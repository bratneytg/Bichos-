"""Descubrimiento de dispositivos: barrido ARP (+ SSDP, nombres DNS y puertos).

Detecta presencia incluso si el dispositivo bloquea ping (el ARP no se puede
bloquear). El primer barrido de una instalación nueva es la "línea base":
lo que hay se marca como de confianza y no dispara alertas.
"""

from __future__ import annotations

import asyncio
import ipaddress
import time
from typing import Any

from ..context import ActionError
from ..netutil import NetProbe
from ..plugin import Plugin

PROBE_PORTS = [22, 80, 443, 445, 554, 631, 1883, 3389, 8008, 9100, 62078]
NAME_RETRY = 3600  # no reintentar DNS inverso fallido durante 1 h


def guess_kind(ports: list[int], vendor: str = "", ssdp: str = "") -> str:
    p = set(ports)
    if 554 in p:
        return "camera"
    if p & {9100, 631}:
        return "printer"
    if 62078 in p:
        return "ios"
    if p & {8008, 8009}:
        return "chromecast"
    if p & {3389, 445}:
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
        return {"192.168.50.40": {"server": "Linux/4.9 UPnP/1.0 SmartTV/1.0"}}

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
        self._probed: set[str] = set()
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
                for ip, mac in found.items():
                    info = ssdp.get(ip, {})
                    reg.observe(
                        mac, ip=ip, source="arp", kind="router" if ip == gateway else None,
                        meta={"ssdp": info["server"]} if info.get("server") else None,
                    )
                await self._enrich(found)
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

    async def _enrich(self, found: dict[str, str]) -> None:
        """Nombre por DNS inverso y tipo por puertos abiertos (acotado por barrido)."""
        reg, now = self.app.registry, time.time()
        sem = asyncio.Semaphore(8)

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
                if not dev.kind and mac not in self._probed and self.cfg.get("probe_ports", True):
                    self._probed.add(mac)
                    ports = await self.probe.ports(ip, PROBE_PORTS)
                    kind = guess_kind(ports, dev.vendor, dev.meta.get("ssdp", ""))
                    if kind:
                        reg.observe(mac, ip=ip, kind=kind, source="ports", meta={"ports": ports})

        await asyncio.gather(*(one(ip, mac) for ip, mac in found.items()))


PLUGIN = Discovery
