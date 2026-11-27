"""Reloj para las reglas: publica `time.at.HH:MM` cada minuto (hora local).

    [[rules]]
    on = "time.at.23:00"
    where = ["now.weekday in mon,tue,wed,thu,fri"]
    do = [{ action = "wifi.disable", network = "guest" }]
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime

from ..plugin import Plugin
from ..rules import DAYS


class Scheduler(Plugin):
    name = "scheduler"

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._task.cancel()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(60 - time.time() % 60 + 0.05)  # alinea al inicio de cada minuto
            now = datetime.now()
            self.app.bus.publish(
                f"time.at.{now:%H:%M}", {"hhmm": f"{now:%H:%M}", "weekday": DAYS[now.weekday()], "hour": now.hour}
            )


PLUGIN = Scheduler
