#!/usr/bin/env bash
# Sabse tez update: sirf naya code copy + service restart (apt/nginx kuch nahi chhedta).
#   sudo bash deploy/quick.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "sudo se chalao: sudo bash deploy/quick.sh"; exit 1; }
SRC="$(cd "$(dirname "$0")/.." && pwd)"
APP=/opt/vault-store
[ -d "$APP" ] || { echo "Pehli baar hai: sudo bash deploy/install.sh chalao"; exit 1; }
rsync -a --delete "$SRC/server/" "$APP/server/"
rsync -a --delete "$SRC/web/" "$APP/web/"
chown -R root:root "$APP"
chmod -R u=rwX,go=rX "$APP"   # files copied from another machine can arrive with tight permissions
systemctl restart vault-store
for _i in $(seq 1 60); do curl -fs http://127.0.0.1:8000/api/settings >/dev/null && { echo "UPDATE DONE - site chal rahi hai"; exit 0; }; sleep 2; done
echo "Service start hone me der lag rahi hai: sudo journalctl -u vault-store -n 30 --no-pager"
