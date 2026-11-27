"""Salud de la conexión: latencia, pérdida y caídas de Internet.

Distingue "falla el router/wifi" de "el router responde pero no hay Internet"
(problema del operador). Eventos: net.health (cada ciclo), net.down, net.up.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections import deque

from ..netutil import ping, tcp_connect
from ..plugin import Plugin


class Health(Plugin):
    name = "health"

    async def start(self) -> None:
        self.history: dict[str, deque] = {}
        self.fails = 0
        self.down_since: float | None = None
        self.last: dict = {}
        self.app.actions.register("health.status", lambda: self.last, "Último estado de la conexión", self.name)
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._task.cancel()

    def status(self) -> dict:
        return self.last

    async def measure(self, host: str, is_gateway: bool) -> float | None:
        """Latencia en ms o None. Sustituible en tests."""
        if self.app.config.get("discovery", {}).get("simulate"):
            return None if random.random() < 0.02 else round(random.uniform(2, 9) if is_gateway else random.uniform(12, 40), 1)
        result = await ping(host)
        if result is None and not is_gateway:
            result = await tcp_connect(host, 443)  # algunos ISP filtran ICMP
        return result

    async def _loop(self) -> None:
        while True:
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception:
                self.log.exception("fallo midiendo la conexión")
            await asyncio.sleep(max(5, int(self.cfg.get("interval", 30))))

    async def check(self) -> None:
        gateway = self.app.services.get("gateway")
        targets = [gateway if t == "gateway" else t for t in self.cfg.get("targets", ["gateway", "1.1.1.1"])]
        targets = [t for t in targets if t]
        if not targets:
            return
        results = dict(zip(targets, await asyncio.gather(*(self.measure(t, t == gateway) for t in targets))))
        for host, ms in results.items():
            self.history.setdefault(host, deque(maxlen=20)).append(ms)
        external = [ms for h, ms in results.items() if h != gateway]
        gw_ms = results.get(gateway)
        internet_ok = any(ms is not None for ms in external) if external else gw_ms is not None
        ext_ms = min((ms for ms in external if ms is not None), default=None)
        samples = [s for h in self.history.values() for s in h]
        loss = round(100 * sum(s is None for s in samples) / len(samples), 1) if samples else 0.0
        self.last = {"ts": time.time(), "internet": internet_ok, "gateway_ms": gw_ms, "internet_ms": ext_ms, "loss_pct": loss}
        self.app.bus.publish("net.health", self.last)

        if internet_ok:
            self.fails = 0
            if self.down_since:
                self.app.bus.publish("net.up", {"down_for": int(time.time() - self.down_since)})
                self.down_since = None
        else:
            self.fails += 1
            if self.fails >= int(self.cfg.get("down_after", 3)) and not self.down_since:
                self.down_since = time.time()
                reason = (
                    "El router responde pero no hay Internet (posible avería del operador)"
                    if gw_ms is not None
                    else "El router no responde (revisa wifi/cable o el propio router)"
                )
                self.app.bus.publish("net.down", {"reason": reason})


PLUGIN = Health
