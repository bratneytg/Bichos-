"""Bus de eventos asíncrono con suscripción por patrón (fnmatch).

Es la columna vertebral: los plugins no se llaman entre sí, publican y escuchan
eventos (`device.new`, `net.down`, `wifi.changed`...). Para escalar a varios
procesos basta con reemplazar esta clase por una que hable con MQTT/Redis
manteniendo la misma interfaz (subscribe/publish).
"""

from __future__ import annotations

import asyncio
import fnmatch
import inspect
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger("bicho.bus")


@dataclass(slots=True)
class Event:
    topic: str
    data: dict[str, Any]
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {"topic": self.topic, "data": self.data, "ts": self.ts}


Handler = Callable[[Event], Any]


class EventBus:
    def __init__(self) -> None:
        self._subs: list[tuple[str, Handler]] = []
        self._tasks: set[asyncio.Task] = set()

    def subscribe(self, pattern: str, handler: Handler) -> Callable[[], None]:
        """Suscribe `handler` a los topics que casen con `pattern` (p. ej. `device.*`)."""
        entry = (pattern, handler)
        self._subs.append(entry)

        def unsubscribe() -> None:
            if entry in self._subs:
                self._subs.remove(entry)

        return unsubscribe

    def publish(self, topic: str, data: dict[str, Any] | None = None) -> Event:
        """Publica un evento; los manejadores corren en tareas aisladas (un fallo no afecta a otros)."""
        event = Event(topic, dict(data or {}))
        loop = asyncio.get_running_loop()
        for pattern, handler in list(self._subs):
            if fnmatch.fnmatchcase(topic, pattern):
                task = loop.create_task(self._run(handler, event))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        return event

    async def _run(self, handler: Handler, event: Event) -> None:
        try:
            result = handler(event)
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("error en manejador de %s", event.topic)

    async def drain(self) -> None:
        """Espera a que terminen los manejadores pendientes (útil en tests y al apagar)."""
        while True:
            pending = [t for t in self._tasks if not t.done()]
            if not pending:
                break
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.difference_update([t for t in self._tasks if t.done()])
