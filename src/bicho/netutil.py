"""Utilidades de red multiplataforma (Windows / Linux / macOS) solo con stdlib."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import platform
import re
import socket
import time
from pathlib import Path

log = logging.getLogger("bicho.net")

_MAC_RE = re.compile(r"(?<![0-9A-Fa-f])((?:[0-9A-Fa-f]{1,2}[:-]){5}[0-9A-Fa-f]{1,2})(?![0-9A-Fa-f])")
_IP_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
_LATENCY_RE = re.compile(r"[=<]\s*([\d.,]+)\s*ms", re.IGNORECASE)


def normalize_mac(raw: str | None) -> str | None:
    """'AA-BB-CC-0-1-2' -> 'aa:bb:cc:00:01:02'. None si no es una MAC válida."""
    if not raw:
        return None
    raw = raw.strip().lower()
    if re.fullmatch(r"[0-9a-f]{12}", raw):
        parts = [raw[i : i + 2] for i in range(0, 12, 2)]
    else:
        parts = re.split(r"[:-]", raw)
    if len(parts) != 6 or not all(re.fullmatch(r"[0-9a-f]{1,2}", p) for p in parts):
        return None
    return ":".join(p.zfill(2) for p in parts)


def parse_arp(text: str) -> dict[str, str]:
    """Extrae {ip: mac} de la salida de `arp -a` (Windows/macOS/Linux) o /proc/net/arp."""
    table: dict[str, str] = {}
    for line in text.splitlines():
        ip_m, mac_m = _IP_RE.search(line), _MAC_RE.search(line)
        if not ip_m or not mac_m:
            continue
        mac = normalize_mac(mac_m.group(1))
        try:
            ip = ipaddress.IPv4Address(ip_m.group(1))
        except ValueError:
            continue
        if not mac or mac in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00"):
            continue
        if int(mac[:2], 16) & 1 or ip.is_multicast or ip == ipaddress.IPv4Address("255.255.255.255"):
            continue  # multicast / broadcast
        table[str(ip)] = mac
    return table


def local_ip() -> str | None:
    """IP local de la interfaz con salida (no envía tráfico)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def default_network(prefix: int = 24) -> ipaddress.IPv4Network | None:
    ip = local_ip()
    return ipaddress.ip_network(f"{ip}/{prefix}", strict=False) if ip else None


def default_gateway() -> str | None:
    """Puerta de enlace (Linux: /proc/net/route). En otros SO se devuelve None y se usa .1 de la subred."""
    route = Path("/proc/net/route")
    if route.exists():
        for line in route.read_text().splitlines()[1:]:
            f = line.split()
            if len(f) > 2 and f[1] == "00000000" and int(f[3], 16) & 2:
                return socket.inet_ntoa(int(f[2], 16).to_bytes(4, "little"))
    return None


async def _run(*cmd: str, timeout: float = 5.0) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
    except (FileNotFoundError, PermissionError):
        return 127, ""
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, ""
    return proc.returncode or 0, out.decode(errors="replace")


async def read_arp() -> dict[str, str]:
    proc_arp = Path("/proc/net/arp")
    if proc_arp.exists():
        return parse_arp(proc_arp.read_text())
    _, out = await _run("arp", "-a")
    return parse_arp(out)


def poke(ips: list[str], port: int = 9) -> None:
    """Un datagrama UDP a cada IP fuerza la resolución ARP; luego se lee la tabla ARP.
    Así se detectan dispositivos aunque bloqueen ping."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setblocking(False)
    try:
        for ip in ips:
            try:
                s.sendto(b"\0", (ip, port))
            except OSError:
                pass
    finally:
        s.close()


async def ping(host: str, timeout: float = 1.5) -> float | None:
    """Latencia en ms o None. Independiente del idioma del SO (Windows alemán incluido)."""
    if platform.system() == "Windows":
        cmd = ["ping", "-n", "1", "-w", str(int(timeout * 1000)), host]
    elif platform.system() == "Darwin":
        cmd = ["ping", "-c", "1", "-W", str(int(timeout * 1000)), host]
    else:
        cmd = ["ping", "-c", "1", "-W", str(max(1, int(timeout))), host]
    start = time.perf_counter()
    code, out = await _run(*cmd, timeout=timeout + 2)
    if code != 0 or "ttl=" not in out.lower():
        return None
    m = _LATENCY_RE.search(out)
    if m:
        try:
            return float(m.group(1).replace(",", "."))
        except ValueError:
            pass
    return round((time.perf_counter() - start) * 1000, 1)


async def tcp_connect(host: str, port: int, timeout: float = 1.5) -> float | None:
    """Tiempo de conexión TCP en ms o None."""
    start = time.perf_counter()
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return None
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return round((time.perf_counter() - start) * 1000, 1)


async def tcp_open(host: str, ports: list[int], timeout: float = 0.8) -> list[int]:
    results = await asyncio.gather(*(tcp_connect(host, p, timeout) for p in ports))
    return [p for p, r in zip(ports, results) if r is not None]


async def reverse_dns(ip: str, timeout: float = 1.5) -> str | None:
    try:
        name = await asyncio.wait_for(asyncio.to_thread(socket.gethostbyaddr, ip), timeout)
        return name[0].split(".")[0] or None
    except (OSError, asyncio.TimeoutError):
        return None


class _SsdpProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.found: dict[str, dict[str, str]] = {}

    def datagram_received(self, data: bytes, addr) -> None:
        headers = {}
        for line in data.decode(errors="replace").split("\r\n")[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        self.found.setdefault(addr[0], {}).update(
            {k: headers[k][:120] for k in ("server", "st", "location") if k in headers}
        )


async def ssdp_search(wait: float = 2.0) -> dict[str, dict[str, str]]:
    """Descubre TVs, Chromecast, routers, impresoras... que anuncian UPnP/SSDP."""
    loop = asyncio.get_running_loop()
    try:
        transport, proto = await loop.create_datagram_endpoint(
            _SsdpProtocol, family=socket.AF_INET, local_addr=("0.0.0.0", 0)
        )
    except OSError:
        return {}
    msg = (
        "M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
        "MX: 2\r\nST: ssdp:all\r\n\r\n"
    ).encode()
    try:
        transport.sendto(msg, ("239.255.255.250", 1900))
        await asyncio.sleep(wait)
        return proto.found
    except OSError:
        return {}
    finally:
        transport.close()


async def upnp_description(location: str, expect_ip: str, timeout: float = 2.0) -> dict[str, str]:
    """Nombre, fabricante y modelo que un dispositivo UPnP publica en su descripción XML.

    La URL la anuncia el propio dispositivo, así que se restringe: solo http, solo hacia
    la IP que respondió (nada de redirecciones a otros sitios), máx. 64 KB y sin DTD/entidades XML.
    """
    import xml.etree.ElementTree as ET
    from urllib.parse import urlparse

    import aiohttp

    url = urlparse(location)
    if url.scheme != "http" or url.hostname != expect_ip:
        return {}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async with session.get(location, allow_redirects=False) as resp:
                if resp.status != 200:
                    return {}
                raw = await resp.content.read(65536)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return {}
    upper = raw.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        return {}
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {}
    wanted = {"friendlyName": "name", "manufacturer": "manufacturer", "modelName": "model"}
    found: dict[str, str] = {}
    for el in root.iter():
        key = wanted.get(el.tag.rsplit("}", 1)[-1])
        if key and key not in found and el.text and el.text.strip():
            found[key] = el.text.strip()[:80]
    return found


class NetProbe:
    """Acceso real a la red. Los tests y el modo simulación sustituyen esta clase."""

    async def network(self, subnet: str = "auto", allow_large: bool = False):
        net = default_network() if subnet == "auto" else ipaddress.ip_network(subnet, strict=False)
        if net is None:
            raise RuntimeError("no se pudo detectar la red local (¿hay conexión wifi/ethernet?)")
        if net.num_addresses > 1024 and not allow_large:
            raise RuntimeError(f"subred {net} demasiado grande (usa allow_large=true si es intencionado)")
        return net

    async def gateway(self, net, configured: str = "auto") -> str:
        if configured != "auto":
            return configured
        return default_gateway() or str(next(net.hosts()))

    async def scan(self, net) -> dict[str, str]:
        poke([str(h) for h in net.hosts()])
        await asyncio.sleep(1.5)
        table = await read_arp()
        return {ip: mac for ip, mac in table.items() if ipaddress.ip_address(ip) in net}

    ssdp = staticmethod(ssdp_search)
    reverse = staticmethod(reverse_dns)
    ports = staticmethod(tcp_open)

    async def mdns(self) -> dict:
        from .mdns import browse

        return await browse()

    async def upnp(self, ip: str, location: str) -> dict[str, str]:
        return await upnp_description(location, ip)
