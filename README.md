# Multimodal Trip Planner

A Plotly Dash interface over [r5py](https://r5py.readthedocs.io) / [R5](https://github.com/conveyal/r5) that compares bus, bike, walking, driving and ride-hail trips across Durham, NC, and can chain several stops with a different mode per segment. Search by address or click the map (pins show the nearest address); results show travel time, cost (bus fare, gas estimate, ride-hail estimate), transfers, waiting, hills, a hint when walking or biking beats the bus, a link to open the trip in Google Maps, and a share link that reopens the exact trip. Built for research and public-sector evaluation of multimodal accessibility in Durham, NC; one setting (`REGION=nc`) runs it for all of North Carolina, and swapping the data files runs it anywhere with OSM + GTFS coverage.

![Transit](docs/images/3-transit.png)

## What's in the repo

```
app/            Dash app: app.py (UI + callbacks), planner.py (trip plans), routing.py (R5 wrapper),
                schedule.py (GTFS lookups: route names, next bus), geocode.py (address search), slopes.py (DEM slopes)
data/           durham.osm.pbf, gtfs.zip (GoDurham), dem.tif (USGS 1/3 arc-second, cropped)
scripts/        clean_gtfs.py, crop_osm.py, update_data.sh (refresh GTFS/OSM), fetch_nc.py + slim_osm.py (statewide data)
deploy/         oracle-setup.sh (one-shot server setup), refresh-gtfs.sh (monthly cron), refresh-osm.sh (yearly cron),
                fetch-dem.sh (extra DEM tiles), fetch-nc.sh (switch the site to all of NC and keep its data fresh)
app/vendor/     r5r.jar (r5r's Java core), carspeed/ (our small fix for driving routes, source included)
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
  about 0.1-1 s in Durham (walk fastest, drive slowest; statewide see *All of North Carolina*); switching the minutes or place types after that is instant, and so is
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

## All of North Carolina (`REGION=nc`)

The same app for the whole state: trips anywhere in NC, an area picker (Triangle, Charlotte, Triad, Asheville,
Wilmington and others) that moves the map and steers address search, and bus schedules from every current NC feed in
the [Mobility Database](https://mobilitydatabase.org). The Durham access map page stays Durham-only.

* **Data**: `python scripts/fetch_nc.py` downloads the
  [Geofabrik NC extract](https://download.geofabrik.de/north-america/us/north-carolina.html) (~430 MB, checksum
  checked), slims it to streets (`scripts/slim_osm.py`, ~160 MB, `data/nc/nc-streets.osm.pbf`), pulls statewide places
  (`data/nc/places.csv`, ~9,500), and installs every NC GTFS feed in the Mobility Database catalog that isn't retired
  and still runs at least a week ahead, cleaned, in `data/nc/gtfs/` (what was kept or skipped: `data/nc/schedules.json`).
  Agencies whose catalog copy is out of date but who publish a current one themselves are listed in `DIRECT_FEEDS`
  (Greensboro GTA, from the link Transitland lists). `--map`, `--schedules` or `--places` do one part. It only
  installs what changed, and its last line is `CHANGED` or `UNCHANGED`. None of this is in git.
* **Safety for the unattended monthly refresh**: each new or changed schedule is test-loaded in R5 first
  (`scripts/check_gtfs.py`, ~20 s each: Durham's streets + that one file) and must give at least one usable route.
  R5 doesn't fail on a broken file, it quietly drops what it can't read, so this is what stops a bad update from
  silently removing an agency's buses. A file that fails the check, or whose download fails, is skipped and the last
  good copy is kept while it is still current. Tested with a file missing its stops and one with unreadable times.
* **Run**: `REGION=nc R5_MAX_MEMORY=6G python app/app.py`. Windows: `update_and_run.bat`, then type `nc` at the area
  question (it fetches the data first). The app needs 6-7 GB of RAM, so use a PC with 16 GB.
* **Measured** (2 cores, 5 GB Java heap): first network build 2.8 min (peak heap 5.1 GB; cached in `data/r5r-nc/`,
  9 s to load after that). App memory 5.8 GB. Trip searches 0.02-0.13 s; "Compare all" Durham to Raleigh 3.5 s.
  Background warm-up ~8 min (it pre-builds reach maps for Durham, Raleigh, Charlotte and Greensboro).
* **Reach maps**: R5 can't make one grid for the whole state (16.7 M squares at the Access tab's zoom; its limit is
  5 M), so each map covers a box around the start, sized to how far that mode can get in an hour (zoom 10, or 9 for
  bus and car). Boxes snap to tiles about 32 km wide. The first map in a new tile takes ~15 s while R5 links the grid
  to the streets; later starting points in that tile take 1-3 s. The 24 most recent linked grids are kept
  (`R5_LINKAGE_CACHE`, ~20 MB each).
* **Live server**: after `git pull` and `sudo docker compose up -d --build`, run `sudo bash deploy/fetch-nc.sh`. The
  first run downloads everything (~15-25 min), sets `REGION=nc`, `R5_MAX_MEMORY=6G` and `APP_MEM_LIMIT=8g` in `.env`
  and restarts the site. The network build (~5 min) and warm-up follow, then the Durham access map is rebuilt once on
  the statewide network in the background (`data/heatmap-nc/`, ~45 min). The monthly and yearly refresh jobs switch
  to `fetch-nc.sh` by themselves. To go back: set `REGION=durham` in `.env` and run `sudo docker compose up -d`.
* **Gaps**: fares differ by agency, so bus rows say "fare varies" (`TRANSIT_FARE_PER_RIDE` forces one fare). Some
  agencies have no current feed in the catalog (Dec 2026: Duke Transit, High Point, AppalCART, Mountain Mobility,
  Greenway; Wave's old entry expired but its newer one is installed), and Fayetteville has none listed: those areas
  get walk, bike and drive but no buses. Each feed has its own end date; the date picker stops at the latest one.
  Drive times are free-flow (no rush-hour traffic).

## Routing engines

| `ROUTING_ENGINE` | What runs | Notes |
|---|---|---|
| `r5r` (default) | r5r 2.5.0's Java core on R5 v7.6, from Python via JPype (`app/engine_r5r.py`) | ~13x faster bus planning. No R needed. Downloads the R5 v7.6 jar (65 MB) once into `data/r5r/` |
| `r5py` | r5py 1.x on R5 v7.5.1 (`app/engine_r5py.py`) | the original engine, kept for comparison |

**Driving routes fix** (`app/vendor/carspeed/`): r5r never sets R5's `carSpeed`, which stays at 2.22 m/s. R5's
one-route search uses that speed for its guess of the time left, so drives came back slow and on surface streets
(Durham Station to RTP: 40 min instead of 22; R5's travel time matrix was always right). A 1 KB subclass of r5r's
itinerary planner sets it to 36.11 m/s (130 km/h, R5's own fallback). Drive times now match the matrix
(16.7 vs 16, 22.7 vs 22, 6.0 vs 6 min on three Durham trips); walk and bike were not affected. Rebuild it with
`javac --release 21 -cp app/vendor/r5r/r5r.jar:data/r5r/r5-v7.6-all.jar` and `jar` (see the source file).

Test results and the precompute experiment: [docs/engine-benchmark.md](docs/engine-benchmark.md).

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `REGION` | `durham` | `nc` runs all of North Carolina from `data/nc/` (see *All of North Carolina*) |
| `R5_MAX_MEMORY` | `4G` | Java heap for R5 (`6G` statewide) |
| `APP_MEM_LIMIT` | `5g` | Docker memory cap for the app (`8g` statewide) |
| `R5_LINKAGE_CACHE` | `24` | Linked reach-map grids R5 keeps (R5's own default is 9) |
| `DATA_DIR` | `./data` | Folder holding the files below |
| `OSM_FILE` | `durham.osm.pbf` | OpenStreetMap extract |
| `GTFS_FILE` | `gtfs.zip` | GTFS feed (cleaned, see below) |
| `DEM_FILE` | `elevation.tif` if present, else `dem.tif` | Elevation GeoTIFF; optional, slope warnings are skipped if missing |
| `USE_DEM_FOR_ROUTING` | `0` (`1` on the server) | `1` makes R5 itself use elevation for walk/bike travel times (Tobler). Tested: trips 2-4% longer, no speed cost |
| `HEATMAP` / `HEATMAP_THREADS` | `1` / all cores but one | Durham access map: `0` off, `load` show what's built only; cores used to build it |
| `TRANSIT_FARE_PER_RIDE` | `0` | Bus fare per ride (GoDurham is fare-free; change if that ends) |
| `COVERAGE_BBOX` | `-79.10,35.80,-78.70,36.20` (statewide: all of NC) | Area the OSM extract covers; clicks and searches outside it are refused politely |
| `LOCAL_TZ` | `America/New_York` | Time zone for "Leave now" (the server clock is UTC) |
| `PHOTON_URL` | `https://photon.komoot.io/api/` | Address search ([Photon](https://github.com/komoot/photon), OpenStreetMap data; fair use, self-host if traffic grows) |
| `MAP_TILES` | OpenStreetMap standard tiles | Leaflet tile URL template (no key; see the OSM tile policy) |
| `CARTO_KEY` | (none) | Optional free [CARTO basemaps key](https://carto.com/basemaps/apikey/): the "Light map" becomes CARTO Positron instead of greyed OSM tiles. Put it in `.env`, never in git |
| `WALK_SPEED_KMH` / `BIKE_SPEED_KMH` | `4.8` / `16` | Walking (3 mph) and cycling (10 mph) speeds |
| `GAS_PRICE_PER_GALLON` / `CAR_MPG` | `3.50` / `25` | Drive cost estimate (gas only) |
| `R5_SUBOPTIMAL_MINUTES` | `0` | Slack for R5's "nearly as good" bus paths; 0 is 2-4x faster and gave equal or better "fastest" answers in tests |
| `R5_WIDE_SUBOPTIMAL_MINUTES` | `5` | Extra wider search merged in for the "least waiting" and "least walking" preferences |
| `PORT` | `8050` | HTTP port |

## Data

* **GTFS**: GoDurham publishes its feed at the link on their [developer resources page](https://godurhamtransit.org/developer-resources). Feeds are only valid for a few months. On the server, `deploy/refresh-gtfs.sh` runs monthly (cron): it downloads the feed, cleans it with `scripts/clean_gtfs.py` (R5 rejects empty tables), checks it covers the coming week, saves it as `data/gtfs_latest.zip` (preferred over the committed `gtfs.zip`) and restarts the app. If a date falls outside the feed, the app says so instead of failing.
* **OSM**: `scripts/crop_osm.py` cuts the [Geofabrik North Carolina extract](https://download.geofabrik.de/north-america/us/north-carolina.html) down to a Durham bounding box (`-79.10, 35.80, -78.70, 36.20`).
* **DEM**: USGS 3DEP 1/3 arc-second tile `n36w079`, cropped to the same box (committed as `data/dem.tif`). It stops at 36.0 N and 79.0 W; run `sudo bash deploy/fetch-dem.sh` on the server once: it adds tiles `n37w079`, `n36w080` and `n37w080` and joins everything into one file, `data/elevation.tif` (untracked), which the app then uses instead of `dem.tif`.

Refresh everything with `bash scripts/update_data.sh` (`REFRESH_OSM=1` to also re-download OSM).

## Deploy for free (Oracle Cloud Always Free)

R5 keeps the whole network in JVM memory, so the app needs an always-on box with a few GB of RAM. Oracle's Always Free Ampere A1 tier (1 OCPU / 6 GB (resizable to 2 / 12 for free)) fits and costs nothing.

1. Create an Always Free account, then a **VM.Standard.A1.Flex** instance (Ubuntu 24.04, 2 OCPU, 12 GB).
2. In the instance's VCN security list, add an ingress rule for TCP port 80.
3. (Optional, recommended) Get a free name at https://www.duckdns.org and point it at the server's public IP. Some ISP filters block bare-IP `http` sites.
4. SSH in and run `DOMAIN=<name>.duckdns.org bash deploy/oracle-setup.sh` (leave `DOMAIN` off for plain http). It installs Docker, opens ports 80/443, clones this repo (`REPO_URL`/`BRANCH` to change which), starts the app behind Caddy (automatic HTTPS), and adds a 6-hourly keep-alive plus the monthly GTFS refresh.
5. Open `https://<name>.duckdns.org` (or `http://<public ip>`).

Update later by re-running the setup script (it pulls, rebuilds and keeps your domain).

## How a trip is computed

For each leg, `routing.itineraries` runs one itinerary search through the routing engine (r5r's Java core by default, see *Routing engines*) (`planner.py` turns the results into plain dicts for the UI). Transit legs return several options; `summarize_transit_options` totals each option (time, wait, transfers, walking distance) and `best_option` picks one by the chosen criterion, preferring options that actually ride transit. If no bus runs, the walk/bike fallback is shown and `schedule.Schedule.next_departure` finds the next bus within ~800 m of the start, with a one-click "plan for that time". Ride-hail = car route + simulated pickup wait and detour + an Uber-style fare formula (an estimate). "Compare all" runs every mode (ride-hail reuses the drive route) in about 2 s. Walk and bike legs are sampled every 30 m along the DEM for mean and max slope. **Calories** for walking and biking are an estimate: MET x body weight x time, with 1 MET ~ 1 kcal/kg/h and MET values from the Compendium of Physical Activities (walking 2.8-3.2 mph on level ground 3.5; bicycling to/from work 6.8). The weight box defaults to 154 lb and is remembered in the visitor's browser only.

## Acknowledgments

* Fink, C., Klumpenhouwer, W., Saraiva, M., Pereira, R., & Tenkanen, H. (2022). r5py: Rapid Realistic Routing with R5 in Python. Zenodo. https://doi.org/10.5281/zenodo.7060438
* Thanks to C2SMARTER, Tier-1 UTC for funding the original project.

## License

MIT
