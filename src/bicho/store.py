"""Persistencia en SQLite (stdlib). Dispositivos y eventos se guardan como JSON,
así añadir campos nuevos no exige migraciones. Para escalar, esta clase es el
único punto a sustituir (Postgres, etc.)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (mac TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
    topic TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, mac TEXT NOT NULL, start REAL NOT NULL, end REAL);
CREATE INDEX IF NOT EXISTS sessions_mac ON sessions(mac, start);
"""


class Store:
    def __init__(self, path: str | Path, keep_events: int = 5000) -> None:
        self.path = str(path)
        self.keep_events = keep_events
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None

    def open(self) -> None:
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._db.commit()

    def close(self) -> None:
        with self._lock:
            if self._db:
                self._db.close()
                self._db = None

    async def _run(self, fn, *args):
        def locked():
            with self._lock:
                if self._db is None:
                    raise RuntimeError("store cerrado")
                return fn(*args)

        return await asyncio.to_thread(locked)

    # --- dispositivos -------------------------------------------------
    async def save_devices(self, devices: list[dict[str, Any]]) -> None:
        def run(devs):
            self._db.executemany(
                "INSERT INTO devices(mac, data) VALUES(?, ?) "
                "ON CONFLICT(mac) DO UPDATE SET data=excluded.data",
                [(d["mac"], json.dumps(d)) for d in devs],
            )
            self._db.commit()

        if devices:
            await self._run(run, devices)

    async def load_devices(self) -> list[dict[str, Any]]:
        def run():
            return [json.loads(r[0]) for r in self._db.execute("SELECT data FROM devices")]

        return await self._run(run)

    async def delete_device(self, mac: str) -> None:
        def run(m):
            self._db.execute("DELETE FROM devices WHERE mac=?", (m,))
            self._db.commit()

        await self._run(run, mac)

    # --- eventos --------------------------------------------------------
    async def add_event(self, ts: float, topic: str, data: dict[str, Any]) -> None:
        def run():
            self._db.execute(
                "INSERT INTO events(ts, topic, data) VALUES(?,?,?)", (ts, topic, json.dumps(data, default=str))
            )
            self._db.execute(
                "DELETE FROM events WHERE id <= (SELECT MAX(id) FROM events) - ?", (self.keep_events,)
            )
            self._db.commit()

        await self._run(run)

    async def recent_events(self, limit: int = 100, like: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))

        def run():
            if like:
                pattern = like.replace("%", r"\%").replace("_", r"\_").replace("*", "%")
                cur = self._db.execute(
                    "SELECT ts, topic, data FROM events WHERE topic LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ?",
                    (pattern, limit),
                )
            else:
                cur = self._db.execute("SELECT ts, topic, data FROM events ORDER BY id DESC LIMIT ?", (limit,))
            return [{"ts": r[0], "topic": r[1], "data": json.loads(r[2])} for r in cur]

        return await self._run(run)

    # --- clave/valor ----------------------------------------------------
    async def kv_get(self, key: str, default: Any = None) -> Any:
        def run():
            row = self._db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

        return await self._run(run)

    async def kv_set(self, key: str, value: Any) -> None:
        def run():
            self._db.execute(
                "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )
            self._db.commit()

        await self._run(run)

    # --- sesiones de conexión (historial por dispositivo) -----------------------
    async def open_sessions(self) -> dict[str, float]:
        def run():
            return {r[0]: r[1] for r in self._db.execute("SELECT mac, start FROM sessions WHERE end IS NULL")}

        return await self._run(run)

    async def session_open(self, mac: str, start: float) -> None:
        def run():
            self._db.execute("INSERT INTO sessions(mac, start) VALUES(?, ?)", (mac, start))
            self._db.commit()

        await self._run(run)

    async def session_close(self, mac: str, end: float) -> None:
        def run():
            self._db.execute("UPDATE sessions SET end=MAX(start, ?) WHERE mac=? AND end IS NULL", (end, mac))
            self._db.commit()

        await self._run(run)

    async def sessions(self, mac: str, since: float) -> list[tuple[float, float | None]]:
        """Sesiones que se solapan con [since, ahora], de la más antigua a la más reciente."""
        def run():
            cur = self._db.execute(
                "SELECT start, end FROM sessions WHERE mac=? AND (end IS NULL OR end>=?) ORDER BY start", (mac, since))
            return [(r[0], r[1]) for r in cur]

        return await self._run(run)

    async def prune_sessions(self, before: float) -> None:
        def run():
            self._db.execute("DELETE FROM sessions WHERE end IS NOT NULL AND end<?", (before,))
            self._db.commit()

        await self._run(run)
