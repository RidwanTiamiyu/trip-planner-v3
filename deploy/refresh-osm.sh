#!/usr/bin/env bash
# Yearly (cron, set up by oracle-setup.sh): refresh the OpenStreetMap road data. Downloads the North Carolina
# extract from Geofabrik (~300 MB), crops it to the coverage box inside a throwaway container, and if the result
# looks sane, saves it as data/durham_latest.osm.pbf (untracked; the app prefers it), clears R5's cache and restarts.
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"
# statewide site (REGION=nc in .env): the NC street map and places are refreshed by fetch-nc.sh instead
if grep -qs '^REGION=nc' .env; then exec bash "$APP_DIR/deploy/fetch-nc.sh" --map; fi
URL="${OSM_URL:-https://download.geofabrik.de/north-america/us/north-carolina-latest.osm.pbf}"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
echo "== $(date -Is) refresh-osm"

curl -fL --retry 3 -o "$tmp/nc.osm.pbf" "$URL"
docker run --rm -v "$tmp:/work" trip-planner:latest sh -c \
  "pip install -q osmium && python scripts/crop_osm.py /work/nc.osm.pbf /work/durham.osm.pbf"

size=$(stat -c %s "$tmp/durham.osm.pbf" 2>/dev/null || echo 0)
if [ "$size" -lt 10000000 ]; then echo "cropped extract looks too small ($size bytes); keeping the current one"; exit 0; fi
cp "$tmp/durham.osm.pbf" data/durham_latest.osm.pbf
echo "new road data installed ($size bytes); rebuilding R5 network"
docker compose -f "$APP_DIR/docker-compose.yml" exec -T trip-planner sh -c 'rm -rf /root/.cache/r5py/*' || true
docker compose -f "$APP_DIR/docker-compose.yml" restart trip-planner
