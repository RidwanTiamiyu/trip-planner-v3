"""'What can I reach?': the area you can get to from one spot within N minutes, and the everyday places
inside it (hospitals, grocery stores, pharmacies, schools, parks, libraries).

One R5 travel time surface per spot + mode (engine.reach: minutes to every ~120 m square of a map grid),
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
import shapely
from shapely.geometry import MultiPolygon, Polygon, shape

import routing

# (key, label in the UI, colour, map icon)
CATEGORIES = [
    ("hospital", "Hospital (ER)", "#dc2626", "🏥"),
    ("urgent_care", "Urgent care", "#ea580c", "🩺"),
    ("grocery", "Grocery store", "#16a34a", "🛒"),
    ("pharmacy", "Pharmacy", "#7c3aed", "💊"),
    ("school", "School", "#ca8a04", "🏫"),
    ("park", "Park", "#0d9488", "🌳"),
    ("library", "Library", "#92400e", "📚"),
]
CAT_LABEL = {k: lbl for k, lbl, _, _ in CATEGORIES}
CAT_COLOR = {k: c for k, _, c, _ in CATEGORIES}
CAT_ICON = {k: i for k, _, _, i in CATEGORIES}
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
MAX_MINUTES = 60           # one search covers the longest choice; 15/30/45 are read from it
STREET_ONLY = {"WALK", "BICYCLE", "CAR"}  # no timetable involved: same answer at any departure time
# Durham's places (always used by the Durham access map); REGION=nc uses the statewide list for this tab
DURHAM_PLACES_PATH = routing.DATA_DIR / "places.csv"
_nc_places = routing.NC_DIR / "places.csv"
PLACES_PATH = _nc_places if routing.REGION == "nc" and _nc_places.exists() else DURHAM_PLACES_PATH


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
_PX = np.array([p["px"] for p in PLACES], dtype=np.float64)  # map-grid position at ZOOM
_PY = np.array([p["py"] for p in PLACES], dtype=np.float64)
_PCAT = np.array([p["category"] for p in PLACES])


def departure_for(when: str) -> datetime:
    """'now' (rounded down to 5 minutes, so repeat clicks reuse the answer), 'weekday_am' (next weekday
    8 am) or 'saturday' (next Saturday noon), Durham time."""
    now = routing.local_now().replace(second=0, microsecond=0)
    if when == "weekday_am":
        d = now.replace(hour=8, minute=0) + timedelta(days=1)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        return d
    if when == "saturday":
        return now.replace(hour=12, minute=0) + timedelta(days=(5 - now.weekday()) % 7 or 7)
    return now.replace(minute=now.minute - now.minute % 5)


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


def sq_miles(geom) -> float:
    if geom.is_empty:
        return 0.0
    lat0 = geom.centroid.y
    km2 = geom.area * 111.32 ** 2 * math.cos(math.radians(lat0))
    return km2 / 2.58999


def bands(grid: dict) -> list[dict]:
    """Reach area as rings every 15 minutes up to an hour, from inside out:
    [{"minutes": 15, "polygon": shapely geom (lon/lat), "leaflet": rings for the map, "sq_mi": area}, ...]
    Smooths the square-cell staircase in grid units first (cheap), then in lon/lat with a low-segment buffer:
    a 60-minute drive statewide (~4,800 sq mi) takes ~1 s instead of ~11."""
    arr, z = grid["minutes"], grid["zoom"]
    to_px = Affine(1, 0, grid["west"], 0, 1, grid["north"])
    cell = 360 / (256 * 2 ** z)  # one grid square, in degrees of longitude

    def to_lonlat(xy):
        lon, lat = _lonlat(xy[:, 0], xy[:, 1], z)
        return np.column_stack([lon, lat])
    out = []
    for cut in range(BAND_STEP, MAX_MINUTES + 1, BAND_STEP):
        mask = arr <= cut
        if not mask.any():
            continue
        parts = []
        for geom, val in features.shapes(mask.astype(np.uint8), mask=mask, transform=to_px):
            if val:
                g = shape(geom).simplify(0.5)  # half a grid square
                parts.extend(g.geoms if g.geom_type == "MultiPolygon" else [g])
        ll = shapely.transform(MultiPolygon([p for p in parts if not p.is_empty]), to_lonlat)
        d = 0.5 * cell  # close gaps and drop specks smaller than about one square
        sm = ll.buffer(d, quad_segs=2, join_style=1).buffer(-d, quad_segs=2, join_style=1).simplify(0.25 * cell)
        out.append({"minutes": cut, "polygon": sm, "leaflet": polygon_rings(sm), "sq_mi": sq_miles(sm)})
    return out


def places_within(grid: dict, minutes: int, groups: list[str]) -> list[dict]:
    """Places in the chosen groups reachable within `minutes`, nearest first."""
    cats = [c for g in groups for c in GROUP_CATS.get(g, [])]
    if not PLACES or not cats:
        return []
    arr = grid["minutes"]
    h, w = arr.shape
    scale = 2 ** (ZOOM - grid["zoom"])  # big statewide reach maps can come back one zoom coarser
    col = np.floor(_PX / scale).astype(np.int64) - grid["west"]
    row = np.floor(_PY / scale).astype(np.int64) - grid["north"]
    inside = (col >= 0) & (col < w) & (row >= 0) & (row < h) & np.isin(_PCAT, cats)
    t = np.full(len(PLACES), 255, dtype=np.int64)
    t[inside] = arr[row[inside], col[inside]]
    found = [{**{k: PLACES[i][k] for k in ("category", "name", "lat", "lon")}, "minutes": int(t[i]), "idx": int(i)}
             for i in np.flatnonzero(t <= minutes)]
    found.sort(key=lambda r: (r["minutes"], r["name"]))
    return found


_CACHE: OrderedDict = OrderedDict()
_LOCK = threading.Lock()
CACHE_SIZE = 48


def reach(network, origin, mode: str, departure: datetime) -> dict:
    """{"grid", "rings"} for one spot and mode (and departure time, for bus modes), worked out once for
    the full hour and kept, so switching between 15/30/45/60 minutes or the place types is instant, and
    walk/bike/car answers are shared across departure times."""
    when = None if mode in STREET_ONLY else departure.strftime("%Y-%m-%d %H:%M")
    key = (round(origin[0], 4), round(origin[1], 4), mode, when)
    with _LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    grid = network.reach(origin, mode, departure, MAX_MINUTES, ZOOM)
    result = {"grid": grid, "rings": bands(grid)}
    with _LOCK:
        _CACHE[key] = result
        while len(_CACHE) > CACHE_SIZE:
            _CACHE.popitem(last=False)
    return result
