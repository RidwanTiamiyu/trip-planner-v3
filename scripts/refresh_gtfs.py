#!/usr/bin/env python3
"""Monthly bus-schedule refresh for every agency in routing.FEEDS (run by deploy/refresh-gtfs.sh, inside the app
image). For each agency: download from the agency's own link (NCDOT's state GTFS portal as a fallback), clean
it (scripts/clean_gtfs.py, including any "stay on the bus" joins), and check it still covers the coming week. A
schedule that changed is test-loaded in R5 (scripts/check_gtfs.py) before it is saved as data/<file>_latest.zip
(untracked; the app prefers it over the copy in git). A failed download, an expiring schedule or one R5 can't
use is skipped and the current copy stays, so one agency's bad day can't take the site down.

usage: python scripts/refresh_gtfs.py        Prints CHANGED on the last line when something new was installed.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "app"))
from clean_gtfs import clean, validity  # noqa: E402
import routing  # noqa: E402

MIN_DAYS_LEFT = 7
UA = {"User-Agent": "ncat-tml-trip-planner (monthly schedule refresh)"}


def download(url: str, dst: Path, tries: int = 3) -> bool:
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300) as r, open(dst, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
            return True
        except Exception as e:
            if k == tries - 1:
                print(f"    {url}: {e}")
                return False
            time.sleep(5 * (k + 1))


def md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest() if path.exists() else "-"


def refresh_one(feed: dict, tmp: Path, cutoff: str) -> bool:
    name = feed["agency"]
    raw, cleaned = tmp / f"{feed['file']}.raw.zip", tmp / f"{feed['file']}.zip"
    for url in feed["urls"]:
        if not download(url, raw):
            continue
        try:
            clean(str(raw), str(cleaned), feed.get("join"))
            start, end = validity(str(cleaned))
        except Exception as e:
            print(f"  {name}: {url} isn't a usable GTFS file ({e}); trying the next link")
            continue
        if not end or end < cutoff:
            print(f"  {name}: {url} runs out {end}; trying the next link")
            continue
        break
    else:
        print(f"  {name}: no current schedule found; keeping {routing.feed_path(feed).name}")
        return False
    current = routing.feed_path(feed)
    if md5(cleaned) == md5(current):
        print(f"  {name}: no change ({start} to {end})")
        return False
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_gtfs.py"), str(cleaned)])
    if r.returncode != 0:
        print(f"  {name}: R5 could not use the new schedule; keeping {current.name}")
        return False
    dst = routing.DATA_DIR / f"{feed['file']}_latest.zip"
    # copy next to the destination first, then swap in one step: the temp folder can be on another disk
    # (in Docker it is), where a plain rename fails with "Invalid cross-device link"
    part = dst.with_name(dst.name + ".part")
    shutil.copyfile(cleaned, part)
    os.replace(part, dst)
    print(f"  {name}: installed new schedule {start} to {end} as {dst.name}")
    return True


def main() -> int:
    cutoff = (date.today() + timedelta(days=MIN_DAYS_LEFT)).strftime("%Y%m%d")
    changed = False
    with tempfile.TemporaryDirectory() as t:
        for feed in routing.FEEDS:
            try:
                changed |= refresh_one(feed, Path(t), cutoff)
            except Exception as e:  # never let one agency stop the others
                print(f"  {feed['agency']}: refresh failed ({e}); keeping the current copy")
    print("CHANGED" if changed else "UNCHANGED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
