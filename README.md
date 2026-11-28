# Multimodal Trip Planner

A Plotly Dash interface over [r5py](https://r5py.readthedocs.io) / [R5](https://github.com/conveyal/r5) that chains walking, cycling, driving, shared-ride and GoDurham transit legs into one trip, with travel time, distance, cost and slope warnings per leg. Built for research and public-sector evaluation of multimodal accessibility in Durham, NC; swap the data files to run it anywhere with OSM + GTFS coverage.

![Transit](docs/images/3-transit.png)

## What's in the repo

```
app/            Dash app (app.py UI + callbacks, routing.py R5 wrapper, slopes.py DEM slopes)
data/           durham.osm.pbf, gtfs.zip (GoDurham), dem.tif (USGS 1/3 arc-second, cropped)
scripts/        clean_gtfs.py, crop_osm.py, update_data.sh (refresh GTFS/OSM)
deploy/         oracle-setup.sh (one-shot server setup)
Dockerfile, docker-compose.yml
```

Everything needed to run is in git, including a 22 MB DEM crop. No separate downloads.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# Java 21 is required (r5py starts a JVM). Check: java -version
python app/app.py                                      # http://127.0.0.1:8050
```

Or with Docker: `docker compose up --build` then open http://localhost.

First start builds the R5 transport network (about 20 s for Durham; cached afterwards in `~/.cache/r5py`).

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `./data` | Folder holding the files below |
| `OSM_FILE` | `durham.osm.pbf` | OpenStreetMap extract |
| `GTFS_FILE` | `gtfs.zip` | GTFS feed (cleaned, see below) |
| `DEM_FILE` | `dem.tif` | Elevation GeoTIFF; optional, slope warnings are skipped if missing |
| `USE_DEM_FOR_ROUTING` | `0` | `1` makes R5 itself use elevation for walk/bike travel times (Tobler) |
| `TRANSIT_FARE_PER_RIDE` | `1.00` | Fare used in the cost summary |
| `PORT` | `8050` | HTTP port |

## Data

* **GTFS**: GoDurham publishes its feed at the link on their [developer resources page](https://godurhamtransit.org/developer-resources). Feeds are only valid for a few months, so transit routing silently returns nothing once the feed expires. `scripts/clean_gtfs.py` strips empty tables (R5 rejects them) and prints the validity window.
* **OSM**: `scripts/crop_osm.py` cuts the [Geofabrik North Carolina extract](https://download.geofabrik.de/north-america/us/north-carolina.html) down to a Durham bounding box (`-79.10, 35.80, -78.70, 36.20`).
* **DEM**: USGS 3DEP 1/3 arc-second tile `n36w079`, cropped to the same box. It covers latitude 35 to 36 only, so routes north of 36.0 N report partial or no slope data. Add tile `n37w079` and merge if full coverage is needed.

Refresh everything with `bash scripts/update_data.sh` (`REFRESH_OSM=1` to also re-download OSM).

## Deploy for free (Oracle Cloud Always Free)

R5 keeps the whole network in JVM memory, so the app needs an always-on box with a few GB of RAM. Oracle's Always Free Ampere A1 tier (1 OCPU / 6 GB (resizable to 2 / 12 for free)) fits and costs nothing.

1. Create an Always Free account, then a **VM.Standard.A1.Flex** instance (Ubuntu 24.04, 2 OCPU, 12 GB).
2. In the instance's VCN security list, add an ingress rule for TCP port 80.
3. (Optional, recommended) Get a free name at https://www.duckdns.org and point it at the server's public IP. Some ISP filters block bare-IP `http` sites.
4. SSH in and run `DOMAIN=<name>.duckdns.org bash deploy/oracle-setup.sh` (leave `DOMAIN` off for plain http). It installs Docker, opens ports 80/443, clones this repo, starts the app behind Caddy (automatic HTTPS) and adds a 6-hourly keep-alive request.
5. Open `https://<name>.duckdns.org` (or `http://<public ip>`).

Update later with `cd ~/trip-planner && git pull && sudo docker compose up -d --build`.

## How a trip is computed

For each leg, `routing.itineraries` runs one `r5py.DetailedItineraries` query. Transit legs return several options; `summarize_transit_options` totals each option (time, wait, transfers, walking distance) and `best_option` picks one by the chosen criterion, preferring options that actually ride transit. Shared ride = car route + simulated wait and detour + a fare formula. Walk and bike legs are sampled every 30 m along the DEM for mean and max slope.

## Acknowledgments

* Fink, C., Klumpenhouwer, W., Saraiva, M., Pereira, R., & Tenkanen, H. (2022). r5py: Rapid Realistic Routing with R5 in Python. Zenodo. https://doi.org/10.5281/zenodo.7060438
* Thanks to C2SMARTER, Tier-1 UTC for funding the original project.

## License

MIT
