#!/usr/bin/env bash
# Attach your domain with free https (Let's Encrypt):   sudo bash deploy/set-domain.sh yourdomain.com
# Before running: in your domain's DNS add an A record  @  ->  this server's IP  (and optionally  www -> same IP).
# If the DNS is on Cloudflare, set those records to "DNS only" (grey cloud) until this script has finished.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }
DOMAIN="${1:-}"
DOMAIN="${DOMAIN#http://}"; DOMAIN="${DOMAIN#https://}"; DOMAIN="${DOMAIN%%/*}"; DOMAIN="${DOMAIN#www.}"; DOMAIN="${DOMAIN,,}"
[[ "$DOMAIN" =~ ^([a-z0-9-]+\.)+[a-z]{2,}$ ]] || { echo "Usage: sudo bash deploy/set-domain.sh yourdomain.com"; exit 1; }
cd "$(dirname "$0")/.."

MYIP=$(curl -4 -fsS https://api.ipify.org || true)
DNSIP=$(getent ahostsv4 "$DOMAIN" | awk '{print $1; exit}' || true)
echo "This server: ${MYIP:-unknown}   $DOMAIN points to: ${DNSIP:-nothing yet}"
if [ -n "$MYIP" ] && [ "$MYIP" != "$DNSIP" ]; then
  echo "The domain does not point to this server yet."
  echo "Add an A record  @  ->  $MYIP  at your domain provider, wait 2-10 minutes, then run this again."
  echo "(Cloudflare DNS: set the record to DNS only / grey cloud.)"
  exit 1
fi

echo "$DOMAIN" > /etc/vault-store.domain
apt-get install -y certbot >/dev/null
bash deploy/install.sh    # serves /.well-known for the certificate check

WWW=()
if [ -n "$(getent ahostsv4 "www.$DOMAIN" | head -1)" ]; then WWW=(-d "www.$DOMAIN"); fi
certbot certonly --webroot -w /var/www/certbot -d "$DOMAIN" "${WWW[@]}" --agree-tos --register-unsafely-without-email --non-interactive
bash deploy/install.sh    # now switches on https + redirect
systemctl enable --now certbot.timer >/dev/null 2>&1 || true
cat > /etc/letsencrypt/renewal-hooks/deploy/vault-reload.sh <<'HOOK'
#!/bin/sh
systemctl restart nginx
HOOK
chmod +x /etc/letsencrypt/renewal-hooks/deploy/vault-reload.sh
echo
echo "Done. Your store is live at https://$DOMAIN"
