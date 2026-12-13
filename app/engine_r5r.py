"""R5 through r5r's Java core (r5r 2.5.0 on R5 v7.6), driven from Python with JPype. No R needed.

Why: r5r 2.5 routes "fastest trip" itineraries with R5's RAPTOR instead of McRAPTOR, and builds the trips
in Java. On the same 30 Durham bus trips (docs/engine-benchmark.md) one bus search takes ~30 ms here
versus ~1.5 s through r5py, most of which is r5py turning R5's results into Python objects.

Returns the same columns routing.py has always used:
option, segment, transport_mode (str), departure_time, distance (m), travel_time, wait_time, route_id, geometry.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

import geopandas as gpd
import jpype
import jpype.imports
import numpy as np
import pandas as pd
import shapely

log = logging.getLogger(__name__)

R5_JAR_URL = "https://github.com/conveyal/r5/releases/download/v7.6/r5-v7.6-all.jar"
R5_JAR_SHA256 = "8bf56cd06964c42ff4b776977d3c39118692bdf3349dc01959d899ec20fb289e"
R5R_JAR = Path(__file__).resolve().parent / "vendor" / "r5r" / "r5r.jar"
JAVA_MEMORY = os.environ.get("R5_MAX_MEMORY", "4G")

# r5r expands TRANSIT into every vehicle type, as R does: R5 has no route whose type is "TRANSIT"
ALL_TRANSIT = "TRANSIT;TRAM;SUBWAY;RAIL;BUS;FERRY;CABLE_CAR;GONDOLA;FUNICULAR"
# ui mode: (direct, transit, access, egress). Bus searches leave out the walk-only trip (direct ""): the app
# compares with walking the whole way itself, and this way the fastest *bus* trip always comes back.
MODES = {
    "TRANSIT_WALK": ("", ALL_TRANSIT, "WALK", "WALK"),
    "TRANSIT_BIKE": ("", ALL_TRANSIT, "BICYCLE", "BICYCLE"),
    "CAR": ("CAR", "", "CAR", ""),
    "BICYCLE": ("BICYCLE", "", "BICYCLE", ""),
    "WALK": ("WALK", "", "WALK", ""),
}
TIME_WINDOW_MIN = 10       # same 10-minute departure window r5py used
MAX_TRIP_MIN = 120         # r5py's default max_time, for bus trips
MAX_STREET_MIN = 360       # walk/bike/car-only: r5py didn't cap these at 2 h (Durham walks of 2.5 h came back)
MAX_ACCESS_MIN = 60        # r5py's TripPlanner looked for stops up to 1 h away
MAX_RIDES = 3


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _r5_jar(cache_dir: Path) -> Path:
    """The R5 v7.6 jar: downloaded once (65 MB) from Conveyal's GitHub release and checked by sha256."""
    jar = cache_dir / "r5-v7.6-all.jar"
    if jar.exists() and _sha256(jar) == R5_JAR_SHA256:
        return jar
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = jar.with_suffix(".part")
    log.info("Downloading R5 v7.6 (65 MB) from %s", R5_JAR_URL)
    with urllib.request.urlopen(R5_JAR_URL, timeout=300) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f)
    if _sha256(tmp) != R5_JAR_SHA256:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("R5 jar download is corrupted (sha256 mismatch); delete data/r5r and try again")
    tmp.replace(jar)
    return jar


def _find_java():
    """Same Java lookup as r5py: inside a conda env with openjdk, use the env's Java if JAVA_HOME isn't set."""
    prefix = os.environ.get("CONDA_PREFIX")
    if "JAVA_HOME" in os.environ or not prefix:
        return
    for sub in ("Library/lib/jvm", "lib/jvm"):  # Windows conda puts Java under Library/
        if (Path(prefix) / sub).exists():
            os.environ["JAVA_HOME"] = str(Path(prefix) / sub)
            return


def _place(src: Path, dst: Path):
    """Put a data file in the network folder: a hard link when possible (no extra disk), else a copy."""
    dst.unlink(missing_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _network_folder(cache_dir: Path, osm: Path, gtfs: list[Path], dem: Path | None) -> Path:
    """r5r builds from every .pbf/.zip/.tif in one folder and caches network.dat there.
    Keep a folder holding exactly the files in use, and rebuild when any of them changes."""
    folder = cache_dir / "network"
    folder.mkdir(parents=True, exist_ok=True)
    sources = [osm, *gtfs] + ([dem] if dem else [])
    stamp = "\n".join(f"{p.name}|{p.stat().st_size}|{int(p.stat().st_mtime)}" for p in sources)
    stamp_file = folder / "sources.txt"
    if stamp_file.exists() and stamp_file.read_text() == stamp and (folder / "network.dat").exists():
        return folder
    log.info("Preparing r5r network folder %s", folder)
    for f in folder.iterdir():
        if f.is_file():
            f.unlink()
    _place(osm, folder / "osm.osm.pbf")
    for i, g in enumerate(gtfs):
        _place(g, folder / f"gtfs{i}.zip")
    if dem:
        _place(dem, folder / "elevation.tif")
    stamp_file.write_text(stamp)
    return folder


class Engine:
    name = "r5r 2.5 (R5 v7.6)"

    def __init__(self, osm: Path, gtfs: list[Path], dem: Path | None = None, cache_dir: Path | None = None,
                 walk_kmh: float = 4.8, bike_kmh: float = 16.0):
        cache_dir = Path(cache_dir or osm.parent / "r5r")
        r5_jar = _r5_jar(cache_dir)
        folder = _network_folder(cache_dir, osm, gtfs, dem)
        if not jpype.isJVMStarted():
            _find_java()
            jpype.startJVM(jpype.getDefaultJVMPath(), f"-Xmx{JAVA_MEMORY}", "-XX:+RestoreMXCSROnJNICalls",
                           "-DR5_VER=7.6.0", "-DR5R_VER=2.5.0",
                           classpath=[str(r5_jar), str(R5R_JAR)])
        from org.ipea.r5r import R5RCore  # noqa: E402  (needs the JVM)

        log.info("Loading/building the R5 network (first build takes ~30 s for Durham)")
        self._core = R5RCore(str(folder), False, "TOBLER" if dem else "NONE")
        self._core.silentMode()
        # r5r keeps routing settings on the core object, so one search at a time (each takes milliseconds)
        self._lock = threading.Lock()
        self.walk_ms = walk_kmh / 3.6
        self.bike_ms = bike_kmh / 3.6

    def itineraries(self, origin, destination, ui_mode: str, departure: datetime, wide: bool = False,
                    max_access_min: int | None = None, fastest: bool = False) -> gpd.GeoDataFrame:
        direct, transit, access, egress = MODES[ui_mode]
        # walk/bike/car-only trips may use the whole trip limit (as r5py and R do); bus trips cap the walk to stops
        access_min = (max_access_min or MAX_ACCESS_MIN) if transit else MAX_STREET_MIN
        trip_min = MAX_TRIP_MIN if transit else MAX_STREET_MIN
        # fastest-only bus search -> RAPTOR (r5r 2.5); preferences that compare options -> McRAPTOR alternatives
        use_raptor = bool(transit) and fastest and not wide
        with self._lock:
            c = self._core
            c.resetRoutingProperties()
            c.silentMode()
            c.setProgress(False)
            c.setWalkSpeed(self.walk_ms)
            c.setBikeSpeed(self.bike_ms)
            c.setMaxRides(MAX_RIDES)
            c.setMaxLevelTrafficStress(3)  # r5py's default bike traffic stress
            c.setMaxFare(-1.0)  # no fare limit (what R sends by default)
            c.setTimeWindowSize(TIME_WINDOW_MIN)
            c.setNumberOfMonteCarloDraws(TIME_WINDOW_MIN)  # R: one draw per minute of the window
            c.setSuboptimalMinutes(5 if wide else 0)
            if use_raptor:
                c.setFastRaptor(True)
                c.setFastRaptorPerOrigin(False)
            out = c.detailedItineraries(
                "o", float(origin[0]), float(origin[1]), "d", float(destination[0]), float(destination[1]),
                direct, transit, access, egress,
                departure.strftime("%Y-%m-%d"), departure.strftime("%H:%M:%S"),
                int(access_min), int(access_min), trip_min, trip_min,
                False,                         # keep geometry
                use_raptor or not transit,     # shortest_path: one trip (street modes have one anyway)
                False)
            return self._to_frame(out, departure)

    def reach(self, origin, ui_mode: str, departure: datetime, max_min: int, zoom: int = 10) -> dict:
        """Travel time from one point to every square of a map grid (R5's travel time surface, the same
        call r5r's isochrone() uses). zoom 10 = squares of about 120 m in Durham.
        Returns {"zoom", "west", "north", "width", "height", "minutes"}: minutes is a (height, width)
        uint8 array, 255 where the square can't be reached within max_min (max_min must be < 255)."""
        direct, transit, access, egress = MODES[ui_mode]
        if transit:
            direct = access  # within reach also means "just walk/bike there"
        walk_cap = min(max_min, MAX_ACCESS_MIN) if transit else max_min
        with self._lock:
            c = self._core
            c.resetRoutingProperties()
            c.silentMode()
            c.setProgress(False)
            c.setWalkSpeed(self.walk_ms)
            c.setBikeSpeed(self.bike_ms)
            c.setMaxRides(MAX_RIDES)
            c.setMaxLevelTrafficStress(3)
            c.setMaxFare(-1.0)
            c.setTimeWindowSize(TIME_WINDOW_MIN)
            c.setNumberOfMonteCarloDraws(TIME_WINDOW_MIN)
            c.setPercentiles(jpype.JArray(jpype.JInt)([50]))  # median over the 10-minute departure window
            c.setSearchType("DEPART_FROM")
            out = c.travelTimeSurfaces(
                "o", float(origin[0]), float(origin[1]), direct, transit, access, egress,
                departure.strftime("%Y-%m-%d"), departure.strftime("%H:%M:%S"),
                int(walk_cap), int(walk_cap), int(max_min), int(max_min), int(zoom))
            g = out[0]
            raw = np.array(g.values[0], dtype=np.int32)  # Java int[] -> numpy in one copy
            grid = {"zoom": int(g.zoom), "west": int(g.west), "north": int(g.north),
                    "width": int(g.width), "height": int(g.height)}
        ok = (raw >= 0) & (raw <= max_min)
        grid["minutes"] = np.where(ok, raw, 255).astype(np.uint8).reshape(grid["height"], grid["width"])
        return grid

    @staticmethod
    def _to_frame(out, departure: datetime) -> gpd.GeoDataFrame:
        cols = ["option", "segment", "transport_mode", "departure_time", "distance", "travel_time",
                "wait_time", "route_id", "geometry"]
        if out is None or out.nRow() == 0:
            return gpd.GeoDataFrame(columns=cols, geometry="geometry", crs="EPSG:4326")
        get = lambda name: list(out.get(name))  # noqa: E731
        df = pd.DataFrame({
            "option": [int(x) for x in get("option")],
            "segment": [int(x) for x in get("segment")],
            "transport_mode": [str(x) for x in get("mode")],
            "trip_departure": [str(x) for x in get("departure_time")],
            "distance": [float(x) for x in get("distance")],
            "seg_min": [float(x) for x in get("segment_duration")],
            "wait_min": [float(x) for x in get("wait")],
            "route_id": [str(x) or None for x in get("route")],
            "geometry": shapely.from_wkt([str(x) for x in get("geometry")]),
        }).sort_values(["option", "segment"], ignore_index=True)
        df["travel_time"] = pd.to_timedelta(df["seg_min"], unit="min")
        df["wait_time"] = pd.to_timedelta(df["wait_min"], unit="min")
        # r5r gives one departure clock time per trip; give each segment its own start like r5py did
        day = datetime.combine(departure.date() if isinstance(departure, datetime) else date.today(), datetime.min.time())
        start = pd.to_timedelta(df["trip_departure"]) + pd.Timestamp(day)
        start = start.where(start >= pd.Timestamp(departure) - pd.Timedelta(hours=12), start + pd.Timedelta(days=1))
        before = (df["travel_time"] + df["wait_time"]).groupby(df["option"]).cumsum() - df["travel_time"]
        df["departure_time"] = start + before
        df["route_id"] = df["route_id"].where(df["route_id"].notna() & (df["route_id"] != ""), None)
        return gpd.GeoDataFrame(df[cols], geometry="geometry", crs="EPSG:4326")
