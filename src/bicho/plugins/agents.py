"""Hub de agentes: los "bichitos" (bicho-agent) que corren en PCs, portátiles o
móviles (Termux) se conectan por WebSocket y permiten comunicación bidireccional.

Hub -> agente:  notify | message | command (solo comandos que el propio agente permite)
Agente -> hub:  hello | heartbeat+telemetría | message | result

El agente usa su propio token (`agent`), que no da acceso a la API de administración.
Más detalles en docs/PROTOCOL.md.
"""

from __future__ import annotations

import asyncio
import hmac
import itertools
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from aiohttp import WSMsgType, web

from ..context import ActionError
from ..netutil import normalize_mac
from ..plugin import Plugin

MAX_AGENTS = 200
HELLO_TIMEOUT = 10
MAX_MSG = 64 * 1024


@dataclass
class AgentConn:
    id: str
    name: str
    ip: str
    ws: web.WebSocketResponse
    platform: str = ""
    mac: str = ""
    connected: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    telemetry: dict[str, Any] = field(default_factory=dict)
    capabilities: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "ip": self.ip, "platform": self.platform, "mac": self.mac,
                "connected": self.connected, "last_seen": self.last_seen, "telemetry": self.telemetry,
                "capabilities": self.capabilities}


class Agents(Plugin):
    name = "agents"

    async def start(self) -> None:
        self.conns: dict[str, AgentConn] = {}
        self._pending: dict[str, asyncio.Future] = {}
        self._ids = itertools.count(1)
        self.app.services["agents"] = self
        a = self.app.actions
        a.register("agent.list", self.list, "Agentes conectados", self.name)
        a.register("agent.notify", self.notify, "Notificación en pantalla (to = nombre/id o vacío para todos)", self.name)
        a.register("agent.message", self.message, "Mensaje de texto a un agente o a todos", self.name)
        a.register("agent.say", self.say, "Un agente lee un texto en voz alta", self.name)
        a.register("agent.ring", self.ring, "Un agente emite un pitido para encontrarlo", self.name)
        a.register("agent.clipboard", self.clipboard, "Copia un texto al portapapeles de un agente (si su dueño lo permite)", self.name)
        a.register("agent.command", self.command, "Ejecuta un comando permitido por el agente", self.name)

    async def stop(self) -> None:
        for conn in list(self.conns.values()):
            await conn.ws.close(code=1001, message=b"bicho apagandose")

    def status(self) -> dict:
        return {"connected": len(self.conns)}

    # --- acciones -------------------------------------------------------------
    def list(self) -> list[dict]:
        return [c.to_dict() for c in self.conns.values()]

    def _targets(self, to: str | None) -> list[AgentConn]:
        if not to or to == "all":
            return list(self.conns.values())
        low = to.lower()
        hits = [c for c in self.conns.values() if low in (c.id.lower(), c.name.lower())]
        if not hits:
            dev = self.app.registry.find(to)
            hits = [c for c in self.conns.values() if dev and c.mac == dev.mac]
        if not hits:
            raise ActionError(f"agente no conectado: {to}")
        return hits

    async def _send(self, conns: list[AgentConn], payload: dict) -> int:
        delivered = 0
        for c in conns:
            try:
                await c.ws.send_json(payload)
                delivered += 1
            except (ConnectionError, RuntimeError):
                pass
        return delivered

    async def notify(self, title: str, message: str = "", to: str | None = None) -> dict:
        n = await self._send(self._targets(to) if to else list(self.conns.values()),
                             {"type": "notify", "title": title, "message": message})
        return {"delivered": n}

    async def message(self, text: str, to: str | None = None, sender: str = "bicho") -> dict:
        n = await self._send(self._targets(to), {"type": "message", "from": sender, "text": str(text)[:2000]})
        return {"delivered": n}

    async def _capable(self, to: str, capability: str, payload: dict) -> dict:
        targets = [c for c in self._targets(to) if capability in c.capabilities]
        if not targets:
            raise ActionError(f"ningún agente de {to!r} admite «{capability}» (¿versión antigua o sin permiso?)")
        return {"delivered": await self._send(targets, payload)}

    async def say(self, text: str, to: str | None = None) -> dict:
        return await self._capable(to or "all", "say", {"type": "say", "text": str(text)[:500]})

    async def ring(self, to: str | None = None, seconds: float = 10) -> dict:
        return await self._capable(to or "all", "ring", {"type": "ring", "seconds": max(1.0, min(float(seconds), 60.0))})

    async def clipboard(self, to: str, text: str) -> dict:
        return await self._capable(to, "clipboard", {"type": "clipboard", "text": str(text)[:2000]})

    async def command(self, to: str, name: str, timeout: float = 15) -> dict:
        """Pide al agente ejecutar `name`; el agente solo ejecuta lo que su dueño permitió con --allow."""
        targets = self._targets(to)
        if len(targets) != 1:
            raise ActionError("indica un único agente")
        cmd_id = f"c{next(self._ids)}"
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[cmd_id] = fut
        try:
            await targets[0].ws.send_json({"type": "command", "id": cmd_id, "name": name})
            return await asyncio.wait_for(fut, min(float(timeout), 60))
        except asyncio.TimeoutError:
            raise ActionError("el agente no respondió a tiempo") from None
        finally:
            self._pending.pop(cmd_id, None)

    def agent_for_mac(self, mac: str) -> str | None:
        return next((c.id for c in self.conns.values() if c.mac == mac), None)

    # --- conexión WebSocket (la monta api.py en /agent) -----------------------------
    async def handle(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=MAX_MSG)
        await ws.prepare(request)
        conn: AgentConn | None = None
        try:
            hello = await asyncio.wait_for(ws.receive_json(), HELLO_TIMEOUT)
            token = str(hello.get("token", ""))
            if hello.get("type") != "hello" or not hmac.compare_digest(token, self.app.tokens["agent"]):
                await asyncio.sleep(0.5)
                await ws.close(code=4401, message=b"token invalido")
                return ws
            if len(self.conns) >= MAX_AGENTS:
                await ws.close(code=4429, message=b"demasiados agentes")
                return ws
            conn = self._register(ws, hello, request.remote or "")
            await ws.send_json({"type": "welcome", "id": conn.id, "server": "bicho"})
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    await self._on_message(conn, msg.json())
                elif msg.type == WSMsgType.ERROR:
                    break
        except (asyncio.TimeoutError, ValueError, TypeError):
            if not ws.closed:
                await ws.close(code=4400, message=b"protocolo invalido")
        finally:
            if conn and self.conns.get(conn.id) is conn:
                del self.conns[conn.id]
                self.app.bus.publish("agent.offline", {"id": conn.id, "name": conn.name})
        return ws

    def _register(self, ws, hello: dict, ip: str) -> AgentConn:
        name = str(hello.get("name") or "agente")[:40]
        agent_id = str(hello.get("id") or uuid.uuid4().hex[:8])[:40]
        old = self.conns.get(agent_id)
        if old:  # reconexión: la sesión anterior queda obsoleta
            asyncio.create_task(old.ws.close(code=4000, message=b"reemplazado"))
        dev = self.app.registry.by_ip(ip)
        mac = dev.mac if dev else (normalize_mac(str(hello.get("mac", ""))) or "")
        conn = AgentConn(agent_id, name, ip, ws, str(hello.get("platform", ""))[:60], mac,
                         capabilities=[str(c)[:40] for c in hello.get("capabilities", [])][:50])
        self.conns[agent_id] = conn
        if mac:
            self.app.registry.observe(mac, ip=ip, hostname=name if not (dev and dev.hostname) else None, source="agent")
        self.app.bus.publish("agent.online", {"id": agent_id, "name": name, "ip": ip, "mac": mac})
        return conn

    async def _on_message(self, conn: AgentConn, msg: dict) -> None:
        conn.last_seen = time.time()
        kind = msg.get("type")
        if kind == "heartbeat":
            conn.telemetry = {k: msg["data"][k] for k in list(msg.get("data", {}))[:20]} if isinstance(msg.get("data"), dict) else {}
            if conn.mac:  # el latido del agente mantiene "online" al dispositivo aunque ARP falle
                self.app.registry.observe(conn.mac, ip=conn.ip, source="agent")
            self.app.bus.publish("agent.telemetry", {"id": conn.id, "name": conn.name, **conn.telemetry})
        elif kind == "message":
            text, to = str(msg.get("text", ""))[:2000], msg.get("to")
            self.app.bus.publish("message.received", {"from": conn.name, "agent": conn.id, "text": text, "to": to or "bicho"})
            if to:
                try:
                    await self.message(text, to=str(to), sender=conn.name)
                except ActionError:
                    await conn.ws.send_json({"type": "error", "error": f"destino no disponible: {to}"})
        elif kind == "result":
            fut = self._pending.get(str(msg.get("id")))
            if fut and not fut.done():
                fut.set_result({"ok": bool(msg.get("ok")), "output": str(msg.get("output", ""))[:4000]})


PLUGIN = Agents
