"""Registro de dispositivos: única fuente de verdad sobre qué hay en la red.

Cualquier plugin (ARP, router, agentes...) llama a `observe()`; el registro
fusiona las observaciones por MAC y emite los eventos device.new / online /
offline / updated.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any

from . import oui
from .bus import EventBus
from .netutil import normalize_mac
from .store import Store


@dataclass
class Device:
    mac: str
    ip: str = ""
    hostname: str = ""
    vendor: str = ""
    name: str = ""  # nombre puesto por el usuario
    kind: str = ""  # camera, printer, pc, phone...
    online: bool = False
    trusted: bool = False
    owner: str = ""
    tags: list[str] = field(default_factory=list)
    first_seen: float = 0.0
    last_seen: float = 0.0
    sources: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def display_name(self) -> str:
        friendly = self.meta.get("friendly") if isinstance(self.meta.get("friendly"), str) else ""
        return self.name or friendly or self.hostname or (f"{self.vendor} {self.mac[-5:]}" if self.vendor else self.mac)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["display_name"] = self.display_name
        d["private_mac"] = oui.is_private(self.mac)
        return d


# Campos que el usuario puede editar a mano
EDITABLE = {"name", "trusted", "owner", "tags", "kind"}


class Registry:
    def __init__(self, bus: EventBus, store: Store) -> None:
        self.bus = bus
        self.store = store
        self.devices: dict[str, Device] = {}
        self._dirty: set[str] = set()
        self.quiet = False  # durante el primer barrido no se emiten device.online
        self.was_empty = True  # ¿arrancó sin dispositivos guardados? (primera ejecución)

    # --- carga / guardado ---------------------------------------------
    async def load(self) -> None:
        for raw in await self.store.load_devices():
            known = {k: v for k, v in raw.items() if k in Device.__dataclass_fields__}
            dev = Device(**known)
            dev.online = False  # no sabemos nada hasta el primer barrido
            self.devices[dev.mac] = dev
        self.was_empty = not self.devices

    async def flush(self) -> None:
        if not self._dirty:
            return
        macs, self._dirty = list(self._dirty), set()
        await self.store.save_devices([self.devices[m].to_dict() for m in macs if m in self.devices])

    # --- consulta ---------------------------------------------------------
    def list(self) -> list[Device]:
        return sorted(self.devices.values(), key=lambda d: (not d.online, d.display_name.lower()))

    def find(self, ref: str) -> Device | None:
        """Busca por MAC, IP, nombre o hostname (sin distinguir mayúsculas)."""
        if not ref:
            return None
        mac = normalize_mac(ref)
        if mac and mac in self.devices:
            return self.devices[mac]
        low = ref.strip().lower()
        for d in self.devices.values():
            if low in (d.ip, d.name.lower(), d.hostname.lower(), d.display_name.lower()):
                return d
        return None

    def select(self, selector: str) -> list[Device]:
        """Resuelve un selector a dispositivos. Admite listas separadas por comas:
        `all`, `online`, `tag:niños`, `owner:Ana` (o `person:`), `kind:tv`, o un dispositivo (nombre, IP, MAC)."""
        found: dict[str, Device] = {}
        for part in (p.strip() for p in str(selector or "").split(",")):
            if not part:
                continue
            key, _, val = part.partition(":")
            key, low = key.strip().lower(), val.strip().lower()
            if part.lower() in ("all", "todos"):
                hits = list(self.devices.values())
            elif part.lower() in ("online", "en-linea"):
                hits = [d for d in self.devices.values() if d.online]
            elif key in ("tag", "etiqueta") and low:
                hits = [d for d in self.devices.values() if low in (t.lower() for t in d.tags)]
            elif key in ("owner", "person", "persona") and low:
                hits = [d for d in self.devices.values() if d.owner.lower() == low]
            elif key == "kind" and low:
                hits = [d for d in self.devices.values() if d.kind == low]
            else:
                dev = self.find(part)
                hits = [dev] if dev else []
            found.update({d.mac: d for d in hits})
        return list(found.values())

    def by_ip(self, ip: str) -> Device | None:
        return next((d for d in self.devices.values() if d.ip == ip and d.online), None) or next(
            (d for d in self.devices.values() if d.ip == ip), None
        )

    # --- observaciones ------------------------------------------------------
    def observe(
        self,
        mac: str,
        *,
        ip: str | None = None,
        hostname: str | None = None,
        vendor: str | None = None,
        kind: str | None = None,
        source: str = "",
        meta: dict[str, Any] | None = None,
    ) -> Device | None:
        mac = normalize_mac(mac) or ""
        if not mac:
            return None
        now = time.time()
        dev = self.devices.get(mac)
        is_new = dev is None
        if is_new:
            dev = Device(mac=mac, first_seen=now)
            self.devices[mac] = dev
            baseline = self.was_empty and self.quiet
            if baseline:
                dev.trusted = True  # primer escaneo = línea base de dispositivos conocidos

        changes: dict[str, Any] = {}
        if ip and ip != dev.ip:
            changes["ip"] = ip
            dev.ip = ip
        if hostname and hostname != dev.hostname:
            changes["hostname"] = hostname
            dev.hostname = hostname
        vendor = vendor or oui.lookup(mac)
        if vendor and vendor != dev.vendor:
            dev.vendor = vendor
        if kind and not dev.kind:
            dev.kind = kind
        if source and source not in dev.sources:
            dev.sources.append(source)
        if meta:
            dev.meta.update(meta)

        was_online = dev.online
        dev.online = True
        dev.last_seen = now
        self._dirty.add(mac)

        if is_new:
            self.bus.publish("device.new", {**dev.to_dict(), "baseline": baseline})
        elif not was_online:
            if not self.quiet:
                self.bus.publish("device.online", dev.to_dict())
        elif changes:
            self.bus.publish("device.updated", {**dev.to_dict(), "changes": changes})
        return dev

    def expire(self, offline_after: float) -> list[Device]:
        """Marca offline los dispositivos no vistos desde hace `offline_after` s."""
        now = time.time()
        gone = []
        for dev in self.devices.values():
            if dev.online and now - dev.last_seen > offline_after:
                dev.online = False
                self._dirty.add(dev.mac)
                gone.append(dev)
                self.bus.publish("device.offline", dev.to_dict())
        return gone

    # --- edición del usuario -------------------------------------------------
    def update(self, ref: str, **fields: Any) -> Device:
        dev = self.find(ref)
        if not dev:
            raise KeyError(f"dispositivo no encontrado: {ref}")
        bad = set(fields) - EDITABLE
        if bad:
            raise ValueError(f"campos no editables: {', '.join(sorted(bad))}")
        for key, value in fields.items():
            if key == "trusted":
                value = bool(value)
            elif key == "tags":
                if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
                    raise ValueError("tags debe ser una lista de textos")
            elif not isinstance(value, str):
                raise ValueError(f"{key} debe ser texto")
            setattr(dev, key, value[:64] if isinstance(value, str) else value)
        self._dirty.add(dev.mac)
        self.bus.publish("device.updated", {**dev.to_dict(), "changes": dict(fields)})
        return dev

    async def forget(self, ref: str) -> None:
        dev = self.find(ref)
        if not dev:
            raise KeyError(f"dispositivo no encontrado: {ref}")
        self.devices.pop(dev.mac, None)
        self._dirty.discard(dev.mac)
        await self.store.delete_device(dev.mac)
        self.bus.publish("device.forgotten", {"mac": dev.mac})
