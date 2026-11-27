# Desplegar Bicho en tu Ubuntu Server

Bicho tiene que estar **dentro de tu red** (en el servidor conectado a tu wifi) para ver los dispositivos y hablar con el router. Un servidor remoto o un hosting en la nube no vería tu red.

## 1. Instalar (una vez)

Conéctate por SSH al servidor y ejecuta:

```bash
sudo apt install -y git            # si no lo tienes
git clone https://github.com/bratneytg/Bichos-.git
cd Bichos-
sudo ./deploy/install.sh
```

El script instala Python y las dependencias, crea un usuario sin privilegios (`bicho`), un servicio systemd que arranca solo con el servidor, la configuración en `/etc/bicho/bicho.toml` y al final **muestra la dirección del dashboard y los dos tokens**. Guárdalos (puedes volver a verlos con `sudo -u bicho /opt/bicho/venv/bin/bicho -c /etc/bicho/bicho.toml token`).

| Qué | Dónde |
|---|---|
| Configuración | `/etc/bicho/bicho.toml` (tras editarla: `sudo systemctl restart bicho`) |
| Secretos (contraseña del router...) | `/etc/bicho/bicho.env` → `ROUTER_PASSWORD=...` |
| Datos (base de datos y tokens) | `/var/lib/bicho` — esto es lo único que hay que respaldar |
| Registro | `journalctl -u bicho -f` |
| Estado | `systemctl status bicho` |

## 2. Antes de seguir: dale una IP fija al servidor

En tu router (Fritz!Box: *Heimnetz → Netzwerk → dispositivo → "Diesem Netzwerkgerät immer die gleiche IPv4-Adresse zuweisen"*). Si la IP cambia, el dashboard, los agentes y el certificado dejarían de coincidir.

## 3. Abrir el dashboard

Desde cualquier equipo de tu wifi: `http://IP_DEL_SERVIDOR:8787` e introduce el token de administración. Si usas `ufw`:
`sudo ufw allow from 192.168.178.0/24 to any port 8787 proto tcp` (cambia la subred por la tuya). No abras este puerto a Internet.

## 4. App instalable en el móvil (HTTPS)

El navegador solo permite instalar la web como app, y mostrar avisos, bajo HTTPS. Bicho genera su propia autoridad de certificación local:

```bash
sudo ./deploy/make-cert.sh        # usa el nombre y las IPs del servidor; admite otras: ... 192.168.178.50 bicho.local
sudoedit /etc/bicho/bicho.toml    # descomenta tls_cert y tls_key
sudo systemctl restart bicho
```

El script imprime cómo hacer que el móvil confíe en la CA (una sola vez) y servir solo `ca.crt`. Luego abre `https://IP_DEL_SERVIDOR:8787` en el móvil y elige **Instalar app / Añadir a pantalla de inicio**. Con la app abierta o en segundo plano, el botón 🔔 activa avisos del navegador (dispositivo nuevo, Internet caído, llegadas...). Para avisos con la app cerrada, configura `[notify.ntfy]` y usa la app ntfy.

Los agentes con TLS se conectan con `--server wss://IP:8787/agent --cafile ca.crt`.

## 5. Conectar el router

Edita `[router]` en `/etc/bicho/bicho.toml` (ejemplo Fritz!Box en el propio archivo), pon `ROUTER_PASSWORD=...` en `/etc/bicho/bicho.env` y reinicia. Crea en la Fritz!Box un usuario dedicado para Bicho en lugar de usar el principal.

## 6. Actualizar

```bash
cd Bichos- && git pull && sudo ./deploy/install.sh
```
Conserva tu configuración y tus datos.

## Notas

* **Servidor por wifi:** funciona, pero el ahorro de energía del adaptador puede cortar la conexión a ratos. Si notas desconexiones: `sudo iw dev <interfaz> set power_save off` (con `iw dev` ves el nombre). Por cable (si puedes) es más fiable para un servicio que debe estar siempre disponible.
* **Qué ve el descubrimiento:** la subred del servidor (normalmente tu red doméstica entera) y no el propio servidor.
* **Desinstalar:** `sudo systemctl disable --now bicho && sudo rm -rf /etc/systemd/system/bicho.service /opt/bicho /etc/bicho && sudo userdel bicho` (los datos quedan en `/var/lib/bicho`; bórralos si quieres).
* El instalador y los certificados se han probado en un Linux de pruebas (con `apt` y `systemctl` simulados, sin systemd real). No se han ejecutado en Ubuntu 26.04: si algo falla, `journalctl -u bicho -n 50` dirá por qué.
