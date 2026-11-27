"""bicho-agent: el "bichito" que corre en un PC, portátil o móvil (Termux) y se conecta al hub.

Es autónomo (solo necesita aiohttp): puedes copiar este único archivo a otro equipo.

    python agent.py --server ws://192.168.178.20:8787/agent --token TOKEN_DE_AGENTE \\
        --name "PC-Salon" --allow "bloquear=rundll32.exe user32.dll,LockWorkStation" --chat

El hub puede enviarle notificaciones y mensajes. Los comandos solo se ejecutan si
TÚ los has permitido con --allow nombre=comando (lista blanca; nunca texto libre).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import platform
import shlex
import shutil
import socket
import ssl
import sys
import time

import aiohttp

HEARTBEAT = 20
MAX_OUTPUT = 4000


def notify_desktop(title: str, message: str) -> None:
    """Notificación nativa. Título/mensaje viajan por variables de entorno o argumentos,
    nunca se interpolan en un shell. Si falla, queda el texto en consola."""
    import subprocess

    title, message = title[:120], message[:500]
    env = {**os.environ, "BICHO_T": title, "BICHO_M": message}
    system = platform.system()
    try:
        if system == "Windows":
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
                "$n=New-Object System.Windows.Forms.NotifyIcon;$n.Icon=[System.Drawing.SystemIcons]::Information;"
                "$n.Visible=$true;$n.ShowBalloonTip(6000,$env:BICHO_T,$env:BICHO_M,'Info');Start-Sleep 7;$n.Dispose()"
            )
            subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif system == "Darwin":
            script = 'display notification (system attribute "BICHO_M") with title (system attribute "BICHO_T")'
            subprocess.Popen(["osascript", "-e", script], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "--", title, message], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif shutil.which("termux-notification"):  # Android con Termux:API
            subprocess.Popen(["termux-notification", "--title", title, "--content", message])
    except OSError:
        pass
    print(f"[bicho] {title}: {message}", flush=True)


def _quiet(*cmd: str, stdin: bytes | None = None, env: dict | None = None) -> bool:
    """Lanza un programa sin shell. Con `stdin`, espera a que termine y devuelve si tuvo éxito."""
    import subprocess

    try:
        if stdin is None:
            subprocess.Popen(list(cmd), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        return subprocess.run(list(cmd), input=stdin, env=env, capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def speak(text: str) -> bool:
    """Lee el texto en voz alta con lo que tenga el sistema. El texto va por variable de entorno o
    argumento, nunca dentro de un comando de shell."""
    text = text[:500]
    env = {**os.environ, "BICHO_T": text}
    system = platform.system()
    if system == "Windows":
        ps = ("Add-Type -AssemblyName System.Speech;"
              "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;$s.Speak($env:BICHO_T)")
        return _quiet("powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps, env=env)
    if system == "Darwin":
        return _quiet("say", "--", text)
    for tool in (("spd-say", "--"), ("espeak-ng", "--"), ("espeak", "--"), ("termux-tts-speak",)):
        if shutil.which(tool[0]):
            return _quiet(*tool, text)
    return False


def ring(seconds: float) -> bool:
    """Pitido repetido durante `seconds` s (máx. 60) para encontrar el equipo."""
    seconds = max(1.0, min(float(seconds), 60.0))
    system = platform.system()
    if system == "Windows":
        ps = "1..[int]$env:BICHO_N | ForEach-Object { [console]::beep(1000,400); Start-Sleep -Milliseconds 300 }"
        return _quiet("powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps,
                      env={**os.environ, "BICHO_N": str(int(seconds * 1.4))})
    if system == "Darwin":
        return _quiet("osascript", "-e", f"repeat {int(seconds)} times\nbeep\ndelay 1\nend repeat")
    if shutil.which("termux-vibrate"):
        _quiet("termux-vibrate", "-d", str(int(seconds * 1000)))
    if shutil.which("paplay") and os.path.exists("/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga"):
        return _quiet("sh", "-c", f'for i in $(seq 1 {int(seconds // 2) or 1}); do paplay /usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga; done')
    print("\a", end="", flush=True)  # campanilla de la terminal
    return True


def set_clipboard(text: str) -> bool:
    text = text[:2000]
    data = text.encode()
    system = platform.system()
    if system == "Windows":
        return _quiet("powershell", "-NoProfile", "-Command", "$input | Set-Clipboard", stdin=data)
    if system == "Darwin":
        return _quiet("pbcopy", stdin=data)
    for tool in (("wl-copy",), ("xclip", "-selection", "clipboard"), ("xsel", "-b", "-i"), ("termux-clipboard-set",)):
        if shutil.which(tool[0]):
            return _quiet(*tool, stdin=data)
    return False


def telemetry() -> dict:
    data: dict = {"platform": platform.platform()[:60]}
    try:
        data["load1"] = round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        pass
    try:
        usage = shutil.disk_usage(os.path.abspath(os.sep))
        data["disk_free_pct"] = round(100 * usage.free / usage.total, 1)
    except OSError:
        pass
    bat = "/sys/class/power_supply/BAT0/capacity"
    if os.path.exists(bat):
        try:
            data["battery"] = int(open(bat).read().strip())
        except (OSError, ValueError):
            pass
    return data


async def run_command(cmd: str) -> tuple[bool, str]:
    try:
        args = shlex.split(cmd, posix=os.name != "nt")
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 30)
        return proc.returncode == 0, out.decode(errors="replace")[:MAX_OUTPUT]
    except asyncio.TimeoutError:
        proc.kill()
        return False, "tiempo agotado (30 s)"
    except (OSError, ValueError) as exc:
        return False, f"no se pudo ejecutar: {exc}"


async def session(args, allow: dict[str, str], ssl_ctx) -> None:
    async with aiohttp.ClientSession() as http:
        async with http.ws_connect(args.server, ssl=ssl_ctx, heartbeat=30, max_msg_size=64 * 1024) as ws:
            await ws.send_json({
                "type": "hello", "token": args.token, "id": args.id, "name": args.name,
                "platform": platform.system(), "capabilities": ["notify", "message", "say", "ring", *(["clipboard"] if args.allow_clipboard else []),
                                 *(f"cmd:{k}" for k in allow)],
            })
            reply = await ws.receive_json(timeout=15)
            if reply.get("type") != "welcome":
                raise ConnectionError(f"el hub rechazó la conexión: {reply}")
            print(f"[bicho] conectado como {args.name} ({reply.get('id')})", flush=True)

            async def beat():
                while True:
                    await ws.send_json({"type": "heartbeat", "data": telemetry()})
                    await asyncio.sleep(HEARTBEAT)

            async def chat():
                while True:
                    line = (await asyncio.to_thread(sys.stdin.readline)).strip()
                    if not line:
                        continue
                    to, text = (line[1:].split(" ", 1) + [""])[:2] if line.startswith("@") else (None, line)
                    await ws.send_json({"type": "message", "text": text, **({"to": to} if to else {})})

            tasks = [asyncio.create_task(beat())]
            if args.chat and sys.stdin and sys.stdin.isatty():
                tasks.append(asyncio.create_task(chat()))
            try:
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        continue
                    data = msg.json()
                    kind = data.get("type")
                    if kind == "notify":
                        notify_desktop(str(data.get("title", "Bicho")), str(data.get("message", "")))
                    elif kind == "message":
                        text = f"{data.get('from', '?')}: {data.get('text', '')}"
                        notify_desktop("Mensaje", text)
                    elif kind == "say":
                        await asyncio.to_thread(speak, str(data.get("text", "")))
                    elif kind == "ring":
                        await asyncio.to_thread(ring, float(data.get("seconds", 10) or 10))
                    elif kind == "clipboard" and args.allow_clipboard:
                        await asyncio.to_thread(set_clipboard, str(data.get("text", "")))
                    elif kind == "command":
                        name = str(data.get("name", ""))
                        if name in allow:
                            ok, out = await run_command(allow[name])
                        else:
                            ok, out = False, f"comando no permitido: {name}"
                        await ws.send_json({"type": "result", "id": data.get("id"), "ok": ok, "output": out})
            finally:
                for t in tasks:
                    t.cancel()


async def run(args) -> None:
    allow = dict(a.split("=", 1) for a in args.allow if "=" in a)
    ssl_ctx = ssl.create_default_context(cafile=args.cafile) if args.cafile else None
    delay = 1
    while True:
        started = time.monotonic()
        try:
            await session(args, allow, ssl_ctx)
        except (aiohttp.ClientError, ConnectionError, asyncio.TimeoutError, OSError) as exc:
            print(f"[bicho] desconectado: {exc}", flush=True)
        delay = 1 if time.monotonic() - started > 60 else min(delay * 2, 60)
        await asyncio.sleep(delay)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="bicho-agent", description="Agente de Bicho para PCs y móviles")
    p.add_argument("--server", required=True, help="ws://IP_DEL_HUB:8787/agent (wss:// con TLS)")
    p.add_argument("--token", default=os.environ.get("BICHO_AGENT_TOKEN", ""), help="token de agente (o BICHO_AGENT_TOKEN)")
    p.add_argument("--name", default=socket.gethostname())
    p.add_argument("--id", default=socket.gethostname().lower(), help="identificador estable de este equipo")
    p.add_argument("--allow", action="append", default=[], metavar="NOMBRE=COMANDO", help="comando que el hub puede pedir")
    p.add_argument("--allow-clipboard", action="store_true",
                   help="deja que el hub copie texto a este portapapeles (desactivado por defecto: podría pisar lo que copiaste)")
    p.add_argument("--chat", action="store_true", help="escribe líneas para enviarlas al hub ('@nombre texto' para otro agente)")
    p.add_argument("--cafile", help="certificado de la CA del hub (si usas TLS autofirmado)")
    args = p.parse_args(argv)
    if not args.token:
        p.error("falta --token (o la variable BICHO_AGENT_TOKEN)")
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
