#!/usr/bin/env python3
"""Can R5 use these bus schedules? Builds a small test network (Durham's streets + the given GTFS files) in
data/r5r-check/ and checks that R5 found routes in them (it skips what it can't read rather than failing). fetch_nc.py runs this before installing new or changed schedules, so one bad file
from one agency can't stop the statewide network from building (which would take the site down).

usage: python scripts/check_gtfs.py feed1.zip [feed2.zip ...]
Exit code 0 = loaded with routes; 1 = failed or no usable routes. ~20 s per run, up to 2 GB of memory.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["R5_MAX_MEMORY"] = os.environ.get("CHECK_MAX_MEMORY", "2G")  # small: the live app runs alongside
sys.path.insert(0, str(ROOT / "app"))
DATA = Path(os.environ.get("DATA_DIR", ROOT / "data"))


def main(paths: list[str]) -> int:
    import engine_r5r
    scratch = DATA / "r5r-check"
    try:
        e = engine_r5r.Engine(DATA / "durham.osm.pbf", [Path(p).resolve() for p in paths], None, cache_dir=scratch)
        routes = e._core.getTransitNetwork()[0].nRow()  # R5 drops what it can't read instead of failing,
        if routes == 0:                                  # so also check that some bus service came through
            print(f"R5 loaded {', '.join(Path(p).name for p in paths)} but found no usable routes in it")
            return 1
        print(f"R5 loaded {', '.join(Path(p).name for p in paths)}: {routes} route patterns")
        return 0
    except Exception as e:
        print(f"R5 could not load {', '.join(Path(p).name for p in paths)}: {e}"[:600])
        return 1
    finally:  # keep the R5 jar for next time, drop the test network
        net = scratch / "network"
        if net.exists():
            for f in net.iterdir():
                f.unlink()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
