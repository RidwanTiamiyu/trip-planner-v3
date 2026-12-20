#!/usr/bin/env python3
"""Get (or refresh) the data for REGION=nc, the statewide planner, into data/nc/:

  nc-streets.osm.pbf  North Carolina's streets: Geofabrik's NC OpenStreetMap extract (~430 MB), slimmed to
                      what R5 routes on (ways with a highway tag + turn restrictions, ~160 MB)
  gtfs/<id>.zip       every NC bus schedule in the MobilityData catalog that is current for at least another
                      week (cleaned the same way as GoDurham's)
  places.csv          everyday places statewide, for the "What can I reach?" tab (scripts/extract_places.py)
  schedules.json      what was found per agency: installed, expired or failed, with dates

usage: python scripts/fetch_nc.py [--map] [--schedules] [--places]   (no flags = all three)
Prints CHANGED on the last line when something new was installed (deploy/fetch-nc.sh then restarts the app).
Needs: pip install osmium. Network: download.geofabrik.de, files.mobilitydatabase.org.
"""
import csv
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from clean_gtfs import clean, validity  # noqa: E402

OUT = Path(os.environ.get("DATA_DIR", ROOT / "data")) / "nc"
GEOFABRIK = "https://download.geofabrik.de/north-america/us/north-carolina-latest.osm.pbf"
CATALOG = "https://files.mobilitydatabase.org/feeds_v2.csv"
NC_BBOX = "-84.33,33.84,-75.46,36.59"
MIN_DAYS_LEFT = 7  # a schedule that runs out within a week isn't worth installing
UA = {"User-Agent": "ncat-tml-trip-planner (data refresh)"}


def get(url: str, dst: Path | None = None, tries: int = 3) -> bytes | None:
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=600) as r:
                if dst is None:
                    return r.read()
                with open(dst, "wb") as f:
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                return b""
        except Exception as e:
            if k == tries - 1:
                print(f"  ! {url}: {e}")
                return None
            time.sleep(5 * (k + 1))


def md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def fetch_map() -> bool:
    """Download the NC extract if Geofabrik has a newer one, check its checksum and slim it."""
    raw_dir = OUT / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    full = raw_dir / "north-carolina-latest.osm.pbf"
    remote_md5 = (get(GEOFABRIK + ".md5") or b"").decode().split()[:1]
    if not remote_md5:
        print("map: couldn't read Geofabrik's checksum; keeping what we have")
        return False
    remote_md5 = remote_md5[0]
    if full.exists() and (OUT / "nc-streets.osm.pbf").exists() and (raw_dir / "map.md5").exists() \
            and (raw_dir / "map.md5").read_text().strip() == remote_md5:
        print("map: already the latest Geofabrik extract")
        return False
    print("map: downloading the NC extract (~430 MB)...")
    tmp = full.with_suffix(".part")
    if get(GEOFABRIK, tmp) is None or md5(tmp) != remote_md5:
        print("map: download failed or checksum mismatch; keeping what we have")
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(full)
    print("map: slimming to streets...")
    slim = OUT / "nc-streets.osm.pbf.part"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "slim_osm.py"), str(full), str(slim)], check=True)
    slim.replace(OUT / "nc-streets.osm.pbf")
    (raw_dir / "map.md5").write_text(remote_md5)
    return True


def fetch_places() -> bool:
    full = OUT / "raw" / "north-carolina-latest.osm.pbf"
    if not full.exists():
        print("places: no full NC extract yet (run with --map first)")
        return False
    print("places: extracting statewide places...")
    tmp = OUT / "places.csv.part"
    env = {**os.environ, "COVERAGE_BBOX": NC_BBOX}
    subprocess.run([sys.executable, str(ROOT / "scripts" / "extract_places.py"), str(full), str(tmp)], check=True, env=env)
    changed = not (OUT / "places.csv").exists() or md5(tmp) != md5(OUT / "places.csv")
    tmp.replace(OUT / "places.csv")
    return changed


def fetch_schedules() -> bool:
    """Every NC GTFS feed in the MobilityData catalog that isn't retired, deduplicated, cleaned, and current."""
    gtfs_dir = OUT / "gtfs"
    gtfs_dir.mkdir(parents=True, exist_ok=True)
    text = get(CATALOG)
    if not text:
        print("schedules: catalog unreachable; keeping what we have")
        return False
    rows = [r for r in csv.DictReader(io.StringIO(text.decode("utf-8-sig")))
            if r.get("location.country_code") == "US" and r.get("location.subdivision_name") == "North Carolina"
            and r.get("data_type") == "gtfs" and r.get("status") != "deprecated" and r.get("urls.latest")]
    seen, feeds = set(), []
    for r in sorted(rows, key=lambda r: (r.get("status") != "active", r["id"])):  # prefer "active" duplicates
        key = (r.get("urls.direct_download") or r["urls.latest"]).rstrip("/").lower()
        if key not in seen:
            seen.add(key)
            feeds.append(r)
    cutoff = (date.today() + timedelta(days=MIN_DAYS_LEFT)).strftime("%Y%m%d")
    report, keep, changed = [], set(), False
    with tempfile.TemporaryDirectory() as tmp:
        for r in feeds:
            fid, agency = r["id"], r.get("provider", "")
            raw, cleaned = Path(tmp) / f"{fid}.raw.zip", Path(tmp) / f"{fid}.zip"
            ok = get(r["urls.latest"], raw) is not None or (r.get("urls.direct_download") and
                                                           get(r["urls.direct_download"], raw) is not None)
            entry = {"id": fid, "agency": agency}
            try:
                if not ok:
                    raise ValueError("download failed")
                clean(str(raw), str(cleaned))
                start, end = validity(str(cleaned))
                entry.update(start=start, end=end)
                if not end or end < cutoff:
                    entry["status"] = "expired"
                else:
                    entry["status"] = "installed"
                    dst = gtfs_dir / f"{fid}.zip"
                    if not dst.exists() or md5(dst) != md5(cleaned):
                        cleaned.replace(dst)
                        changed = True
                    keep.add(dst.name)
            except Exception as e:
                entry.update(status="failed", error=str(e)[:200])
            report.append(entry)
            print(f"  {entry['status']:9} {fid:10} {agency[:50]:50} {entry.get('start', '')}-{entry.get('end', '')}")
    if not keep:
        print("schedules: nothing current came back; keeping what we have")
        return False
    for old in gtfs_dir.glob("*.zip"):  # retire schedules that dropped out or expired
        if old.name not in keep:
            old.unlink()
            changed = True
    (OUT / "schedules.json").write_text(json.dumps({"checked": date.today().isoformat(), "feeds": report}, indent=1))
    print(f"schedules: {len(keep)} installed of {len(feeds)} listed")
    return changed


if __name__ == "__main__":
    flags = set(sys.argv[1:]) or {"--map", "--schedules", "--places"}
    OUT.mkdir(parents=True, exist_ok=True)
    changed = False
    if not (OUT / "places.csv").exists():
        flags.add("--places")  # first run, or an earlier one stopped part way
    if "--map" in flags:
        map_changed = fetch_map()
        changed |= map_changed
        if map_changed:
            flags.add("--places")  # a new map means new places
    if "--schedules" in flags:
        changed |= fetch_schedules()
    if "--places" in flags:
        changed |= fetch_places()
    print("CHANGED" if changed else "UNCHANGED")
