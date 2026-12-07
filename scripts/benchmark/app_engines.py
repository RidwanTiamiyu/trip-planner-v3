"""End-to-end engine test: the app's planner.plan() on 30 Durham trips, every mode and the two bus preferences,
with ROUTING_ENGINE set by the caller (r5r or r5py). Writes timings and answers so the engines can be compared.
Run from the repo root:  ROUTING_ENGINE=r5r python scripts/benchmark/app_engines.py   (results: docs/engine-benchmark.md)"""
import json, os, statistics, sys, time
from datetime import datetime

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT / "app"))
import proj_env  # noqa: F401,E402
import routing, planner, schedule  # noqa: E402

engine = routing.ENGINE
PAIRS = json.load(open(ROOT / "scripts" / "benchmark" / "od_pairs.json"))
DEP = datetime(2026, 12, 8, 8, 0)
t0 = time.time()
net = routing.load_network()
load_s = time.time() - t0
sched = schedule.Schedule(routing.GTFS_PATH)
print(f"[{engine}] network load {load_s:.1f}s", flush=True)

CASES = [("TRANSIT_WALK", "total_time"), ("TRANSIT_WALK", "walking_biking_distance"), ("TRANSIT_WALK", "transfers"),
         ("TRANSIT_BIKE", "total_time"), ("WALK", "total_time"), ("BICYCLE", "total_time"), ("CAR", "total_time")]
planner.plan(net, sched, [tuple(PAIRS[0]["o"]), tuple(PAIRS[0]["d"])], ["TRANSIT_WALK"], DEP.replace(hour=7), "total_time")  # warm-up

rows = []
for p in PAIRS:
    stops = [tuple(p["o"]), tuple(p["d"])]
    for mode, crit in CASES:
        t = time.perf_counter()
        r = planner.plan(net, sched, stops, [mode], DEP, crit)
        s = time.perf_counter() - t
        leg = (r.get("legs") or [{}])[0]
        facts = dict((k, v) for k, v in leg.get("facts", []) if isinstance(k, str))
        rows.append({"id": p["id"], "mode": mode, "criteria": crit, "s": round(s, 4), "status": r.get("status"),
                     "minutes": round(r["seconds"] / 60, 1) if r.get("seconds") else None,
                     "buses": facts.get("Buses"), "walking": facts.get("Walking") or facts.get("Biking"),
                     "error": r.get("error")})
    print(p["id"], " ".join(f"{x['mode'][:9]}/{x['criteria'][:5]}={x['s']:.2f}s" for x in rows[-len(CASES):]), flush=True)

json.dump({"engine": engine, "load_s": load_s, "rows": rows}, open(ROOT / "scripts" / "benchmark" / f"app_{engine}.json", "w"), indent=1)
print(f"\n[{engine}] median seconds per planned trip (cold, no cache):")
for mode, crit in CASES:
    ts = [r["s"] for r in rows if r["mode"] == mode and r["criteria"] == crit]
    print(f"  {mode:13s} {crit:24s} median {statistics.median(ts):6.3f}  max {max(ts):6.3f}")
