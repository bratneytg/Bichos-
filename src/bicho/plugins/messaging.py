"""Mensajes a dispositivos, con varios canales y entrega inteligente.

Un móvil o un televisor no tienen "agente"; por eso Bicho prueba, por este orden, los
canales que ese dispositivo tenga disponible y se queda con el primero que funcione:

  agent   el programa bicho-agent en un PC / portátil / Termux (notificación nativa)
  screen  el dashboard de Bicho abierto en ese dispositivo (la web instalada en el móvil):
          ventana con el mensaje, aviso del navegador, vibración y sonido
  ntfy    la app gratuita ntfy en el móvil, aunque Bicho esté cerrado (hay que vincularla)
  printer (solo si lo pides con via="printer") imprime el texto en una impresora de red

Destinatarios (`to`): un dispositivo (nombre, IP, MAC), `online`, `all`, `tag:niños`,
`owner:Ana` (o `person:Ana`), `kind:tv`, o varios separados por comas.

    [messaging]
    ntfy_url = "https://ntfy.sh"     # o tu servidor ntfy propio; vacío = canal ntfy desactivado
    ntfy_token = "${NTFY_TOKEN}"     # solo si tu servidor ntfy lo exige

Los textos van como datos (JSON); nunca se interpretan como comandos.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import uuid

import aiohttp

from ..context import ActionError
from ..plugin import Plugin

CHANNELS = ("agent", "screen", "ntfy")
BROADCAST = {"all", "todos", "online", "en-linea"}
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
PRIORITIES = {"low": 2, "default": 3, "high": 4, "urgent": 5}
MAX_TEXT = 1000


class Messaging(Plugin):
    name = "messaging"

    async def start(self) -> None:
        self.ntfy_url = str(self.cfg.get("ntfy_url", "") or "").rstrip("/")
        self.topics: dict[str, str] = await self.app.store.kv_get("message.topics", {})
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8))
        self.app.services["messaging"] = self
        a = self.app.actions
        a.register("message.send", self.send, "Envía un mensaje a uno o varios dispositivos (entrega inteligente)", self.name)
        a.register("message.ring", self.ring, "Hace sonar un dispositivo para encontrarlo (agente o dashboard abierto)", self.name)
        a.register("message.pair", self.pair, "Vincula un móvil con la app ntfy (devuelve el tema al que suscribirse)", self.name)
        a.register("message.unpair", self.unpair, "Desvincula ntfy de un dispositivo", self.name)
        a.register("printer.print", self.print_text, "Imprime un texto en una impresora de red (puerto 9100)", self.name)

    async def stop(self) -> None:
        await self.session.close()

    def status(self) -> dict:
        return {"ntfy": bool(self.ntfy_url), "paired": len(self.topics)}

    # --- canales disponibles ---------------------------------------------------
    def _agent_conn(self, dev):
        hub = self.app.services.get("agents")
        return next((c for c in hub.conns.values() if c.mac == dev.mac), None) if hub else None

    def _screens(self, dev) -> int:
        return sum(1 for ip in self.app.screens.values() if dev.ip and ip == dev.ip)

    def channels_for(self, dev) -> list[str]:
        out = []
        if self._agent_conn(dev):
            out.append("agent")
        if self._screens(dev):
            out.append("screen")
        if self.ntfy_url and dev.mac in self.topics:
            out.append("ntfy")
        return out

    # --- enviar -------------------------------------------------------------------
    def _targets(self, to: str):
        devs = self.app.registry.select(to)
        if not devs:
            raise ActionError(f"ningún dispositivo coincide con {to!r}")
        return devs

    async def send(self, to: str, text: str, title: str = "", priority: str = "default",
                   via: str = "auto", sender: str = "Bicho") -> dict:
        text = str(text).strip()[:MAX_TEXT]
        if not text:
            raise ActionError("falta el texto del mensaje")
        priority = priority if priority in PRIORITIES else "default"
        title = str(title).strip()[:80] or f"Mensaje de {sender}"
        sender = str(sender)[:40]
        msg_id = uuid.uuid4().hex[:10]
        broadcast = any(p.strip().lower() in BROADCAST for p in str(to).split(","))
        wanted = self._wanted(via)
        devs = self.app.registry.select(to)
        delivered, failed = [], []
        if not devs:  # puede ser un agente cuyo equipo aún no está en el registro: se busca por id o nombre
            hub = self.app.services.get("agents")
            names = {p.strip().lower() for p in str(to).split(",") if p.strip()}
            conns = [c for c in (hub.conns.values() if hub else []) if {c.id.lower(), c.name.lower()} & names]
            if not conns or "agent" not in wanted:
                raise ActionError(f"ningún dispositivo coincide con {to!r}")
            for c in conns:
                try:
                    await c.ws.send_json({"type": "notify", "title": title, "message": text})
                    delivered.append({"device": c.name, "via": ["agent"]})
                except (ConnectionError, RuntimeError):
                    failed.append(c.name)
        for dev in devs[:100]:
            used = []
            for ch in wanted:
                if await self._deliver(ch, dev, msg_id, title, text, priority, sender):
                    used.append(ch)
                    if via in ("auto", ""):
                        break  # entrega inteligente: basta el primer canal que funcione
            (delivered if used else failed).append({"device": dev.display_name, "via": used} if used else dev.display_name)
        extra_screens = 0
        if broadcast and "screen" in wanted:  # pantallas abiertas que no corresponden a ningún dispositivo conocido
            known = {d.ip for d in devs}
            extra_screens = sum(1 for ip in self.app.screens.values() if ip not in known)
            if extra_screens:
                self._screen_event("*", msg_id, title, text, priority, sender)
        result = {"id": msg_id, "delivered": delivered, "failed": failed, "extra_screens": extra_screens}
        self.app.bus.publish("message.sent", {"id": msg_id, "to": str(to)[:80], "title": title, "text": text,
                                              "sender": sender, "delivered": len(delivered) + extra_screens,
                                              "failed": len(failed)})
        return result

    def _wanted(self, via: str) -> list[str]:
        if via in ("auto", "", None):
            return list(CHANNELS)
        if via == "all":
            return list(CHANNELS)
        chosen = [v.strip() for v in str(via).split(",") if v.strip()]
        bad = [v for v in chosen if v not in (*CHANNELS, "printer")]
        if bad:
            raise ActionError(f"canal desconocido: {', '.join(bad)} (usa {', '.join((*CHANNELS, 'printer'))})")
        return chosen

    async def _deliver(self, channel: str, dev, msg_id, title, text, priority, sender) -> bool:
        try:
            if channel == "agent":
                conn = self._agent_conn(dev)
                if not conn:
                    return False
                await conn.ws.send_json({"type": "notify", "title": title, "message": text})
                return True
            if channel == "screen":
                if not self._screens(dev):
                    return False
                self._screen_event(dev.ip, msg_id, title, text, priority, sender)
                return True
            if channel == "ntfy":
                return await self._ntfy(dev, title, text, priority)
            if channel == "printer":
                await self.print_text(dev.mac, f"{title}\n\n{text}")
                return True
        except (ConnectionError, RuntimeError, OSError, aiohttp.ClientError, asyncio.TimeoutError, ActionError) as exc:
            self.log.info("canal %s falló para %s: %s", channel, dev.display_name, exc)
        return False

    def _screen_event(self, ip: str, msg_id, title, text, priority, sender, kind: str = "message", **extra) -> None:
        self.app.bus.publish("screen." + kind, {"ip": ip, "id": msg_id, "title": title, "text": text,
                                                "priority": priority, "sender": sender, **extra})

    async def _ntfy(self, dev, title: str, text: str, priority: str) -> bool:
        topic = self.topics.get(dev.mac)
        if not (self.ntfy_url and topic):
            return False
        headers = {"Authorization": f"Bearer {self.cfg['ntfy_token']}"} if self.cfg.get("ntfy_token") else {}
        body = {"topic": topic, "title": title, "message": text, "priority": PRIORITIES[priority]}
        async with self.session.post(self.ntfy_url, json=body, headers=headers) as r:
            return r.status < 300

    # --- encontrar un dispositivo --------------------------------------------------
    async def ring(self, to: str, seconds: float = 20) -> dict:
        """Hace sonar el dispositivo. Agente: pitido; dashboard abierto: sirena + vibración hasta que se pare."""
        seconds = max(3.0, min(float(seconds), 120.0))
        msg_id = uuid.uuid4().hex[:10]
        done = []
        for dev in self._targets(to)[:20]:
            used = []
            conn = self._agent_conn(dev)
            if conn:
                try:
                    await conn.ws.send_json({"type": "ring", "seconds": seconds})
                    used.append("agent")
                except (ConnectionError, RuntimeError):
                    pass
            if self._screens(dev):
                self._screen_event(dev.ip, msg_id, "Aquí estoy", "Alguien te está buscando", "urgent", "Bicho",
                                   kind="ring", seconds=seconds)
                used.append("screen")
            if not used and await self._ntfy(dev, "¿Dónde estás?", "Alguien está buscando este dispositivo", "urgent"):
                used.append("ntfy")
            done.append({"device": dev.display_name, "via": used})
        return {"results": done, "found": sum(1 for d in done if d["via"])}

    # --- vincular un móvil con ntfy -----------------------------------------------------
    async def pair(self, device: str) -> dict:
        if not self.ntfy_url:
            raise ActionError("ntfy no está configurado: añade [messaging] ntfy_url en bicho.toml")
        dev = self.app.registry.find(device)
        if not dev:
            raise ActionError(f"dispositivo no encontrado: {device}")
        topic = self.topics.get(dev.mac) or "bicho-" + secrets.token_urlsafe(12).replace("=", "")
        self.topics[dev.mac] = topic
        await self.app.store.kv_set("message.topics", self.topics)
        return {"device": dev.display_name, "server": self.ntfy_url, "topic": topic,
                "howto": f"En el móvil abre la app ntfy, pulsa + y suscríbete al tema «{topic}»"
                         + ("" if self.ntfy_url == "https://ntfy.sh" else f" en el servidor {self.ntfy_url}")}

    async def unpair(self, device: str) -> dict:
        dev = self.app.registry.find(device)
        if not dev:
            raise ActionError(f"dispositivo no encontrado: {device}")
        self.topics.pop(dev.mac, None)
        await self.app.store.kv_set("message.topics", self.topics)
        return {"device": dev.display_name, "paired": False}

    # --- impresora -----------------------------------------------------------------------
    async def print_text(self, device: str, text: str) -> dict:
        dev = self.app.registry.find(device)
        if not dev or not dev.ip:
            raise ActionError(f"dispositivo no encontrado: {device}")
        if dev.kind != "printer" and 9100 not in dev.meta.get("ports", []):
            raise ActionError(f"{dev.display_name} no parece una impresora de red")
        data = (str(text)[:2000].replace("\r", "") .replace("\n", "\r\n") + "\r\n\f").encode("latin-1", "replace")
        port = int(self.cfg.get("printer_port", 9100))
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(dev.ip, port), 4)
            writer.write(data)
            await asyncio.wait_for(writer.drain(), 4)
            writer.close()
            await writer.wait_closed()
        except (OSError, asyncio.TimeoutError) as exc:
            raise ActionError(f"no se pudo imprimir: {exc}") from None
        return {"device": dev.display_name, "bytes": len(data)}


PLUGIN = Messaging
