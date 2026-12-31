# Multimodal Trip Planner

A Plotly Dash interface over [r5py](https://r5py.readthedocs.io) / [R5](https://github.com/conveyal/r5) that compares bus (GoDurham, GoTriangle, Chapel Hill Transit), bike, walking, driving and ride-hail trips across Durham, NC, and nearby areas, and can chain several stops with a different mode per segment. Search by address or click the map (pins show the nearest address); results show travel time, cost (bus fare, gas estimate, ride-hail estimate), transfers, waiting, hills, a hint when walking or biking beats the bus, a link to open the trip in Google Maps, and a share link that reopens the exact trip. Built for research and public-sector evaluation of multimodal accessibility in Durham, NC; swap the data files to run it anywhere with OSM + GTFS coverage.

![Transit](docs/images/3-transit.png)

## What's in the repo

```
app/            Dash app: app.py (UI + callbacks), planner.py (trip plans), routing.py (R5 wrapper),
                schedule.py (GTFS lookups: route names, next bus), geocode.py (address search from our own map data), slopes.py (DEM slopes),
                airports.py (airport searches land on the passenger terminal)
data/           durham.osm.pbf, search_places.csv.gz (address search), bus schedules gtfs.zip (GoDurham), gtfs_gotriangle.zip, gtfs_chapelhill.zip, dem.tif (USGS 1/3 arc-second, cropped)
scripts/        clean_gtfs.py, refresh_gtfs.py + check_gtfs.py (weekly schedule refresh), crop_osm.py, build_search.py (address-search list), update_data.sh (refresh GTFS/OSM)
deploy/         oracle-setup.sh (one-shot server setup), refresh-gtfs.sh (monthly cron), refresh-osm.sh (yearly cron),
                fetch-dem.sh (extra DEM tiles)
Dockerfile, docker-compose.yml
```

Everything needed to run is in git, including a 22 MB DEM crop. No separate downloads.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# Java 21 is required (R5 runs in a JVM). Check: java -version
python app/app.py                                      # http://127.0.0.1:8050
```

Or with Docker: `docker compose up --build` then open http://localhost.

**Windows, one click:** double-click `update_and_run.bat`. It pulls the latest code from GitHub (asks which branch),
installs packages only when `requirements.txt` changed, starts the app and opens the browser. If you have edited
files it stops instead of overwriting them.

First start builds the R5 transport network (about 30 s for Durham; cached afterwards in `data/r5r/`).

## What can I reach? (Access tab)

Pick a spot (search or click the map), a way to get around (bus + walk, bus + bike, walk, bike, drive) and a time limit
(15-60 min). The map shades everywhere you can get to, in 15-minute rings, and lists the hospitals (with an ER), urgent
care, grocery stores, pharmacies, schools, parks and libraries inside, nearest first.

* One R5 *travel time surface* per spot and mode (`engine_r5r.reach`, the call behind r5r's `isochrone()`): minutes
  from the spot to every ~120 m square of a map grid, always for the full hour. The reach rings (15/30/45/60 min) are
  traced from that grid once (`access.py`), and each place's time is read from the square it sits in. A new spot takes
  about 0.1-1 s (walk fastest, drive slowest); switching the minutes or place types after that is instant, and so is
  switching the time for walk/bike/drive (no timetable involved). The last 48 answers are kept in memory.
  Times are the median over a 10-minute departure window.
* Map: the start is a dark pin; each place type has its own icon and colour.
* Places: `data/places.csv`, pulled from the OSM extract by `scripts/extract_places.py` (rules in that file). Re-run it
  after an OSM refresh: `pip install osmium && python scripts/extract_places.py`.
* Needs the r5r engine (the default).

## Durham access map (`/access-map/`)

A separate page on the same site: every ~250 m block of the coverage area (22,273 blocks
with a street nearby) coloured by access to the same everyday places, by bus + walk (weekday 8 AM and Saturday
noon), walking, biking and driving.

* **Colour by** minutes to the nearest place of a type, or how many are within 15/30/45/60 minutes. Click a block for
  all its numbers. Downloads: CSV per mode (Excel/R/Python) and one GeoPackage with a layer per mode (QGIS/ArcGIS).
* **Precomputed** (`app/heatmap.py`): R5 travel time matrices from every block to the 546 places, same settings as the
  Access tab (a block's numbers match clicking its centre there: median difference 0 min, 90% within 2 min). Driving
  is worked out from each place outward (546 searches instead of 22,273; one-way streets change it by under 2 min for
  90% of trips) and uses free-flow speeds, so no traffic.
* **Built in the background** after the app starts, in ~1.5 s slices so trip searches only wait a moment, on all but
  one CPU core. Saved in `data/heatmap/` (about 11 MB, plus a ~40 MB GeoPackage made on the first download). Each
  layer rebuilds by itself when what it depends on changes: the bus layers after the monthly schedule refresh
  (about 6 min), walk/bike/drive only when the street map, hill data or place list changes.
* Build times on 1 core (the Oracle server's setting): bus 2.7 min per departure time, walk 2.4 min, bike 25 min,
  drive 8.4 min; **41 min for everything**. Memory: about 60 MB for the tables; the app peaked at 1.2 GB while
  building. Trip plans made during a build took a median 1.5 s, the same as with no build running.
* `HEATMAP=0` switches it off, `HEATMAP=load` shows only what's already built (never computes);
  `HEATMAP_THREADS` sets the cores used (default: all but one).

## Routing engines

| `ROUTING_ENGINE` | What runs | Notes |
|---|---|---|
| `r5r` (default) | r5r 2.5.0's Java core on R5 v7.6, from Python via JPype (`app/engine_r5r.py`) | ~13x faster bus planning. No R needed. Downloads the R5 v7.6 jar (65 MB) once into `data/r5r/` |
| `r5py` | r5py 1.x on R5 v7.5.1 (`app/engine_r5py.py`) | the original engine, kept for comparison |

**Driving routes fix** (`app/vendor/carspeed/`): r5r never sets R5's `carSpeed`, which stays at 2.22 m/s. R5's
one-route search uses that speed for its guess of the time left, so drives came back slow and on surface streets
(Durham Station to RTP: 40 min instead of 22; R5's travel time matrix was always right). A 1 KB subclass of r5r's
itinerary planner sets it to 36.11 m/s (130 km/h, R5's own fallback), for itineraries only. Drive times now match
the matrix (16.7 vs 16, 22.7 vs 22, 6.0 vs 6 min on three Durham trips); walk and bike were not affected. Drive and
ride-hail times are still free-flow (no traffic), and the results list and trip details say so. Rebuild it
with `javac --release 21 -cp app/vendor/r5r/r5r.jar:data/r5r/r5-v7.6-all.jar` and `jar` (see the source file).

**Address search** runs on our own map data, with no outside service: `scripts/build_search.py` turns
`durham.osm.pbf` into `data/search_places.csv.gz` (about 164,000 addresses, 7,600 named places and 12,500 street
stretches, 3 MB), and `app/geocode.py` loads it into a SQLite full-text index (Python's built-in `sqlite3`, FTS5,
FTS4 as a fallback) under `data/search/` on first start, a few seconds once. Words match as prefixes ("515 w pett",
"durham sta"), short forms are indexed too (st, rd, ave, w, e; plus local names such as MLK, UNC, NCCU, RTP), and
results are ranked by kind, matches in the name itself, exact names and distance from the map centre; most
searches take under 20 ms. Map pins are named after the address within 60 m, else a named place within 60 m,
else "Near <street>" within 250 m. The yearly map refresh rebuilds the list (`data/search_places_latest.csv.gz`).
Until Dec 2026 search used the free public Photon server, which then refused our server's connections; set
`PHOTON_URL` to a Photon server you run yourself to add its results after ours.

**Airports**: map data puts an airport in the middle of the airfield, which routes to a runway service road.
`app/airports.py` lists the passenger terminal(s) of NC's ten airports with passenger flights (RDU Terminals 1 and 2,
at GoTriangle's curb stops, in the Durham area); a search for a code such as "RDU" or "CLT airport" offers them first,
and a pin dropped at a terminal is named after it.

Test results and the precompute experiment: [docs/engine-benchmark.md](docs/engine-benchmark.md).

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `./data` | Folder holding the files below |
| `OSM_FILE` | `durham.osm.pbf` | OpenStreetMap extract |
| `GTFS_FILE` | (unset) | Use this one GTFS file instead of the three agencies in `routing.FEEDS` (e.g. a test feed) |
| `DEM_FILE` | `elevation.tif` if present, else `dem.tif` | Elevation GeoTIFF; optional, slope warnings are skipped if missing |
| `USE_DEM_FOR_ROUTING` | `0` (`1` on the server) | `1` makes R5 itself use elevation for walk/bike travel times (Tobler). Tested: trips 2-4% longer, no speed cost |
| `HEATMAP` / `HEATMAP_THREADS` | `1` / all cores but one | Durham access map: `0` off, `load` show what's built only; cores used to build it |
| `GOTRIANGLE_FARE` | `2.50` | GoTriangle full fare per trip (GoDurham and Chapel Hill Transit are fare-free; fares live in `routing.FEEDS`) |
| `TIGHT_TRANSFER_MIN` | `3` | Changes of bus with less time than this to spare get a "Tight transfer" warning |
| `COVERAGE_BBOX` | `-79.10,35.80,-78.70,36.20` | Area the OSM extract covers; clicks and searches outside it are refused politely |
| `LOCAL_TZ` | `America/New_York` | Time zone for "Leave now" (the server clock is UTC) |
| `PHOTON_URL` | (unset) | Optional: a [Photon](https://github.com/komoot/photon) server you run yourself, to add its results after our own address search |
| `MAP_TILES` | OpenStreetMap standard tiles | Leaflet tile URL template (no key; see the OSM tile policy) |
| `CARTO_KEY` | (none) | Optional free [CARTO basemaps key](https://carto.com/basemaps/apikey/): the "Light map" becomes CARTO Positron instead of greyed OSM tiles. Put it in `.env`, never in git |
| `WALK_SPEED_KMH` / `BIKE_SPEED_KMH` | `4.8` / `16` | Walking (3 mph) and cycling (10 mph) speeds |
| `GAS_PRICE_PER_GALLON` / `CAR_MPG` | `3.50` / `25` | Drive cost estimate (gas only) |
| `R5_SUBOPTIMAL_MINUTES` | `0` | Slack for R5's "nearly as good" bus paths; 0 is 2-4x faster and gave equal or better "fastest" answers in tests |
| `R5_WIDE_SUBOPTIMAL_MINUTES` | `5` | Extra wider search merged in for the "least waiting" and "least walking" preferences |
| `PORT` | `8050` | HTTP port |

## Data

* **GTFS**: three agencies serve the coverage box, listed in `routing.FEEDS`: GoDurham (`data/gtfs.zip`), GoTriangle (`data/gtfs_gotriangle.zip`) and Chapel Hill Transit (`data/gtfs_chapelhill.zip`). R5 merges them into one network, so a trip can change from one agency's bus to another's (e.g. GoDurham 6, then GoTriangle 705 to the Regional Transit Center, then the RDU Shuttle). Stops outside the box have no streets in our map, so nobody boards or leaves there, but buses still run through them. Each schedule is only valid for a few months. On the server, `deploy/refresh-gtfs.sh` runs weekly (cron, Mondays) and calls `scripts/refresh_gtfs.py` inside the app image: for each agency it downloads the schedule from the agency's own link (NCDOT's state GTFS portal, `gtfs.transitportal.org`, as a fallback; on Dec 30, 2026 the portal's links still served 2025 schedules), cleans it with `scripts/clean_gtfs.py`, checks it covers the coming week, test-loads a changed one in R5 (`scripts/check_gtfs.py`), saves it as `data/<file>_latest.zip` (preferred over the copy in git unless the git copy runs later) and restarts the app only if something changed. A failed download or a schedule R5 can't use is skipped and the current copy stays. If a date falls outside the schedules, the app says so instead of failing; the date picker stops at the first agency's end date.
* **Stay-on-the-bus joins**: R5 doesn't let riders stay on a bus between two trips it runs back to back (GTFS `block_id`). GoTriangle's RDU Shuttle is one loop split into RTC -> Terminal 1 and Terminal 1 -> Terminal 2 -> RTC, so without help R5 had riders for Terminal 2 get off at Terminal 1 and walk ~870 m. `clean_gtfs.py` joins those trips for the routes named under `"join"` in `routing.FEEDS` (only `RDU` for now): same route, same bus, meeting at the same stop within 5 minutes; times unchanged and shapes joined.
* **Fares and transfers**: GoDurham and Chapel Hill Transit are fare-free; GoTriangle is $2.50 full fare with two transfers within two hours included and a $5 daily cap (youth 13 to 18 and seniors 65+ ride free with a GoPass). Express routes (names ending in X) may cost more; the app says so when one is used. R5 needs at least 1 minute between arriving at a stop and boarding the next bus; changes with less than `TIGHT_TRANSFER_MIN` to spare are flagged, since schedules assume buses run on time.
* **OSM**: `scripts/crop_osm.py` cuts the [Geofabrik North Carolina extract](https://download.geofabrik.de/north-america/us/north-carolina.html) down to a Durham bounding box (`-79.10, 35.80, -78.70, 36.20`).
* **DEM**: USGS 3DEP 1/3 arc-second tile `n36w079`, cropped to the same box (committed as `data/dem.tif`). It stops at 36.0 N and 79.0 W; run `sudo bash deploy/fetch-dem.sh` on the server once: it adds tiles `n37w079`, `n36w080` and `n37w080` and joins everything into one file, `data/elevation.tif` (untracked), which the app then uses instead of `dem.tif`.

Refresh everything with `bash scripts/update_data.sh` (`REFRESH_OSM=1` to also re-download OSM).

## Deploy for free (Oracle Cloud Always Free)

R5 keeps the whole network in JVM memory, so the app needs an always-on box with a few GB of RAM. Oracle's Always Free Ampere A1 tier (1 OCPU / 6 GB (resizable to 2 / 12 for free)) fits and costs nothing.

1. Create an Always Free account, then a **VM.Standard.A1.Flex** instance (Ubuntu 24.04, 2 OCPU, 12 GB).
2. In the instance's VCN security list, add an ingress rule for TCP port 80.
3. (Optional, recommended) Get a free name at https://www.duckdns.org and point it at the server's public IP. Some ISP filters block bare-IP `http` sites.
4. SSH in and run `DOMAIN=<name>.duckdns.org bash deploy/oracle-setup.sh` (leave `DOMAIN` off for plain http). It installs Docker, opens ports 80/443, clones this repo (`REPO_URL`/`BRANCH` to change which), starts the app behind Caddy (automatic HTTPS), and adds a 6-hourly keep-alive plus the weekly bus-schedule refresh (all three agencies; Mondays).
5. Open `https://<name>.duckdns.org` (or `http://<public ip>`).

Update later by re-running the setup script (it pulls, rebuilds and keeps your domain).

## How a trip is computed

For each leg, `routing.itineraries` runs one itinerary search through the routing engine (r5r's Java core by default, see *Routing engines*) (`planner.py` turns the results into plain dicts for the UI). Transit legs return several options; `summarize_transit_options` totals each option (time, wait, transfers, walking distance) and `best_option` picks one by the chosen criterion, preferring options that actually ride transit. If no bus runs, the walk/bike fallback is shown and `schedule.Schedule.next_departure` finds the next bus within ~800 m of the start, with a one-click "plan for that time". Ride-hail = car route + simulated pickup wait and detour + an Uber-style fare formula (an estimate). "Compare all" runs every mode (ride-hail reuses the drive route) in about 2 s. Walk and bike legs are sampled every 30 m along the DEM for mean and max slope. **Calories** for walking and biking are an estimate: MET x body weight x time, with 1 MET ~ 1 kcal/kg/h and MET values from the Compendium of Physical Activities (walking 2.8-3.2 mph on level ground 3.5; bicycling to/from work 6.8). The weight box defaults to 154 lb and is remembered in the visitor's browser only.

## Acknowledgments

* Fink, C., Klumpenhouwer, W., Saraiva, M., Pereira, R., & Tenkanen, H. (2022). r5py: Rapid Realistic Routing with R5 in Python. Zenodo. https://doi.org/10.5281/zenodo.7060438
* Thanks to C2SMARTER, Tier-1 UTC for funding the original project.

## License

MIT
