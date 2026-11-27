"""Acciones HTTP configurables: conecta Bicho con enchufes inteligentes, luces, Home Assistant...
cualquier cosa que se controle con una petición web.

    [http.actions.luz_salon_on]
    url = "http://192.168.178.50/cm?cmnd=Power%20On"      # Tasmota
    [http.actions.luz_salon_off]
    url = "http://192.168.178.50/cm?cmnd=Power%20Off"
    [http.actions.wled]
    url = "http://192.168.178.60/json/state"
    method = "POST"
    body = '{"on": true, "bri": {brillo}}'                # {variables} se rellenan con `vars`
    headers = { Content-Type = "application/json" }

Uso: http.call(name="luz_salon_on")  o  http.call(name="wled", vars={"brillo": 120}).
Las URLs solo salen de este archivo (nunca de la API): no hay forma de pedirle a Bicho que visite una URL arbitraria.
Las variables se codifican en la URL y limitan su longitud.
"""

from __future__ import annotations

import re
from urllib.parse import quote, urlsplit

import aiohttp

from ..context import ActionError
from ..plugin import Plugin

_VAR = re.compile(r"\{([A-Za-z_]\w*)\}")


class Http(Plugin):
    name = "http"

    async def start(self) -> None:
        self.defs: dict[str, dict] = {}
        for name, conf in (self.cfg.get("actions") or {}).items():
            url = str(conf.get("url", ""))
            if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname:
                self.log.error("acción http %r ignorada: URL no válida", name)
                continue
            self.defs[str(name)] = conf
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8))
        a = self.app.actions
        a.register("http.call", self.call, "Ejecuta una acción HTTP definida en la configuración", self.name)
        a.register("http.list", self.list, "Acciones HTTP configuradas", self.name)

    async def stop(self) -> None:
        await self.session.close()

    def status(self) -> dict:
        return {"actions": len(self.defs)}

    def list(self) -> list[dict]:
        return [{"name": n, "method": c.get("method", "GET").upper(), "host": urlsplit(c["url"]).hostname}
                for n, c in self.defs.items()]

    async def call(self, name: str, vars: dict | None = None) -> dict:
        conf = self.defs.get(str(name))
        if not conf:
            raise ActionError(f"acción http no configurada: {name}")
        values = {str(k): str(v)[:200] for k, v in (vars or {}).items()}

        def fill(text: str, encode: bool) -> str:
            return _VAR.sub(lambda m: (quote(values[m.group(1)], safe="") if encode else values[m.group(1)])
                            if m.group(1) in values else m.group(0), text)

        method = str(conf.get("method", "GET")).upper()
        if method not in ("GET", "POST", "PUT"):
            raise ActionError("método no permitido")
        body = fill(str(conf["body"]), False) if conf.get("body") else None
        try:
            async with self.session.request(method, fill(conf["url"], True), data=body, headers=conf.get("headers") or {},
                                            allow_redirects=False) as r:
                text = (await r.content.read(2048)).decode(errors="replace")
                return {"status": r.status, "ok": r.status < 400, "response": text[:500]}
        except (aiohttp.ClientError, OSError) as exc:
            raise ActionError(f"fallo al llamar a {name}: {type(exc).__name__}") from None


PLUGIN = Http
