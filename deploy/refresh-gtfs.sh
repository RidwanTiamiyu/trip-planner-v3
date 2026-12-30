#!/usr/bin/env bash
# Weekly (cron, Mondays, set up by oracle-setup.sh), and once after a deploy that adds an agency: refresh every agency's
# bus schedule (GoDurham, GoTriangle, Chapel Hill Transit; list in app/routing.py FEEDS) from the agency's own
# link (NCDOT's state GTFS portal as a fallback), inside the app image (scripts/refresh_gtfs.py). New schedules are cleaned, checked to cover the coming
# week and test-loaded in R5 before they're saved as data/<file>_latest.zip (untracked, so `git pull` stays
# clean); anything that fails is skipped and the current copy stays. Restarts the app only when something changed
# (R5 then rebuilds its network, ~1 min, and the access map redoes its two bus layers in the background).
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"
echo "== $(date -Is) refresh-gtfs"
log="$(mktemp)"; trap 'rm -f "$log"' EXIT
if ! docker run --rm -v "$APP_DIR/data:/app/data" trip-planner:latest python scripts/refresh_gtfs.py | tee "$log"; then
  echo "refresh script failed; keeping the current schedules"; exit 0
fi
if [ "$(tail -n 1 "$log")" = "CHANGED" ]; then
  echo "new schedule(s) installed; restarting the app"
  docker compose -f "$APP_DIR/docker-compose.yml" restart trip-planner
fi
