"""Registro de acciones: el 'vocabulario de control' de Bicho.

Los plugins registran acciones con nombre (`wifi.disable`, `wol.wake`,
`agent.notify`...). Las reglas, la API REST y otros plugins las invocan por
nombre, sin conocerse entre sí.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Callable

from .bus import EventBus


class ActionError(Exception):
    """Error esperable al ejecutar una acción (parámetros, dispositivo inexistente, router caído...)."""


@dataclass
class ActionSpec:
    name: str
    fn: Callable[..., Any]
    doc: str
    plugin: str


class Actions:
    def __init__(self, bus: EventBus) -> None:
        self._bus = bus
        self._actions: dict[str, ActionSpec] = {}

    def register(self, name: str, fn: Callable[..., Any], doc: str = "", plugin: str = "core") -> None:
        if name in self._actions:
            raise ValueError(f"la acción {name} ya está registrada por {self._actions[name].plugin}")
        self._actions[name] = ActionSpec(name, fn, doc or (fn.__doc__ or "").strip().split("\n")[0], plugin)

    def has(self, name: str) -> bool:
        return name in self._actions

    def accepts(self, name: str, param: str) -> bool:
        """¿La acción existe y admite ese parámetro?"""
        spec = self._actions.get(name)
        return bool(spec) and param in inspect.signature(spec.fn).parameters

    def list(self) -> list[dict[str, Any]]:
        out = []
        for spec in sorted(self._actions.values(), key=lambda s: s.name):
            sig = inspect.signature(spec.fn)
            params = {
                p.name: ("obligatorio" if p.default is inspect.Parameter.empty else f"opcional (= {p.default!r})")
                for p in sig.parameters.values()
                if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
            }
            out.append({"name": spec.name, "doc": spec.doc, "plugin": spec.plugin, "params": params})
        return out

    async def call(self, name: str, /, **params: Any) -> Any:
        # `name` es solo posicional para que las acciones puedan tener un parámetro llamado `name`.
        spec = self._actions.get(name)
        if spec is None:
            raise ActionError(f"acción desconocida: {name}")
        try:
            inspect.signature(spec.fn).bind(**params)
        except TypeError as exc:
            raise ActionError(f"parámetros inválidos para {name}: {exc}") from None
        try:
            result = spec.fn(**params)
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            # No se publican los parámetros: pueden contener datos sensibles.
            self._bus.publish("action.called", {"name": name, "ok": False, "error": str(exc)})
            raise
        self._bus.publish("action.called", {"name": name, "ok": True})
        return result
