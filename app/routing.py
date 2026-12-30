"""Routing layer: keeps all R5 calls in one place, behind one of two interchangeable engines.

ROUTING_ENGINE=r5r (default): r5r 2.5's Java core on R5 v7.6, driven from Python (engine_r5r.py); no R needed.
ROUTING_ENGINE=r5py: the original r5py 1.x path (engine_r5py.py), kept for side-by-side comparison."""
from __future__ import annotations

import logging
import os
import threading
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import geopandas as gpd
import numpy as np

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- config
ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
# deploy/refresh-osm.sh drops a newer road extract in durham_latest.osm.pbf (untracked); prefer it
_osm_default = "durham_latest.osm.pbf" if (DATA_DIR / "durham_latest.osm.pbf").exists() else "durham.osm.pbf"
OSM_PATH = DATA_DIR / os.environ.get("OSM_FILE", _osm_default)
# Bus schedules (GTFS), one file per agency serving the coverage box. "file" is the stem in data/: git holds
# <file>.zip, and the monthly refresh (deploy/refresh-gtfs.sh -> scripts/refresh_gtfs.py) saves newer copies as
# <file>_latest.zip (untracked), which the app prefers. "urls" are tried in order: the agency's own link, then
# NCDOT's state GTFS portal (on Dec 30, 2026 its links still served 2025 schedules). Fares: full adult, per trip, USD.
FEEDS = [
    {"agency": "GoDurham", "file": "gtfs", "fare": 0.0,  # fare-free since 2020
     "urls": ["https://godurham.rideralerts.com/InfoPoint/GTFS-Zip.ashx",
              "https://gtfs.transitportal.org/CurrentGTFS/GoDurham_211/GoDurham.zip"]},
    # $2.50 full fare, two transfers within two hours included (gotriangle.org/fare-faqs, Dec 2026)
    # "join": routes whose back-to-back trips are one bus loop R5 should let riders stay on (scripts/clean_gtfs.py):
    # the RDU Shuttle runs RTC -> Terminal 1 and Terminal 1 -> Terminal 2 -> RTC as two trips.
    {"agency": "GoTriangle", "file": "gtfs_gotriangle", "fare": float(os.environ.get("GOTRIANGLE_FARE", "2.50")),
     "join": ["RDU"],
     "urls": ["https://gotriangle.org/gtfs",
              "https://gtfs.transitportal.org/CurrentGTFS/GoTriangle_239/GoTriangle.zip"]},
    {"agency": "Chapel Hill Transit", "file": "gtfs_chapelhill", "fare": 0.0,  # fare-free since 2002
     "urls": ["http://mychtransit.org/gtfs",
              "https://gtfs.transitportal.org/CurrentGTFS/Chapel%20Hill%20Transit_205/ChapelHillTransit.zip"]},
]


def _feed_end(path: Path) -> str:
    """Last service date in a GTFS zip (YYYYMMDD), '' if unreadable."""
    import csv
    import io
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            dates = []
            if "calendar.txt" in z.namelist():
                dates += [r["end_date"] for r in csv.DictReader(io.TextIOWrapper(z.open("calendar.txt"), "utf-8-sig"))]
            if "calendar_dates.txt" in z.namelist():
                dates += [r["date"] for r in csv.DictReader(io.TextIOWrapper(z.open("calendar_dates.txt"), "utf-8-sig"))]
        return max(dates) if dates else ""
    except Exception:
        return ""


def feed_path(feed: dict) -> Path:
    """The refreshed copy (<file>_latest.zip) unless the one in git runs later (e.g. git got a newer schedule)."""
    latest, committed = DATA_DIR / f"{feed['file']}_latest.zip", DATA_DIR / f"{feed['file']}.zip"
    if not latest.exists():
        return committed
    if committed.exists() and _feed_end(committed) > _feed_end(latest):
        return committed
    return latest


GTFS_PATHS = [feed_path(f) for f in FEEDS]
if os.environ.get("GTFS_FILE"):  # old setting: use this one file only (e.g. a test feed)
    GTFS_PATHS = [DATA_DIR / os.environ["GTFS_FILE"]]
GTFS_PATH = GTFS_PATHS[0]  # GoDurham
AGENCIES = [f["agency"] for f in FEEDS] if not os.environ.get("GTFS_FILE") else ["GoDurham"]


def agency_list(names=None) -> str:
    """'GoDurham, GoTriangle and Chapel Hill Transit'"""
    names = list(names if names is not None else AGENCIES)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
# Elevation: one joined file, data/elevation.tif (made by deploy/fetch-dem.sh), when it exists;
# otherwise the committed data/dem.tif, which only covers south Durham.
ELEVATION_PATH = DATA_DIR / "elevation.tif"
DEM_PATH = DATA_DIR / os.environ.get("DEM_FILE", "elevation.tif" if ELEVATION_PATH.exists() else "dem.tif")
# extra elevation tiles (e.g. dem_north.tif from deploy/fetch-dem.sh) are picked up automatically
DEM_PATHS = [ELEVATION_PATH] if ELEVATION_PATH.exists() else sorted(p for p in DATA_DIR.glob("dem*.tif"))

# area the OSM extract covers (scripts/crop_osm.py): min_lon, min_lat, max_lon, max_lat
BBOX = tuple(float(v) for v in os.environ.get("COVERAGE_BBOX", "-79.10,35.80,-78.70,36.20").split(","))
LOCAL_TZ = ZoneInfo(os.environ.get("LOCAL_TZ", "America/New_York"))


def local_now() -> datetime:
    """Wall-clock time in Durham, as a naive datetime (what R5 and the GTFS feed expect).
    The server itself runs on UTC, so plain datetime.now() would be 5 hours off."""
    return datetime.now(LOCAL_TZ).replace(tzinfo=None, second=0, microsecond=0)


def in_coverage(lat: float, lon: float) -> bool:
    min_lon, min_lat, max_lon, max_lat = BBOX
    return min_lat <= lat <= max_lat and min_lon <= lon <= max_lon
# If true and the DEM exists, R5 itself uses elevation for walk/bike costs.
USE_DEM_FOR_ROUTING = os.environ.get("USE_DEM_FOR_ROUTING", "0") == "1"

METERS_TO_MILES = 0.000621371
# 4.8 km/h = 3 mph, a common planning value (r5py's default 3.6 km/h made every bus trip's walk ~30% longer)
WALK_SPEED_KMH = float(os.environ.get("WALK_SPEED_KMH", "4.8"))
BIKE_SPEED_KMH = float(os.environ.get("BIKE_SPEED_KMH", "16"))  # ~10 mph, a typical commuting pace
ENGINE = os.environ.get("ROUTING_ENGINE", "r5r").strip().lower()
UI_MODES = ("TRANSIT_WALK", "TRANSIT_BIKE", "CAR", "BICYCLE", "WALK", "SHARED_RIDE")
# segment modes that ride a vehicle on a schedule (both engines report modes as plain names)
TRANSIT_SEGMENT_MODES = {"BUS", "RAIL", "TRAM", "SUBWAY", "FERRY", "TRANSIT", "CABLE_CAR", "GONDOLA", "FUNICULAR", "AIR"}
# "Least waiting" / "least walking" also ask for "nearly as good" bus paths (5 min of slack) and merge them in.


def dem_available() -> bool:
    return bool(DEM_PATHS)


def load_network():
    """The routing engine with the Durham network loaded. Same .itineraries() interface either way."""
    for p in (OSM_PATH, *GTFS_PATHS):
        if not p.exists():
            raise FileNotFoundError(f"Missing data file: {p}")
    dem = DEM_PATH if USE_DEM_FOR_ROUTING and DEM_PATH.exists() else None
    if dem:
        log.info("R5 will use DEM for walk/bike costs: %s", dem)
    if ENGINE == "r5py":
        import engine_r5py as engine
    else:
        import engine_r5r as engine
    log.info("Routing engine %s: building transport network from %s + %s", engine.Engine.name, OSM_PATH,
             ", ".join(p.name for p in GTFS_PATHS))
    return engine.Engine(OSM_PATH, GTFS_PATHS, dem, cache_dir=DATA_DIR / "r5r",
                         walk_kmh=WALK_SPEED_KMH, bike_kmh=BIKE_SPEED_KMH)


_CACHE: OrderedDict = OrderedDict()
_CACHE_LOCK = threading.Lock()
CACHE_SIZE = 256


def itineraries(network, origin, destination, ui_mode: str, departure: datetime, wide: bool = False,
                max_access_min: int | None = None, fastest: bool = False) -> gpd.GeoDataFrame:
    """One itinerary search (memoised). Returns a GeoDataFrame with columns
    option, segment, transport_mode, departure_time, distance, travel_time, wait_time, route_id, geometry.

    fastest=True asks only for the fastest bus trip, which the r5r engine answers with RAPTOR (much faster);
    preferences that compare options (fewest transfers, least waiting/walking) ask for alternatives.
    Results are cached by (stops, mode, departure, search): changing the bus preference, switching between
    Compare all and a single mode, or re-planning the same trip doesn't ask R5 again.
    Ride-hail shares the driving route."""
    mode = "CAR" if ui_mode == "SHARED_RIDE" else ui_mode
    fastest = fastest and mode.startswith("TRANSIT")
    key = (tuple(origin), tuple(destination), mode, departure, wide, max_access_min, fastest)
    with _CACHE_LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    df = network.itineraries(origin, destination, mode, departure, wide=wide,
                             max_access_min=max_access_min, fastest=fastest)
    with _CACHE_LOCK:
        _CACHE[key] = df
        while len(_CACHE) > CACHE_SIZE:
            _CACHE.popitem(last=False)
    return df


def summarize_transit_options(df: gpd.GeoDataFrame):
    """Per-option totals used to pick the best option. Vectorized, no per-group apply."""
    df = df.copy()
    df["is_transit"] = df["transport_mode"].isin(TRANSIT_SEGMENT_MODES)
    df["total_time"] = df["travel_time"] + df["wait_time"]
    grouped = df.groupby("option").agg(
        total_time=("total_time", "sum"),
        wait_time=("wait_time", "sum"),
        distance=("distance", "sum"),
        num_rides=("is_transit", "sum"),
    )
    nontransit = df[~df["is_transit"]].groupby("option").agg(
        walking_biking_distance=("distance", "sum"),
        walking_biking_time=("travel_time", "sum"),
    )
    grouped = grouped.join(nontransit).fillna({"walking_biking_distance": 0})
    grouped["num_transfers"] = (grouped["num_rides"] - 1).clip(lower=0)
    return grouped.reset_index()


CRITERIA_COLUMN = {
    "total_time": "total_time",
    "transfers": "num_transfers",
    "wait_time": "wait_time",
    "walking_biking_distance": "walking_biking_distance",
}


def best_option(summary, criteria: str):
    col = CRITERIA_COLUMN.get(criteria, "total_time")
    # the user asked for transit: prefer options that actually ride transit, if any exist
    with_transit = summary[summary["num_rides"] > 0]
    if not with_transit.empty:
        summary = with_transit
    # tie-break on total time so e.g. "fewest transfers" still prefers the faster of equals
    return summary.sort_values([col, "total_time"]).iloc[0]


def shared_ride_adjustment(rng=np.random.default_rng()):
    """Simulated TNC wait + detour, minutes. Same distributions as the original app."""
    wait = float(np.clip(rng.normal(8, 3), 1, 15))
    extra = float(np.clip(rng.exponential(2), 1, 8))
    return wait, extra


def fare(base_fare, cost_per_mile, cost_per_minute, service_fee, distance_miles, duration_minutes, additional_fees=0.0):
    return base_fare + cost_per_mile * distance_miles + cost_per_minute * duration_minutes + service_fee + additional_fees
