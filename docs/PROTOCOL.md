# Protocolo de agentes

WebSocket en `ws(s)://HUB:8787/agent`. Mensajes JSON de texto (máx. 64 KB). Autenticación con el **token de agente** en el primer mensaje (nunca en la URL).

## Agente → hub

| `type` | Campos | Efecto |
|---|---|---|
| `hello` (obligatorio, primero, antes de 10 s) | `token`, `id` (estable), `name`, `platform`, `capabilities[]`, `mac?` | Registra el agente. Se asocia al dispositivo por la IP de origen (si la conoce el registro). Código de cierre `4401` = token inválido. |
| `heartbeat` | `data{}` (telemetría: `battery`, `load1`, `disk_free_pct`...) | Mantiene el dispositivo *online* y emite `agent.telemetry`. Cada ~20 s. |
| `message` | `text`, `to?` (nombre/id de otro agente) | Emite `message.received`; si hay `to`, se reenvía a ese agente. |
| `result` | `id`, `ok`, `output` | Respuesta a un `command`. |

## Hub → agente

| `type` | Campos | Qué debe hacer el agente |
|---|---|---|
| `welcome` | `id`, `server` | Confirma el registro. |
| `notify` | `title`, `message` | Mostrar una notificación. |
| `message` | `from`, `text` | Mostrar un mensaje. |
| `command` | `id`, `name` | Ejecutar **solo** si `name` está en su lista blanca local; responder con `result`. |
| `error` | `error` | Informativo. |

El hub nunca envía comandos como texto libre: `name` es una etiqueta que el dueño del equipo asoció a un comando concreto (`--allow etiqueta=comando`).

## Eventos que genera

`agent.online`, `agent.offline`, `agent.telemetry`, `message.received`.

## Acciones relacionadas

`agent.list`, `agent.notify(title, message, to?)`, `agent.message(text, to?)`, `agent.command(to, name, timeout?)`.
