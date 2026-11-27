"""API REST + WebSocket + dashboard.

  GET  /                      dashboard (sin token; pide el token de admin al abrirlo)
  GET  /api/status            estado general
  GET  /api/whoami            qué dispositivo de la red eres tú (por tu IP)
  GET  /api/devices           dispositivos          PATCH/DELETE /api/devices/{id}
  GET  /api/events?limit&like historial de eventos
  GET  /api/actions           catálogo de acciones  POST /api/actions/{name}  (JSON con parámetros)
  GET  /api/rules             reglas cargadas
  GET  /api/agents            agentes conectados
  GET  /api/messages          historial de mensajes enviados y recibidos
  POST /api/messages          {to, text, title?, priority?, via?}  envía un mensaje (ver plugin messaging)
  POST /hook/{name}           dispara el evento `hook.{name}` (token `hook` en la cabecera Authorization: Bearer)
  WS   /ws                    flujo de eventos en vivo para el dashboard (1.er mensaje: auth)
  WS   /agent                 conexión de agentes (token de agente)
Todo bajo /api y /ws exige el token de administración (cabecera Authorization: Bearer ...).
/hook solo acepta el token `hook`, que no da acceso a nada más.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import WSMsgType, web

from .context import ActionError

if TYPE_CHECKING:  # pragma: no cover
    from .app import Bicho

log = logging.getLogger("bicho.api")
WEB_DIR = Path(__file__).parent / "web"
CSP = "default-src 'self'; connect-src 'self' ws: wss:; img-src 'self' data:; frame-ancestors 'none'"


def _err(message: str, status: int) -> web.Response:
    return web.json_response({"error": message}, status=status)


def _token_ok(given: str, expected: str) -> bool:
    return bool(given) and hmac.compare_digest(given.encode(), expected.encode())


HOOK_NAME = re.compile(r"^[a-z0-9_-]{1,40}$")
HOOK_LIMIT = 30  # disparos por minuto, entre todos


def create_api(app: "Bicho") -> web.Application:
    hook_times: list[float] = []

    @web.middleware
    async def guard(request: web.Request, handler):
        if request.path.startswith("/api/"):
            header = request.headers.get("Authorization", "")
            if not (header.startswith("Bearer ") and _token_ok(header[7:], app.tokens["admin"])):
                await asyncio.sleep(0.3)  # frena la fuerza bruta
                return _err("no autorizado", 401)
        try:
            response = await handler(request)
        except web.HTTPException:
            raise
        except ActionError as exc:
            return _err(str(exc), 400)
        except Exception:
            log.exception("error en %s", request.path)
            return _err("error interno", 500)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = CSP
        response.headers["Cache-Control"] = "no-store"
        return response

    async def body(request: web.Request) -> dict:
        if not request.can_read_body:
            return {}
        try:
            data = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text='{"error": "JSON no válido"}', content_type="application/json")
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text='{"error": "se esperaba un objeto JSON"}', content_type="application/json")
        return data

    def device_json(d):
        agents = app.services.get("agents")
        msg = app.services.get("messaging")
        return {**d.to_dict(), "agent": agents.agent_for_mac(d.mac) if agents else None,
                "channels": msg.channels_for(d) if msg else []}

    # --- handlers -----------------------------------------------------------------
    async def index(_):
        return web.FileResponse(WEB_DIR / "index.html")

    async def service_worker(_):
        return web.FileResponse(WEB_DIR / "sw.js", headers={"Content-Type": "text/javascript", "Service-Worker-Allowed": "/"})

    async def manifest(_):
        return web.FileResponse(WEB_DIR / "manifest.webmanifest", headers={"Content-Type": "application/manifest+json"})

    async def status(_):
        return web.json_response(app.status())

    async def whoami(request):
        """¿Qué dispositivo de la red está usando el dashboard ahora mismo? (por la IP de la conexión)"""
        ip = request.remote or ""
        dev = app.registry.by_ip(ip)
        return web.json_response({"ip": ip, "mac": dev.mac if dev else None})

    async def devices(_):
        return web.json_response([device_json(d) for d in app.registry.list()])

    async def device_patch(request):
        data = await body(request)
        try:
            dev = app.registry.update(request.match_info["ref"], **data)
        except KeyError as exc:
            return _err(str(exc).strip("'\""), 404)
        except ValueError as exc:
            return _err(str(exc), 400)
        return web.json_response(device_json(dev))

    async def device_delete(request):
        try:
            await app.registry.forget(request.match_info["ref"])
        except KeyError as exc:
            return _err(str(exc).strip("'\""), 404)
        return web.json_response({"ok": True})

    async def events(request):
        limit = int(request.query.get("limit", 100)) if request.query.get("limit", "100").isdigit() else 100
        return web.json_response(await app.store.recent_events(limit, request.query.get("like")))

    async def actions_list(_):
        return web.json_response(app.actions.list())

    async def action_call(request):
        name = request.match_info["name"]
        if not app.actions.has(name):
            return _err(f"acción desconocida: {name}", 404)
        result = await app.actions.call(name, **await body(request))
        return web.json_response({"ok": True, "result": result})

    async def rules(_):
        return web.json_response(app.rules.describe())

    async def agents_list(_):
        return web.json_response(await app.actions.call("agent.list") if app.actions.has("agent.list") else [])

    async def messages_list(request):
        limit = int(request.query["limit"]) if request.query.get("limit", "").isdigit() else 40
        return web.json_response(await app.store.recent_events(limit, "message.*"))

    async def message_send(request):
        data = await body(request)
        if not data.get("text"):
            return _err("falta 'text'", 400)
        if app.actions.has("message.send"):
            params = {k: data[k] for k in ("title", "priority", "via") if k in data}
            result = await app.actions.call("message.send", to=data.get("to") or "online", text=data["text"],
                                            sender=str(data.get("sender") or "Dashboard")[:40], **params)
            return web.json_response(result)
        if not app.actions.has("agent.message"):
            return _err("ni messaging ni agents están activos", 400)
        result = await app.actions.call("agent.message", text=data["text"], to=data.get("to"), sender="dashboard")
        app.bus.publish("message.sent", {"to": data.get("to") or "todos", "text": str(data["text"])[:200]})
        return web.json_response(result)

    async def hook(request):
        """Entrada para atajos del móvil, Tasker, IFTTT, scripts...: dispara `hook.<name>` con el JSON recibido."""
        header = request.headers.get("Authorization", "")
        given = header[7:] if header.startswith("Bearer ") else request.headers.get("X-Bicho-Token", "")
        if not _token_ok(given, app.tokens["hook"]):
            await asyncio.sleep(0.3)
            return _err("no autorizado", 401)
        name = request.match_info["name"]
        if not HOOK_NAME.match(name):
            return _err("nombre no válido (a-z, 0-9, - y _, máx. 40)", 400)
        now = time.monotonic()
        while hook_times and now - hook_times[0] > 60:
            hook_times.pop(0)
        if len(hook_times) >= HOOK_LIMIT:
            return _err("demasiados disparos por minuto", 429)
        hook_times.append(now)
        data = await body(request) if request.can_read_body else {}
        flat = {str(k)[:40]: (v if isinstance(v, (int, float, bool)) or v is None else str(v)[:500])
                for k, v in list(data.items())[:20]}
        app.bus.publish(f"hook.{name}", {**flat, "ip": request.remote or ""})
        return web.json_response({"ok": True, "event": f"hook.{name}"})

    async def ws_dashboard(request):
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=4096)
        await ws.prepare(request)
        try:
            first = await asyncio.wait_for(ws.receive_json(), 10)
        except (asyncio.TimeoutError, ValueError, TypeError):
            await ws.close(code=4400)
            return ws
        if first.get("type") != "auth" or not _token_ok(str(first.get("token", "")), app.tokens["admin"]):
            await asyncio.sleep(0.3)
            await ws.close(code=4401, message=b"no autorizado")
            return ws
        queue: asyncio.Queue = asyncio.Queue(maxsize=500)

        def on_event(ev):
            if queue.full():
                queue.get_nowait()  # cliente lento: descarta lo más antiguo
            queue.put_nowait(ev.to_dict())

        unsubscribe = app.bus.subscribe("*", on_event)
        app.screens[id(ws)] = request.remote or ""
        try:
            await ws.send_json({"type": "ready"})

            async def pump():
                while True:
                    await ws.send_json({"type": "event", **await queue.get()})

            sender = asyncio.create_task(pump())
            try:
                async for msg in ws:  # solo para detectar el cierre
                    if msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                        break
            finally:
                sender.cancel()
        finally:
            unsubscribe()
            app.screens.pop(id(ws), None)
        return ws

    async def ws_agent(request):
        hub = app.services.get("agents")
        if not hub:
            return _err("el plugin agents no está activo", 503)
        return await hub.handle(request)

    api = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    api.add_routes([
        web.get("/", index),
        web.get("/sw.js", service_worker),
        web.get("/manifest.webmanifest", manifest),
        web.get("/api/status", status),
        web.get("/api/whoami", whoami),
        web.get("/api/devices", devices),
        web.patch("/api/devices/{ref}", device_patch),
        web.delete("/api/devices/{ref}", device_delete),
        web.get("/api/events", events),
        web.get("/api/actions", actions_list),
        web.post("/api/actions/{name}", action_call),
        web.get("/api/rules", rules),
        web.get("/api/agents", agents_list),
        web.get("/api/messages", messages_list),
        web.post("/api/messages", message_send),
        web.post("/hook/{name}", hook),
        web.get("/ws", ws_dashboard),
        web.get("/agent", ws_agent),
        web.static("/static", WEB_DIR, follow_symlinks=False),
    ])
    return api
