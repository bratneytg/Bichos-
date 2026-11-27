import asyncio

import aiohttp
import pytest

from bicho.api import create_api


@pytest.fixture
async def client(bicho, aiohttp_client):
    return await aiohttp_client(create_api(bicho))


def auth(bicho, role="admin"):
    return {"Authorization": f"Bearer {bicho.tokens[role]}"}


async def test_api_requires_admin_token(client, bicho):
    assert (await client.get("/api/devices")).status == 401
    assert (await client.get("/api/devices", headers={"Authorization": "Bearer mal"})).status == 401
    # el token de agente NO sirve para la API de administración
    assert (await client.get("/api/devices", headers=auth(bicho, "agent"))).status == 401
    r = await client.get("/api/devices", headers=auth(bicho))
    assert r.status == 200 and len(await r.json()) == 6


async def test_dashboard_is_public_with_security_headers(client):
    r = await client.get("/")
    assert r.status == 200 and "Content-Security-Policy" in r.headers
    assert (await client.get("/static/app.js")).status == 200
    assert (await client.get("/static/../app.py")).status in (403, 404)


async def test_status_actions_rules(client, bicho):
    h = auth(bicho)
    status = await (await client.get("/api/status", headers=h)).json()
    assert status["devices"]["total"] == 6 and status["plugins"]["router"] == "ok"
    names = {a["name"] for a in await (await client.get("/api/actions", headers=h)).json()}
    assert {"wifi.disable", "wol.wake", "agent.notify", "device.update", "discovery.scan"} <= names
    assert len(await (await client.get("/api/rules", headers=h)).json()) == 5  # reglas incluidas


async def test_call_action_and_errors(client, bicho):
    h = auth(bicho)
    r = await client.post("/api/actions/wifi.disable", json={"network": "guest"}, headers=h)
    assert r.status == 200 and (await r.json())["result"]["enabled"] is False
    assert (await client.post("/api/actions/nope", headers=h)).status == 404
    assert (await client.post("/api/actions/wifi.disable", json={"bogus": 1}, headers=h)).status == 400
    assert (await client.post("/api/actions/wifi.disable", data="no json", headers=h)).status == 400
    assert (await client.post("/api/actions/router.reboot", json={}, headers=h)).status == 400


async def test_patch_device(client, bicho):
    h = auth(bicho)
    r = await client.patch("/api/devices/b8:27:eb:00:00:20", json={"name": "Servidor", "trusted": True}, headers=h)
    assert (await r.json())["display_name"] == "Servidor"
    assert (await client.patch("/api/devices/xx", json={"name": "a"}, headers=h)).status == 404
    assert (await client.patch("/api/devices/b8:27:eb:00:00:20", json={"mac": "x"}, headers=h)).status == 400


async def test_events_history_is_persisted(client, bicho):
    await bicho.bus.drain()
    await asyncio.sleep(0.1)
    events = await (await client.get("/api/events?like=device.*", headers=auth(bicho))).json()
    assert events and all(e["topic"].startswith("device.") for e in events)


async def test_dashboard_websocket_auth_and_stream(client, bicho):
    async with client.ws_connect("/ws") as ws:
        await ws.send_json({"type": "auth", "token": "mal"})
        msg = await ws.receive()
        assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
    async with client.ws_connect("/ws") as ws:
        await ws.send_json({"type": "auth", "token": bicho.tokens["admin"]})
        assert (await ws.receive_json())["type"] == "ready"
        bicho.bus.publish("wifi.changed", {"network": "3", "enabled": False})
        ev = await asyncio.wait_for(ws.receive_json(), 2)
        assert ev["type"] == "event" and ev["topic"] == "wifi.changed"


async def agent_hello(client, bicho, name="pc", **kw):
    ws = await client.ws_connect("/agent")
    await ws.send_json({"type": "hello", "token": bicho.tokens["agent"], "id": name, "name": name, **kw})
    welcome = await ws.receive_json()
    assert welcome["type"] == "welcome"
    return ws


async def test_agent_rejects_wrong_token(client, bicho):
    ws = await client.ws_connect("/agent")
    await ws.send_json({"type": "hello", "token": bicho.tokens["admin"], "name": "x"})  # el de admin tampoco vale
    assert (await ws.receive()).type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
    assert bicho.plugins["agents"].conns == {}


async def test_agent_notify_message_and_command_roundtrip(client, bicho):
    seen = []
    bicho.bus.subscribe("agent.*", lambda e: seen.append(e.topic))
    bicho.bus.subscribe("message.received", lambda e: seen.append((e.topic, e.data["text"])))
    ws = await agent_hello(client, bicho, "salon", platform="Windows")
    assert [a["name"] for a in await bicho.actions.call("agent.list")] == ["salon"]

    await bicho.actions.call("agent.notify", title="Hola", message="mundo")
    assert await ws.receive_json() == {"type": "notify", "title": "Hola", "message": "mundo"}
    await bicho.actions.call("agent.message", text="ey", to="salon")
    assert (await ws.receive_json())["text"] == "ey"

    task = asyncio.create_task(bicho.actions.call("agent.command", to="salon", name="bloquear"))
    cmd = await ws.receive_json()
    assert cmd["type"] == "command" and cmd["name"] == "bloquear"
    await ws.send_json({"type": "result", "id": cmd["id"], "ok": True, "output": "hecho"})
    assert await task == {"ok": True, "output": "hecho"}

    await ws.send_json({"type": "message", "text": "buenas"})
    await ws.send_json({"type": "heartbeat", "data": {"battery": 80}})
    await asyncio.sleep(0.1)
    await bicho.bus.drain()
    assert ("message.received", "buenas") in seen and bicho.plugins["agents"].conns["salon"].telemetry == {"battery": 80}
    await ws.close()
    await asyncio.sleep(0.1)
    assert "agent.offline" in seen


async def test_agent_links_to_known_device_by_ip(client, bicho):
    # en los tests la conexión llega desde 127.0.0.1: lo registramos como un dispositivo conocido
    bicho.registry.observe("de:ad:be:ef:00:01", ip="127.0.0.1", source="arp")
    ws = await agent_hello(client, bicho, "local")
    assert bicho.plugins["agents"].conns["local"].mac == "de:ad:be:ef:00:01"
    devices = await (await client.get("/api/devices", headers=auth(bicho))).json()
    assert [d["agent"] for d in devices if d["mac"] == "de:ad:be:ef:00:01"] == ["local"]
    await ws.close()


async def test_post_message_endpoint(client, bicho):
    ws = await agent_hello(client, bicho, "movil")
    r = await client.post("/api/messages", json={"text": "cena lista", "to": "movil"}, headers=auth(bicho))
    body = await r.json()
    assert body["delivered"] == [{"device": "movil", "via": ["agent"]}] and body["failed"] == []
    assert await ws.receive_json() == {"type": "notify", "title": "Mensaje de Dashboard", "message": "cena lista"}
    assert (await client.post("/api/messages", json={}, headers=auth(bicho))).status == 400
    await ws.close()


async def test_pwa_files_are_public_and_valid(client):
    import json

    m = await client.get("/manifest.webmanifest")
    assert m.status == 200 and "manifest+json" in m.headers["Content-Type"]
    manifest = json.loads(await m.text())
    assert manifest["display"] == "standalone" and {i["sizes"] for i in manifest["icons"]} == {"192x192", "512x512"}
    for icon in manifest["icons"]:
        png = await (await client.get(icon["src"])).read()
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
    sw = await client.get("/sw.js")
    assert sw.status == 200 and sw.headers["Service-Worker-Allowed"] == "/" and "javascript" in sw.headers["Content-Type"]


def test_service_worker_never_caches_private_paths():
    from pathlib import Path

    sw = (Path(__file__).parent.parent / "src/bicho/web/sw.js").read_text(encoding="utf-8")
    shell = sw.split("const SHELL = [")[1].split("]")[0]
    assert "/api" not in shell and "/ws" not in shell and "/agent" not in shell
