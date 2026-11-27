"""Adaptadores de router. Cada marca implementa `RouterAdapter`; el plugin `router`
solo habla con esta interfaz. Para añadir un router nuevo (OpenWrt, UniFi...)
crea una subclase y regístrala en el grupo de entry points `bicho.routers`
o en `ADAPTERS`.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from typing import Any
from xml.sax.saxutils import escape

import aiohttp


class RouterError(Exception):
    pass


class NotSupported(RouterError):
    pass


@dataclass
class WifiNetwork:
    id: str
    ssid: str
    enabled: bool
    guest: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class RouterClient:
    mac: str
    ip: str
    hostname: str
    iface: str  # "wifi" | "lan"


class RouterAdapter:
    kind = "base"

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg

    async def open(self) -> None: ...
    async def close(self) -> None: ...

    def groups(self, networks: list[WifiNetwork]) -> dict[str, list[str]]:
        """Grupos de redes por nombre: main / guest / all."""
        return {
            "main": [n.id for n in networks if not n.guest],
            "guest": [n.id for n in networks if n.guest],
            "all": [n.id for n in networks],
        }

    async def info(self) -> dict[str, Any]:
        raise NotSupported("info")

    async def clients(self) -> list[RouterClient]:
        raise NotSupported("clients")

    async def wifi_networks(self) -> list[WifiNetwork]:
        raise NotSupported("wifi")

    async def set_wifi(self, network_id: str, enabled: bool) -> None:
        raise NotSupported("wifi")

    async def reboot(self) -> None:
        raise NotSupported("reboot")

    async def set_blocked(self, ip: str, blocked: bool) -> None:
        raise NotSupported("bloqueo de dispositivos")


# --------------------------------------------------------------------------- simulado
class MockRouter(RouterAdapter):
    """Router en memoria para probar reglas y dashboard sin hardware."""

    kind = "mock"

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__(cfg)
        self.networks = {
            "1": WifiNetwork("1", "Casa-2.4G", True),
            "2": WifiNetwork("2", "Casa-5G", True),
            "3": WifiNetwork("3", "Casa-Invitados", True, guest=True),
        }
        self.blocked: set[str] = set()
        self.reboots = 0

    async def info(self):
        return {"model": "Router simulado", "firmware": "0.0", "uptime": 12345}

    async def clients(self):
        return []

    async def wifi_networks(self):
        return list(self.networks.values())

    async def set_wifi(self, network_id, enabled):
        if network_id not in self.networks:
            raise RouterError(f"red desconocida: {network_id}")
        self.networks[network_id].enabled = enabled

    async def reboot(self):
        self.reboots += 1

    async def set_blocked(self, ip, blocked):
        (self.blocked.add if blocked else self.blocked.discard)(ip)


# --------------------------------------------------------------------------- Fritz!Box
class FritzBox(RouterAdapter):
    """AVM Fritz!Box por TR-064 (muy común en Alemania).

    Requisitos en la Fritz!Box: Heimnetz > Netzwerk > Heimnetzwerk > "Zugriff für
    Anwendungen zulassen" activado y un usuario con permiso de configuración.
    NOTA: escrito según la especificación TR-064 de AVM; probado contra un
    servidor simulado, no contra hardware real.
    """

    kind = "fritzbox"
    WLAN = "urn:dslforum-org:service:WLANConfiguration:{n}"
    HOSTS = ("/upnp/control/hosts", "urn:dslforum-org:service:Hosts:1")
    DEVINFO = ("/upnp/control/deviceinfo", "urn:dslforum-org:service:DeviceInfo:1")
    DEVCONFIG = ("/upnp/control/deviceconfig", "urn:dslforum-org:service:DeviceConfig:1")
    HOSTFILTER = ("/upnp/control/x_hostfilter", "urn:dslforum-org:service:X_AVM-DE_HostFilter:1")

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__(cfg)
        host, port = cfg.get("host", "fritz.box"), int(cfg.get("port", 49000))
        self.base = cfg.get("base_url") or f"http://{host}:{port}"
        nets = cfg.get("networks", {})
        self.main_ids = [str(i) for i in nets.get("main", [1, 2])]
        self.guest_ids = [str(i) for i in nets.get("guest", [3])]
        self.session: aiohttp.ClientSession | None = None

    async def open(self) -> None:
        user, password = self.cfg.get("user", ""), self.cfg.get("password", "")
        middlewares = (aiohttp.DigestAuthMiddleware(user, password),) if user else ()
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10), middlewares=middlewares)

    async def close(self) -> None:
        if self.session:
            await self.session.close()

    async def _soap(self, control: tuple[str, str] | str, action: str, **args: Any) -> dict[str, str]:
        path, service = control if isinstance(control, tuple) else (None, control)
        if path is None:  # WLANConfiguration:N -> /upnp/control/wlanconfigN
            path = f"/upnp/control/wlanconfig{service.rsplit(':', 1)[1]}"
        body = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in args.items())
        envelope = (
            '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{service}">{body}</u:{action}></s:Body></s:Envelope>'
        )
        headers = {"Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{service}#{action}"'}
        assert self.session is not None, "adaptador sin abrir"
        try:
            async with self.session.post(self.base + path, data=envelope.encode(), headers=headers) as resp:
                text = await resp.text()
                if resp.status == 401:
                    raise RouterError("la Fritz!Box rechazó usuario/contraseña")
                if resp.status >= 400:
                    raise RouterError(f"{action}: {self._upnp_error(text) or f'HTTP {resp.status}'}")
        except aiohttp.ClientError as exc:
            raise RouterError(f"no se pudo contactar con la Fritz!Box: {exc}") from None
        return self._parse(text, action)

    @staticmethod
    def _local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    def _parse(self, xml_text: str, action: str) -> dict[str, str]:
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            raise RouterError(f"respuesta ilegible: {exc}") from None
        for el in root.iter():
            if self._local(el.tag) == f"{action}Response":
                return {self._local(c.tag): (c.text or "") for c in el}
        return {}

    def _upnp_error(self, xml_text: str) -> str:
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return ""
        vals = {self._local(e.tag): (e.text or "") for e in root.iter()}
        return f"{vals.get('errorDescription', '')} ({vals.get('errorCode', '?')})".strip()

    # --- interfaz -------------------------------------------------------------
    def groups(self, networks):
        return {"main": self.main_ids, "guest": self.guest_ids, "all": self.main_ids + self.guest_ids}

    async def info(self):
        r = await self._soap(self.DEVINFO, "GetInfo")
        return {"model": r.get("NewModelName", ""), "firmware": r.get("NewSoftwareVersion", ""),
                "uptime": int(r.get("NewUpTime") or 0)}

    async def wifi_networks(self):
        out = []
        for nid in self.main_ids + self.guest_ids:
            try:
                r = await self._soap(self.WLAN.format(n=nid), "GetInfo")
            except RouterError as exc:
                if "401" in str(exc) or "rechaz" in str(exc):
                    raise
                continue  # esa red no existe en este modelo
            out.append(WifiNetwork(nid, r.get("NewSSID", ""), r.get("NewEnable") == "1", nid in self.guest_ids,
                                   {"channel": r.get("NewChannel", ""), "standard": r.get("NewStandard", "")}))
        return out

    async def set_wifi(self, network_id, enabled):
        await self._soap(self.WLAN.format(n=network_id), "SetEnable", NewEnable=int(enabled))

    async def clients(self):
        total = int((await self._soap(self.HOSTS, "GetHostNumberOfEntries")).get("NewHostNumberOfEntries") or 0)
        out = []
        for i in range(min(total, 512)):
            r = await self._soap(self.HOSTS, "GetGenericHostEntry", NewIndex=i)
            if r.get("NewActive") == "1" and r.get("NewMACAddress"):
                iface = "wifi" if "802.11" in r.get("NewInterfaceType", "") else "lan"
                out.append(RouterClient(r["NewMACAddress"], r.get("NewIPAddress", ""), r.get("NewHostName", ""), iface))
        return out

    async def reboot(self):
        await self._soap(self.DEVCONFIG, "Reboot")

    async def set_blocked(self, ip, blocked):
        await self._soap(self.HOSTFILTER, "DisallowWANAccessByIP", NewIPv4Address=ip, NewDisallow=int(blocked))


ADAPTERS: dict[str, type[RouterAdapter]] = {"mock": MockRouter, "fritzbox": FritzBox}


def create_adapter(cfg: dict[str, Any]) -> RouterAdapter | None:
    kind = cfg.get("kind", "none")
    if kind in ("none", "", None):
        return None
    for ep in entry_points(group="bicho.routers"):
        if ep.name == kind:
            return ep.load()(cfg)
    if kind not in ADAPTERS:
        raise RouterError(f"router desconocido: {kind} (disponibles: {', '.join(ADAPTERS)})")
    return ADAPTERS[kind](cfg)
