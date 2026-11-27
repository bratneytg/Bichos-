import asyncio

import pytest
from aiohttp import web

from bicho.context import ActionError
from bicho.plugins.discovery import SimulatedProbe, guess_kind
from bicho.plugins.wol import magic_packet
from bicho.routers import FritzBox


def topics(app):
    seen = []
    app.bus.subscribe("*", lambda e: seen.append((e.topic, e.data)))
    return seen


async def test_first_sweep_is_baseline_and_trusted(bicho):
    devs = bicho.registry.devices
    assert len(devs) == 6
    assert all(d.trusted and d.online for d in devs.values())
    assert devs["3c:a6:2f:00:00:01"].kind == "router"
    assert devs["b8:27:eb:00:00:20"].vendor == "Raspberry Pi"
    assert devs["a2:11:22:33:44:32"].kind == "ios"
    assert devs["00:11:22:33:44:50"].kind == "printer"


async def test_intruder_alert_and_offline_events(bicho):
    seen = topics(bicho)
    bicho.registry.quiet = False
    await bicho.plugins["discovery"].sweep()  # barrido 2
    await bicho.plugins["discovery"].sweep()  # barrido 3: aparece el intruso y se va el móvil
    bicho.registry.expire(0)  # fuerza caducidad
    await bicho.bus.drain()
    new = [d for t, d in seen if t == "device.new"]
    assert len(new) == 1 and new[0]["mac"] == "02:aa:bb:cc:dd:99" and new[0]["baseline"] is False
    assert not bicho.registry.devices["02:aa:bb:cc:dd:99"].trusted
    assert any(t == "device.offline" for t, _ in seen)


async def test_restart_does_not_flood_alerts(tmp_path):
    from bicho.app import Bicho
    from tests.conftest import make_config

    first = Bicho(make_config(tmp_path))
    await first.start()
    await first.plugins["discovery"].sweep()
    await first.stop()

    second = Bicho(make_config(tmp_path))
    await second.start()
    seen = topics(second)
    await second.plugins["discovery"].sweep()
    await second.bus.drain()
    assert [t for t, _ in seen if t in ("device.new", "device.online")] == []
    assert len(second.registry.devices) == 6 and all(d.online for d in second.registry.devices.values())
    await second.stop()


async def test_builtin_rule_notifies_agents_about_unknown_device(bicho):
    got = []
    bicho.actions._actions.pop("agent.notify")
    bicho.actions.register("agent.notify", lambda title, message, to=None: got.append((title, message)) or {"delivered": 1})
    bicho.registry.quiet = False
    for _ in range(2):
        await bicho.plugins["discovery"].sweep()
    await bicho.bus.drain()
    await asyncio.sleep(0.05)
    assert any("Dispositivo nuevo" in t for t, _ in got)


async def test_device_update_and_forget(bicho):
    out = await bicho.actions.call("device.update", device="raspberrypi", name="Servidor", owner="Ana", trusted=True)
    assert out["display_name"] == "Servidor" and out["owner"] == "Ana"
    with pytest.raises(ActionError):
        await bicho.actions.call("device.update", device="nope", name="x")
    with pytest.raises(ActionError):
        await bicho.actions.call("device.nope")
    with pytest.raises(ActionError):
        await bicho.actions.call("device.update", bogus=1)
    await bicho.actions.call("device.forget", device="Servidor")
    assert bicho.registry.find("Servidor") is None


async def test_presence_events(bicho):
    pres = bicho.plugins["presence"]
    await bicho.actions.call("device.update", device="pixel-9", owner="Ana")
    await bicho.actions.call("device.update", device="iphone-de-ana", owner="Ana")
    pres.state = {p: v["home"] for p, v in pres.who().items()}
    pres.ready = True
    seen = topics(bicho)
    for name in ("pixel-9", "iphone-de-ana"):
        bicho.registry.find(name).online = False
    pres._recompute()
    for name in ("pixel-9", "iphone-de-ana"):
        bicho.registry.find(name).online = True
    pres._recompute()
    await bicho.bus.drain()
    assert [t for t, _ in seen if t.startswith(("person.", "home."))] == [
        "person.left", "home.empty", "person.arrived", "home.occupied"]


def test_guess_kind():
    assert guess_kind([554]) == "camera" and guess_kind([9100]) == "printer" and guess_kind([22, 80]) == ""


def test_wol_packet():
    p = magic_packet("AA:BB:CC:DD:EE:FF")
    assert len(p) == 102 and p[:6] == b"\xff" * 6 and p[6:12] == bytes.fromhex("aabbccddeeff")
    with pytest.raises(ValueError):
        magic_packet("zz")


async def test_wol_action_unknown_device(bicho):
    with pytest.raises(ActionError):
        await bicho.actions.call("wol.wake", device="no-existe")
    res = await bicho.actions.call("wol.wake", device="raspberrypi")
    assert res["mac"] == "b8:27:eb:00:00:20"


async def test_wifi_control_with_mock_router(bicho):
    status = await bicho.actions.call("wifi.status")
    assert {n["id"]: n["enabled"] for n in status} == {"1": True, "2": True, "3": True}
    seen = topics(bicho)
    await bicho.actions.call("wifi.disable", network="guest")
    await bicho.actions.call("wifi.disable", network="main")
    status = await bicho.actions.call("wifi.status")
    assert [n["enabled"] for n in status] == [False, False, False]
    await bicho.bus.drain()
    assert len([t for t, _ in seen if t == "wifi.changed"]) == 3
    with pytest.raises(ActionError):
        await bicho.actions.call("wifi.enable", network="nope")


async def test_reboot_and_block_guards(bicho):
    with pytest.raises(ActionError):
        await bicho.actions.call("router.reboot")
    await bicho.actions.call("router.reboot", confirm=True)
    assert bicho.plugins["router"].adapter.reboots == 1
    await bicho.actions.call("device.block", device="hp-laserjet")
    assert "192.168.50.50" in bicho.plugins["router"].adapter.blocked


async def test_notify_webhook_channel(bicho, aiohttp_server):
    received = []

    async def hook(request):
        received.append(await request.json())
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_post("/hook", hook)
    server = await aiohttp_server(app)
    bicho.plugins["notify"].cfg["webhook"] = {"url": str(server.make_url("/hook"))}
    result = await bicho.actions.call("notify.send", title="Hola", message="mundo")
    assert result["channels"]["webhook"] == "ok"
    assert received == [{"title": "Hola", "message": "mundo", "priority": "default"}]


# ---------------------------------------------------------------- Fritz!Box contra un TR-064 simulado
def fake_fritz():
    state = {"wlan": {"1": 1, "2": 1, "3": 0}, "blocked": [], "rebooted": False}

    def reply(action, service, inner=""):
        return web.Response(
            text=f'<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
                 f'<u:{action}Response xmlns:u="{service}">{inner}</u:{action}Response></s:Body></s:Envelope>',
            content_type="text/xml")

    async def handler(request):
        text = await request.text()
        service, action = request.headers["SOAPACTION"].strip('"').split("#")
        path = request.path
        if path.startswith("/upnp/control/wlanconfig"):
            n = path[-1]
            if n not in state["wlan"]:
                return web.Response(status=500, text="<e><errorCode>714</errorCode><errorDescription>x</errorDescription></e>")
            if action == "SetEnable":
                state["wlan"][n] = int(text.split("<NewEnable>")[1].split("<")[0])
                return reply(action, service)
            return reply(action, service, f"<NewEnable>{state['wlan'][n]}</NewEnable><NewSSID>Red{n}</NewSSID><NewChannel>6</NewChannel>")
        if action == "GetHostNumberOfEntries":
            return reply(action, service, "<NewHostNumberOfEntries>2</NewHostNumberOfEntries>")
        if action == "GetGenericHostEntry":
            i = int(text.split("<NewIndex>")[1].split("<")[0])
            host = [("AA:BB:CC:00:00:01", "192.168.178.30", "pixel", "802.11", 1),
                    ("AA:BB:CC:00:00:02", "192.168.178.31", "viejo", "Ethernet", 0)][i]
            return reply(action, service, f"<NewMACAddress>{host[0]}</NewMACAddress><NewIPAddress>{host[1]}</NewIPAddress>"
                                          f"<NewHostName>{host[2]}</NewHostName><NewInterfaceType>{host[3]}</NewInterfaceType>"
                                          f"<NewActive>{host[4]}</NewActive>")
        if action == "DisallowWANAccessByIP":
            state["blocked"].append(text.split("<NewIPv4Address>")[1].split("<")[0])
            return reply(action, service)
        if action == "Reboot":
            state["rebooted"] = True
            return reply(action, service)
        if action == "GetInfo":
            return reply(action, service, "<NewModelName>FRITZ!Box 7590</NewModelName><NewSoftwareVersion>7.57</NewSoftwareVersion><NewUpTime>99</NewUpTime>")
        return web.Response(status=500, text="<e/>")

    app = web.Application()
    app.router.add_post("/upnp/control/{name}", handler)
    return app, state


async def test_fritzbox_adapter(aiohttp_server):
    app, state = fake_fritz()
    server = await aiohttp_server(app)
    fritz = FritzBox({"base_url": str(server.make_url("")).rstrip("/"), "user": "u", "password": "p"})
    await fritz.open()
    try:
        nets = await fritz.wifi_networks()
        assert [(n.id, n.ssid, n.enabled, n.guest) for n in nets] == [("1", "Red1", True, False), ("2", "Red2", True, False), ("3", "Red3", False, True)]
        await fritz.set_wifi("3", True)
        assert state["wlan"]["3"] == 1
        clients = await fritz.clients()
        assert [(c.mac, c.iface) for c in clients] == [("AA:BB:CC:00:00:01", "wifi")]
        await fritz.set_blocked("192.168.178.30", True)
        assert state["blocked"] == ["192.168.178.30"]
        await fritz.reboot()
        assert state["rebooted"]
        assert (await fritz.info())["model"] == "FRITZ!Box 7590"
    finally:
        await fritz.close()


async def test_external_plugin_and_broken_plugin_isolated(tmp_path):
    from bicho.app import Bicho
    from tests.conftest import make_config

    cfg = make_config(tmp_path)
    cfg["plugins"]["enabled"] = ["tests.sample_plugin:Sample", "tests.sample_plugin:Broken", "wol"]
    app = Bicho(cfg)
    await app.start()
    try:
        assert await app.actions.call("sample.hola", quien="Ana") == "hola Ana"
        assert app.plugin_state["sample"] == "ok"
        assert app.plugin_state["tests.sample_plugin:Broken"].startswith("error")
        assert app.actions.has("wol.wake")  # el plugin roto no impidió cargar los siguientes
    finally:
        await app.stop()
