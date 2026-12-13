#!/usr/bin/env bash
# One-time: download the USGS elevation tiles that the committed data/dem.tif doesn't cover
# (north Durham above 36.0N, and the strip west of 79.0W), crop them to the coverage box, then join
# everything into ONE file, data/elevation.tif, which the app uses for hill facts (and hill-aware routing
# when USE_DEM_FOR_ROUTING=1). Each raw tile is ~400 MB; it is deleted right after cropping.
# Run on the server (the ubuntu@trip-planner prompt), from anywhere:
#   sudo bash ~/trip-planner/deploy/fetch-dem.sh
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"
TILES="${TILES:-n37w079 n36w080 n37w080}"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT

for t in $TILES; do
  out="data/dem_${t}.tif"
  if [ -f "$out" ]; then echo "== $t: already have $out"; continue; fi
  echo "== $t: downloading (~400 MB)"
  curl -fL --retry 3 -o "$tmp/$t.tif" "https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/13/TIFF/current/$t/USGS_13_$t.tif" \
    || curl -fL --retry 3 -o "$tmp/$t.tif" "https://rockyweb.usgs.gov/vdelivery/Datasets/Staged/Elevation/13/TIFF/current/$t/USGS_13_$t.tif"
  # crop inside the app image (it already has rasterio)
  docker run --rm -v "$tmp:/raw" -v "$APP_DIR/data:/app/data" trip-planner:latest \
    python scripts/crop_dem.py "/raw/$t.tif" "/app/data/dem_${t}.tif" || echo "   (skipped)"
  rm -f "$tmp/$t.tif"
done

echo "== Joining all elevation pieces into data/elevation.tif"
pieces=$(cd "$APP_DIR" && ls data/dem.tif data/dem_n*.tif 2>/dev/null | sed 's#^#/app/#' | tr '\n' ' ')
docker run --rm -v "$APP_DIR/data:/app/data" trip-planner:latest \
  python scripts/merge_dem.py /app/data/elevation.tif $pieces
# the cropped pieces are now inside elevation.tif; data/dem.tif stays (it is part of the repo)
rm -f "$APP_DIR"/data/dem_n*.tif

echo "== Restarting app so it picks up data/elevation.tif"
docker compose -f "$APP_DIR/docker-compose.yml" restart trip-planner
