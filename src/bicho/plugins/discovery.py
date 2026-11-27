"""Descubrimiento de dispositivos: barrido ARP (+ SSDP, nombres DNS y puertos).

Detecta presencia incluso si el dispositivo bloquea ping (el ARP no se puede
bloquear). El primer barrido de una instalación nueva es la "línea base":
lo que hay se marca como de confianza y no dispara alertas.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import time
from typing import Any

from ..context import ActionError
from ..netutil import NetProbe
from ..plugin import Plugin

PROBE_PORTS = [22, 80, 443, 445, 554, 631, 1883, 3389, 8008, 9100, 62078]
NAME_RETRY = 3600  # no reintentar DNS inverso fallido durante 1 h
PORT_RECHECK = 6 * 3600  # cada cuánto se vuelven a mirar los puertos de un dispositivo (para avisar si abre uno nuevo)
RECHECKS_PER_SWEEP = 4


# Pistas por nombre de equipo (DHCP/mDNS). Son estimaciones: el tipo se muestra como "estimado".
HINT_EXACT = {"tv": "tv", "pc": "pc", "esp": "iot", "ps4": "console", "ps5": "console", "xbox": "console"}
HINT_PREFIX = {
    "iphone": "ios", "ipad": "ios", "android": "android", "pixel": "phone", "galaxy": "phone", "oneplus": "phone",
    "redmi": "phone", "xiaomi": "phone", "huawei": "phone", "macbook": "mac", "imac": "mac", "desktop": "pc",
    "laptop": "pc", "chromecast": "chromecast", "roku": "tv", "firetv": "tv", "echo": "speaker", "alexa": "speaker",
    "sonos": "speaker", "printer": "printer", "raspberry": "raspberry", "esp32": "iot", "esp8266": "iot",
}


def _kind_from_name(name: str) -> str:
    for token in re.split(r"[^a-z0-9]+", name.lower()):
        if token in HINT_EXACT:
            return HINT_EXACT[token]
        for prefix, kind in HINT_PREFIX.items():
            if token.startswith(prefix):
                return kind
    return ""


def guess_kind(ports=(), vendor: str = "", ssdp: str = "", services=(), name: str = "", model: str = "") -> str:
    """Tipo estimado a partir de puertos abiertos, servicios mDNS, nombre y modelo."""
    p = set(ports)
    svc = {s.split(".")[0] for s in services}
    if 554 in p:
        return "camera"
    if p & {9100, 631} or svc & {"_ipp", "_printer"}:
        return "printer"
    if "_googlecast" in svc:
        return "tv" if "tv" in model.lower() else "chromecast"
    if 62078 in p:
        return "ios"
    if p & {8008, 8009}:
        return "chromecast"
    by_name = _kind_from_name(name)
    if by_name:
        return by_name
    if "_hap" in svc:
        return "homekit"
    if svc & {"_airplay", "_raop"}:
        return "airplay"
    if "_workstation" in svc:
        return "linux"
    if "_smb" in svc or p & {3389, 445}:
        return "pc"
    if 1883 in p:
        return "iot"
    if "raspberry" in vendor.lower():
        return "raspberry"
    if "tv" in ssdp.lower():
        return "tv"
    return ""


class SimulatedProbe:
    """Red doméstica ficticia para probar Bicho sin hardware (`discovery.simulate = true`).
    En el 3.er barrido aparece un dispositivo desconocido para ver las alertas en acción."""

    NET = "192.168.50.0/24"
    DEVICES = {
        "192.168.50.1": ("3c:a6:2f:00:00:01", "fritz.box", [80, 443]),
        "192.168.50.20": ("b8:27:eb:00:00:20", "raspberrypi", [22, 80]),
        "192.168.50.31": ("a2:11:22:33:44:31", "pixel-9", []),
        "192.168.50.32": ("a2:11:22:33:44:32", "iphone-de-ana", [62078]),
        "192.168.50.40": ("00:11:22:33:44:40", "salon-tv", [8008]),
        "192.168.50.50": ("00:11:22:33:44:50", "hp-laserjet", [9100, 631]),
    }
    INTRUDER = ("192.168.50.99", ("02:aa:bb:cc:dd:99", "", []))

    def __init__(self) -> None:
        self.sweeps = 0

    async def network(self, subnet="auto", allow_large=False):
        return ipaddress.ip_network(self.NET)

    async def gateway(self, net, configured="auto") -> str:
        return "192.168.50.1"

    async def scan(self, net) -> dict[str, str]:
        self.sweeps += 1
        found = {ip: v[0] for ip, v in self.DEVICES.items()}
        if self.sweeps % 3 == 0:
            found.pop("192.168.50.31")  # el móvil "se va de casa" un rato
        if self.sweeps >= 3:
            found[self.INTRUDER[0]] = self.INTRUDER[1][0]
        return found

    async def ssdp(self) -> dict[str, dict[str, str]]:
        return {"192.168.50.40": {"server": "Linux/4.9 UPnP/1.0 SmartTV/1.0", "location": "http://192.168.50.40:8008/desc.xml"}}

    async def mdns(self) -> dict:
        return {
            "192.168.50.40": {"hostname": "Chromecast-1234", "instance": "Salón TV", "services": ["_googlecast._tcp"],
                              "txt": {"md": "Chromecast with Google TV", "fn": "Salón TV"}},
            "192.168.50.31": {"hostname": "Pixel-9", "instance": "", "services": [], "txt": {}},
        }

    async def upnp(self, ip: str, location: str) -> dict[str, str]:
        return {"name": "Salón TV", "manufacturer": "Acme Electronics", "model": "SmartTV 55"} if ip.endswith(".40") else {}

    async def reverse(self, ip: str) -> str | None:
        return (self.DEVICES.get(ip) or (None, None))[1] or None

    async def ports(self, ip: str, ports: list[int]) -> list[int]:
        return (self.DEVICES.get(ip) or (0, 0, []))[2]


class Discovery(Plugin):
    name = "discovery"

    async def start(self) -> None:
        self.probe = SimulatedProbe() if self.cfg.get("simulate") else NetProbe()
        self.sweeps = 0
        self.last_sweep: dict[str, Any] = {}
        self._lock = asyncio.Lock()
        self._no_name: dict[str, float] = {}
        self._port_checked: dict[str, float] = {}
        self._budget = 0
        self._described: set[str] = set()
        self.app.actions.register("discovery.scan", self.scan_now, "Escanea la red ahora mismo", self.name)
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._task.cancel()

    def status(self) -> dict:
        return {"sweeps": self.sweeps, "last": self.last_sweep}

    async def scan_now(self) -> dict[str, Any]:
        """Lanza un barrido inmediato y devuelve el resumen."""
        try:
            await self.sweep()
        except RuntimeError as exc:
            raise ActionError(str(exc)) from None
        return self.last_sweep

    async def _loop(self) -> None:
        while True:
            try:
                await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log.warning("barrido fallido: %s", exc)
            await asyncio.sleep(max(5, int(self.cfg.get("interval", 60))))

    async def sweep(self) -> None:
        async with self._lock:
            reg = self.app.registry
            first = self.sweeps == 0
            reg.quiet = first
            started = time.monotonic()
            try:
                net = await self.probe.network(self.cfg.get("subnet", "auto"), self.cfg.get("allow_large", False))
                gateway = await self.probe.gateway(net, self.cfg.get("gateway", "auto"))
                self.app.services["gateway"] = gateway
                self.app.services["broadcast"] = str(net.broadcast_address)
                found = await self.probe.scan(net)
                ssdp = await self.probe.ssdp() if self.cfg.get("ssdp", True) else {}
                mdns = await self.probe.mdns() if self.cfg.get("mdns", True) else {}
                for ip, mac in found.items():
                    self._observe(mac, ip, gateway, ssdp.get(ip, {}), mdns.get(ip, {}))
                await self._enrich(found, ssdp)
                reg.expire(float(self.cfg.get("offline_after", 240)))
            finally:
                reg.quiet = False
            await reg.flush()
            self.sweeps += 1
            self.last_sweep = {
                "ts": time.time(), "network": str(net), "gateway": gateway, "found": len(found),
                "took": round(time.monotonic() - started, 2), "first": first,
            }
            self.app.bus.publish("discovery.sweep", self.last_sweep)

    def _observe(self, mac: str, ip: str, gateway: str, ssdp: dict, mdns: dict) -> None:
        """Registra el dispositivo con lo que cuenta de sí mismo (SSDP, mDNS)."""
        reg = self.app.registry
        meta: dict = {}
        if ssdp.get("server"):
            meta["ssdp"] = ssdp["server"]
        if mdns:
            txt = mdns.get("txt", {})
            meta["services"] = mdns.get("services", [])
            model = txt.get("md") or txt.get("model") or txt.get("am") or txt.get("product") or ""
            if model:
                meta["model"] = model
            friendly = txt.get("fn") or mdns.get("instance") or ""
            if friendly:
                meta["friendly"] = friendly
        known = reg.devices.get(mac)
        if ip == gateway and not known:
            # otro equipo reclama la IP del router mientras el router de siempre sigue activo: señal típica de ARP spoofing
            old = next((d for d in reg.devices.values() if d.kind == "router" and d.ip == gateway and d.online), None)
            if old:
                self.app.bus.publish("net.gateway_changed", {"ip": ip, "mac": mac, "previous": old.mac})
        # el nombre mDNS solo se usa si no hay otro: así no "baila" entre fuentes que no coinciden
        hostname = mdns.get("hostname") if mdns and not (known and known.hostname) else None
        dev = reg.observe(mac, ip=ip, hostname=hostname or None, source="arp",
                          kind="router" if ip == gateway else None, meta=meta or None)
        if dev and mdns and "mdns" not in dev.sources:
            dev.sources.append("mdns")

    def _record_ports(self, mac: str, ip: str, ports: list[int]) -> None:
        """Guarda los puertos y avisa si un dispositivo ya conocido abre uno que nunca había tenido abierto."""
        reg = self.app.registry
        dev = reg.devices.get(mac)
        seen = set(dev.meta.get("ports_seen", [])) if dev else set()
        new = sorted(set(ports) - seen)
        reg.observe(mac, ip=ip, meta={"ports": ports, "ports_seen": sorted(seen | set(ports))})
        if seen and new and dev:
            self.app.bus.publish("device.ports_opened", {**dev.to_dict(), "opened": new})

    async def _enrich(self, found: dict[str, str], ssdp: dict) -> None:
        """Nombre por DNS inverso, ficha UPnP, puertos abiertos y tipo estimado (acotado por barrido)."""
        reg, now = self.app.registry, time.time()
        sem = asyncio.Semaphore(8)
        self._budget = RECHECKS_PER_SWEEP

        async def one(ip: str, mac: str) -> None:
            dev = reg.devices.get(mac)
            if not dev:
                return
            async with sem:
                if not dev.hostname and now - self._no_name.get(mac, 0) > NAME_RETRY:
                    name = await self.probe.reverse(ip)
                    if name:
                        reg.observe(mac, ip=ip, hostname=name, source="dns")
                    else:
                        self._no_name[mac] = now
                location = ssdp.get(ip, {}).get("location")
                if location and mac not in self._described:
                    self._described.add(mac)
                    info = await self.probe.upnp(ip, location)
                    if info:
                        meta: dict = {"upnp": info}
                        if info.get("name") and not dev.meta.get("friendly"):
                            meta["friendly"] = info["name"]
                        reg.observe(mac, ip=ip, vendor=None if dev.vendor else info.get("manufacturer"),
                                    source="upnp", meta=meta)
                checked = self._port_checked.get(mac)
                recheck = checked is not None and now - checked > PORT_RECHECK and self._budget > 0
                if self.cfg.get("probe_ports", True) and ((not dev.kind and checked is None) or recheck):
                    if recheck:
                        self._budget -= 1
                    self._port_checked[mac] = now
                    ports = await self.probe.ports(ip, PROBE_PORTS)
                    self._record_ports(mac, ip, ports)
                if not dev.kind:
                    kind = guess_kind(
                        dev.meta.get("ports", []), dev.vendor, dev.meta.get("ssdp", ""), dev.meta.get("services", []),
                        f"{dev.name} {dev.hostname} {dev.meta.get('friendly', '')}", dev.meta.get("model", ""),
                    )
                    if kind:
                        reg.observe(mac, ip=ip, kind=kind)

        await asyncio.gather(*(one(ip, mac) for ip, mac in found.items()))


PLUGIN = Discovery
