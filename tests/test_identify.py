import random
import struct

from aiohttp import web

from bicho import mdns
from bicho.netutil import upnp_description
from bicho.plugins.discovery import guess_kind


def name(*labels):
    return b"".join(bytes([len(x.encode())]) + x.encode() for x in labels) + b"\0"


def rr(nm, rtype, rdata, ttl=120):
    return nm + struct.pack(">HHIH", rtype, 0x8001, ttl, len(rdata)) + rdata


def txt(*pairs):
    return b"".join(bytes([len(p.encode())]) + p.encode() for p in pairs)


def chromecast_packet():
    inst = name("Salon TV", "_googlecast", "_tcp", "local")
    host = name("Chromecast-1234", "local")
    body = (
        rr(name("_googlecast", "_tcp", "local"), 12, inst)
        + rr(inst, 33, struct.pack(">HHH", 0, 0, 8009) + host)
        + rr(inst, 16, txt("md=Chromecast Ultra", "fn=Salon TV", "id=secreto-no-whitelisted"))
        + rr(host, 1, bytes([192, 168, 50, 40]))
    )
    return struct.pack(">HHHHHH", 0, 0x8400, 0, 2, 0, 2) + body


def test_parse_chromecast_response():
    info = mdns.summarize([(chromecast_packet(), "192.168.50.40")])["192.168.50.40"]
    assert info["hostname"] == "Chromecast-1234" and info["instance"] == "Salon TV"
    assert info["services"] == ["_googlecast._tcp"]
    assert info["txt"] == {"md": "Chromecast Ultra", "fn": "Salon TV"}  # "id" no está en la lista blanca


def test_compression_pointers_are_followed():
    # el nombre del PTR del segundo registro apunta (0xC00C) al nombre del primero
    first = name("_airplay", "_tcp", "local")
    pkt = struct.pack(">HHHHHH", 0, 0x8400, 0, 2, 0, 0) + rr(first, 12, name("Sala", "_airplay", "_tcp", "local"))
    pkt += b"\xc0\x0c" + struct.pack(">HHIH", 12, 0x8001, 120, 0)  # nombre comprimido, rdata vacío
    assert mdns.parse_message(pkt)[0]["name"] == ["_airplay", "_tcp", "local"]


def test_malicious_pointer_loop_does_not_hang_or_raise():
    loop = struct.pack(">HHHHHH", 0, 0x8400, 0, 1, 0, 0) + b"\xc0\x0c" + struct.pack(">HHIH", 12, 1, 0, 0)
    assert mdns.parse_message(loop) == []


def test_truncated_and_garbage_packets_never_raise():
    good = chromecast_packet()
    for cut in range(len(good)):
        mdns.parse_message(good[:cut])
    rnd = random.Random(1234)
    for _ in range(3000):
        mdns.parse_message(rnd.randbytes(rnd.randint(0, 200)))
        mdns.summarize([(rnd.randbytes(rnd.randint(0, 120)), "10.0.0.1")])


def test_query_is_wellformed():
    q = mdns.build_query(["_services._dns-sd._udp.local", "_ipp._tcp.local"])
    assert struct.unpack(">HHHHHH", q[:12])[2] == 2  # dos preguntas
    assert mdns.parse_message(q) == []  # una consulta no trae respuestas


def test_guess_kind_from_services_name_and_model():
    assert guess_kind(services=["_googlecast._tcp"], model="Chromecast with Google TV") == "tv"
    assert guess_kind(services=["_googlecast._tcp"], model="Chromecast Ultra") == "chromecast"
    assert guess_kind(services=["_ipp._tcp"]) == "printer"
    assert guess_kind(name="iPhone-de-Ana") == "ios"
    assert guess_kind(name="DESKTOP-4F2KQ1") == "pc"
    assert guess_kind(name="Pixel-9") == "phone"
    assert guess_kind(name="Android-2-fritz-box") == "android"  # "Android" también es el nombre por defecto de TVs y electrodomésticos
    assert guess_kind(name="ESP-3A4B5C") == "iot"
    assert guess_kind(name="espresso-machine") == ""  # "esp" solo cuenta como palabra exacta
    assert guess_kind(name="tvoli-nas") == ""
    assert guess_kind(ports=[554], name="iphone") == "camera"  # puertos fiables ganan a las pistas de nombre


async def test_upnp_description_and_its_restrictions(aiohttp_server):
    xml = (b'<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device>'
           b"<friendlyName>Salon TV</friendlyName><manufacturer>Acme</manufacturer><modelName>SmartTV 55</modelName>"
           b"</device></root>")

    async def desc(_):
        return web.Response(body=xml, content_type="text/xml")

    async def bomb(_):
        return web.Response(body=b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><root>&a;</root>', content_type="text/xml")

    async def redirect(_):
        raise web.HTTPFound("http://169.254.169.254/latest")

    app = web.Application()
    app.router.add_get("/desc.xml", desc)
    app.router.add_get("/bomb.xml", bomb)
    app.router.add_get("/redir.xml", redirect)
    server = await aiohttp_server(app)

    ok = await upnp_description(str(server.make_url("/desc.xml")), "127.0.0.1")
    assert ok == {"name": "Salon TV", "manufacturer": "Acme", "model": "SmartTV 55"}
    # la URL la anuncia el dispositivo: solo se acepta si apunta a su propia IP
    assert await upnp_description(str(server.make_url("/desc.xml")), "192.168.1.99") == {}
    assert await upnp_description("http://169.254.169.254/latest/meta-data", "169.254.169.254x") == {}
    assert await upnp_description("file:///etc/passwd", "127.0.0.1") == {}
    assert await upnp_description(str(server.make_url("/bomb.xml")), "127.0.0.1") == {}  # entidades XML rechazadas
    assert await upnp_description(str(server.make_url("/redir.xml")), "127.0.0.1") == {}  # sin redirecciones


async def test_discovery_enriches_devices_without_flapping(bicho):
    tv = bicho.registry.find("Salón TV")
    assert tv and tv.kind == "tv" and tv.vendor == "Acme Electronics" and tv.meta["model"] == "Chromecast with Google TV"
    assert tv.hostname == "Chromecast-1234" and {"arp", "mdns", "upnp"} <= set(tv.sources)
    assert bicho.registry.find("pixel-9").kind == "phone"
    seen = []
    bicho.bus.subscribe("device.updated", lambda e: seen.append(e.data["mac"]))
    await bicho.plugins["discovery"].sweep()
    await bicho.bus.drain()
    assert seen == []  # un segundo barrido sin cambios no genera device.updated


async def test_whoami_identifies_the_viewer(bicho, aiohttp_client):
    from bicho.api import create_api

    client = await aiohttp_client(create_api(bicho))
    h = {"Authorization": f"Bearer {bicho.tokens['admin']}"}
    assert (await client.get("/api/whoami")).status == 401
    assert (await (await client.get("/api/whoami", headers=h)).json())["mac"] is None
    bicho.registry.observe("de:ad:be:ef:00:02", ip="127.0.0.1", source="arp")
    assert (await (await client.get("/api/whoami", headers=h)).json()) == {"ip": "127.0.0.1", "mac": "de:ad:be:ef:00:02"}
