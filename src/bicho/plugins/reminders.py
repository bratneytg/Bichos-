"""Recordatorios y temporizadores que se entregan como mensajes a los dispositivos.

    reminder.add(text, minutes=10)                          # dentro de 10 minutos
    reminder.add(text, at="19:30", to="owner:Ana")          # hoy (o mañana) a las 19:30
    reminder.add(text, at="07:00", repeat="weekdays")       # cada día laborable
    reminder.list()   reminder.cancel(id)

Se guardan en la base de datos: sobreviven a reinicios (si venció mientras estaba apagado, se envía al arrancar).
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from datetime import datetime, timedelta

from ..context import ActionError
from ..plugin import Plugin

MAX_REMINDERS = 100
REPEATS = ("", "daily", "weekdays")
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def next_due(now: float, at: str) -> float:
    """Próxima vez que ocurra la hora local `HH:MM` (hoy si aún no pasó, si no mañana)."""
    m = _HHMM.match(at)
    if not m:
        raise ActionError("la hora debe ser HH:MM (24 h)")
    base = datetime.fromtimestamp(now)
    due = base.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    if due.timestamp() <= now:
        due += timedelta(days=1)
    return due.timestamp()


def advance(due: float, repeat: str, now: float) -> float:
    """Siguiente disparo de un recordatorio periódico (conserva la hora local aunque cambie el horario de verano)."""
    cur = datetime.fromtimestamp(due)
    while cur.timestamp() <= now or (repeat == "weekdays" and cur.weekday() >= 5):
        cur += timedelta(days=1)
    return cur.timestamp()


class Reminders(Plugin):
    name = "reminders"

    async def start(self) -> None:
        self.items: list[dict] = await self.app.store.kv_get("reminders", [])
        self._lock = asyncio.Lock()
        a = self.app.actions
        a.register("reminder.add", self.add, "Programa un mensaje (en N minutos o a una hora, con repetición opcional)", self.name)
        a.register("reminder.list", self.list, "Recordatorios pendientes", self.name)
        a.register("reminder.cancel", self.cancel, "Cancela un recordatorio por id", self.name)
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._task.cancel()

    def status(self) -> dict:
        return {"pending": len(self.items)}

    async def _save(self) -> None:
        await self.app.store.kv_set("reminders", self.items)

    async def add(self, text: str, minutes: float | None = None, at: str | None = None, to: str = "online",
                  title: str = "", repeat: str = "", sender: str = "Recordatorio") -> dict:
        text = str(text).strip()[:500]
        if not text:
            raise ActionError("falta el texto")
        if repeat not in REPEATS:
            raise ActionError("repeat debe ser vacío, daily o weekdays")
        if (minutes is None) == (at is None):
            raise ActionError("indica `minutes` o `at` (HH:MM), uno de los dos")
        if repeat and not at:
            raise ActionError("para repetir usa `at` (HH:MM)")
        now = time.time()
        if at is not None:
            due = next_due(now, str(at))
        else:
            try:
                mins = float(minutes)
            except (TypeError, ValueError):
                raise ActionError("minutes debe ser un número") from None
            if not 0 < mins <= 525600:
                raise ActionError("minutes debe estar entre 0 y 525600 (1 año)")
            due = now + mins * 60
        if not self.app.registry.select(str(to)) and str(to).lower() not in ("online", "all"):
            raise ActionError(f"ningún dispositivo coincide con {to!r}")
        async with self._lock:
            if len(self.items) >= MAX_REMINDERS:
                raise ActionError("demasiados recordatorios pendientes")
            item = {"id": uuid.uuid4().hex[:8], "text": text, "to": str(to)[:80], "due": due,
                    "repeat": repeat, "title": str(title)[:80], "sender": str(sender)[:40]}
            self.items.append(item)
            await self._save()
        return dict(item)

    def list(self) -> list[dict]:
        return sorted(self.items, key=lambda i: i["due"])

    async def cancel(self, id: str) -> dict:
        async with self._lock:
            before = len(self.items)
            self.items = [i for i in self.items if i["id"] != id]
            if len(self.items) == before:
                raise ActionError(f"recordatorio no encontrado: {id}")
            await self._save()
        return {"cancelled": id}

    async def _loop(self) -> None:
        while True:
            try:
                await self.fire_due()
            except asyncio.CancelledError:
                raise
            except Exception:
                self.log.exception("error en recordatorios")
            await asyncio.sleep(5)

    async def fire_due(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        async with self._lock:
            due = [i for i in self.items if i["due"] <= now]
            if not due:
                return 0
            for item in due:
                if item["repeat"]:
                    item["due"] = advance(item["due"], item["repeat"], now)
                else:
                    self.items.remove(item)
            await self._save()
        for item in due:
            try:
                await self.app.actions.call("message.send", to=item["to"], text=item["text"],
                                            title=item["title"], sender=item["sender"])
                self.app.bus.publish("reminder.fired", {"id": item["id"], "text": item["text"], "to": item["to"]})
            except Exception as exc:
                self.app.bus.publish("reminder.error", {"id": item["id"], "text": item["text"], "error": str(exc)})
        return len(due)


PLUGIN = Reminders
