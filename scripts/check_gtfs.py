#!/usr/bin/env python3
"""Can R5 use these bus schedules? Builds a small test network (Durham's streets + the given GTFS files) in
data/r5r-check/ and checks that R5 found routes in them (it skips what it can't read rather than failing).
scripts/refresh_gtfs.py runs this before installing a new schedule, so one bad download can't stop the live
network from building (which would take the site down).

usage: python scripts/check_gtfs.py feed1.zip [feed2.zip ...]
Exit code 0 = loaded with routes; 1 = failed or no usable routes. ~20-40 s per run, up to 2 GB of memory.
"""
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["R5_MAX_MEMORY"] = os.environ.get("CHECK_MAX_MEMORY", "2G")  # small: the live app runs alongside
sys.path.insert(0, str(ROOT / "app"))
DATA = Path(os.environ.get("DATA_DIR", ROOT / "data"))


def main(paths: list[str]) -> int:
    import engine_r5r
    scratch = DATA / "r5r-check"
    scratch.mkdir(parents=True, exist_ok=True)
    jar, live_jar = scratch / "r5-v7.6-all.jar", DATA / "r5r" / "r5-v7.6-all.jar"
    if not jar.exists() and live_jar.exists():  # reuse the app's copy instead of downloading 65 MB again
        try:
            os.link(live_jar, jar)
        except OSError:
            shutil.copy2(live_jar, jar)
    osm = DATA / "durham_latest.osm.pbf"
    osm = osm if osm.exists() else DATA / "durham.osm.pbf"
    names = ", ".join(Path(p).name for p in paths)
    try:
        e = engine_r5r.Engine(osm, [Path(p).resolve() for p in paths], None, cache_dir=scratch)
        routes = e._core.getTransitNetwork()[0].nRow()  # R5 drops what it can't read instead of failing,
        if routes == 0:                                  # so also check that some bus service came through
            print(f"R5 loaded {names} but found no usable routes in it")
            return 1
        print(f"R5 loaded {names}: {routes} route patterns")
        return 0
    except Exception as ex:
        print(f"R5 could not load {names}: {ex}"[:600])
        return 1
    finally:  # keep the R5 jar for next time, drop the test network
        net = scratch / "network"
        if net.exists():
            shutil.rmtree(net, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
