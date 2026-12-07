"""Make a fixed set of realistic Durham trips: pairs of points near bus stops, 2-10 km apart,
nudged ~150 m off the stop so they behave like street addresses. Same pairs for every engine."""
import csv, io, json, math, random, sys, zipfile

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]
GTFS = ROOT / "data" / "gtfs.zip"
OUT = ROOT / "scripts" / "benchmark" / "od_pairs.json"
N = int(sys.argv[1]) if len(sys.argv) > 1 else 30


def km(a, b):
    dy = (a[0] - b[0]) * 111.0
    dx = (a[1] - b[1]) * 111.0 * math.cos(math.radians(a[0]))
    return math.hypot(dx, dy)


rng = random.Random(42)
with zipfile.ZipFile(GTFS) as z:
    stops = [(float(r["stop_lat"]), float(r["stop_lon"]))
             for r in csv.DictReader(io.TextIOWrapper(z.open("stops.txt"), encoding="utf-8-sig"))]
pairs = []
while len(pairs) < N:
    a, b = rng.sample(stops, 2)
    if 2 <= km(a, b) <= 10:
        nudge = lambda p: (round(p[0] + rng.uniform(-0.0013, 0.0013), 6), round(p[1] + rng.uniform(-0.0016, 0.0016), 6))
        pairs.append({"id": f"t{len(pairs):02d}", "o": nudge(a), "d": nudge(b), "km": round(km(a, b), 1)})
json.dump(pairs, open(OUT, "w"), indent=1)
print(f"{len(pairs)} pairs, median {sorted(p['km'] for p in pairs)[len(pairs)//2]} km")
