"""Control del wifi y del router: encender/apagar redes (incluida la de invitados),
listar clientes, cortar Internet a un dispositivo, reiniciar.

    [router]
    kind = "fritzbox"            # fritzbox | mock | none
    host = "fritz.box"
    user = "bicho"
    password = "${ROUTER_PASSWORD}"
    # networks = { main = [1, 2], guest = [3] }

Acciones: wifi.status, wifi.enable, wifi.disable, router.info, router.clients,
router.reboot, device.block, device.unblock. Eventos: wifi.changed, router.error/ok
"""

from __future__ import annotations

import asyncio

from ..context import ActionError
from ..plugin import Plugin
from ..routers import RouterAdapter, RouterError, create_adapter


class Router(Plugin):
    name = "router"

    async def start(self) -> None:
        self.adapter: RouterAdapter | None = create_adapter(self.cfg)
        self.healthy: bool | None = None
        if self.adapter is None:
            self.log.info("sin router configurado: solo se detectan dispositivos")
            return
        await self.adapter.open()
        a = self.app.actions
        a.register("wifi.status", self.wifi_status, "Estado de las redes wifi", self.name)
        a.register("wifi.enable", self.wifi_enable, "Enciende wifi: network = main|guest|all|<id>", self.name)
        a.register("wifi.disable", self.wifi_disable, "Apaga wifi: network = main|guest|all|<id>", self.name)
        a.register("router.info", self.info, "Modelo, firmware y tiempo encendido", self.name)
        a.register("router.clients", self.clients, "Clientes conectados según el router", self.name)
        a.register("router.reboot", self.reboot, "Reinicia el router (exige confirm=true)", self.name)
        a.register("device.block", self.block, "Corta el acceso a Internet de un dispositivo", self.name)
        a.register("device.unblock", self.unblock, "Restablece el acceso a Internet de un dispositivo", self.name)
        self._task = asyncio.create_task(self._poll())

    async def stop(self) -> None:
        if self.adapter:
            self._task.cancel()
            await self.adapter.close()

    def status(self) -> dict:
        return {"kind": self.adapter.kind if self.adapter else "none", "healthy": self.healthy}

    # --- sincronización con el registro -----------------------------------
    async def _poll(self) -> None:
        while True:
            try:
                for c in await self.adapter.clients():
                    self.app.registry.observe(c.mac, ip=c.ip or None, hostname=c.hostname or None,
                                              source="router", meta={"iface": c.iface})
                self._set_health(True)
            except RouterError as exc:
                self._set_health(False, str(exc))
            except asyncio.CancelledError:
                raise
            except Exception:
                self.log.exception("fallo sincronizando con el router")
            await asyncio.sleep(max(10, int(self.cfg.get("poll_interval", 60))))

    def _set_health(self, ok: bool, error: str = "") -> None:
        if ok != self.healthy:
            self.app.bus.publish("router.ok" if ok else "router.error", {"error": error})
            self.healthy = ok

    # --- acciones -------------------------------------------------------------
    async def _guard(self, coro):
        try:
            return await coro
        except RouterError as exc:
            raise ActionError(str(exc)) from None

    async def wifi_status(self) -> list[dict]:
        nets = await self._guard(self.adapter.wifi_networks())
        return [{"id": n.id, "ssid": n.ssid, "enabled": n.enabled, "guest": n.guest, **n.extra} for n in nets]

    async def _set(self, network: str, enabled: bool) -> dict:
        nets = await self._guard(self.adapter.wifi_networks())
        groups = self.adapter.groups(nets)
        ids = groups.get(network) or ([network] if network in {n.id for n in nets} else [])
        if not ids:
            raise ActionError(f"red desconocida: {network} (usa main, guest, all o un id)")
        for nid in ids:
            await self._guard(self.adapter.set_wifi(nid, enabled))
            self.app.bus.publish("wifi.changed", {"network": nid, "group": network, "enabled": enabled})
        return {"networks": ids, "enabled": enabled}

    async def wifi_enable(self, network: str = "guest") -> dict:
        return await self._set(network, True)

    async def wifi_disable(self, network: str = "guest") -> dict:
        return await self._set(network, False)

    async def info(self) -> dict:
        return await self._guard(self.adapter.info())

    async def clients(self) -> list[dict]:
        return [c.__dict__ for c in await self._guard(self.adapter.clients())]

    async def reboot(self, confirm: bool = False) -> dict:
        if confirm is not True:
            raise ActionError("reiniciar corta toda la red: repite con confirm=true")
        await self._guard(self.adapter.reboot())
        self.app.bus.publish("router.rebooting", {})
        return {"rebooting": True}

    async def _block(self, device: str, blocked: bool) -> dict:
        dev = self.app.registry.find(device)
        if not dev or not dev.ip:
            raise ActionError(f"dispositivo sin IP conocida: {device}")
        await self._guard(self.adapter.set_blocked(dev.ip, blocked))
        self.app.bus.publish("device.blocked" if blocked else "device.unblocked", {"mac": dev.mac, "name": dev.display_name})
        return {"device": dev.display_name, "blocked": blocked}

    async def block(self, device: str) -> dict:
        return await self._block(device, True)

    async def unblock(self, device: str) -> dict:
        return await self._block(device, False)


PLUGIN = Router
