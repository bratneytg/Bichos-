"""Base y cargador de plugins.

Un plugin es una clase con `name` que recibe el `Bicho` (app) y puede:
  * escuchar eventos      -> self.app.bus.subscribe("device.*", handler)
  * publicar eventos      -> self.app.bus.publish("mi.evento", {...})
  * exponer acciones      -> self.app.actions.register("mi.accion", fn)
  * leer su configuración -> self.cfg  (sección [<name>] del TOML)

Se cargan por nombre desde tres sitios, en este orden:
  1. entry points del grupo `bicho.plugins` (paquetes pip de terceros),
  2. módulos internos `bicho.plugins.<name>` (que definen `PLUGIN = Clase`),
  3. rutas `paquete.modulo:Clase` escritas directamente en la configuración.
"""

from __future__ import annotations

import importlib
import logging
from importlib.metadata import entry_points
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .app import Bicho


class Plugin:
    name = "plugin"

    def __init__(self, app: "Bicho") -> None:
        self.app = app
        self.cfg: dict = app.config.get(self.name, {}) or {}
        self.log = logging.getLogger(f"bicho.plugin.{self.name}")

    async def start(self) -> None:
        """Se llama una vez al arrancar. Registra acciones y lanza tareas en segundo plano."""

    async def stop(self) -> None:
        """Se llama al apagar. Cancela tus tareas."""

    def status(self) -> dict:
        """Información extra para /api/status."""
        return {}


def resolve(name: str) -> type[Plugin]:
    for ep in entry_points(group="bicho.plugins"):
        if ep.name == name:
            return ep.load()
    if ":" in name:
        mod, _, cls = name.partition(":")
        return getattr(importlib.import_module(mod), cls)
    return importlib.import_module(f"bicho.plugins.{name}").PLUGIN
