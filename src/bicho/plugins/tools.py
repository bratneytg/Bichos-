"""Herramientas de diagnóstico de red desde el dashboard o la API.

    tool.ping(target, count=4)    latencia y pérdida
    tool.ports(target)            puertos abiertos frecuentes
    tool.dns(name)                resuelve un nombre

`target` es un dispositivo conocido o una IP privada: Bicho no sirve para escanear Internet.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket

from .. import netutil
from ..context import ActionError
from ..plugin import Plugin

COMMON_PORTS = {
    21: "ftp", 22: "ssh", 23: "telnet", 53: "dns", 80: "http", 139: "netbios", 443: "https", 445: "smb",
    554: "rtsp (cámara)", 631: "ipp (impresora)", 1883: "mqtt", 3389: "escritorio remoto", 5000: "upnp/nas",
    5353: "mdns", 8000: "web", 8008: "chromecast", 8080: "web", 8443: "https alt.", 8883: "mqtt tls",
    9100: "impresora raw", 32400: "plex", 62078: "iphone sync",
}
RISKY = {21: "ftp sin cifrar", 23: "telnet sin cifrar", 139: "netbios", 445: "smb: no lo expongas fuera de casa", 3389: "escritorio remoto"}
_NAME = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


class Tools(Plugin):
    name = "tools"

    async def start(self) -> None:
        a = self.app.actions
        a.register("tool.ping", self.ping, "Ping a un dispositivo de la red (latencia y pérdida)", self.name)
        a.register("tool.ports", self.ports, "Puertos abiertos frecuentes de un dispositivo", self.name)
        a.register("tool.dns", self.dns, "Resuelve un nombre de dominio", self.name)

    def _resolve(self, target: str) -> tuple[str, str]:
        dev = self.app.registry.find(str(target))
        ip = dev.ip if dev else str(target).strip()
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            raise ActionError(f"dispositivo no encontrado: {target}") from None
        if not addr.is_private or addr.is_multicast or addr.is_unspecified:
            raise ActionError("solo se permiten dispositivos de la red local")
        return ip, dev.display_name if dev else ip

    async def ping(self, target: str, count: int = 4) -> dict:
        ip, label = self._resolve(target)
        count = max(1, min(int(count), 10))
        times = [t for t in await asyncio.gather(*(netutil.ping(ip) for _ in range(count))) if t is not None]
        out = {"target": label, "ip": ip, "sent": count, "received": len(times),
               "loss_pct": round(100 * (count - len(times)) / count)}
        if times:
            out.update(min_ms=round(min(times), 1), avg_ms=round(sum(times) / len(times), 1), max_ms=round(max(times), 1))
        return out

    async def ports(self, target: str) -> dict:
        ip, label = self._resolve(target)
        ports = sorted(COMMON_PORTS)
        open_ports = await netutil.tcp_open(ip, ports, timeout=1.0)
        return {"target": label, "ip": ip, "scanned": len(ports),
                "open": [{"port": p, "service": COMMON_PORTS[p], **({"warning": RISKY[p]} if p in RISKY else {})}
                         for p in open_ports]}

    async def dns(self, name: str) -> dict:
        name = str(name).strip().rstrip(".")
        if not _NAME.match(name):
            raise ActionError("nombre de dominio no válido")
        try:
            infos = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(name, None, type=socket.SOCK_STREAM), 5)
        except (OSError, asyncio.TimeoutError) as exc:
            raise ActionError(f"no se pudo resolver {name}: {exc}") from None
        return {"name": name, "addresses": sorted({i[4][0] for i in infos})}


PLUGIN = Tools
