#!/usr/bin/env bash
# Crea una autoridad certificadora local y un certificado HTTPS para Bicho.
#   sudo ./deploy/make-cert.sh [nombre-o-IP ...]     (por defecto: hostname, hostname.local y las IPs del servidor)
# Se puede repetir (p. ej. al cambiar la IP): reutiliza la CA, así el móvil sigue confiando en ella.
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "Ejecútalo con sudo." >&2; exit 1; }
command -v openssl >/dev/null || { echo "Falta openssl (sudo apt install openssl)." >&2; exit 1; }

TLS="${BICHO_TLS_DIR:-/etc/bicho/tls}"
GROUP="${BICHO_GROUP:-bicho}"
mkdir -p "$TLS"; chmod 750 "$TLS"

names=("$@")
if [[ ${#names[@]} -eq 0 ]]; then
  host="$(hostname)"
  names=("$host" "$host.local" $(hostname -I 2>/dev/null || true))
fi
san=""
for n in "${names[@]}"; do
  [[ -n "$n" ]] || continue
  if [[ "$n" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then san+="IP:$n,"; else san+="DNS:$n,"; fi
done
san="${san%,}"

cd "$TLS"
if [[ ! -f ca.key ]]; then
  openssl genrsa -out ca.key 4096 2>/dev/null
  # Las extensiones son necesarias: clientes con verificación estricta (Python 3.13+, bicho-agent) rechazan una CA sin ellas
  openssl req -x509 -new -nodes -key ca.key -sha256 -days 3650 -subj "/CN=Bicho Local CA" \
    -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" -out ca.crt
  chmod 600 ca.key
  echo "==> CA nueva creada"
fi

openssl genrsa -out server.key 2048 2>/dev/null
openssl req -new -key server.key -subj "/CN=bicho" -out server.csr
cat > server.ext <<EXT
subjectAltName=$san
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
EXT
# 825 días: el máximo que aceptan iOS y macOS
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out server.crt -days 825 -sha256 -extfile server.ext 2>/dev/null
rm -f server.csr server.ext

chmod 644 ca.crt server.crt
if getent group "$GROUP" >/dev/null; then chgrp "$GROUP" . server.key server.crt; chmod 640 server.key; else chmod 600 server.key; fi

echo "==> Certificado para: $san"
cat <<MSG

Siguientes pasos
1) Activa HTTPS: edita /etc/bicho/bicho.toml y descomenta
     tls_cert = "$TLS/server.crt"
     tls_key  = "$TLS/server.key"
   y reinicia:  sudo systemctl restart bicho

2) Haz que el móvil confíe en tu CA (solo hay que hacerlo una vez).
   Sirve SOLO el certificado público (nunca la carpeta $TLS, contiene claves):
     mkdir -p /tmp/bicho-ca && cp $TLS/ca.crt /tmp/bicho-ca/ && cd /tmp/bicho-ca && python3 -m http.server 8000
   Desde el móvil abre http://${names[0]}:8000/ca.crt  (o la IP del servidor) e instálalo; después Ctrl+C aquí.
   - Android: Ajustes > Seguridad > Cifrado y credenciales > Instalar un certificado > Certificado de CA.
   - iPhone: instala el perfil descargado y actívalo en Ajustes > General > Información > Ajustes de confianza de certificados.

3) Abre https://${names[0]}:8787 en el móvil y usa "Instalar app" / "Añadir a pantalla de inicio".
   Los agentes con HTTPS se conectan con:  --server wss://...:8787/agent --cafile ca.crt

Guarda $TLS/ca.key en un sitio seguro y no la compartas: quien la tenga puede suplantar tu servidor ante los dispositivos que confían en la CA.
Si el servidor cambia de IP, vuelve a ejecutar este script con la nueva IP. Mejor: reserva una IP fija para el servidor en tu router.
MSG
