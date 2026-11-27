# 🐞 Bicho

Servicio doméstico que vive en tu wifi y te da **control, comunicación e interacción** con la red y con los dispositivos que hay en ella. Se ejecuta en cualquier equipo siempre encendido (PC con Windows, Raspberry Pi, NAS...) y se maneja desde un dashboard web, una API REST o reglas automáticas.

## Qué hace

| Área | Funciones |
|---|---|
| **Descubrimiento** | Detecta todos los dispositivos de la red (ARP + mDNS/Bonjour + UPnP + DNS + puertos), sin depender de que respondan a ping. Para cada uno reúne nombre, modelo, fabricante, servicios y un tipo estimado (cámara, impresora, TV, iPhone...), y marca cuál eres tú. Ver [`docs/IDENTIFICAR.md`](docs/IDENTIFICAR.md). |
| **Seguridad** | Primer escaneo = línea base de confianza. Cualquier dispositivo nuevo y desconocido dispara un aviso. Cortar el acceso a Internet de un dispositivo con un clic. |
| **Wifi / router** | Encender y apagar redes (2.4/5 GHz, invitados), listar clientes, reiniciar. Adaptador **Fritz!Box (TR-064)** incluido; adaptadores intercambiables para otros routers. |
| **Mensajes** | Envía un mensaje a un móvil, PC o grupo (`tag:niños`, `owner:Ana`, `online`...). Entrega inteligente: prueba el **agente**, el **dashboard abierto** en ese aparato (ventana, vibración y sonido) y **ntfy** (push con la app cerrada). También **encontrar mi móvil** (sirena), **recordatorios** programados y repetibles, y imprimir un aviso en la impresora de red. Ver [`docs/FUNCIONES.md`](docs/FUNCIONES.md). |
| **Escenas y grupos** | Botones que lanzan varias acciones (`[[scenes]]`), acciones sobre grupos de dispositivos (`group.run`) y acciones HTTP configurables para enchufes, luces o Home Assistant. |
| **Historial** | Cuándo se conectó cada dispositivo, % de disponibilidad y a qué horas suele estar. Resumen diario de la red. |
| **Herramientas** | Ping, puertos abiertos y DNS desde el dashboard. Avisa si un dispositivo abre un puerto nuevo o si alguien se hace pasar por el router. |
| **Webhooks** | `POST /hook/<nombre>` con un token propio: lanza reglas desde un atajo del móvil, Tasker, IFTTT o un script. |
| **Comunicación** | Los **agentes** (`bicho-agent`) se instalan en PCs/móviles: reciben notificaciones y mensajes del hub, se hablan entre sí, envían telemetría y ejecutan *solo* comandos que tú permitas. |
| **Presencia** | Quién está en casa según sus dispositivos: eventos `person.arrived`, `person.left`, `home.empty`. |
| **Salud de la conexión** | Latencia y pérdida, y distingue "falla el router" de "el router va pero el operador está caído". Avisa por red local aunque no haya Internet. |
| **Control** | Wake-on-LAN, notificaciones (agentes, ntfy, Telegram, webhook). |
| **Automatización** | Reglas "cuando X, si Y, haz Z" en TOML, sin `eval`. Ej.: apagar el wifi de invitados a las 23:30. |

## Desplegarlo en tu servidor

En un Ubuntu/Debian de tu red (el sitio donde Bicho puede ver tu wifi):

```bash
git clone https://github.com/bratneytg/Bichos-.git && cd Bichos-
sudo ./deploy/install.sh
```

Instala un servicio systemd que arranca con el servidor y muestra los tokens. El dashboard es una **app web instalable** (PWA) en el móvil: solo falta HTTPS local con `sudo ./deploy/make-cert.sh`. Guía completa en [`docs/DEPLOY.md`](docs/DEPLOY.md).

## Arranque rápido (en tu PC, para probar)

```bash
pip install -e .            # Python 3.11+  (solo depende de aiohttp)
bicho init                  # crea bicho.toml de ejemplo
bicho                       # arranca; la primera vez muestra los tokens
```

Abre `http://IP_DEL_EQUIPO:8787` e introduce el **token de administración**. Más comandos: `bicho scan` (escaneo único por consola), `bicho token` (ver tokens), `bicho oui-update` (lista completa de fabricantes).

**¿Quieres verlo sin tocar tu red?** Pon `simulate = true` en `[discovery]` y `kind = "mock"` en `[router]`: crea una casa ficticia (con un intruso que aparece al tercer barrido).

### Conectar un PC o móvil como agente

```bash
python -m bicho.agent --server ws://IP_DEL_HUB:8787/agent --token TOKEN_DE_AGENTE \
    --name "PC-Salon" --allow "bloquear=rundll32.exe user32.dll,LockWorkStation" --chat
```

`bicho-agent` es un único archivo (`src/bicho/agent.py`) que solo necesita `aiohttp`; cópialo a cualquier equipo. En Android sirve Termux (+ Termux:API para notificaciones).

### Fritz!Box

```toml
[router]
kind = "fritzbox"
host = "fritz.box"
user = "bicho"
password = "${ROUTER_PASSWORD}"
```
Activa en la Fritz!Box *Heimnetz → Netzwerk → Heimnetzwerk → "Zugriff für Anwendungen zulassen"* y crea un usuario con permiso de configuración. Los ids de las redes (`networks = { main = [1, 2], guest = [3] }`) dependen del modelo.

## Automatizaciones

```toml
[[rules]]
name = "Wifi de invitados fuera de horario"
on = "time.at.23:30"
where = ["now.weekday in mon,tue,wed,thu,fri"]
do = [{ action = "wifi.disable", network = "guest" }]

[[rules]]
name = "Aviso si un dispositivo de Ana se conecta de noche"
on = "device.online"
where = ["data.owner == Ana", "time between 00:00-06:00"]
do = [{ action = "notify.send", title = "Actividad nocturna", message = "{data.display_name} se conectó" }]
```

Condiciones: `==  !=  >  <  >=  <=  in  not in  contains  exists  missing` y `time between HH:MM-HH:MM`. Plantillas `{data.campo}`. Las reglas incluidas por defecto avisan de dispositivos desconocidos y de caídas de Internet. Ejemplos de reglas con mensajes en [`docs/FUNCIONES.md`](docs/FUNCIONES.md). Catálogo completo de acciones y eventos: `GET /api/actions`, y `docs/PLUGINS.md`.

## Arquitectura (y por qué escala)

```
 dashboard / API REST / WebSocket ─┐
                                   ▼
   ┌────────── Núcleo ───────────────────────────────┐
   │ EventBus ── Registry ── Actions ── Rules ── Store│
   └───▲───────────▲───────────▲──────────▲──────────┘
       │ eventos   │ observe() │ acciones │ plugins
   discovery  router(adaptadores)  agents  health  presence  wol  notify  scheduler  + los tuyos
```

* **Los plugins no se conocen entre sí**: publican eventos (`device.new`, `net.down`...), registran acciones (`wifi.disable`...) y alimentan un único registro de dispositivos. Añadir una función = añadir un archivo; nada del núcleo cambia.
* **Puntos de extensión**: plugins (`entry_points` grupo `bicho.plugins`), routers (`bicho.routers`), sondas de red y reglas. Guía en `docs/PLUGINS.md`.
* **Piezas sustituibles**: `EventBus` (→ MQTT/Redis para varios procesos) y `Store` (→ Postgres) son los dos únicos sitios a cambiar para pasar de una casa a muchas.
* Un plugin que falla no tumba al resto; los manejadores de eventos están aislados; las reglas llevan freno anti-bucles.

## Seguridad

Controla tu red, así que el diseño parte de ahí:
* Todo `/api` y `/ws` exige un **token de administración**; los agentes usan **otro token** sin acceso a la API. Comparación en tiempo constante, tokens aleatorios de 256 bits en `data/tokens.json`.
* Por defecto escucha en la red local **sin cifrar (HTTP)**. En redes con invitados o dispositivos poco fiables activa TLS (`tls_cert`/`tls_key`). **No lo expongas a Internet** (nada de reenviar el puerto).
* El token de **webhooks** es distinto y solo puede lanzar eventos `hook.*` (con límite de 30 por minuto); nunca abre la API. El portapapeles de un agente solo se puede escribir si su dueño arranca con `--allow-clipboard`.
* Los agentes **nunca ejecutan texto libre**: solo comandos con nombre que el dueño del equipo permitió con `--allow`.
* Las URLs de notificación salen únicamente de la configuración (no de la API) para evitar SSRF; reiniciar el router exige `confirm=true`.
* El dashboard escapa todo lo que llega de la red (cualquiera en tu wifi puede ponerle a su móvil un nombre malicioso) y usa una CSP estricta.

## Limitaciones conocidas

* El adaptador **Fritz!Box está probado contra un servidor TR-064 simulado, no contra una Fritz!Box real**. Los ids de redes y el bloqueo por IP pueden variar por modelo/firmware.
* La detección por ARP solo ve la **subred del equipo** donde corre Bicho (típicamente /24) y no ve su propia máquina. En Docker solo funciona con `network_mode: host` en Linux; en Windows/macOS ejecútalo directamente.
* Los móviles duermen: con `offline_after` bajo pueden aparecer como desconectados; el agente instalado en ellos mejora mucho la presencia.
* La lista de fabricantes incluida es mínima; el instalador y `bicho oui-update` descargan la oficial (esa descarga no se ha podido probar desde el entorno de desarrollo).
* La identificación por mDNS y UPnP se probó con paquetes fabricados y una red simulada, no con aparatos reales; el tipo mostrado es una estimación y los nombres que anuncian los dispositivos no están verificados.
* Las notificaciones nativas del agente (Windows, macOS, Linux, Termux) no se han probado en ningún sistema real; lo verificado es la recepción y el aviso por consola.
* El dashboard se probó con un Chrome de escritorio automatizado (carga, ficha, mensajes en pantalla, sirena, escenas); **no** en un móvil real ni la instalación como app. Los avisos del navegador y el service worker necesitan HTTPS; sin él, los mensajes siguen apareciendo dentro de la app abierta.
* Mensajes por ntfy, impresión en red y la voz, el pitido y el portapapeles de los agentes se probaron con servidores y programas simulados, no con un móvil con ntfy, una impresora o un PC reales. La sirena del dashboard solo suena si el navegador permite audio (suele exigir haber tocado la página antes).
* Un mensaje a la "pantalla" de un dispositivo se reconoce por su IP: detrás de un proxy inverso todos los navegadores parecen venir de la IP del proxy.
* El instalador se probó en un Linux de pruebas con `apt`/`systemctl` simulados, no en Ubuntu 26.04.

## Desarrollo

```bash
pip install -e ".[dev]" && pytest
```
Protocolo de agentes: `docs/PROTOCOL.md`. Cómo escribir un plugin: `docs/PLUGINS.md`. Despliegue: `docs/DEPLOY.md`. Reconocer dispositivos: `docs/IDENTIFICAR.md`. Los iconos de la app se regeneran con `python tools/make_icons.py`.
