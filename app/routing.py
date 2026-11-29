"""Routing layer: wraps r5py 1.x and keeps all R5 calls in one place."""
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
import r5py
from shapely.geometry import Point

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- config
ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
# deploy/refresh-osm.sh drops a newer road extract in durham_latest.osm.pbf (untracked); prefer it
_osm_default = "durham_latest.osm.pbf" if (DATA_DIR / "durham_latest.osm.pbf").exists() else "durham.osm.pbf"
OSM_PATH = DATA_DIR / os.environ.get("OSM_FILE", _osm_default)
# deploy/refresh-gtfs.sh drops a newer feed in gtfs_latest.zip (untracked); prefer it over the committed one
_gtfs_default = "gtfs_latest.zip" if (DATA_DIR / "gtfs_latest.zip").exists() else "gtfs.zip"
GTFS_PATH = DATA_DIR / os.environ.get("GTFS_FILE", _gtfs_default)
DEM_PATH = DATA_DIR / os.environ.get("DEM_FILE", "dem.tif")
# extra elevation tiles (e.g. dem_north.tif from deploy/fetch-dem.sh) are picked up automatically
DEM_PATHS = sorted(p for p in DATA_DIR.glob("dem*.tif"))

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
# R5 also enumerates "nearly as good" bus paths (default 5 min of slack). We only show the best one, and turning
# the slack off makes bus queries 2-4x faster in Durham tests with the same or better answers.
SUBOPTIMAL_MINUTES = int(os.environ.get("R5_SUBOPTIMAL_MINUTES", "0"))
# ...but "least waiting" / "least walking" benefit from those near-misses (e.g. a route 5 min slower with 1 km
# less walking), so for those preferences we run a second, wider search and merge the options.
WIDE_SUBOPTIMAL_MINUTES = int(os.environ.get("R5_WIDE_SUBOPTIMAL_MINUTES", "5"))
_LOCAL = threading.local()

_orig_task_init = r5py.r5.regional_task.RegionalTask.__init__


def _task_init(self, *args, **kwargs):
    _orig_task_init(self, *args, **kwargs)
    self._regional_task.suboptimalMinutes = getattr(_LOCAL, "suboptimal", SUBOPTIMAL_MINUTES)


r5py.r5.regional_task.RegionalTask.__init__ = _task_init

# r5py's TripPlanner searches for bus stops up to a fixed 1 hour of walking/biking from each end and ignores
# max_time_walking. Let a call narrow that per thread (used by the "least walking" search).
from r5py.r5 import trip_planner as _tp  # noqa: E402

_orig_tp_init = _tp.TripPlanner.__init__


def _tp_init(self, *args, **kwargs):
    _orig_tp_init(self, *args, **kwargs)
    limit = getattr(_LOCAL, "max_access", None)
    if limit is not None:
        self.MAX_ACCESS_TIME = self.MAX_EGRESS_TIME = limit


_tp.TripPlanner.__init__ = _tp_init

MODE = r5py.TransportMode
UI_MODES = {
    # ui value : (transport_modes, access_modes, egress_modes)
    "TRANSIT_WALK": ([MODE.TRANSIT], [MODE.WALK], [MODE.WALK]),
    "TRANSIT_BIKE": ([MODE.TRANSIT, MODE.BICYCLE], [MODE.BICYCLE], [MODE.BICYCLE]),
    "CAR": ([MODE.CAR], [], []),
    "BICYCLE": ([MODE.BICYCLE], [], []),
    "WALK": ([MODE.WALK], [], []),
    "SHARED_RIDE": ([MODE.CAR], [], []),
}
TRANSIT_SEGMENT_MODES = {MODE.BUS, MODE.RAIL, MODE.TRAM, MODE.SUBWAY, MODE.FERRY, MODE.TRANSIT}


def dem_available() -> bool:
    return bool(DEM_PATHS)


def load_network() -> r5py.TransportNetwork:
    for p in (OSM_PATH, GTFS_PATH):
        if not p.exists():
            raise FileNotFoundError(f"Missing data file: {p}")
    kwargs = {}
    if USE_DEM_FOR_ROUTING and DEM_PATH.exists():
        kwargs["elevation_model"] = DEM_PATH
        log.info("R5 will use DEM for walk/bike costs: %s", DEM_PATH)
    log.info("Building transport network from %s + %s", OSM_PATH, GTFS_PATH)
    return r5py.TransportNetwork(OSM_PATH, [GTFS_PATH], **kwargs)


def _points(lat_lon_origin, lat_lon_dest):
    o = gpd.GeoDataFrame([{"id": "origin", "geometry": Point(lat_lon_origin[1], lat_lon_origin[0])}], crs="EPSG:4326")
    d = gpd.GeoDataFrame([{"id": "destination", "geometry": Point(lat_lon_dest[1], lat_lon_dest[0])}], crs="EPSG:4326")
    return o, d


_CACHE: OrderedDict = OrderedDict()
_CACHE_LOCK = threading.Lock()
CACHE_SIZE = 256


def itineraries(network, origin, destination, ui_mode: str, departure: datetime, wide: bool = False,
                max_access_min: int | None = None) -> gpd.GeoDataFrame:
    """One DetailedItineraries call (memoised). Returns a GeoDataFrame with columns
    option, segment, transport_mode, departure_time, distance, travel_time, wait_time, route_id, geometry.

    Results are cached by (stops, mode, departure): changing the bus preference, switching between
    Compare all and a single mode, or re-planning the same trip doesn't ask R5 again.
    Ride-hail shares the driving route."""
    key = (tuple(origin), tuple(destination), "CAR" if ui_mode == "SHARED_RIDE" else ui_mode, departure, wide, max_access_min)
    with _CACHE_LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    transport_modes, access_modes, egress_modes = UI_MODES[ui_mode]
    o, d = _points(origin, destination)
    _LOCAL.suboptimal = WIDE_SUBOPTIMAL_MINUTES if wide else SUBOPTIMAL_MINUTES
    # cap the walk/bike to and from the bus, to find routes with less walking/biking
    _LOCAL.max_access = timedelta(minutes=max_access_min) if max_access_min else None
    df = gpd.GeoDataFrame(r5py.DetailedItineraries(
        network,
        origins=o,
        destinations=d,
        departure=departure,
        transport_modes=transport_modes,
        access_modes=access_modes,
        egress_modes=egress_modes,
        speed_walking=WALK_SPEED_KMH,
        speed_cycling=BIKE_SPEED_KMH,
    ))  # may be empty: callers turn that into a friendly message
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
