"""Mensajería, historial, recordatorios, escenas, herramientas, resumen, HTTP, webhooks y alertas nuevas."""

import asyncio
import time
from datetime import datetime

import aiohttp
import pytest
from aiohttp import web

from bicho.api import create_api
from bicho.app import Bicho
from bicho.context import ActionError
from bicho.plugins import reminders, tools
from bicho.plugins.history import compute_history
from tests.conftest import make_config

PIXEL = "a2:11:22:33:44:31"   # pixel-9, 192.168.50.31
IPHONE = "a2:11:22:33:44:32"  # iphone-de-ana, 192.168.50.32
TV = "00:11:22:33:44:40"
PRINTER = "00:11:22:33:44:50"


@pytest.fixture
async def client(bicho, aiohttp_client):
    return await aiohttp_client(create_api(bicho))


def auth(bicho, role="admin"):
    return {"Authorization": f"Bearer {bicho.tokens[role]}"}


async def events(bicho, pattern):
    await bicho.bus.drain()
    return [e for e in await bicho.store.recent_events(200, pattern)]


async def connect_agent(client, bicho, mac, caps=("notify", "message"), agent_id="pc1"):
    ws = await client.ws_connect("/agent")
    await ws.send_json({"type": "hello", "token": bicho.tokens["agent"], "id": agent_id, "name": agent_id,
                        "mac": mac, "capabilities": list(caps)})
    assert (await ws.receive_json())["type"] == "welcome"
    return ws


# ---------------------------------------------------------------- selectores
async def test_select_by_tag_owner_kind_online(bicho):
    reg = bicho.registry
    reg.update(PIXEL, tags=["niños", "movil"], owner="Ana")
    reg.update(IPHONE, tags=["Niños"], owner="Ana")
    assert {d.mac for d in reg.select("tag:niños")} == {PIXEL, IPHONE}
    assert {d.mac for d in reg.select("owner:ana")} == {PIXEL, IPHONE}
    assert {d.mac for d in reg.select("person:Ana, kind:printer")} == {PIXEL, IPHONE, PRINTER}
    assert len(reg.select("all")) == 6 and len(reg.select("online")) == 6
    assert [d.mac for d in reg.select("192.168.50.40")] == [TV]
    assert reg.select("tag:nada") == [] and reg.select("") == []


# ---------------------------------------------------------------- mensajes
async def test_message_to_open_dashboard_screen(bicho):
    bicho.screens[1] = "192.168.50.32"  # el móvil de Ana tiene el dashboard abierto
    got = []
    bicho.bus.subscribe("screen.*", lambda e: got.append((e.topic, e.data)))
    res = await bicho.actions.call("message.send", to="iphone-de-ana", text="Hola Ana", sender="Papá")
    await bicho.bus.drain()
    assert res["delivered"] == [{"device": "iphone-de-ana", "via": ["screen"]}] and res["failed"] == []
    topic, data = got[0]
    assert topic == "screen.message" and data["ip"] == "192.168.50.32" and data["text"] == "Hola Ana"
    assert data["title"] == "Mensaje de Papá"
    # los mensajes de pantalla no se guardan dos veces en el historial
    assert not await events(bicho, "screen.*") and len(await events(bicho, "message.sent")) == 1


async def test_message_prefers_agent_then_falls_back(bicho, client):
    ws = await connect_agent(client, bicho, PIXEL)
    res = await bicho.actions.call("message.send", to=PIXEL, text="Cena lista", title="Casa")
    assert res["delivered"][0]["via"] == ["agent"]
    assert await ws.receive_json() == {"type": "notify", "title": "Casa", "message": "Cena lista"}
    await ws.close()
    await asyncio.sleep(0.05)
    res = await bicho.actions.call("message.send", to=PIXEL, text="¿Sigues ahí?")
    assert res["delivered"] == [] and len(res["failed"]) == 1  # sin agente, sin pantalla y sin ntfy


async def test_message_all_channels_and_validation(bicho, client):
    ws = await connect_agent(client, bicho, PIXEL)
    bicho.screens[1] = "127.0.0.1"  # el agente se conecta desde aquí, así que el dispositivo pasa a tener esta IP
    res = await bicho.actions.call("message.send", to=PIXEL, text="doble", via="all")
    assert res["delivered"][0]["via"] == ["agent", "screen"]
    await ws.receive_json()
    with pytest.raises(ActionError, match="ningún dispositivo"):
        await bicho.actions.call("message.send", to="tag:nadie", text="x")
    with pytest.raises(ActionError, match="falta el texto"):
        await bicho.actions.call("message.send", to="online", text="   ")
    with pytest.raises(ActionError, match="canal desconocido"):
        await bicho.actions.call("message.send", to="online", text="x", via="paloma")


async def test_broadcast_reaches_unknown_screens(bicho):
    bicho.screens[1] = "192.168.50.32"
    bicho.screens[2] = "10.9.9.9"  # dashboard desde un sitio que no es un dispositivo conocido (p. ej. tras un proxy)
    got = []
    bicho.bus.subscribe("screen.message", lambda e: got.append(e.data["ip"]))
    res = await bicho.actions.call("message.send", to="online", text="para todos")
    await bicho.bus.drain()
    assert res["extra_screens"] == 1 and "*" in got and "192.168.50.32" in got


async def test_ntfy_pairing_and_delivery(bicho, aiohttp_server):
    seen = []

    async def handler(request):
        seen.append(await request.json())
        return web.json_response({"ok": True})

    app = web.Application()
    app.router.add_post("/", handler)
    server = await aiohttp_server(app)
    msg = bicho.plugins["messaging"]
    with pytest.raises(ActionError, match="ntfy no está configurado"):
        await bicho.actions.call("message.pair", device=PIXEL)
    msg.ntfy_url = str(server.make_url("")).rstrip("/") + "/"
    msg.ntfy_url = msg.ntfy_url.rstrip("/")
    info = await bicho.actions.call("message.pair", device=PIXEL)
    assert info["topic"].startswith("bicho-") and len(info["topic"]) >= 16
    assert (await bicho.actions.call("message.pair", device=PIXEL))["topic"] == info["topic"]  # estable
    # persiste
    assert (await bicho.store.kv_get("message.topics"))[PIXEL] == info["topic"]
    res = await bicho.actions.call("message.send", to=PIXEL, text="push", priority="urgent")
    assert res["delivered"][0]["via"] == ["ntfy"]
    assert seen[0]["topic"] == info["topic"] and seen[0]["message"] == "push" and seen[0]["priority"] == 5
    await bicho.actions.call("message.unpair", device=PIXEL)
    assert (await bicho.actions.call("message.send", to=PIXEL, text="x"))["failed"] == ["Pixel-9"]


async def test_ring_agent_and_screen(bicho, client):
    ws = await connect_agent(client, bicho, PIXEL)
    bicho.screens[1] = "192.168.50.32"
    got = []
    bicho.bus.subscribe("screen.ring", lambda e: got.append(e.data))
    res = await bicho.actions.call("message.ring", to=f"{PIXEL},iphone-de-ana", seconds=500)
    await bicho.bus.drain()
    assert res["found"] == 2
    assert await ws.receive_json() == {"type": "ring", "seconds": 120.0}  # acotado
    assert got[0]["ip"] == "192.168.50.32" and got[0]["seconds"] == 120.0
    assert (await bicho.actions.call("message.ring", to=TV))["found"] == 0


async def test_print_text_to_network_printer(bicho):
    received = []

    async def handle(reader, writer):
        received.append(await reader.read())
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    bicho.plugins["messaging"].cfg["printer_port"] = port
    bicho.registry.observe(PRINTER, ip="127.0.0.1")
    res = await bicho.actions.call("printer.print", device="hp-laserjet", text="Hola\nmundo ñ")
    await asyncio.sleep(0.05)
    server.close()
    assert received[0].startswith(b"Hola\r\nmundo \xf1") and received[0].endswith(b"\f") and res["bytes"] == len(received[0])
    with pytest.raises(ActionError, match="no parece una impresora"):
        await bicho.actions.call("printer.print", device=TV, text="x")


# ---------------------------------------------------------------- agentes: voz, sonido, portapapeles
async def test_agent_say_ring_clipboard_need_capability(bicho, client):
    ws = await connect_agent(client, bicho, PIXEL, caps=("notify", "say", "ring"))
    await bicho.actions.call("agent.say", text="Hola", to="pc1")
    assert await ws.receive_json() == {"type": "say", "text": "Hola"}
    await bicho.actions.call("agent.ring", to="pc1", seconds=5)
    assert (await ws.receive_json())["type"] == "ring"
    with pytest.raises(ActionError, match="clipboard"):  # el agente no dio permiso
        await bicho.actions.call("agent.clipboard", to="pc1", text="secreto")
    await ws.close()


# ---------------------------------------------------------------- historial
def test_compute_history_uptime_and_hours():
    now = datetime(2026, 11, 28, 12, 0).timestamp()
    h = 3600
    sessions = [(now - 30 * h, now - 20 * h), (now - 5 * h, None)]  # una cerrada y una abierta (sigue conectado)
    r = compute_history(sessions, now, hours=24, since_seen=now - 40 * h)
    assert r["uptime_pct"] == round(100 * (4 * h + 5 * h) / (24 * h), 1)  # 4 h de la sesión cerrada dentro de las 24 h + 5 h
    assert r["connections"] == 2 and r["sessions"][0]["end"] is None and len(r["hourly"]) == 24
    assert max(r["hourly"]) <= 100 and any(r["hourly"])
    # un dispositivo visto por primera vez hace 1 h no se penaliza por el tiempo anterior a existir
    r = compute_history([(now - h, None)], now, hours=24, since_seen=now - h)
    assert r["uptime_pct"] == 100.0


async def test_history_records_sessions(bicho):
    hist = bicho.plugins["history"]
    await bicho.bus.drain()
    await hist._reconcile(list(bicho.registry.devices.values()))
    assert len(hist.open) == 6
    dev = bicho.registry.devices[PIXEL]
    dev.online = False
    await hist._reconcile([dev])
    assert PIXEL not in hist.open
    out = await bicho.actions.call("device.history", device=PIXEL)
    assert out["connections"] == 1 and out["sessions"][0]["end"] is not None
    assert (await bicho.actions.call("device.history", device=TV))["online"] is True
    with pytest.raises(ActionError):
        await bicho.actions.call("device.history", device="no-existe")


# ---------------------------------------------------------------- recordatorios
def test_next_due_and_advance():
    now = datetime(2026, 11, 27, 18, 0).timestamp()  # viernes
    assert datetime.fromtimestamp(reminders.next_due(now, "19:30")).day == 27
    assert datetime.fromtimestamp(reminders.next_due(now, "07:00")).day == 28
    with pytest.raises(ActionError):
        reminders.next_due(now, "25:00")
    due = datetime(2026, 11, 27, 19, 30).timestamp()
    nxt = datetime.fromtimestamp(reminders.advance(due, "weekdays", due + 1))  # viernes -> lunes
    assert (nxt.month, nxt.day, nxt.hour, nxt.minute) == (11, 30, 19, 30)
    assert datetime.fromtimestamp(reminders.advance(due, "daily", due + 1)).day == 28


async def test_reminder_lifecycle(bicho):
    sent = []

    async def fake_send(to, text, title="", sender=""):
        sent.append((to, text, sender))

    bicho.actions._actions["message.send"].fn = fake_send
    plug = bicho.plugins["reminders"]
    bicho.registry.update(PIXEL, owner="Ana")
    item = await bicho.actions.call("reminder.add", text="Sacar la basura", minutes=10, to="owner:Ana")
    assert (await bicho.store.kv_get("reminders"))[0]["id"] == item["id"]
    assert await plug.fire_due(now=time.time()) == 0 and sent == []
    assert await plug.fire_due(now=time.time() + 11 * 60) == 1
    assert sent == [("owner:Ana", "Sacar la basura", "Recordatorio")] and plug.list() == []
    daily = await bicho.actions.call("reminder.add", text="Pastilla", at="08:00", repeat="daily")
    assert await plug.fire_due(now=daily["due"] + 1) == 1
    assert plug.list()[0]["due"] > daily["due"]  # sigue programado
    await bicho.actions.call("reminder.cancel", id=daily["id"])
    assert plug.list() == []


async def test_reminder_validation(bicho):
    add = lambda **kw: bicho.actions.call("reminder.add", **kw)  # noqa: E731
    for bad in (dict(text="x"), dict(text="x", minutes=1, at="08:00"), dict(text="x", minutes=0),
                dict(text="x", minutes="abc"), dict(text="", minutes=1), dict(text="x", minutes=5, repeat="daily"),
                dict(text="x", at="08:00", repeat="a veces"), dict(text="x", minutes=1, to="tag:nadie")):
        with pytest.raises(ActionError):
            await add(**bad)
    with pytest.raises(ActionError):
        await bicho.actions.call("reminder.cancel", id="nope")


# ---------------------------------------------------------------- escenas y grupos
@pytest.fixture
async def scenic(tmp_path):
    cfg = make_config(tmp_path, scenes=[
        {"name": "Noche", "icon": "🌙", "do": [
            {"action": "test.mark", "value": 1}, {"action": "wait", "seconds": 0},
            {"action": "test.boom"}, {"action": "test.mark", "value": 2}]},
        {"name": "Bucle", "do": [{"action": "scene.run", "name": "Bucle"}]},
        {"name": "sin pasos", "do": []},
    ])
    app = Bicho(cfg)
    await app.start()
    marks = []
    app.actions.register("test.mark", lambda value: marks.append(value) or "ok")

    def boom():
        raise ActionError("fallo")

    app.actions.register("test.boom", boom)
    app.marks = marks
    yield app
    await app.stop()


async def test_scenes_run_steps_and_report_failures(scenic):
    assert {s["name"] for s in await scenic.actions.call("scene.list")} == {"Noche", "Bucle"}  # la vacía se descarta
    res = await scenic.actions.call("scene.run", name="noche")
    assert scenic.marks == [1, 2]  # un paso que falla no impide los demás
    assert [r["ok"] for r in res["results"]] == [True, True, False, True]
    with pytest.raises(ActionError, match="no encontrada"):
        await scenic.actions.call("scene.run", name="otra")


async def test_scene_recursion_is_bounded(scenic):
    await scenic.actions.call("scene.run", name="Bucle")  # se llama a sí misma: se corta a los 3 niveles
    await scenic.bus.drain()
    assert len(await scenic.store.recent_events(50, "scene.ran")) == 3


async def test_group_run(bicho):
    calls = []
    bicho.actions.register("test.act", lambda device, x=0: calls.append((device, x)))
    bicho.actions.register("test.nodev", lambda: None)
    bicho.registry.update(PIXEL, tags=["niños"])
    bicho.registry.update(IPHONE, tags=["niños"])
    res = await bicho.actions.call("group.run", selector="tag:niños", action="test.act", params={"x": 7})
    assert res["ok"] == 2 and sorted(calls) == [(PIXEL, 7), (IPHONE, 7)]
    res = await bicho.actions.call("group.run", selector="tag:niños", action_name="test.act")  # forma para reglas y escenas
    assert res["ok"] == 2
    for bad in (dict(selector="tag:niños", action="test.nodev"), dict(selector="tag:niños", action="group.run"),
                dict(selector="tag:fantasma", action="test.act"), dict(selector="all", action="no.existe")):
        with pytest.raises(ActionError):
            await bicho.actions.call("group.run", **bad)


# ---------------------------------------------------------------- herramientas
async def test_tools_ping_ports_dns(bicho, monkeypatch):
    answers = iter([10.0, None, 30.0, 20.0])

    async def fake_ping(host, timeout=1.5):
        return next(answers)

    monkeypatch.setattr("bicho.netutil.ping", fake_ping)
    res = await bicho.actions.call("tool.ping", target=TV, count=4)
    assert res["received"] == 3 and res["loss_pct"] == 25 and res["min_ms"] == 10.0 and res["avg_ms"] == 20.0

    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(tools, "COMMON_PORTS", {port: "prueba", port + 1: "cerrado"})
    monkeypatch.setattr(tools, "RISKY", {port: "ojo"})
    res = await bicho.actions.call("tool.ports", target="127.0.0.1")
    server.close()
    assert res["open"] == [{"port": port, "service": "prueba", "warning": "ojo"}]

    assert (await bicho.actions.call("tool.dns", name="localhost"))["addresses"]
    for bad in ("8.8.8.8", "no-existe", "224.0.0.1"):
        with pytest.raises(ActionError):
            await bicho.actions.call("tool.ping", target=bad)  # solo red local
    for bad in ("a b", "x" * 300, "http://evil", "-malo.com"):
        with pytest.raises(ActionError):
            await bicho.actions.call("tool.dns", name=bad)


# ---------------------------------------------------------------- resumen
async def test_digest_now_and_send(bicho):
    await bicho.actions.call("device.update", device=PIXEL, owner="Ana")
    bicho.bus.publish("net.up", {"down_for": 120})
    await bicho.bus.drain()
    d = await bicho.actions.call("digest.now")
    assert "6 de 6 dispositivos" in d["text"] and "1 vez" in d["text"] and "2.0 min" in d["text"]
    sent = []
    bicho.actions._actions["notify.send"].fn = lambda title, message="", priority="default": sent.append((title, message))
    await bicho.actions.call("digest.send")
    assert sent and sent[0][0] == "Resumen de tu red"


# ---------------------------------------------------------------- acciones HTTP
async def test_http_actions(tmp_path, aiohttp_server):
    seen = []

    async def handler(request):
        seen.append((request.method, (request.path, dict(request.query)), await request.text(), request.headers.get("X-Test")))
        return web.Response(text="hecho")

    srv = web.Application()
    srv.router.add_route("*", "/{tail:.*}", handler)
    server = await aiohttp_server(srv)
    base = str(server.make_url("")).rstrip("/")
    cfg = make_config(tmp_path, http={"actions": {
        "on": {"url": base + "/cm?cmnd=Power%20On"},
        "dim": {"url": base + "/dim?v={nivel}", "method": "post", "body": '{"bri": {nivel}}', "headers": {"X-Test": "1"}},
        "malo": {"url": "file:///etc/passwd"},
    }})
    app = Bicho(cfg)
    await app.start()
    try:
        assert {a["name"] for a in await app.actions.call("http.list")} == {"on", "dim"}  # la URL no válida se descarta
        assert (await app.actions.call("http.call", name="on"))["response"] == "hecho"
        await app.actions.call("http.call", name="dim", vars={"nivel": "5&x=../y"})
            # la variable viaja codificada: el «&» no abre un parámetro nuevo
        assert seen[1] == ("POST", ("/dim", {"v": "5&x=../y"}), '{"bri": 5&x=../y}', "1")
        with pytest.raises(ActionError, match="no configurada"):
            await app.actions.call("http.call", name="malo")
    finally:
        await app.stop()


# ---------------------------------------------------------------- API: webhooks, mensajes, pantallas
async def test_hook_endpoint_uses_its_own_token(client, bicho):
    got = []
    bicho.bus.subscribe("hook.*", lambda e: got.append((e.topic, e.data)))
    assert (await client.post("/hook/llegue")).status == 401
    assert (await client.post("/hook/llegue", headers=auth(bicho))).status == 401   # el token de admin no vale
    assert (await client.post("/hook/llegue", headers=auth(bicho, "agent"))).status == 401
    r = await client.post("/hook/llegue", json={"quien": "Ana", "nivel": 3, "x": {"a": 1}}, headers=auth(bicho, "hook"))
    assert r.status == 200
    r2 = await client.post("/hook/sin-datos", headers={"X-Bicho-Token": bicho.tokens["hook"]})
    assert r2.status == 200
    assert (await client.post("/hook/MAL NOMBRE", headers=auth(bicho, "hook"))).status in (400, 404)
    await bicho.bus.drain()
    assert got[0][0] == "hook.llegue" and got[0][1]["quien"] == "Ana" and got[0][1]["nivel"] == 3 and got[0][1]["x"] == "{'a': 1}"
    assert got[1][0] == "hook.sin-datos"
    # el token de hook tampoco abre la API
    assert (await client.get("/api/devices", headers=auth(bicho, "hook"))).status == 401


async def test_hook_triggers_rules_and_is_rate_limited(client, bicho):
    seen = []
    bicho.actions.register("test.seen", lambda who="": seen.append(who))
    from bicho.rules import Rule
    bicho.rules.rules.append(Rule.from_config({"on": "hook.llegue", "do": [{"action": "test.seen", "who": "{data.quien}"}]}))
    await client.post("/hook/llegue", json={"quien": "Ana"}, headers=auth(bicho, "hook"))
    await bicho.bus.drain()
    assert seen == ["Ana"]
    codes = [(await client.post("/hook/spam", headers=auth(bicho, "hook"))).status for _ in range(35)]
    assert 429 in codes


async def test_api_messages_and_channels(client, bicho):
    h = auth(bicho)
    assert (await client.post("/api/messages", json={}, headers=h)).status == 400
    bicho.screens[1] = "192.168.50.40"
    r = await client.post("/api/messages", json={"to": TV, "text": "Película en 5", "title": "Salón"}, headers=h)
    assert r.status == 200 and (await r.json())["delivered"][0]["via"] == ["screen"]
    r = await client.post("/api/messages", json={"to": "nadie", "text": "x"}, headers=h)
    assert r.status == 400
    await bicho.bus.drain()
    hist = await (await client.get("/api/messages", headers=h)).json()
    assert hist[0]["topic"] == "message.sent" and hist[0]["data"]["text"] == "Película en 5"
    devs = {d["mac"]: d for d in await (await client.get("/api/devices", headers=h)).json()}
    assert devs[TV]["channels"] == ["screen"] and devs[PIXEL]["channels"] == []


async def test_dashboard_websocket_registers_screen(client, bicho):
    assert bicho.screens == {}
    ws = await client.ws_connect("/ws")
    await ws.send_json({"type": "auth", "token": bicho.tokens["admin"]})
    assert (await ws.receive_json())["type"] == "ready"
    assert list(bicho.screens.values()) == ["127.0.0.1"]
    await ws.close()
    await asyncio.sleep(0.1)
    assert bicho.screens == {}


# ---------------------------------------------------------------- alertas de seguridad nuevas
async def test_alert_when_device_opens_new_port(bicho):
    disc = bicho.plugins["discovery"]
    pi_mac, pi_ip = "b8:27:eb:00:00:20", "192.168.50.20"
    disc.probe.DEVICES = {**disc.probe.DEVICES, pi_ip: (pi_mac, "raspberrypi", [22, 80])}
    got = []
    bicho.bus.subscribe("device.ports_opened", lambda e: got.append(e.data))

    async def recheck():
        disc._port_checked[pi_mac] = 0.0  # hace mucho que no se miran sus puertos
        await disc.sweep()
        await bicho.bus.drain()

    await recheck()  # primera lectura: solo fija la línea base
    assert got == [] and bicho.registry.devices[pi_mac].meta["ports_seen"] == [22, 80]
    await recheck()  # nada nuevo
    assert got == []
    disc.probe.DEVICES = {**disc.probe.DEVICES, pi_ip: (pi_mac, "raspberrypi", [22, 80, 8080])}
    await recheck()
    assert got[0]["opened"] == [8080] and got[0]["ip"] == pi_ip
    disc.probe.DEVICES = {**disc.probe.DEVICES, pi_ip: (pi_mac, "raspberrypi", [22])}
    await recheck()  # cerrar puertos no alerta, y volver a abrir uno conocido tampoco
    disc.probe.DEVICES = {**disc.probe.DEVICES, pi_ip: (pi_mac, "raspberrypi", [22, 8080])}
    await recheck()
    assert len(got) == 1


async def test_alert_when_someone_claims_router_ip(bicho):
    disc = bicho.plugins["discovery"]
    got = []
    bicho.bus.subscribe("net.gateway_changed", lambda e: got.append(e.data))
    real_scan = disc.probe.scan

    async def spoofed(net):
        found = await real_scan(net)
        found["192.168.50.1"] = "de:ad:be:ef:00:01"
        return found

    disc.probe.scan = spoofed
    await disc.sweep()
    await bicho.bus.drain()
    assert got and got[0]["mac"] == "de:ad:be:ef:00:01" and got[0]["previous"] == "3c:a6:2f:00:00:01"
