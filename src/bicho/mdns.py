"""Descubrimiento mDNS / DNS-SD (Bonjour, Avahi, Chromecast...) solo con stdlib.

Pregunta por los servicios habituales y recoge lo que cada dispositivo cuenta de
sí mismo: nombre de equipo, nombre del servicio ("Salón TV"), modelo y tipo de
servicios. Los paquetes vienen de la red y no son de fiar: el lector tiene
límites estrictos (punteros, longitudes, nº de registros) y nunca lanza
excepciones hacia fuera.
"""

from __future__ import annotations

import asyncio
import socket
import struct
from typing import Any

MDNS_GROUP = ("224.0.0.251", 5353)
SERVICE_TYPES = [
    "_googlecast._tcp", "_airplay._tcp", "_raop._tcp", "_ipp._tcp", "_printer._tcp", "_hap._tcp",
    "_companion-link._tcp", "_workstation._tcp", "_smb._tcp", "_spotify-connect._tcp",
    "_device-info._tcp", "_http._tcp", "_apple-mobdev2._tcp", "_sleep-proxy._udp",
]
TXT_KEYS = ("fn", "md", "model", "am", "ty", "product", "name", "nm")
MAX_RECORDS = 100
MAX_PACKETS = 500
PTR, TXT, SRV, A = 12, 16, 33, 1


def build_query(names: list[str]) -> bytes:
    """Consulta PTR para cada nombre. El bit QU pide respuesta unicast directa a nuestro puerto."""
    out = struct.pack(">HHHHHH", 0, 0, len(names), 0, 0, 0)
    for name in names:
        for label in name.rstrip(".").split("."):
            raw = label.encode("utf-8")
            out += bytes([len(raw)]) + raw
        out += b"\x00" + struct.pack(">HH", PTR, 0x8001)
    return out


def _read_labels(data: bytes, pos: int) -> tuple[list[str], int]:
    """Lee un nombre DNS (con compresión por punteros). ValueError si es inválido."""
    labels: list[str] = []
    end: int | None = None
    jumps = total = 0
    while True:
        if pos >= len(data):
            raise ValueError("fuera de rango")
        length = data[pos]
        if length == 0:
            pos += 1
            break
        if length & 0xC0 == 0xC0:
            if pos + 1 >= len(data):
                raise ValueError("puntero cortado")
            jumps += 1
            ptr = ((length & 0x3F) << 8) | data[pos + 1]
            if jumps > 10 or ptr >= len(data):
                raise ValueError("puntero inválido")
            if end is None:
                end = pos + 2
            pos = ptr
            continue
        if length & 0xC0:
            raise ValueError("tipo de etiqueta no soportado")
        pos += 1
        if pos + length > len(data):
            raise ValueError("etiqueta cortada")
        total += length + 1
        if total > 255:
            raise ValueError("nombre demasiado largo")
        labels.append(data[pos : pos + length].decode("utf-8", "replace"))
        pos += length
    return labels, (end if end is not None else pos)


def _parse_txt(raw: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    i = 0
    while i < len(raw):
        n = raw[i]
        chunk = raw[i + 1 : i + 1 + n]
        i += 1 + n
        key, sep, value = chunk.partition(b"=")
        k = key.decode("utf-8", "replace").lower()
        if sep and k in TXT_KEYS and value:
            out[k] = value.decode("utf-8", "replace")[:80]
    return out


def parse_message(data: bytes) -> list[dict[str, Any]]:
    """Registros útiles (PTR, SRV, A, TXT) de un mensaje mDNS. Ante datos corruptos devuelve lo leído hasta ahí."""
    records: list[dict[str, Any]] = []
    if len(data) < 12:
        return records
    try:
        _, _, qd, an, ns, ar = struct.unpack(">HHHHHH", data[:12])
        pos = 12
        for _ in range(min(qd, 20)):
            _, pos = _read_labels(data, pos)
            pos += 4
        for _ in range(min(an + ns + ar, MAX_RECORDS)):
            name, pos = _read_labels(data, pos)
            rtype, _, _, rdlen = struct.unpack(">HHIH", data[pos : pos + 10])
            start = pos + 10
            pos = start + rdlen
            if pos > len(data):
                break
            rec: dict[str, Any] = {"name": name, "type": rtype}
            if rtype == PTR:
                rec["target"], _ = _read_labels(data, start)
            elif rtype == SRV:
                rec["target"], _ = _read_labels(data, start + 6)
            elif rtype == A and rdlen == 4:
                rec["ip"] = socket.inet_ntoa(data[start:pos])
            elif rtype == TXT:
                rec["txt"] = _parse_txt(data[start:pos])
            else:
                continue
            records.append(rec)
    except (ValueError, struct.error, IndexError):
        pass
    return records


def summarize(packets: list[tuple[bytes, str]]) -> dict[str, dict[str, Any]]:
    """Agrupa por IP de origen (la que respondió) lo que ese dispositivo cuenta de sí mismo."""
    out: dict[str, dict[str, Any]] = {}
    for data, ip in packets:
        info = out.setdefault(ip, {"services": set(), "txt": {}, "hostname": "", "instance": ""})
        for rec in parse_message(data):
            kind = rec["type"]
            if kind == PTR:
                target = rec["target"]
                if len(target) >= 4 and target[-1] == "local" and target[-3].startswith("_"):
                    info["services"].add(f"{target[-3]}.{target[-2]}")
                    info["instance"] = info["instance"] or ".".join(target[:-3])[:63]
                elif len(target) == 3 and target[0].startswith("_") and target[-1] == "local":
                    info["services"].add(f"{target[0]}.{target[1]}")
            elif kind == SRV:
                host = rec["target"]
                if len(host) >= 2 and host[-1] == "local":
                    info["hostname"] = info["hostname"] or ".".join(host[:-1])[:63]
            elif kind == TXT:
                info["txt"].update(rec["txt"])
    return {
        ip: {**info, "services": sorted(info["services"])[:12]}
        for ip, info in out.items()
        if info["services"] or info["hostname"] or info["instance"] or info["txt"]
    }


class _Collector(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.packets: list[tuple[bytes, str]] = []

    def datagram_received(self, data: bytes, addr) -> None:
        if len(self.packets) < MAX_PACKETS:
            self.packets.append((data, addr[0]))


async def browse(wait: float = 2.5) -> dict[str, dict[str, Any]]:
    """Consulta mDNS y devuelve {ip: {hostname, instance, services[], txt{}}}."""
    loop = asyncio.get_running_loop()
    try:
        transport, proto = await loop.create_datagram_endpoint(
            _Collector, family=socket.AF_INET, local_addr=("0.0.0.0", 0)
        )
    except OSError:
        return {}
    try:
        names = ["_services._dns-sd._udp.local"] + [f"{t}.local" for t in SERVICE_TYPES]
        transport.sendto(build_query(names), MDNS_GROUP)
        await asyncio.sleep(wait)
    except OSError:
        return {}
    finally:
        transport.close()
    return summarize(proto.packets)
