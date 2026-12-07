"""R5 through r5py 1.x (R5 v7.5.1): the original engine, kept so the two can be compared
(ROUTING_ENGINE=r5py). Moved here unchanged from routing.py, plus transport modes as plain names."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta
from pathlib import Path

import geopandas as gpd
import r5py
from r5py.r5 import trip_planner as _tp
from shapely.geometry import Point

_LOCAL = threading.local()
SUBOPTIMAL_MINUTES = 0
WIDE_SUBOPTIMAL_MINUTES = 5

_orig_task_init = r5py.r5.regional_task.RegionalTask.__init__


def _task_init(self, *args, **kwargs):
    _orig_task_init(self, *args, **kwargs)
    self._regional_task.suboptimalMinutes = getattr(_LOCAL, "suboptimal", SUBOPTIMAL_MINUTES)


r5py.r5.regional_task.RegionalTask.__init__ = _task_init

# r5py's TripPlanner searches for bus stops up to a fixed 1 hour of walking/biking from each end and ignores
# max_time_walking. Let a call narrow that per thread (used by the "least walking" search).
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
}


def _points(lat_lon_origin, lat_lon_dest):
    o = gpd.GeoDataFrame([{"id": "origin", "geometry": Point(lat_lon_origin[1], lat_lon_origin[0])}], crs="EPSG:4326")
    d = gpd.GeoDataFrame([{"id": "destination", "geometry": Point(lat_lon_dest[1], lat_lon_dest[0])}], crs="EPSG:4326")
    return o, d


class Engine:
    name = "r5py 1.1 (R5 v7.5.1)"

    def __init__(self, osm: Path, gtfs: list[Path], dem: Path | None = None, cache_dir=None,
                 walk_kmh: float = 4.8, bike_kmh: float = 16.0):
        kwargs = {"elevation_model": dem} if dem else {}
        self._network = r5py.TransportNetwork(osm, gtfs, **kwargs)
        self.walk_kmh, self.bike_kmh = walk_kmh, bike_kmh

    def itineraries(self, origin, destination, ui_mode: str, departure: datetime, wide: bool = False,
                    max_access_min: int | None = None, fastest: bool = False) -> gpd.GeoDataFrame:
        transport_modes, access_modes, egress_modes = UI_MODES[ui_mode]
        o, d = _points(origin, destination)
        _LOCAL.suboptimal = WIDE_SUBOPTIMAL_MINUTES if wide else SUBOPTIMAL_MINUTES
        # cap the walk/bike to and from the bus, to find routes with less walking/biking
        _LOCAL.max_access = timedelta(minutes=max_access_min) if max_access_min else None
        df = gpd.GeoDataFrame(r5py.DetailedItineraries(
            self._network,
            origins=o,
            destinations=d,
            departure=departure,
            transport_modes=transport_modes,
            access_modes=access_modes,
            egress_modes=egress_modes,
            speed_walking=self.walk_kmh,
            speed_cycling=self.bike_kmh,
        ))  # may be empty: callers turn that into a friendly message
        if not df.empty:
            df["transport_mode"] = df["transport_mode"].map(lambda m: getattr(m, "name", m))
        return df
