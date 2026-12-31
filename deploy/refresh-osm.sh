#!/usr/bin/env bash
# Yearly (cron, set up by oracle-setup.sh): refresh the OpenStreetMap road data. Downloads the North Carolina
# extract from Geofabrik (~300 MB), crops it to the coverage box inside a throwaway container, and if the result
# looks sane, saves it as data/durham_latest.osm.pbf (untracked; the app prefers it) with a matching address-search
# list (data/search_places_latest.csv.gz, from scripts/build_search.py), clears R5's cache and restarts.
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"
URL="${OSM_URL:-https://download.geofabrik.de/north-america/us/north-carolina-latest.osm.pbf}"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
echo "== $(date -Is) refresh-osm"

curl -fL --retry 3 -o "$tmp/nc.osm.pbf" "$URL"
docker run --rm -v "$tmp:/work" trip-planner:latest sh -c \
  "pip install -q osmium && python scripts/crop_osm.py /work/nc.osm.pbf /work/durham.osm.pbf \
   && python scripts/build_search.py /work/durham.osm.pbf /work/search_places.csv.gz"

size=$(stat -c %s "$tmp/durham.osm.pbf" 2>/dev/null || echo 0)
if [ "$size" -lt 10000000 ]; then echo "cropped extract looks too small ($size bytes); keeping the current one"; exit 0; fi
cp "$tmp/durham.osm.pbf" data/durham_latest.osm.pbf
if [ -s "$tmp/search_places.csv.gz" ]; then  # address search list from the same map (app rebuilds its index)
  cp "$tmp/search_places.csv.gz" data/search_places_latest.csv.gz
fi
echo "new road data installed ($size bytes); rebuilding R5 network"
docker compose -f "$APP_DIR/docker-compose.yml" exec -T trip-planner sh -c 'rm -rf /root/.cache/r5py/*' || true
docker compose -f "$APP_DIR/docker-compose.yml" restart trip-planner
