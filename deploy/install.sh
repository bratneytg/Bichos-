#!/usr/bin/env bash
# Instala o actualiza Bicho como servicio systemd en Ubuntu/Debian.
#   sudo ./deploy/install.sh
# Es idempotente: para actualizar, `git pull` y vuelve a ejecutarlo (no pisa tu configuración).
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "Ejecútalo con sudo:  sudo ./deploy/install.sh" >&2; exit 1; }

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP=/opt/bicho
CONF=/etc/bicho
DATA=/var/lib/bicho
SVC_USER=bicho

echo "==> Paquetes del sistema"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 python3-venv iputils-ping openssl >/dev/null

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || {
  echo "Bicho necesita Python 3.11 o superior (tienes $(python3 --version))." >&2; exit 1; }

echo "==> Usuario y carpetas"
id -u "$SVC_USER" >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --create-home --shell /usr/sbin/nologin "$SVC_USER"
install -d -o root -g root -m 755 "$APP"
install -d -o root -g "$SVC_USER" -m 750 "$CONF"
install -d -o "$SVC_USER" -g "$SVC_USER" -m 750 "$DATA"

echo "==> Entorno Python (puede tardar un minuto)"
python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install --quiet --upgrade pip
"$APP/venv/bin/pip" install --quiet --upgrade "$SRC"

echo "==> Configuración"
if [[ ! -f "$CONF/bicho.toml" ]]; then
  install -m 640 -o root -g "$SVC_USER" "$SRC/deploy/bicho.server.toml" "$CONF/bicho.toml"
  echo "    creada $CONF/bicho.toml"
else
  echo "    se conserva tu $CONF/bicho.toml"
fi
if [[ ! -f "$CONF/bicho.env" ]]; then
  printf '# Secretos para bicho.toml, uno por línea. Ejemplo:\n# ROUTER_PASSWORD=mi-contraseña\n' > "$CONF/bicho.env"
  chown root:"$SVC_USER" "$CONF/bicho.env"; chmod 640 "$CONF/bicho.env"
fi

echo "==> Lista oficial de fabricantes (para reconocer la marca de cada dispositivo)"
runuser -u "$SVC_USER" -- "$APP/venv/bin/bicho" -c "$CONF/bicho.toml" oui-update 2>&1 | sed 's/^/    /' \
  || echo "    no se pudo descargar ahora; se puede reintentar luego con: sudo -u $SVC_USER $APP/venv/bin/bicho -c $CONF/bicho.toml oui-update"

PORT="$(sed -nE 's/^[[:space:]]*port[[:space:]]*=[[:space:]]*([0-9]+).*/\1/p' "$CONF/bicho.toml" | head -1)"
PORT="${PORT:-8787}"
if ss -ltn "sport = :$PORT" 2>/dev/null | grep -q LISTEN && ! systemctl is-active --quiet bicho; then
  echo "El puerto $PORT ya lo usa otro programa de este servidor:" >&2
  ss -ltnp "sport = :$PORT" 2>/dev/null | tail -n +2 >&2
  echo "Cambia 'port' en $CONF/bicho.toml (por ejemplo a 8790) y vuelve a ejecutar: sudo ./deploy/install.sh" >&2
  exit 1
fi

echo "==> Servicio systemd"
install -m 644 "$SRC/deploy/bicho.service" /etc/systemd/system/bicho.service
systemctl daemon-reload
systemctl enable bicho >/dev/null 2>&1
systemctl restart bicho
sleep 4
if ! systemctl is-active --quiet bicho; then
  echo "El servicio no arrancó. Últimas líneas del registro:" >&2
  journalctl -u bicho -n 30 --no-pager >&2 || true
  exit 1
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
SCHEME=http; grep -qE '^\s*tls_cert\s*=' "$CONF/bicho.toml" && SCHEME=https
echo
echo "Bicho está en marcha."
echo "  Dashboard:  $SCHEME://${IP:-IP_DEL_SERVIDOR}:$PORT"
echo "  Tokens (guárdalos; el de admin abre el dashboard, el de agente es para bicho-agent):"
runuser -u "$SVC_USER" -- "$APP/venv/bin/bicho" -c "$CONF/bicho.toml" token | sed 's/^/    /'
echo
echo "  Config:     $CONF/bicho.toml   (sudo systemctl restart bicho tras editarla)"
echo "  Registro:   journalctl -u bicho -f"
echo "  HTTPS/app móvil: sudo ./deploy/make-cert.sh"
echo "  Si usas ufw: sudo ufw allow from <tu-subred, p. ej. 192.168.178.0/24> to any port $PORT proto tcp"
