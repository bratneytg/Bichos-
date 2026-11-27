# Funciones: mensajes, escenas, historial y más

Todo esto está en el dashboard y también como **acciones** (`POST /api/actions/<nombre>` o desde reglas y escenas).

## Mensajes a dispositivos

`message.send(to, text, title?, priority?, via?)` prueba, por este orden, los canales que ese dispositivo tenga y se queda con el primero que funcione:

| Canal | Qué necesita | Qué ve el destinatario |
|---|---|---|
| **agent** | `bicho-agent` en un PC, portátil o Termux | Notificación nativa del sistema |
| **screen** | El dashboard de Bicho **abierto** en ese aparato (p. ej. la web instalada en el móvil) | Ventana con el mensaje, vibración, sonido y aviso del navegador (este con HTTPS) |
| **ntfy** | La app gratuita *ntfy* en el móvil, vinculada | Push aunque Bicho y el navegador estén cerrados |
| **printer** | Impresora de red con puerto 9100 (solo con `via = "printer"`) | El texto impreso |

**Cómo hacer llegar mensajes a tu móvil sin instalar nada raro**
1. Abre el dashboard en el móvil (y añádelo a la pantalla de inicio). Mientras esté abierto recibe mensajes y puede sonar.
2. Para recibir con la app cerrada, instala *ntfy*, activa `[messaging] ntfy_url` en `bicho.toml`, abre la ficha del móvil → **Vincular ntfy** y suscríbete en la app al tema que te muestra. Si usas `ntfy.sh` (servidor público), el tema es lo único que protege tus mensajes: Bicho genera uno aleatorio largo. Para más privacidad, monta tu propio servidor ntfy.

**Destinatarios (`to`)**: un dispositivo (nombre, IP o MAC), `online`, `all`, `tag:niños`, `owner:Ana` (o `person:Ana`), `kind:tv`, o varios separados por comas. También vale el nombre de un agente aunque su equipo aún no esté en el registro.

`via`: `auto` (por defecto, entrega inteligente), `all` (todos los canales a la vez), o uno o varios nombres (`agent,screen`).

La respuesta indica a quién llegó, por qué canal y a quién **no** pudo llegar. Los mensajes enviados y recibidos quedan en el historial (`GET /api/messages`).

## Encontrar mi móvil

`message.ring(to, seconds=20)`: en un PC con agente suena un pitido; en un móvil con el dashboard abierto aparece una pantalla roja con sirena y vibración hasta que pulses **Parar**; si solo hay ntfy, llega un aviso urgente. Los navegadores suelen exigir haber tocado la página antes de dejar sonar audio.

## Voz y portapapeles en PCs (agentes)

`agent.say(text, to)` lee el texto en voz alta (Windows SAPI, `say` en macOS, `spd-say`/`espeak` en Linux, Termux TTS). `agent.clipboard(to, text)` copia texto al portapapeles, pero **solo** si el dueño del PC arrancó el agente con `--allow-clipboard`.

## Recordatorios y mensajes programados

```
reminder.add(text="Sacar la basura", minutes=30, to="owner:Ana")
reminder.add(text="Pastilla", at="08:00", repeat="daily", to="owner:Ana")   # daily | weekdays
reminder.list    reminder.cancel(id)
```
Se guardan en la base de datos: si vencen con Bicho apagado, se envían al arrancar. En el dashboard: escribe el mensaje y pon "en N min".

## Escenas y grupos

```toml
[[scenes]]
name = "Hora de dormir"
icon = "🌙"
do = [
  { action = "message.send", to = "tag:niños", text = "A dormir", priority = "high" },
  { action = "wifi.disable", network = "guest" },
  { action = "wait", seconds = 2 },
  { action = "group.run", selector = "tag:niños", action_name = "device.block" },
]
```
Los botones salen en el dashboard. Un paso que falla no impide los siguientes; el resultado lista cuáles fallaron. `wait` pausa hasta 30 s. Las escenas pueden llamarse entre sí hasta 3 niveles.

`group.run(selector, action, params?)` aplica cualquier acción que acepte `device` (`device.block`, `wol.wake`, `message.send`...) a todos los dispositivos de un grupo. Las **etiquetas** se editan en la ficha de cada dispositivo (Etiquetas) y la **persona** con "Persona".

## Quién está en casa

Pon el nombre de una persona en sus dispositivos (ficha → Persona) y el dashboard muestra quién está en casa. Eventos: `person.arrived`, `person.left`, `home.occupied`, `home.empty`. Ejemplo:

```toml
[[rules]]
name = "Bienvenida"
on = "person.arrived"
do = [{ action = "message.send", to = "online", text = "{data.person} ha llegado a casa" }]
```

## Historial y resumen

* Ficha de dispositivo → historial: % conectado en 24 h, últimas conexiones y a qué horas suele estar (7 días). `device.history(device, hours)`.
* `digest.now` / `digest.send`: resumen de 24 h (conectados, quién está en casa, caídas de Internet, nuevos, batería baja). Para recibirlo cada día: `[digest] at = "08:00"` (por los canales de `notify`).

## Herramientas de red

`tool.ping(target)`, `tool.ports(target)` (puertos frecuentes, avisa de los inseguros) y `tool.dns(name)`. Solo aceptan dispositivos de tu red o IPs privadas: Bicho no sirve para escanear Internet.

## Webhooks: dispara cosas desde el móvil

```bash
curl -X POST http://IP:8787/hook/llegue -H "Authorization: Bearer TOKEN_HOOK" -H "Content-Type: application/json" -d '{"quien":"Ana"}'
```
El token `hook` aparece con `bicho token` y solo puede lanzar `hook.<nombre>` (30/min). Úsalo en *Atajos* de iPhone ("Obtener contenido de URL"), Tasker, *HTTP Request Shortcuts* o IFTTT, y reacciona con reglas:

```toml
[[rules]]
on = "hook.llegue"
do = [{ action = "scene.run", name = "Hora de cenar" }]
```

## Acciones HTTP (enchufes, luces, Home Assistant)

```toml
[http.actions.luz_on]
url = "http://192.168.178.50/cm?cmnd=Power%20On"       # Tasmota
[http.actions.brillo]
url = "http://192.168.178.60/json/state"               # WLED
method = "POST"
body = '{"on": true, "bri": {nivel}}'
headers = { Content-Type = "application/json" }
```
`http.call(name="brillo", vars={"nivel": 120})`. Las URLs solo se leen de `bicho.toml`; las variables se codifican en la URL. No se prueba contra ningún aparato concreto: son peticiones HTTP genéricas.

## Alertas de seguridad nuevas

* `device.ports_opened`: un dispositivo ya conocido abre un puerto que nunca había tenido abierto (se revisa cada 6 h, 4 dispositivos por barrido).
* `net.gateway_changed`: otro equipo reclama la IP del router mientras el router de siempre sigue activo (señal típica de ARP spoofing).
Ambas avisan por los canales de `notify` con las reglas incluidas.
