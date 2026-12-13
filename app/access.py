"""'What can I reach?': the area you can get to from one spot within N minutes, and the everyday places
inside it (hospitals, grocery stores, pharmacies, schools, parks, libraries).

One R5 travel time surface per request (engine.reach: minutes to every ~120 m square of a map grid),
then: the reach area is traced from the grid, and each place's time is read from the square it sits in.
Times are the median over a 10-minute departure window, so they are typical, not best-case.
"""
from __future__ import annotations

import csv
import math
import threading
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from affine import Affine
from rasterio import features
from shapely.geometry import MultiPolygon, Polygon, shape
from shapely.ops import transform, unary_union

import routing

# (key, label in the UI, map colour)
CATEGORIES = [
    ("hospital", "Hospital (ER)", "#dc2626"),
    ("urgent_care", "Urgent care", "#f97316"),
    ("grocery", "Grocery store", "#16a34a"),
    ("pharmacy", "Pharmacy", "#7c3aed"),
    ("school", "School", "#2563eb"),
    ("park", "Park", "#65a30d"),
    ("library", "Library", "#a16207"),
]
CAT_LABEL = {k: lbl for k, lbl, _ in CATEGORIES}
CAT_COLOR = {k: c for k, _, c in CATEGORIES}
# checkboxes in the UI -> categories
GROUPS = [
    ("health", "Hospitals & urgent care", ["hospital", "urgent_care"]),
    ("grocery", "Grocery stores", ["grocery"]),
    ("pharmacy", "Pharmacies", ["pharmacy"]),
    ("school", "Schools", ["school"]),
    ("park", "Parks", ["park"]),
    ("library", "Libraries", ["library"]),
]
GROUP_CATS = {g: cats for g, _, cats in GROUPS}
ZOOM = 10                  # grid squares of ~120 m in Durham
BAND_STEP = 15             # shade the reach area in 15-minute rings
PLACES_PATH = routing.DATA_DIR / "places.csv"


def _px(lat: float, lon: float, zoom: int = ZOOM) -> tuple[float, float]:
    """Web Mercator pixel coordinates (the grid R5 uses)."""
    n = 256 * 2 ** zoom
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def _lonlat(x, y, zoom: int = ZOOM):
    n = 256 * 2 ** zoom
    lon = np.asarray(x) / n * 360 - 180
    lat = np.degrees(np.arctan(np.sinh(np.pi - np.asarray(y) / n * 2 * np.pi)))
    return lon, lat


def load_places(path: Path = PLACES_PATH) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["lat"], r["lon"] = float(r["lat"]), float(r["lon"])
        r["px"], r["py"] = _px(r["lat"], r["lon"])
    return rows


PLACES = load_places()


def departure_for(when: str) -> datetime:
    """'now', 'weekday_am' (next weekday 8 am) or 'saturday' (next Saturday noon), Durham time."""
    now = routing.local_now()
    if when == "weekday_am":
        d = now.replace(hour=8, minute=0) + timedelta(days=1)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        return d
    if when == "saturday":
        d = now.replace(hour=12, minute=0) + timedelta(days=(5 - now.weekday()) % 7 or 7)
        return d
    return now


def _grid_array(grid: dict) -> np.ndarray:
    a = np.array([np.nan if v is None else v for v in grid["minutes"]], dtype=float)
    return a.reshape(grid["height"], grid["width"])


def bands(grid: dict, minutes: int) -> list[dict]:
    """Reach area as rings: [{"minutes": 15, "polygon": shapely geom (lon/lat)}, ...] from inside out."""
    arr = _grid_array(grid)
    to_ll = Affine(1, 0, grid["west"], 0, 1, grid["north"])
    cuts = [m for m in range(BAND_STEP, minutes + 1, BAND_STEP)] or [minutes]
    if cuts[-1] != minutes:
        cuts.append(minutes)
    out = []
    for cut in cuts:
        mask = np.nan_to_num(arr, nan=1e9) <= cut
        if not mask.any():
            continue
        polys = [shape(geom) for geom, val in features.shapes(mask.astype(np.uint8), mask=mask, transform=to_ll) if val]
        merged = unary_union(polys)
        ll = transform(lambda x, y, z=None: _lonlat(x, y, grid["zoom"]), merged)
        # smooth the square-cell staircase a little and drop tiny specks
        sm = ll.buffer(0.0007, join_style=1).buffer(-0.0007, join_style=1).simplify(0.0003)
        out.append({"minutes": cut, "polygon": sm})
    return out


def sq_miles(geom) -> float:
    if geom.is_empty:
        return 0.0
    lat0 = geom.centroid.y
    km2 = geom.area * 111.32 ** 2 * math.cos(math.radians(lat0))
    return km2 / 2.58999


def places_within(grid: dict, minutes: int, groups: list[str]) -> list[dict]:
    """Places in the chosen groups reachable within `minutes`, nearest first."""
    cats = {c for g in groups for c in GROUP_CATS.get(g, [])}
    arr = _grid_array(grid)
    h, w = arr.shape
    found = []
    for p in PLACES:
        if p["category"] not in cats:
            continue
        col, row = int(p["px"]) - grid["west"], int(p["py"]) - grid["north"]
        if not (0 <= col < w and 0 <= row < h):
            continue
        t = arr[row, col]
        if not np.isnan(t) and t <= minutes:
            found.append({**{k: p[k] for k in ("category", "name", "lat", "lon")}, "minutes": int(t)})
    found.sort(key=lambda r: (r["minutes"], r["name"]))
    return found


def polygon_rings(geom) -> list[list[list[list[float]]]]:
    """Leaflet-ready rings: one entry per polygon, [outer, *holes], each a list of [lat, lon]."""
    polys = list(geom.geoms) if isinstance(geom, MultiPolygon) else [geom] if isinstance(geom, Polygon) else []
    out = []
    for p in polys:
        if p.is_empty:
            continue
        rings = [p.exterior] + list(p.interiors)
        out.append([[[round(y, 5), round(x, 5)] for x, y in r.coords] for r in rings])
    return out


_CACHE: OrderedDict = OrderedDict()
_LOCK = threading.Lock()


def reach(network, origin, mode: str, departure: datetime, minutes: int) -> dict:
    """Grid for one request, cached (same spot, mode, time and limit come straight back)."""
    key = (round(origin[0], 5), round(origin[1], 5), mode, departure.replace(second=0, microsecond=0), minutes)
    with _LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    grid = network.reach(origin, mode, departure, minutes, ZOOM)
    with _LOCK:
        _CACHE[key] = grid
        while len(_CACHE) > 32:
            _CACHE.popitem(last=False)
    return grid
