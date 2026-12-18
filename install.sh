#!/usr/bin/env bash
# Installe ou met à jour le service cff-led sur le Raspberry Pi.
# Relançable sans risque, par exemple après chaque `git pull`.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_NAME="cff-led"
UNIT_PATH="/etc/systemd/system/${SERVICE_NAME}.service"

if [[ $EUID -eq 0 ]]; then
    echo "Lance ce script avec ton utilisateur, sans sudo : ./install.sh" >&2
    echo "(il demande sudo lui-même quand il en a besoin)" >&2
    exit 1
fi
RUN_USER="$(id -un)"

echo "==> Dépendances"
if ! dpkg -s python3-gpiozero python3-lgpio >/dev/null 2>&1; then
    sudo apt-get update
    sudo apt-get install -y python3-gpiozero python3-lgpio
else
    echo "python3-gpiozero et python3-lgpio déjà installés"
fi

if ! /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo "Python 3.11 ou plus récent est requis (Pi OS Bookworm ou plus récent)." >&2
    exit 1
fi

if ! id -nG "$RUN_USER" | grep -qw gpio; then
    echo "==> Ajout de $RUN_USER au groupe gpio"
    sudo usermod -aG gpio "$RUN_USER"
fi

echo "==> Configuration"
if [[ ! -f "$REPO_DIR/config.toml" ]]; then
    cp "$REPO_DIR/config.example.toml" "$REPO_DIR/config.toml"
    echo "config.toml créé depuis l'exemple."
    echo "Indique tes gares :  nano $REPO_DIR/config.toml"
    echo "puis relance :       ./install.sh"
    exit 0
fi

echo "==> Service systemd"
sed -e "s|@USER@|${RUN_USER}|g" -e "s|@DIR@|${REPO_DIR}|g" \
    "$REPO_DIR/cff-led.service" | sudo tee "$UNIT_PATH" >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE_NAME" >/dev/null
sudo systemctl restart "$SERVICE_NAME"

echo
systemctl --no-pager --lines=5 status "$SERVICE_NAME" || true
echo
echo "Service ${SERVICE_NAME} lancé. Journal en direct : journalctl -u ${SERVICE_NAME} -f"
