"""Notificaciones multicanal. Siempre avisa a los agentes conectados (red local,
funciona aunque se caiga Internet) y, si lo configuras, a ntfy, Telegram o un webhook.

    [notify.ntfy]       url = "https://ntfy.sh"  topic = "mi-casa-secreto"  token = "${NTFY_TOKEN}"
    [notify.telegram]   token = "${TELEGRAM_TOKEN}"  chat_id = "123456"
    [notify.webhook]    url = "https://ejemplo.com/hook"

Las URLs solo se leen de la configuración, nunca de parámetros de la API (evita SSRF).
"""

from __future__ import annotations

import aiohttp

from ..plugin import Plugin

NTFY_PRIORITY = {"low": 2, "default": 3, "high": 4, "urgent": 5}


class Notify(Plugin):
    name = "notify"

    async def start(self) -> None:
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        self.app.actions.register("notify.send", self.send, "Envía una notificación por todos los canales", self.name)

    async def stop(self) -> None:
        await self.session.close()

    async def send(self, title: str, message: str = "", priority: str = "default") -> dict:
        title, message = str(title)[:200], str(message)[:2000]
        if priority not in NTFY_PRIORITY:
            priority = "default"
        results: dict[str, str] = {}
        if self.app.actions.has("agent.notify"):
            try:
                n = await self.app.actions.call("agent.notify", title=title, message=message)
                results["agents"] = f"{n['delivered']} agentes"
            except Exception as exc:
                results["agents"] = f"error: {exc}"
        for channel in ("ntfy", "telegram", "webhook"):
            conf = self.cfg.get(channel)
            if not conf:
                continue
            try:
                await getattr(self, f"_{channel}")(conf, title, message, priority)
                results[channel] = "ok"
            except Exception as exc:
                self.log.warning("canal %s falló: %s", channel, exc)
                results[channel] = f"error: {type(exc).__name__}"
        return {"title": title, "channels": results}

    async def _ntfy(self, conf: dict, title: str, message: str, priority: str) -> None:
        headers = {"Authorization": f"Bearer {conf['token']}"} if conf.get("token") else {}
        body = {"topic": conf["topic"], "title": title, "message": message or title, "priority": NTFY_PRIORITY[priority]}
        async with self.session.post(conf.get("url", "https://ntfy.sh"), json=body, headers=headers) as r:
            r.raise_for_status()

    async def _telegram(self, conf: dict, title: str, message: str, priority: str) -> None:
        url = f"https://api.telegram.org/bot{conf['token']}/sendMessage"
        async with self.session.post(url, json={"chat_id": conf["chat_id"], "text": f"{title}\n{message}".strip()}) as r:
            r.raise_for_status()

    async def _webhook(self, conf: dict, title: str, message: str, priority: str) -> None:
        async with self.session.post(conf["url"], json={"title": title, "message": message, "priority": priority}) as r:
            r.raise_for_status()


PLUGIN = Notify
