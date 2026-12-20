#!/usr/bin/env bash
# Monthly (cron, set up by oracle-setup.sh): fetch the latest GoDurham GTFS feed. If it is valid and
# different from what the app uses, save it as data/gtfs_latest.zip (untracked, so `git pull` stays clean),
# clear R5's cache and restart the app. A broken or expired download is ignored and the old feed stays.
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"
# statewide site (REGION=nc in .env): every NC agency's schedule is refreshed by fetch-nc.sh instead
if grep -qs '^REGION=nc' .env; then exec bash "$APP_DIR/deploy/fetch-nc.sh" --schedules; fi
URL="${GTFS_URL:-https://godurham.rideralerts.com/InfoPoint/GTFS-Zip.ashx}"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
echo "== $(date -Is) refresh-gtfs"

curl -fsSL --retry 3 -o "$tmp/raw.zip" "$URL"
# clean (drop empty tables R5 rejects) and check it still covers the coming week, inside the app image
docker run --rm -v "$tmp:/work" trip-planner:latest python -c "
import sys, datetime; sys.path.insert(0, 'scripts')
from clean_gtfs import clean, validity
clean('/work/raw.zip', '/work/gtfs.zip')
start, end = validity('/work/gtfs.zip')
print('feed valid', start, 'to', end)
sys.exit(0 if end and end >= (datetime.date.today() + datetime.timedelta(days=7)).strftime('%Y%m%d') else 1)
" || { echo "new feed missing or expiring; keeping the current one"; exit 0; }

current="data/gtfs_latest.zip"; [ -f "$current" ] || current="data/gtfs.zip"
if cmp -s "$tmp/gtfs.zip" "$current"; then echo "no change"; exit 0; fi
cp "$tmp/gtfs.zip" data/gtfs_latest.zip
echo "new feed installed; rebuilding R5 network"
docker compose -f "$APP_DIR/docker-compose.yml" exec -T trip-planner sh -c 'rm -rf /root/.cache/r5py/*' || true
docker compose -f "$APP_DIR/docker-compose.yml" restart trip-planner
