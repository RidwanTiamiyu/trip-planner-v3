#!/usr/bin/env bash
# All of North Carolina (REGION=nc) for the live site.
#   sudo bash deploy/fetch-nc.sh               first time: download the NC street map, every current NC bus
#                                              schedule and statewide places (~15-25 min), switch the site to
#                                              REGION=nc with more memory, and restart it
#   sudo bash deploy/fetch-nc.sh --schedules   monthly (refresh-gtfs.sh calls this): newer bus schedules
#   sudo bash deploy/fetch-nc.sh --map         yearly (refresh-osm.sh calls this): newer street map + places
# Restarts the app only when something changed. Switch back to Durham-only: set REGION=durham in .env and run
# `sudo docker compose up -d`.
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"
echo "== $(date -Is) fetch-nc $*"
# runs inside a throwaway copy of the app container (same image, same ./data folder)
result=$(docker compose run --rm -T --no-deps trip-planner python scripts/fetch_nc.py "$@" | tee /dev/stderr | tail -1)

touch .env
setenv() { if grep -q "^$1=" .env; then sed -i "s/^$1=.*/$1=$2/" .env; else echo "$1=$2" >> .env; fi; }
if ! grep -q '^REGION=nc' .env; then
  # statewide needs a bigger memory cap: building the network peaks around 5 GB (12 GB server, still $0)
  setenv REGION nc; setenv APP_MEM_LIMIT 8g; setenv R5_MAX_MEMORY 6G
  echo "switched the site to all of North Carolina; starting it (first start builds the network, ~5 min)"
  docker compose up -d
elif [ "$result" = "CHANGED" ]; then
  echo "new data installed; restarting (the network rebuilds, ~5 min)"
  docker compose restart trip-planner
else
  echo "nothing new"
fi
