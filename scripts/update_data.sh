#!/usr/bin/env bash
# Refresh the GTFS feed and OSM extract, then rebuild the container.
# Run on the server (or locally) from the repo root:  bash scripts/update_data.sh
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data/raw

echo "== GoDurham GTFS"
curl -fsSL -o data/raw/gtfs_raw.zip "https://godurham.rideralerts.com/InfoPoint/GTFS-Zip.ashx"
python3 scripts/clean_gtfs.py data/raw/gtfs_raw.zip data/gtfs.zip

if [ "${REFRESH_OSM:-0}" = "1" ]; then
  echo "== OSM (North Carolina extract, ~300 MB, cropped to Durham)"
  curl -fsSL -o data/raw/north-carolina-latest.osm.pbf "https://download.geofabrik.de/north-america/us/north-carolina-latest.osm.pbf"
  pip3 show osmium >/dev/null 2>&1 || pip3 install osmium
  python3 scripts/crop_osm.py data/raw/north-carolina-latest.osm.pbf data/durham.osm.pbf
fi

if command -v docker >/dev/null && [ -f docker-compose.yml ]; then
  echo "== Restarting app (R5 rebuilds its network from the new files)"
  sudo docker compose up -d --build
fi
