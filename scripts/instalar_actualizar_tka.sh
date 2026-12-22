#!/usr/bin/env bash
# Instalación ÚNICA de la ruta rápida /actualizar-bot en Oracle mini-2.
# Uso (en mini-2, una sola vez):
#   sudo bash scripts/instalar_actualizar_tka.sh /home/ubuntu/tka-bot
# Si no pasas la ruta, se detecta desde la ubicación de este script.
#
# Deja:
#   /usr/local/sbin/actualizar-tka.sh  (root:root, 755; el bot no puede editarlo)
#   /etc/tka-actualizar.conf           (BOT_DIR, EXPECTED_MEMBERS, SERVICE)
#   tka-actualizar.service + tka-actualizar.path (systemd, habilitados)
# El bot solo escribe .actualizar-trigger en su carpeta; systemd corre
# la actualización como root fuera del proceso del bot. No se concede
# sudo al usuario del bot.
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "Corre esto con sudo en mini-2." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
BOT_DIR="${1:-$(dirname "$SCRIPT_DIR")}"
if [ ! -f "$BOT_DIR/main.py" ] || [ ! -d "$BOT_DIR/cogs" ]; then
  echo "No parece la raíz del bot: $BOT_DIR" >&2
  exit 1
fi
BOT_DIR="$(cd "$BOT_DIR" && pwd)"

install -o root -g root -m 0755 "$SCRIPT_DIR/actualizar_tka.sh" /usr/local/sbin/actualizar-tka.sh

cat > /etc/tka-actualizar.conf <<EOF
BOT_DIR=$BOT_DIR
EXPECTED_MEMBERS=127
SERVICE=tka-bot
EOF
chmod 0644 /etc/tka-actualizar.conf

cat > /etc/systemd/system/tka-actualizar.service <<EOF
[Unit]
Description=Actualizar TKA bot desde GitHub main (ruta rapida)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/actualizar-tka.sh
EOF

cat > /etc/systemd/system/tka-actualizar.path <<EOF
[Unit]
Description=Disparar actualizacion de TKA bot cuando /actualizar-bot deja el trigger

[Path]
PathExists=$BOT_DIR/.actualizar-trigger
Unit=tka-actualizar.service

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now tka-actualizar.path
systemctl is-active tka-actualizar.path
echo "Ruta rápida instalada para $BOT_DIR"
echo "Prueba sin tocar el bot: sudo TKA_ACTUALIZAR_DRY_RUN=1 /usr/local/sbin/actualizar-tka.sh"
