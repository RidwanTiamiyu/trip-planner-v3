#!/usr/bin/env bash
# One-shot setup for an Oracle Cloud Always Free Ampere A1 VM (Ubuntu 22.04/24.04, 2 OCPU / 12 GB).
# Run as the default 'ubuntu' user:  bash <(curl -fsSL <raw url of this file>)   or copy-paste it in.
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/tml-ncat/Multimodal-Trip-Planner.git}"
BRANCH="${BRANCH:-v2}"
APP_DIR="$HOME/trip-planner"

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

echo "== 2/5 Open port 80 (Oracle images ship with iptables rules that block everything but 22)"
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
sudo apt-get install -y iptables-persistent >/dev/null 2>&1 || true
sudo netfilter-persistent save >/dev/null 2>&1 || true
echo "   (also add an Ingress rule for TCP 80 in the VCN security list in the Oracle console)"

echo "== 3/5 Code"
if [ -d "$APP_DIR/.git" ]; then git -C "$APP_DIR" pull; else git clone -b "$BRANCH" "$REPO_URL" "$APP_DIR"; fi

echo "== 4/5 Build + run"
cd "$APP_DIR"
sudo docker compose up -d --build

echo "== 5/5 Keep-alive (Oracle reclaims Always Free VMs idle for 7 days; a routing request every 6h keeps it warm)"
( crontab -l 2>/dev/null | grep -v trip-planner-keepalive ; echo "0 */6 * * * curl -fs http://localhost/ >/dev/null 2>&1 # trip-planner-keepalive" ) | crontab -

echo
echo "Done. First boot builds the R5 network (~1-2 min). Then open http://$(curl -fs ifconfig.me || echo '<public ip>')"
echo "Logs: sudo docker compose -f $APP_DIR/docker-compose.yml logs -f"
