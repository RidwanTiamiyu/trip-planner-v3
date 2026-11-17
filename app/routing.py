"""Routing layer: wraps r5py 1.x and keeps all R5 calls in one place."""
from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import numpy as np
import r5py
from shapely.geometry import Point

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- config
ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
OSM_PATH = DATA_DIR / os.environ.get("OSM_FILE", "durham.osm.pbf")
GTFS_PATH = DATA_DIR / os.environ.get("GTFS_FILE", "gtfs.zip")
DEM_PATH = DATA_DIR / os.environ.get("DEM_FILE", "dem.tif")
# If true and the DEM exists, R5 itself uses elevation for walk/bike costs.
USE_DEM_FOR_ROUTING = os.environ.get("USE_DEM_FOR_ROUTING", "0") == "1"

METERS_TO_MILES = 0.000621371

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
    return DEM_PATH.exists()


def load_network() -> r5py.TransportNetwork:
    for p in (OSM_PATH, GTFS_PATH):
        if not p.exists():
            raise FileNotFoundError(f"Missing data file: {p}")
    kwargs = {}
    if USE_DEM_FOR_ROUTING and dem_available():
        kwargs["elevation_model"] = DEM_PATH
        log.info("R5 will use DEM for walk/bike costs: %s", DEM_PATH)
    log.info("Building transport network from %s + %s", OSM_PATH, GTFS_PATH)
    return r5py.TransportNetwork(OSM_PATH, [GTFS_PATH], **kwargs)


def _points(lat_lon_origin, lat_lon_dest):
    o = gpd.GeoDataFrame([{"id": "origin", "geometry": Point(lat_lon_origin[1], lat_lon_origin[0])}], crs="EPSG:4326")
    d = gpd.GeoDataFrame([{"id": "destination", "geometry": Point(lat_lon_dest[1], lat_lon_dest[0])}], crs="EPSG:4326")
    return o, d


def itineraries(network, origin, destination, ui_mode: str, departure: datetime) -> gpd.GeoDataFrame:
    """One DetailedItineraries call. Returns a GeoDataFrame with columns
    option, segment, transport_mode, departure_time, distance, travel_time, wait_time, route_id, geometry."""
    transport_modes, access_modes, egress_modes = UI_MODES[ui_mode]
    o, d = _points(origin, destination)
    df = r5py.DetailedItineraries(
        network,
        origins=o,
        destinations=d,
        departure=departure,
        transport_modes=transport_modes,
        access_modes=access_modes,
        egress_modes=egress_modes,
    )
    if df.empty:
        raise ValueError(f"No {ui_mode.replace('_', ' + ').title()} route found. "
                         "For transit, check that the departure date is inside the GTFS feed's validity window.")
    return gpd.GeoDataFrame(df)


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
