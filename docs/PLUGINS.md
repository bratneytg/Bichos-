# Escribir un plugin

Un plugin es una clase con `name` que recibe la app. Puede **escuchar** eventos, **publicar** eventos y **registrar acciones**; con eso las reglas, la API y el dashboard ya lo pueden usar.

```python
# mi_paquete/tv.py
from bicho.plugin import Plugin

class TvPlugin(Plugin):
    name = "tv"                                   # sección [tv] de bicho.toml -> self.cfg

    async def start(self):
        self.app.actions.register("tv.apagar", self.apagar, "Apaga la tele del salón", self.name)
        self.app.bus.subscribe("home.empty", self.on_empty)

    async def stop(self): ...                     # cancela tus tareas

    async def apagar(self, device: str = "salon-tv") -> dict:
        dev = self.app.registry.find(device)      # dispositivos conocidos
        ...                                       # habla con la tele (HDMI-CEC, API, WoL...)
        self.app.bus.publish("tv.off", {"device": dev.display_name})
        return {"ok": True}

    def on_empty(self, event):                    # puede ser async
        ...
```

Regístralo con un entry point (paquete pip) o directamente en la configuración:

```toml
[plugins]
enabled = ["discovery", "router", "mi_paquete.tv:TvPlugin"]   # "modulo:Clase"
```
```toml
# pyproject.toml de tu paquete
[project.entry-points."bicho.plugins"]
tv = "mi_paquete.tv:TvPlugin"
```

## API disponible para plugins (`self.app`)

| Atributo | Para qué |
|---|---|
| `bus` | `subscribe(patron, fn)`, `publish(topic, datos)`. Patrones `device.*`, `time.at.23:00`... |
| `registry` | `observe(mac, ip=, hostname=, kind=, source=)` para aportar dispositivos; `find()`, `list()`, `update()`. |
| `actions` | `register(nombre, fn)`, `await call(nombre, **params)`. |
| `store` | `kv_get/kv_set` para guardar estado propio; historial de eventos. |
| `services` | Diccionario para compartir objetos entre plugins (p. ej. `services["agents"]`). |
| `config` / `self.cfg` | Configuración completa / tu sección. |

Reglas de convivencia: no llames directamente a otros plugins (usa acciones y eventos), lanza `ActionError` con un mensaje claro para errores esperables, y no pongas secretos en eventos ni en parámetros de acciones (se registran).

## Eventos principales

`device.new | online | offline | updated | forgotten | blocked`, `discovery.sweep`, `net.health | down | up`, `wifi.changed`, `router.ok | error | rebooting`, `person.arrived | left`, `home.occupied | empty`, `agent.online | offline | telemetry`, `message.received | sent`, `time.at.HH:MM`, `rule.fired | error`, `action.called`.

## Añadir un router nuevo

Hereda de `bicho.routers.RouterAdapter`, implementa `wifi_networks`, `set_wifi`, `clients`... (lo que tu router permita; lo demás lanza `NotSupported`) y regístralo en el grupo de entry points `bicho.routers`. Después `kind = "tu-router"` en `[router]`.

## Tests

`tests/conftest.py` ofrece la fixture `bicho`: una app completa con red simulada y router `mock`.
