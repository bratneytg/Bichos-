"""Escenas: botones que ejecutan varias acciones seguidas.

    [[scenes]]
    name = "Buenas noches"
    icon = "🌙"
    do = [
      { action = "message.send", to = "online", text = "Es hora de dormir" },
      { action = "wifi.disable", network = "guest" },
      { action = "wait", seconds = 2 },
      { action = "group.run", selector = "tag:niños", action_name = "device.block" },
    ]

Los pasos usan el mismo formato que las reglas. `wait` (seconds, máx. 30) pausa entre pasos.
Una escena puede llamar a otra (`scene.run`) hasta 3 niveles. Una regla puede lanzar una escena:
`do = [{ action = "scene.run", name = "Buenas noches" }]`.
"""

from __future__ import annotations

import asyncio
import contextvars

from ..context import ActionError
from ..plugin import Plugin

MAX_DEPTH = 3
MAX_STEPS = 30
_depth: contextvars.ContextVar[int] = contextvars.ContextVar("scene_depth", default=0)


class Scenes(Plugin):
    name = "scenes"

    async def start(self) -> None:
        self.scenes: dict[str, dict] = {}
        for raw in self.app.config.get("scenes", []):
            name = str(raw.get("name", "")).strip()
            steps = raw.get("do") or []
            if not name or not steps or len(steps) > MAX_STEPS or any("action" not in s for s in steps):
                self.log.error("escena ignorada: %r (necesita name y do con 'action' en cada paso)", name or raw)
                continue
            self.scenes[name.lower()] = {"name": name, "icon": str(raw.get("icon", "▶️"))[:4], "do": steps}
        a = self.app.actions
        a.register("scene.list", self.list, "Escenas disponibles", self.name)
        a.register("scene.run", self.run, "Ejecuta una escena por nombre", self.name)

    def status(self) -> dict:
        return {"scenes": len(self.scenes)}

    def list(self) -> list[dict]:
        return [{"name": s["name"], "icon": s["icon"], "steps": len(s["do"])} for s in self.scenes.values()]

    async def run(self, name: str) -> dict:
        scene = self.scenes.get(str(name).lower())
        if not scene:
            raise ActionError(f"escena no encontrada: {name}")
        depth = _depth.get()
        if depth >= MAX_DEPTH:
            raise ActionError("escenas anidadas demasiado profundas")
        token = _depth.set(depth + 1)
        results = []
        try:
            for step in scene["do"]:
                action = step["action"]
                params = {k: v for k, v in step.items() if k != "action"}
                if action == "wait":
                    await asyncio.sleep(max(0.0, min(float(params.get("seconds", 1)), 30.0)))
                    results.append({"action": "wait", "ok": True})
                    continue
                try:
                    await self.app.actions.call(action, **params)
                    results.append({"action": action, "ok": True})
                except Exception as exc:
                    results.append({"action": action, "ok": False, "error": str(exc)})
        finally:
            _depth.reset(token)
        self.app.bus.publish("scene.ran", {"name": scene["name"], "ok": sum(r["ok"] for r in results), "failed": sum(not r["ok"] for r in results)})
        return {"scene": scene["name"], "results": results}


PLUGIN = Scenes
