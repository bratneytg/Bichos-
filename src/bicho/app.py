"""Ensamblado de Bicho: bus + registro + almacén + acciones + reglas + plugins + API."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import ssl
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from . import __version__, oui
from .bus import Event, EventBus
from .context import ActionError, Actions
from .plugin import Plugin, resolve
from .registry import Registry
from .rules import RulesEngine
from .store import Store

log = logging.getLogger("bicho")

# Eventos frecuentes que no merece la pena guardar en el historial
EPHEMERAL = ("net.health", "time.at.*", "discovery.sweep", "agent.telemetry", "action.called", "screen.*")


def load_tokens(data_dir: Path) -> dict[str, str]:
    """Tres tokens: `admin` (API y dashboard), `agent` (dispositivos) y `hook` (solo puede disparar eventos
    `hook.*` desde un móvil/atajo). Mínimo privilegio."""
    path = data_dir / "tokens.json"
    tokens: dict[str, str] = {}
    if path.exists():
        tokens = json.loads(path.read_text())
    changed = False
    for role in ("admin", "agent", "hook"):
        env = os.environ.get(f"BICHO_{role.upper()}_TOKEN")
        if env:
            tokens[role] = env
        elif role not in tokens:
            tokens[role] = secrets.token_urlsafe(32)
            changed = True
    if changed:
        path.write_text(json.dumps(tokens, indent=2))
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return tokens


class Bicho:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.started = time.time()
        self.data_dir = Path(config["server"]["data_dir"])
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.tokens_are_new = not (self.data_dir / "tokens.json").exists() and not os.environ.get("BICHO_ADMIN_TOKEN")
        self.tokens = load_tokens(self.data_dir)
        self.bus = EventBus()
        self.store = Store(self.data_dir / "bicho.db")
        self.registry = Registry(self.bus, self.store)
        self.actions = Actions(self.bus)
        self.rules = RulesEngine(self)
        self.screens: dict[int, str] = {}  # dashboards abiertos (id de conexión -> IP)
        self.services: dict[str, Any] = {}  # servicios compartidos entre plugins (p. ej. "agents")
        self.plugins: dict[str, Plugin] = {}
        self.plugin_state: dict[str, str] = {}
        self._bg: list[asyncio.Task] = []
        self._runner: web.AppRunner | None = None

    # --- ciclo de vida -------------------------------------------------------
    async def start(self) -> None:
        self.store.open()
        oui.load_file(self.data_dir / "oui.csv")
        await self.registry.load()
        self._register_core_actions()
        self.bus.subscribe("*", self._persist_event)
        self.rules.load()
        for name in self.config["plugins"]["enabled"]:
            await self._start_plugin(name)
        self._bg.append(asyncio.create_task(self._flush_loop()))
        self.bus.publish("bicho.started", {"version": __version__})

    async def _start_plugin(self, name: str) -> None:
        try:
            plugin = resolve(name)(self)
            await plugin.start()
        except Exception as exc:  # un plugin roto no tumba el servicio
            log.exception("plugin %s no arrancó", name)
            self.plugin_state[name] = f"error: {exc}"
            return
        self.plugins[plugin.name] = plugin
        self.plugin_state[plugin.name] = "ok"

    async def stop(self) -> None:
        for task in self._bg:
            task.cancel()
        for plugin in reversed(list(self.plugins.values())):
            try:
                await plugin.stop()
            except Exception:
                log.exception("error al parar %s", plugin.name)
        if self._runner:
            await self._runner.cleanup()
        await self.bus.drain()
        await self.registry.flush()
        self.store.close()

    async def serve(self) -> None:
        from .api import create_api

        await self.start()
        server = self.config["server"]
        ssl_ctx = None
        if server.get("tls_cert") and server.get("tls_key"):
            ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            ssl_ctx.load_cert_chain(server["tls_cert"], server["tls_key"])
        self._runner = web.AppRunner(create_api(self))
        await self._runner.setup()
        site = web.TCPSite(self._runner, server["host"], int(server["port"]), ssl_context=ssl_ctx)
        await site.start()
        scheme = "https" if ssl_ctx else "http"
        log.info("Bicho %s escuchando en %s://%s:%s", __version__, scheme, server["host"], server["port"])
        if self.tokens_are_new:  # solo la primera vez: un log no debería guardar secretos de forma permanente
            log.info("Token de administración (dashboard/API): %s", self.tokens["admin"])
            log.info("Token de agentes: %s", self.tokens["agent"])
        else:
            log.info("Tokens guardados en %s (muéstralos con `bicho token`)", self.data_dir / "tokens.json")
        await asyncio.Event().wait()

    # --- tareas internas -----------------------------------------------------------
    async def _persist_event(self, event: Event) -> None:
        from fnmatch import fnmatchcase

        if not any(fnmatchcase(event.topic, p) for p in EPHEMERAL):
            await self.store.add_event(event.ts, event.topic, event.data)

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(10)
            try:
                await self.registry.flush()
            except Exception:
                log.exception("no se pudo guardar el registro")

    # --- acciones del núcleo -----------------------------------------------------------
    def _register_core_actions(self) -> None:
        reg = self.registry

        def device_list() -> list[dict]:
            """Lista los dispositivos conocidos."""
            return [d.to_dict() for d in reg.list()]

        def device_update(device: str, name: str | None = None, trusted: bool | None = None,
                          owner: str | None = None, kind: str | None = None, tags: list | None = None) -> dict:
            """Edita nombre, confianza, propietario, tipo o etiquetas de un dispositivo."""
            fields = {k: v for k, v in dict(name=name, trusted=trusted, owner=owner, kind=kind, tags=tags).items()
                      if v is not None}
            try:
                return reg.update(device, **fields).to_dict()
            except (KeyError, ValueError) as exc:
                raise ActionError(str(exc)) from None

        async def device_forget(device: str) -> dict:
            """Olvida un dispositivo (volverá a aparecer como nuevo si sigue en la red)."""
            try:
                await reg.forget(device)
            except KeyError as exc:
                raise ActionError(str(exc)) from None
            return {"forgotten": device}

        async def group_run(selector: str, action: str = "", params: dict | None = None, action_name: str = "") -> dict:
            """Ejecuta una acción sobre varios dispositivos a la vez (selector: tag:niños, owner:Ana, online, kind:tv...).
            En reglas y escenas, donde `action` ya nombra el paso, usa `action_name`."""
            action = action_name or action
            if action == "group.run" or not self.actions.accepts(action, "device"):
                raise ActionError(f"{action} no se puede aplicar a dispositivos")
            devs = reg.select(selector)
            if not devs:
                raise ActionError(f"ningún dispositivo coincide con {selector!r}")
            results = []
            for dev in devs[:50]:
                try:
                    await self.actions.call(action, **{**(params or {}), "device": dev.mac})
                    results.append({"device": dev.display_name, "ok": True})
                except Exception as exc:
                    results.append({"device": dev.display_name, "ok": False, "error": str(exc)})
            return {"results": results, "ok": sum(r["ok"] for r in results), "failed": sum(not r["ok"] for r in results)}

        self.actions.register("group.run", group_run)
        self.actions.register("device.list", device_list)
        self.actions.register("device.update", device_update)
        self.actions.register("device.forget", device_forget)

    def status(self) -> dict[str, Any]:
        devices = list(self.registry.devices.values())
        return {
            "version": __version__,
            "uptime": int(time.time() - self.started),
            "devices": {"total": len(devices), "online": sum(d.online for d in devices),
                        "untrusted": sum(not d.trusted for d in devices)},
            "plugins": {**self.plugin_state},
            "plugin_info": {n: p.status() for n, p in self.plugins.items() if p.status()},
        }
