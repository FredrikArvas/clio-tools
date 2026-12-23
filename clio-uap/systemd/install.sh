#!/bin/bash
# Installerar clio-uap-harvest service och timer till systemd.
# Körs som root eller med sudo på EliteDeskGPU.

set -euo pipefail

SYSTEMD=/etc/systemd/system
DIR="$(cd "$(dirname "$0")" && pwd)"

cp "$DIR/clio-uap-harvest.service" "$SYSTEMD/"
cp "$DIR/clio-uap-harvest.timer"   "$SYSTEMD/"
cp "$DIR/clio-uap-harvest.path"    "$SYSTEMD/"
cp "$DIR/../../clio-core/clio-secrets.tmpfiles.conf" /etc/tmpfiles.d/clio-secrets.conf
systemd-tmpfiles --create /etc/tmpfiles.d/clio-secrets.conf

systemctl daemon-reload
systemctl enable --now clio-uap-harvest.timer
systemctl enable --now clio-uap-harvest.path

echo "Installerat. Status:"
systemctl status clio-uap-harvest.timer --no-pager
