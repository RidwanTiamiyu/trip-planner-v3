"""Durham access map: minutes from every ~250 m block of the coverage area to each everyday place in
places.csv, worked out ahead of time ("precomputed") for each way of getting around, so the county-wide map
loads instantly.

* Built in a background thread after the app starts, in slices of about 1.5 s, so live trip searches only
  wait a moment while it runs. Saved in data/heatmap/; rebuilt by itself when the street map, bus schedule,
  hill data, place list or settings change (for example after the monthly bus-schedule refresh).
* Same R5 settings as the Access tab: a block's time to a place here matches clicking that block there.
* Driving is worked out from each place outward (546 searches instead of 22,000; one-way streets make the
  two directions differ by under 2 minutes for 90% of pairs in our test). Everything else runs block -> place.
"""
import base64
import hashlib
import io
import json
import logging
import os
import struct
import tempfile
import threading
import time
import zlib
from datetime import datetime
from pathlib import Path

import numpy as np

import access
import routing

log = logging.getLogger("trip-planner")

VERSION = 1
ZOOM = 9                 # web-map squares of ~247 m in Durham: the "blocks"
SNAP_RADIUS_M = 250      # blocks with no street this close to their centre are left blank
MAX_MIN = 60
CUTS = (15, 30, 45, 60)
NONE = 255               # "not reachable within MAX_MIN"
# statewide runs build their own copy (same Durham blocks, bigger street network), so switching back and
# forth between REGION=durham and nc never throws away the other one
OUT_DIR = routing.DATA_DIR / ("heatmap-nc" if routing.REGION == "nc" else "heatmap")
THREADS = int(os.environ.get("HEATMAP_THREADS", max(1, (os.cpu_count() or 2) - 1)))  # leave a core for visitors
SLICE_S = 1.5            # aim for searches of about this long, then let live requests in
PAUSE_S = 0.05

# (key, label, R5 mode, departure choice or None, direction)
COMBOS = [
    ("bus_weekday", "Bus + walk, weekday 8 AM", "TRANSIT_WALK", "weekday_am", "forward"),
    ("bus_saturday", "Bus + walk, Saturday noon", "TRANSIT_WALK", "saturday", "forward"),
    ("walk", "Walk", "WALK", None, "forward"),
    ("bike", "Bike", "BICYCLE", None, "forward"),
    ("drive", "Drive (no traffic)", "CAR", None, "reverse"),
]
COMBO_LABEL = {c[0]: c[1] for c in COMBOS}
COMBO_PHRASE = {"bus_weekday": "by bus + walk, weekday 8 AM", "bus_saturday": "by bus + walk, Saturday noon",
                "walk": "on foot", "bike": "by bike", "drive": "by car (no traffic)"}
GROUPS = [
    ("hospital", "Hospitals (ER)", ["hospital"]),
    ("health", "Hospitals & urgent care", ["hospital", "urgent_care"]),
    ("grocery", "Grocery stores", ["grocery"]),
    ("pharmacy", "Pharmacies", ["pharmacy"]),
    ("school", "Schools", ["school"]),
    ("park", "Parks", ["park"]),
    ("library", "Libraries", ["library"]),
]
GROUP_LABEL = {g: lbl for g, lbl, _ in GROUPS}
GROUP_NOUN = {"hospital": "hospital with an ER", "health": "hospital or urgent care", "grocery": "grocery store",
              "pharmacy": "pharmacy", "school": "school", "park": "park", "library": "library"}

# colours: one blue ramp, darker = better access; a warm grey for "none within an hour"
BLUES = {100: "#cce3fd", 150: "#b6d5f8", 200: "#9dc8f7", 250: "#84b9f3", 300: "#6aabf1", 350: "#519ced",
         400: "#338ced", 450: "#257de0", 500: "#2370cd", 550: "#1b64be", 600: "#1757ac", 650: "#0f4a96",
         700: "#0e3d7e"}
# 5 steps of the blue ramp, checked with the dataviz palette validator (ordinal: monotone, every adjacent pair
# visibly different, lightest still 2:1 against a white map). Bins line up with the 15/30/45/60-minute marks.
RAMP5 = [250, 350, 450, 550, 700]
NONE_COLOR = "#b8b0a8"
NONE_ALPHA = 120           # "none within an hour" recedes so the blocks with access stand out
NONE_LEGEND = "rgba({},{},{},{:.2f})".format(*(int(NONE_COLOR[i:i + 2], 16) for i in (1, 3, 5)), NONE_ALPHA / 255)
MINUTE_BINS = [(5, 700), (15, 550), (30, 450), (45, 350), (60, 250)]


# Durham's own places (data/places.csv), even when the planner runs statewide (REGION=nc)
PLACES = access.load_places(access.DURHAM_PLACES_PATH)
_PCAT = np.array([p["category"] for p in PLACES])


class _State:
    def __init__(self):
        self.lock = threading.Lock()
        self.grid = None      # zoom/col0/row0/width/height + lat, lon of the kept blocks + lookup
        self.tables = {}      # combo key -> uint8 (blocks, places), NONE where not within MAX_MIN
        self.meta = {}        # combo key -> dict
        self.status = {"phase": "not started", "combo": None, "done": 0, "total": 0, "error": None}
        self.cache = {}


STATE = _State()


# ---------- grid ----------

def _grid_box() -> dict:
    w, s, e, n = routing.DURHAM_BBOX  # the access map stays Durham's, whatever REGION the planner uses
    x0, y1 = access._px(s, w, ZOOM)
    x1, y0 = access._px(n, e, ZOOM)
    col0, row0 = int(x0), int(y0)
    return {"zoom": ZOOM, "col0": col0, "row0": row0, "width": int(x1) - col0 + 1, "height": int(y1) - row0 + 1}


def _centres(box: dict):
    cols, rows = np.meshgrid(np.arange(box["width"]), np.arange(box["height"]))
    lon, lat = access._lonlat(cols.ravel() + box["col0"] + 0.5, rows.ravel() + box["row0"] + 0.5, ZOOM)
    return lat, lon


def bounds() -> list[list[float]]:
    """[[south, west], [north, east]] of the block grid, for the map overlay."""
    b = _grid_box()
    lon0, lat0 = access._lonlat(b["col0"], b["row0"], ZOOM)
    lon1, lat1 = access._lonlat(b["col0"] + b["width"], b["row0"] + b["height"], ZOOM)
    return [[float(lat1), float(lon0)], [float(lat0), float(lon1)]]


# ---------- build ----------

def _md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest() if path.exists() else "-"


def _stamp(network, uses_schedule: bool, *parts) -> str:
    """Fingerprint of everything a layer depends on. Walk/bike/drive layers ignore the bus schedule files,
    so the monthly schedule refresh only rebuilds the two bus layers (a few minutes)."""
    lines = (Path(network.folder) / "sources.txt").read_text().splitlines()
    if not uses_schedule:
        lines = [ln for ln in lines if not ln.split("|")[0].lower().endswith(".zip")]
    text = "|".join(map(str, (VERSION, ZOOM, SNAP_RADIUS_M, MAX_MIN, network.walk_ms, network.bike_ms,
                               "\n".join(lines), _md5(access.DURHAM_PLACES_PATH), *parts)))
    return hashlib.sha1(text.encode()).hexdigest()


def _load(path: Path, stamp: str):
    try:
        with np.load(path, allow_pickle=False) as z:
            if str(z["stamp"]) != stamp:
                return None
            return {k: z[k] for k in z.files}
    except Exception:
        return None


def _set_status(**kw):
    with STATE.lock:
        STATE.status.update(kw)


def _blocks(network, box: dict) -> np.ndarray:
    """Indices (row-major in the box) of blocks with a street within SNAP_RADIUS_M."""
    path = OUT_DIR / "blocks.npz"
    stamp = _stamp(network, False, "blocks")
    z = _load(path, stamp)
    if z is not None:
        return z["keep"]
    lat, lon = _centres(box)
    keep = np.flatnonzero(network.snap(lat, lon, SNAP_RADIUS_M)).astype(np.int32)
    np.savez_compressed(path, keep=keep, stamp=np.array(stamp))
    return keep


def _compute(network, combo, blat, blon):
    key, label, mode, when, direction = combo
    dep = access.departure_for(when or "weekday_am")
    plat = np.array([p["lat"] for p in PLACES])
    plon = np.array([p["lon"] for p in PLACES])
    table = np.full((len(blat), len(plat)), NONE, dtype=np.uint8)
    n_items = len(blat) if direction == "forward" else len(plat)
    started, i, size = time.time(), 0, 8
    while i < n_items:
        sl = slice(i, min(i + size, n_items))
        t = time.time()
        if direction == "forward":
            fi, ti, tt = network.matrix((blat[sl], blon[sl]), (plat, plon), mode, dep, MAX_MIN, THREADS)
            table[fi + sl.start, ti] = tt
        else:  # from each place outward to every block
            fi, ti, tt = network.matrix((plat[sl], plon[sl]), (blat, blon), mode, dep, MAX_MIN, THREADS)
            table[ti, fi + sl.start] = tt
        took = time.time() - t
        i = sl.stop
        size = int(np.clip(size * SLICE_S / max(took, 1e-3), 1, 400))  # next slice about SLICE_S long
        _set_status(done=i, total=n_items)
        time.sleep(PAUSE_S)  # let waiting trip searches take the engine
    meta = {"departure": dep.isoformat() if when else None, "built": datetime.now().isoformat(timespec="seconds"),
            "seconds": round(time.time() - started, 1), "direction": direction, "threads": THREADS}
    return table, meta


def _build_all(network):
    try:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        box = _grid_box()
        _set_status(phase="finding blocks next to streets", error=None)
        keep = _blocks(network, box)
        lat, lon = _centres(box)
        lookup = np.full(box["width"] * box["height"], -1, dtype=np.int32)
        lookup[keep] = np.arange(len(keep), dtype=np.int32)
        with STATE.lock:
            STATE.grid = {**box, "keep": keep, "lat": lat[keep], "lon": lon[keep], "lookup": lookup}
        todo = []
        for combo in COMBOS:  # pass 1: load what's already built and current
            stamp = _stamp(network, combo[2].startswith("TRANSIT"), *combo)
            z = _load(OUT_DIR / f"{combo[0]}.npz", stamp)
            if z is None:
                todo.append((combo, stamp))
                continue
            with STATE.lock:
                STATE.tables[combo[0]] = z["table"]
                STATE.meta[combo[0]] = json.loads(str(z["meta"]))
                STATE.cache.clear()
        if os.environ.get("HEATMAP", "1") == "load":  # load-only: show what's built, never compute
            todo = []
        for combo, stamp in todo:  # pass 2: work out the rest
            _set_status(phase="building", combo=combo[1], done=0, total=0)
            log.info("Access map: building %s", combo[1])
            table, meta = _compute(network, combo, lat[keep], lon[keep])
            np.savez_compressed(OUT_DIR / f"{combo[0]}.npz", table=table, meta=np.array(json.dumps(meta)),
                                stamp=np.array(stamp))
            log.info("Access map: %s done in %.0f s", combo[1], meta["seconds"])
            with STATE.lock:
                STATE.tables[combo[0]] = table
                STATE.meta[combo[0]] = meta
                STATE.cache.clear()
        _set_status(phase="ready", combo=None)
    except Exception as e:  # keep the rest of the app running
        log.exception("Access map build failed")
        _set_status(phase="failed", error=str(e))


def start(network) -> None:
    """Load or build the Durham access map in the background (call once, after the warm-up)."""
    if not hasattr(network, "matrix"):
        _set_status(phase="failed", error="the access map needs the r5r engine")
        return
    if os.environ.get("HEATMAP", "1") == "0":
        _set_status(phase="off")
        return
    threading.Thread(target=_build_all, args=(network,), daemon=True, name="access-map").start()


def status() -> dict:
    with STATE.lock:
        return {**STATE.status, "ready": [c[0] for c in COMBOS if c[0] in STATE.tables]}


# ---------- measures ----------

def _place_cols(group: str) -> np.ndarray:
    cats = dict((g, c) for g, _, c in GROUPS)[group]
    return np.flatnonzero(np.isin(_PCAT, cats))


def measures(key: str, group: str) -> dict | None:
    """Per block: minutes to the nearest place of the group (NONE if over an hour), which place, and how many
    are within 15/30/45/60 minutes."""
    with STATE.lock:
        table = STATE.tables.get(key)
        hit = STATE.cache.get(("m", key, group))
    if table is None:
        return None
    if hit is not None:
        return hit
    cols = _place_cols(group)
    sub = table[:, cols]
    arg = sub.argmin(axis=1)
    nearest = sub[np.arange(len(sub)), arg]
    out = {"nearest": nearest, "nearest_place": np.where(nearest < NONE, cols[arg], -1),
           "counts": {c: (sub <= c).sum(axis=1).astype(np.int32) for c in CUTS}}
    with STATE.lock:
        STATE.cache[("m", key, group)] = out
    return out


def _nice(x: float) -> int:
    return int(round(x)) if x < 10 else int(5 * round(x / 5)) if x < 50 else int(10 * round(x / 10))


def _count_bins(v: np.ndarray) -> list[tuple[int, int, str]]:
    """(low, high, label) bins for the non-zero counts: breaks at the 20/40/60/80th percentiles, rounded, so the
    blocks spread over the colours (fixed breaks put almost every block in one bin for parks or driving)."""
    nz = v[v > 0]
    if nz.size == 0:
        return [(1, 1, "1")]
    mx = int(nz.max())
    edges = sorted({1, *(max(1, _nice(q)) for q in np.quantile(nz, [0.2, 0.4, 0.6, 0.8]))})
    edges = [e for e in edges if e <= mx][:len(RAMP5)]
    bins = []
    for k, lo in enumerate(edges):
        last = k + 1 == len(edges)
        hi = mx if last else edges[k + 1] - 1
        bins.append((lo, hi, str(lo) if lo == hi else (f"{lo}+" if last else f"{lo}-{hi}")))
    return bins


def _hex(c: str):
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def _png(rgba: np.ndarray) -> bytes:
    """Minimal PNG writer (standard library only)."""
    h, w, _ = rgba.shape
    raw = np.hstack([np.zeros((h, 1), np.uint8), rgba.reshape(h, w * 4)]).tobytes()

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def layer(key: str, group: str, measure: str, cut: int) -> dict | None:
    """The coloured block image for the map (data URI), its legend, and a one-line summary."""
    ck = ("layer", key, group, measure, cut)
    with STATE.lock:
        hit = STATE.cache.get(ck)
        grid = STATE.grid
    if hit is not None:
        return hit
    m = measures(key, group)
    if m is None or grid is None:
        return None
    n = len(grid["keep"])
    color_idx = np.zeros(n, dtype=np.int16)  # 0 = none
    if measure == "nearest":
        v = m["nearest"]
        legend, lo = [], -1
        for k, (hi, step) in enumerate(MINUTE_BINS, start=1):
            color_idx[(v > lo) & (v <= hi)] = k
            legend.append((f"{lo + 1 if lo >= 0 else 0}-{hi} min", BLUES[step]))
            lo = hi
        legend.append(("none within an hour", NONE_LEGEND))
        colors = [NONE_COLOR] + [BLUES[s] for _, s in MINUTE_BINS]
    else:
        v = m["counts"][cut]
        bins = _count_bins(v)
        # few -> many = light -> dark, spread over the 5 checked steps
        steps = [550] if len(bins) == 1 else [RAMP5[int(round(x))] for x in np.linspace(0, len(RAMP5) - 1, len(bins))]
        legend = []
        for k, ((lo, hi, label), step) in enumerate(zip(bins, steps), start=1):
            color_idx[(v >= lo) & (v <= hi)] = k
            legend.append((label, BLUES[step]))
        legend.append((f"none within {cut} min", NONE_LEGEND))
        colors = [NONE_COLOR] + [BLUES[s] for s in steps]
    palette = np.array([(*_hex(c), NONE_ALPHA if k == 0 else 255) for k, c in enumerate(colors)], dtype=np.uint8)
    img = np.zeros((grid["height"] * grid["width"], 4), dtype=np.uint8)  # transparent: no street nearby
    img[grid["keep"]] = palette[color_idx]
    uri = "data:image/png;base64," + base64.b64encode(_png(img.reshape(grid["height"], grid["width"], 4))).decode()
    out = {"url": uri, "legend": legend, "summary": summary(key, group, measure, cut, m)}
    with STATE.lock:
        STATE.cache[ck] = out
    return out


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%" if x >= 0.01 or x == 0 else "under 1%"


def summary(key, group, measure, cut, m) -> dict:
    n = len(m["nearest"])
    noun = GROUP_NOUN[group]
    if measure == "nearest":
        v = m["nearest"]
        reach = v[v < NONE]
        return {"blocks": n, "headline": [
            (_pct((v <= 15).mean()), f"of blocks are within 15 min of a {noun}"),
            (_pct((v <= 30).mean()), "within 30 min"),
            (_pct((v == NONE).mean()), "have none within an hour"),
        ], "median": f"Typical block: {int(np.median(reach))} min to the nearest" if reach.size else ""}
    v = m["counts"][cut]
    return {"blocks": n, "headline": [
        (f"{int(np.median(v))}", f"{GROUP_LABEL[group].lower()} within {cut} min of the typical block"),
        (_pct((v == 0).mean()), "of blocks can reach none"),
    ], "median": f"Most from one block: {int(v.max())}"}


def block_at(lat: float, lon: float) -> int | None:
    """Index of the kept block containing this point, or None."""
    with STATE.lock:
        grid = STATE.grid
    if grid is None:
        return None
    x, y = access._px(lat, lon, ZOOM)
    col, row = int(x) - grid["col0"], int(y) - grid["row0"]
    if not (0 <= col < grid["width"] and 0 <= row < grid["height"]):
        return None
    k = int(grid["lookup"][row * grid["width"] + col])
    return k if k >= 0 else None


def block_card(key: str, k: int) -> list[dict]:
    """Every group's numbers for one block: nearest minutes and name, counts within 15/30/45/60."""
    rows = []
    for g, label, _ in GROUPS:
        m = measures(key, g)
        if m is None:
            return []
        t = int(m["nearest"][k])
        place = PLACES[int(m["nearest_place"][k])]["name"] if t < NONE else None
        rows.append({"group": g, "label": label, "nearest": t if t < NONE else None, "place": place,
                     "counts": {c: int(m["counts"][c][k]) for c in CUTS}})
    return rows


def block_polygon(k: int) -> list[list[float]]:
    with STATE.lock:
        grid = STATE.grid
    b = int(grid["keep"][k])
    col, row = grid["col0"] + b % grid["width"], grid["row0"] + b // grid["width"]
    (lon0, lon1), (lat0, lat1) = access._lonlat([col, col + 1], [row, row + 1], ZOOM)
    return [[float(lat0), float(lon0)], [float(lat0), float(lon1)], [float(lat1), float(lon1)], [float(lat1), float(lon0)]]


# ---------- downloads ----------

def _frame(key: str):
    import pandas as pd
    with STATE.lock:
        grid = STATE.grid
    cols = {"block_id": grid["keep"], "lat": np.round(grid["lat"], 6), "lon": np.round(grid["lon"], 6)}
    names = np.array([p["name"] for p in PLACES] + [""], dtype=object)
    for g, _, _ in GROUPS:
        m = measures(key, g)
        cols[f"{g}_nearest_min"] = pd.array(np.where(m["nearest"] == NONE, None, m["nearest"].astype(object)),
                                             dtype="Int64")  # blank when none within an hour
        cols[f"{g}_nearest_name"] = names[m["nearest_place"]]
        for c in CUTS:
            cols[f"{g}_within_{c}"] = m["counts"][c]
    return pd.DataFrame(cols)


def csv_bytes(key: str) -> bytes:
    """One row per block for one way of getting around (Excel, R, pandas)."""
    return _frame(key).to_csv(index=False).encode()


def gpkg_path() -> Path | None:
    """One GeoPackage (QGIS/ArcGIS) with a layer of block squares per way of getting around. Rebuilt when
    the data changes."""
    import geopandas as gpd
    from shapely import box as shp_box
    with STATE.lock:
        grid = STATE.grid
        keys = [c[0] for c in COMBOS if c[0] in STATE.tables]
        stamp = hashlib.sha1(json.dumps({k: STATE.meta[k]["built"] for k in keys}).encode()).hexdigest()[:12]
    if grid is None or not keys:
        return None
    path = OUT_DIR / f"durham_access_blocks_{stamp}.gpkg"
    if path.exists():
        return path
    for old in OUT_DIR.glob("durham_access_blocks_*.gpkg"):
        old.unlink(missing_ok=True)
    col = grid["col0"] + grid["keep"] % grid["width"]
    row = grid["row0"] + grid["keep"] // grid["width"]
    lon0, lat0 = access._lonlat(col, row, ZOOM)
    lon1, lat1 = access._lonlat(col + 1, row + 1, ZOOM)
    geom = shp_box(lon0, lat1, lon1, lat0)
    tmp = Path(tempfile.mkdtemp()) / "blocks.gpkg"
    for k in keys:
        gpd.GeoDataFrame(_frame(k), geometry=geom, crs="EPSG:4326").to_file(tmp, layer=k, driver="GPKG")
    tmp.replace(path)
    return path


def methods(key: str) -> dict:
    with STATE.lock:
        meta = dict(STATE.meta.get(key, {}))
        n_blocks = len(STATE.grid["keep"]) if STATE.grid else 0
    return {"meta": meta, "blocks": n_blocks, "places": len(PLACES)}
