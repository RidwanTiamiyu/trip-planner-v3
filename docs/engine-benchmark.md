# Routing engine test: r5py vs r5r (December 2026)

## TL;DR
- **The "40x faster" claim is real, but it isn't about R.** r5r 2.5.0 (Nov 2026) finds the *fastest* trip with R5's
  RAPTOR algorithm instead of McRAPTOR and builds trips in Java. r5r's own notes report 28-225x on their Porto Alegre sample.
- **We get that speed without R.** The `r5r-engine` branch drives r5r's Java core from Python (`app/engine_r5r.py`).
  On 30 Durham trips the whole app plans a bus trip in **0.14 s instead of 1.9 s (13x)**, and the slowest preference
  ("least walking") in **0.5 s instead of 5.2 s (11x; worst case 3 s instead of 14 s)**.
- **Same answers:** car, bike and walk results are identical, and the status (bus found / no bus) matches on all 210 test plans.
  Bus trip times are within a few minutes of r5py's (median +0.5 min).
- **Precompute idea:** Durham's full bus+walk table (every 500 m square to every other one) builds in **20 s** and is
  **30 MB raw, under 1 MB zipped**. That's great for maps and accessibility studies. It isn't needed for trip-planning speed any more.

## Setup
- **Data:** Durham OSM crop and GoDurham GTFS (the app's own data).
- **Trips:** 30 random trips between points near bus stops, 2-10 km apart (median 6.1 km), nudged about 150 m off the stop.
- **Departure:** Tuesday 8 Dec 2026, 08:00.
- **Machine:** cloud workspace, 2 CPU cores and 7 GB RAM. Your PC and the Oracle server have similar or more cores.
- **Scripts:** in `scripts/benchmark/`.

## 1. One bus search (engine only)
| Engine | Median per trip | What it returns |
|---|---|---|
| r5py 1.1.7 (today's app) | **1,468 ms** | up to 60 options |
| r5r 2.5.0 in R, alternatives (McRAPTOR) | 148 ms | 1-4 options |
| r5r 2.5.0 in R, fastest (RAPTOR) | 107 ms | 1 option |
| r5r Java core from Python, alternatives (McRAPTOR) | 77 ms | 1-4 options |
| **r5r Java core from Python, fastest (RAPTOR)** | **28 ms** | 1 option |

Why r5py is slow here: profiling shows most of its 1.5 s is spent in Python, not in R5:
- 274,000 callbacks from Java into Python per 5 trips
- parsing the shape of every street segment
- 60 departure samples instead of 10

r5r does all of that inside Java. R itself adds about 80 ms per call, which is why the Python route is fastest.

## 2. Whole app, same 30 trips (planner.plan, nothing cached)
| Mode / preference | r5py (median, worst) | r5r engine (median, worst) | Speed-up | Answers |
|---|---|---|---|---|
| Bus + walk, Fastest | 1.87 s, 2.82 s | **0.14 s, 0.32 s** | 13x | same status 30/30, trip time +0.5 min median (-1.6 to +4.7) |
| Bus + walk, Least walking | 5.23 s, 14.3 s | **0.48 s, 2.96 s** | 11x | same status 30/30, same walking distance median |
| Bike + bus, Fastest | 2.03 s, 3.32 s | **0.15 s, 0.41 s** | 13x | same status 30/30 |
| Walk / Bike / Car | 0.02-0.03 s | 0.02 s | about the same | identical (within 0.1 min) |

- 12 trips planned at once on 6 threads gave answers identical to running them one at a time.
- The app boots in about 4 s once the network is built. The first build takes about 30 s.

## 3. Precompute test (the advisor's idea)
- **Grid:** 500 m squares over the Durham coverage box. That's 6,570 squares, 5,509 of them near a street.
- **Search:** bus + walk, 08:00, 10-minute window, 2 h max trip, 30 min max walk.

| | Result |
|---|---|
| Pairs | 5,509 x 5,509 = 30.3 million |
| Reachable within 2 h | 1.06 million (3.5%) |
| Build time | **20 s** (2 cores) |
| File, 1 byte per pair | **30 MB** raw, **0.9 MB** gzipped |
| Lookup | about 9 microseconds per trip |
| Accuracy vs routed trips | median +4.8 min (range -12 to +31). Values are a typical departure from the 500 m square, not your exact door and best bus |

### Scaling up (rough estimates from the Durham numbers)
- **One metro (Charlotte, Greensboro): easy.** About 1-2x Durham's area, so about 30-120 MB raw per departure time, built in a minute or two.
- **All of North Carolina in one table: not like this.** NC is about 140,000 km², so about 560,000 squares at 500 m.
  - The full table is about 310 billion pairs, roughly **300 GB per departure time**. That's the blow-up you expected.
  - It scales with the area squared: doubling the width gives 16x the pairs.
- **Workaround:** store only the pairs reachable within 2 h. Most of NC has no buses, so very little is reachable on foot. Durham's 3.5% suggests well under 1 GB for the state, but car trips can't be stored that way.
- **Times of day multiply it:** weekday AM, midday, PM, evening, Saturday and Sunday is 6x.

### What precompute is good for now
- **Not needed for speed:** with the r5r engine, a live search is about 0.1 s.
- **Useful for:**
  - accessibility maps for agencies like DOT ("jobs reachable by bus in 30 min" by neighborhood)
  - before/after comparisons of a route change
  - hosting with no Java at all: static files on GitHub Pages (published sites up to 1 GB, 100 GB/month bandwidth)

## Caveats
- **R5 version:** r5r 2.5.0 runs on R5 v7.6, while r5py 1.1.7 is still on v7.5.1.
- **Fastest bus trip:** r5r's RAPTOR checks every minute of the 10-minute window. r5py sampled 60 random times, so its "fastest" can differ by a few minutes either way.
- **Alternatives:** "Fewest transfers" and "Least waiting" still use McRAPTOR alternatives (77 ms). r5r returns fewer near-duplicate options, so the choice between similar routes can differ from r5py.
- **Not yet tested:** elevation-aware walking/biking (`USE_DEM_FOR_ROUTING=1`), which uses r5r's Tobler setting.

## 4. Research access map build (Dec 13, 2026)
Every ~250 m block (22,273 with a street within 250 m) to the 546 places in `data/places.csv`, 60 min cap,
same settings as the Access tab. 1 R5 thread (what the 2-core Oracle server uses, leaving a core for visitors).

| Layer | Direction | Build time | File |
|---|---|---|---|
| Bus + walk, weekday 8 AM | block -> place | 2.7 min | 0.76 MB |
| Bus + walk, Saturday noon | block -> place | 2.7 min | 0.76 MB |
| Walk | block -> place | 2.4 min | 0.64 MB |
| Bike | block -> place | 25 min | 2.4 MB |
| Drive | place -> block | 8.4 min | 6.4 MB |
| **All** | | **41 min** | **11 MB** |

- **Why driving runs in reverse:** block -> place would take about 3.3 h on 1 thread (0.5 s per block). Place -> block
  is 546 searches. Checked on 32,638 pairs: median difference 0 min, 90% within 2 min, max 7 (one-way streets).
- **Bus + bike left out:** 0.2 s per block (about 2.5 h per departure time), mostly from 60-minute bike access to stops.
- **Agreement with the live Access tab** (same block centre, clicked live): median difference 0 min for all four modes;
  90% of pairs within 1-2 min (bike 1, others 2). Max 7-12 min, near the 60-minute edge or where the live tab reads
  the place from a ~120 m square.
- **Trip plans during a build:** median 1.5 s (0.9-2.7 s) end to end in the browser, the same as with nothing building.
- **Hill-aware routing** (`USE_DEM_FOR_ROUTING=1`, 15 trips, south Durham DEM): trips 2-3% longer; speed unchanged
  (walk 26 -> 20 ms, bike 24 -> 21 ms, bus 42 -> 59 ms per trip, all noise-level).
