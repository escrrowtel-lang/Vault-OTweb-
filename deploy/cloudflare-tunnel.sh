#!/usr/bin/env bash
# Free https address for the whole store, no domain needed:  sudo bash deploy/cloudflare-tunnel.sh
# Installs Cloudflare's "cloudflared" and runs a quick tunnel to this server's nginx (port 80).
# You get an address like https://something-random.trycloudflare.com . It CHANGES whenever the tunnel restarts
# (reboot, update of the service). For a permanent address use your own domain + a named tunnel.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }
cd "$(dirname "$0")/.."
bash deploy/install.sh   # makes sure nginx trusts the tunnel's visitor IP header

if ! command -v cloudflared >/dev/null; then
  arch=$(dpkg --print-architecture)
  curl -fsSL -o /tmp/cloudflared.deb "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${arch}.deb"
  dpkg -i /tmp/cloudflared.deb
  rm -f /tmp/cloudflared.deb
fi

cat > /etc/systemd/system/vault-tunnel.service <<'UNIT'
[Unit]
Description=Cloudflare quick tunnel for Vault Store
After=network-online.target nginx.service
Wants=network-online.target

[Service]
ExecStart=/usr/bin/cloudflared tunnel --no-autoupdate --url http://127.0.0.1:80
Restart=always
RestartSec=5
DynamicUser=yes

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now vault-tunnel
systemctl restart vault-tunnel

echo "Waiting for the address..."
for i in $(seq 1 30); do
  url=$(journalctl -u vault-tunnel --no-pager -n 50 2>/dev/null | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -1 || true)
  [ -n "$url" ] && break
  sleep 2
done
echo
echo "Your https address:  ${url:-not ready yet, run: sudo journalctl -u vault-tunnel -n 30 --no-pager}"
