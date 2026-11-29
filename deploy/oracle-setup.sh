#!/usr/bin/env bash
# One-shot setup for an Oracle Cloud Always Free Ampere A1 VM (Ubuntu 22.04/24.04, 2 OCPU / 12 GB).
# Run as the default 'ubuntu' user:  bash <(curl -fsSL <raw url of this file>)   or copy-paste it in.
# HTTPS: point a domain (e.g. a free DuckDNS name) at the server's public IP, then run with
#   DOMAIN=your-name.duckdns.org bash <(curl -fsSL <raw url>)
# Caddy then fetches a free Let's Encrypt certificate on first start.
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/tml-ncat/Multimodal-Trip-Planner.git}"
BRANCH="${BRANCH:-v3}"
APP_DIR="$HOME/trip-planner"
DOMAIN="${DOMAIN:-}"

echo "== 1/5 Docker"
if ! command -v docker >/dev/null; then
  sudo apt-get update
  sudo apt-get install -y ca-certificates curl git
  sudo install -m 0755 -d /etc/apt/keyrings
  sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
  sudo apt-get update
  sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
  sudo usermod -aG docker "$USER"
fi

echo "== 2/5 Open ports 80 + 443 (Oracle images ship with iptables rules that block everything but 22)"
for port in 80 443; do
  sudo iptables -C INPUT -m state --state NEW -p tcp --dport "$port" -j ACCEPT 2>/dev/null \
    || sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport "$port" -j ACCEPT
done
sudo apt-get install -y iptables-persistent >/dev/null 2>&1 || true
sudo netfilter-persistent save >/dev/null 2>&1 || true
echo "   (also add Ingress rules for TCP 80 and 443 in the VCN security list in the Oracle console)"

echo "== 3/5 Code"
if [ -d "$APP_DIR/.git" ]; then
  # also handles switching repo/branch (e.g. lab repo v2 -> personal repo v3); untracked files like .env are kept
  git -C "$APP_DIR" remote set-url origin "$REPO_URL"
  git -C "$APP_DIR" fetch origin "$BRANCH"
  git -C "$APP_DIR" checkout -B "$BRANCH" "origin/$BRANCH"
else
  git clone -b "$BRANCH" "$REPO_URL" "$APP_DIR"
fi
[ -n "$DOMAIN" ] || DOMAIN="$(sed -n 's/^SITE_ADDRESS=//p' "$APP_DIR/.env" 2>/dev/null || true)"

echo "== 4/5 Build + run"
cd "$APP_DIR"
if [ -n "$DOMAIN" ]; then echo "SITE_ADDRESS=$DOMAIN" > .env; fi
sudo docker compose up -d --build --remove-orphans

echo "== 4b Monthly bus-schedule refresh (3rd of each month, 09:17 UTC = early morning in Durham)"
( crontab -l 2>/dev/null | grep -v trip-planner-gtfs || true
  echo "17 9 3 * * bash $APP_DIR/deploy/refresh-gtfs.sh >> $HOME/refresh-gtfs.log 2>&1 # trip-planner-gtfs"
) | crontab -

echo "== 4c Yearly road-data refresh (Jan 15, 09:23 UTC)"
( crontab -l 2>/dev/null | grep -v trip-planner-osm || true
  echo "23 9 15 1 * bash $APP_DIR/deploy/refresh-osm.sh >> $HOME/refresh-osm.log 2>&1 # trip-planner-osm"
) | crontab -

echo "== 5/5 Keep-alive (Oracle reclaims Always Free VMs idle for 7 days; a routing request every 6h keeps it warm)"
( crontab -l 2>/dev/null | grep -v trip-planner-keepalive || true
  echo "0 */6 * * * docker compose -f $APP_DIR/docker-compose.yml exec -T trip-planner curl -fs http://localhost:8050/ >/dev/null 2>&1 # trip-planner-keepalive"
) | crontab -

echo
if [ -n "$DOMAIN" ]; then URL="https://$DOMAIN"; else URL="http://$(curl -fs ifconfig.me || echo '<public ip>')"; fi
echo "Done. First boot builds the R5 network (~1-2 min). Then open $URL"
echo "Logs: sudo docker compose -f $APP_DIR/docker-compose.yml logs -f"
