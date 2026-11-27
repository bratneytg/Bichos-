"""Resumen de la red: qué ha pasado en las últimas 24 h.

    [digest]
    at = "08:00"          # hora local a la que enviarlo cada día (vacío = solo bajo demanda)

Acciones: digest.now (devuelve el texto) y digest.send (lo manda por todos los canales de notify).
Necesita el plugin `scheduler` para el envío diario.
"""

from __future__ import annotations

import time

from ..plugin import Plugin


class Digest(Plugin):
    name = "digest"

    async def start(self) -> None:
        at = str(self.cfg.get("at", "") or "")
        a = self.app.actions
        a.register("digest.now", self.now, "Resumen de las últimas 24 h", self.name)
        a.register("digest.send", self.send, "Envía el resumen por los canales de notificación", self.name)
        if at:
            self.app.bus.subscribe(f"time.at.{at}", self._daily)

    async def _daily(self, event) -> None:
        try:
            await self.send()
        except Exception:
            self.log.exception("no se pudo enviar el resumen diario")

    async def now(self) -> dict:
        store, reg = self.app.store, self.app.registry
        since = time.time() - 86400
        new = [e for e in await store.recent_events(500, "device.new") if e["ts"] >= since and not e["data"].get("baseline")]
        downs = [e for e in await store.recent_events(500, "net.up") if e["ts"] >= since]
        down_secs = sum(float(e["data"].get("down_for") or 0) for e in downs)
        devices = list(reg.devices.values())
        online = [d for d in devices if d.online]
        lines = [f"{len(online)} de {len(devices)} dispositivos en línea."]
        presence = self.app.plugins.get("presence")
        if presence:
            who = presence.who()
            if who:
                lines.append("En casa: " + (", ".join(p for p, v in who.items() if v["home"]) or "nadie") + ".")
        if downs:
            lines.append(f"Internet se cayó {len(downs)} vez/veces ({round(down_secs / 60, 1)} min en total).")
        else:
            lines.append("Internet sin caídas.")
        if new:
            lines.append("Dispositivos nuevos: " + ", ".join(e["data"].get("display_name", "?") for e in new[:8]) + ".")
        untrusted = [d.display_name for d in online if not d.trusted]
        if untrusted:
            lines.append("Sin marcar como de confianza: " + ", ".join(untrusted[:8]) + ".")
        low = [f"{c['name']} ({c['telemetry']['battery']}%)" for c in self._agents() if c["telemetry"].get("battery", 100) < 20]
        if low:
            lines.append("Batería baja: " + ", ".join(low) + ".")
        return {"title": "Resumen de tu red", "text": "\n".join(lines)}

    def _agents(self) -> list[dict]:
        hub = self.app.services.get("agents")
        return hub.list() if hub else []

    async def send(self) -> dict:
        d = await self.now()
        if self.app.actions.has("notify.send"):
            await self.app.actions.call("notify.send", title=d["title"], message=d["text"])
        return d


PLUGIN = Digest
