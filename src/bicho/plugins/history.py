"""Historial de conexión por dispositivo: cuándo estuvo en la red, % de disponibilidad
y a qué horas suele estar conectado (últimos 7 días).

Acción: device.history(device, hours=24). Se guarda en SQLite y se poda a 30 días.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime

from ..context import ActionError
from ..plugin import Plugin

KEEP_DAYS = 30
Session = tuple[float, float | None]


def compute_history(sessions: list[Session], now: float, hours: float, since_seen: float) -> dict:
    """Disponibilidad en la ventana y perfil horario (7 días). Función pura: se prueba sin red."""
    def overlap(a: float, b: float) -> float:
        total = 0.0
        for start, end in sessions:
            lo, hi = max(a, start), min(b, end if end is not None else now)
            if hi > lo:
                total += hi - lo
        return total

    window_start = max(now - hours * 3600, since_seen)
    span = max(now - window_start, 1.0)
    uptime = min(100.0, 100 * overlap(window_start, now) / span)

    # perfil horario: para cada hora del día, qué fracción del tiempo estuvo conectado en los últimos 7 días
    hourly_on, hourly_all = [0.0] * 24, [0.0] * 24
    slot = int(now // 3600) * 3600
    for i in range(7 * 24):
        a, b = slot - i * 3600, slot - i * 3600 + 3600
        if b <= since_seen:
            break
        a_eff, b_eff = max(a, since_seen), min(b, now)
        if b_eff <= a_eff:
            continue
        h = datetime.fromtimestamp(a).hour
        hourly_all[h] += b_eff - a_eff
        hourly_on[h] += overlap(a_eff, b_eff)
    hourly = [round(100 * on / all_) if all_ else 0 for on, all_ in zip(hourly_on, hourly_all)]
    recent = [{"start": s, "end": e} for s, e in reversed(sessions[-20:])]
    return {"uptime_pct": round(uptime, 1), "connections": len(sessions), "hourly": hourly, "sessions": recent}


class History(Plugin):
    name = "history"

    async def start(self) -> None:
        self.open: dict[str, float] = await self.app.store.open_sessions()
        self._lock = asyncio.Lock()
        bus = self.app.bus
        bus.subscribe("discovery.sweep", self._on_sweep)
        for topic in ("device.online", "device.offline", "device.new"):
            bus.subscribe(topic, self._on_device)
        self.app.actions.register("device.history", self.history, "Historial de conexión de un dispositivo", self.name)

    async def _on_sweep(self, event) -> None:
        await self._reconcile(list(self.app.registry.devices.values()))
        await self.app.store.prune_sessions(time.time() - KEEP_DAYS * 86400)

    async def _on_device(self, event) -> None:
        dev = self.app.registry.devices.get(event.data.get("mac", ""))
        if dev:
            await self._reconcile([dev])

    async def _reconcile(self, devices) -> None:
        """Alinea las sesiones abiertas con el estado real (sirve también tras reiniciar el servicio)."""
        async with self._lock:
            store = self.app.store
            for dev in devices:
                if dev.online and dev.mac not in self.open:
                    self.open[dev.mac] = dev.last_seen or time.time()
                    await store.session_open(dev.mac, self.open[dev.mac])
                elif not dev.online and dev.mac in self.open:
                    del self.open[dev.mac]
                    await store.session_close(dev.mac, dev.last_seen or time.time())

    async def history(self, device: str, hours: float = 24) -> dict:
        dev = self.app.registry.find(device)
        if not dev:
            raise ActionError(f"dispositivo no encontrado: {device}")
        hours = max(1.0, min(float(hours), 24 * 30))
        now = time.time()
        sessions = await self.app.store.sessions(dev.mac, now - max(hours, 168) * 3600)
        return {"device": dev.display_name, "online": dev.online, "hours": hours,
                **compute_history(sessions, now, hours, dev.first_seen or now - 3600)}


PLUGIN = History
