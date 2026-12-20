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
import math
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
# our small fix on top of r5r (source in vendor/carspeed/src): true fastest driving routes, see that file
CARSPEED_JAR = Path(__file__).parent / "vendor" / "carspeed" / "carspeed.jar"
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
# reach maps: average speed per mode for sizing the map box (bus covers express runs like Durham -> Raleigh;
# car: an hour on 70 mph interstates is ~113 km, but trips start on local streets), and the most squares a
# reach map may have before it drops to a coarser zoom. With the tile snapping below, bus and car boxes reach
# at least 63 and 95 km from the start in every direction.
REACH_SPEED_KMH = {"WALK": 4.8, "BICYCLE": 17, "TRANSIT_WALK": 55, "TRANSIT_BIKE": 55, "CAR": 90}
MAX_REACH_SQUARES = 700_000
# boxes snap to a fixed lattice of tiles this many squares wide (~32 km at zoom 9), so clicks near each other
# share one box and R5 reuses its linked grid (a new box costs 10-15 s statewide; a reused one ~0.3 s)
REACH_TILE = 128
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
    for sibling in ("r5r", "r5r-nc", "r5r-check"):  # reuse a copy another mode already downloaded
        other = cache_dir.parent / sibling / jar.name
        if other != jar and other.exists() and _sha256(other) == R5_JAR_SHA256:
            shutil.copyfile(other, jar)
            return jar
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


def _quiet_r5_logs() -> None:
    """After the network is built, keep only R5's warnings: many-point searches otherwise log 3 lines per
    origin (thousands a minute), which would pile up in the server's Docker log."""
    try:
        from ch.qos.logback.classic import Level
        from org.slf4j import LoggerFactory
        for lg in LoggerFactory.getILoggerFactory().getLoggerList():
            if str(lg.getName()).startswith("com.conveyal"):
                lg.setLevel(Level.WARN)
    except Exception:  # logging only; never worth failing over
        log.debug("Couldn't quiet R5 logging", exc_info=True)


def _doubles(values):
    return jpype.JArray(jpype.JDouble)([float(v) for v in values])


def _int_column(col) -> np.ndarray:
    """A Java list of number strings -> int array, via one joined string (element by element is ~50x slower)."""
    text = str(jpype.JClass("java.lang.String").join(",", col))
    return np.array(text.split(","), dtype=np.int64) if text else np.empty(0, dtype=np.int64)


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
                           classpath=[str(r5_jar), str(R5R_JAR), str(CARSPEED_JAR)])
        from org.ipea.r5r import R5RCore  # noqa: E402  (needs the JVM)

        log.info("Loading/building the R5 network (first build takes ~30 s for Durham)")
        self.folder = folder  # sources.txt in here says which data files the network was built from
        # R5 keeps 9 "linked" map grids (each reach-map box, per street mode) before it re-links one, which costs
        # 10-15 s statewide; keep more so clicks around several cities stay fast. Must be set before loading.
        from com.conveyal.r5.analyst import LinkageCache
        LinkageCache.LINKAGE_CACHE_SIZE = int(os.environ.get("R5_LINKAGE_CACHE", "24"))
        self._core = R5RCore(str(folder), False, "TOBLER" if dem else "NONE")
        self._core.silentMode()
        _quiet_r5_logs()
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
            if direct == "CAR" and not transit:  # drives: r5r's planner with the car-speed fix (vendor/carspeed)
                out = self._drive(c, origin, destination, departure, trip_min)
            else:
                out = c.detailedItineraries(
                    "o", float(origin[0]), float(origin[1]), "d", float(destination[0]), float(destination[1]),
                    direct, transit, access, egress,
                    departure.strftime("%Y-%m-%d"), departure.strftime("%H:%M:%S"),
                    int(access_min), int(access_min), trip_min, trip_min,
                    False,                         # keep geometry
                    use_raptor or not transit,     # shortest_path: one trip (street modes have one anyway)
                    False)
            return self._to_frame(out, departure)

    @staticmethod
    def _internals(c):
        """R5RCore's thread pool, routing settings and runProcess (all private), for running r5r's own
        planners with our changes."""
        from org.ipea.r5r.Process import R5Process
        from java.lang import Class
        k = Class.forName("org.ipea.r5r.R5RCore")
        pool_f = k.getDeclaredField("r5rThreadPool"); pool_f.setAccessible(True)
        props_f = k.getDeclaredField("routingProperties"); props_f.setAccessible(True)
        run_m = k.getDeclaredMethod("runProcess", R5Process.class_); run_m.setAccessible(True)
        return pool_f.get(c), props_f.get(c), run_m

    def _drive(self, c, origin, destination, departure, trip_min):
        """One driving route, set up exactly as R5RCore.detailedItineraries does (its default fast planner),
        but with our subclass of that planner."""
        from edu.ncat.tml import CarSpeedItineraryPlanner
        pool, props, run_m = self._internals(c)
        proc = CarSpeedItineraryPlanner(pool, props)
        proc.setOrigins(jpype.JArray(jpype.JString)(["o"]), _doubles([origin[0]]), _doubles([origin[1]]))
        proc.setDestinations(jpype.JArray(jpype.JString)(["d"]), _doubles([destination[0]]), _doubles([destination[1]]))
        proc.setModes("CAR", "", "", "")  # r5r's order: direct, access, transit, egress
        proc.setDepartureDateTime(departure.strftime("%Y-%m-%d"), departure.strftime("%H:%M:%S"))
        proc.setTripDuration(MAX_STREET_MIN, MAX_STREET_MIN, trip_min, trip_min)
        proc.shortestPathOnly()  # one route (what r5r does for street-only trips with shortest_path)
        return run_m.invoke(c, proc)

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
            ext = self._extents(origin, ui_mode, max_min, zoom)
            out = self._bounded_surface(c, origin, direct, transit, access, egress, departure,
                                        int(walk_cap), int(max_min), ext)
            g = out[0]
            raw = np.array(g.values[0], dtype=np.int32)  # Java int[] -> numpy in one copy
            grid = {"zoom": int(g.zoom), "west": int(g.west), "north": int(g.north),
                    "width": int(g.width), "height": int(g.height)}
        ok = (raw >= 0) & (raw <= max_min)
        grid["minutes"] = np.where(ok, raw, 255).astype(np.uint8).reshape(grid["height"], grid["width"])
        return grid

    def _settings(self, c) -> None:
        """Search settings shared by the many-point searches below (same as reach())."""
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

    def snap(self, lats, lons, radius_m: float, mode: str = "WALK") -> np.ndarray:
        """True for each point that has a street R5 can route on within radius_m (r5r's find_snap)."""
        ids = jpype.JArray(jpype.JString)([str(i) for i in range(len(lats))])
        with self._lock:
            out = self._core.findSnapPoints(ids, _doubles(lats), _doubles(lons), float(radius_m), mode)
            pid = _int_column(out.get("point_id"))
            found = np.array([bool(x) for x in out.get("found")])
        ok = np.zeros(len(lats), dtype=bool)
        ok[pid[found]] = True
        return ok

    def matrix(self, origins, destinations, ui_mode: str, departure: datetime, max_min: int,
               threads: int | None = None):
        """Travel times between many points at once (r5r's travel_time_matrix): origins and destinations are
        (lats, lons) arrays. Returns (origin_index, destination_index, minutes) numpy arrays for the pairs
        reachable within max_min; minutes are the median over the 10-minute departure window.
        Settings match reach(), so a square's time here equals the Access tab's for the same trip."""
        direct, transit, access, egress = MODES[ui_mode]
        if transit:
            direct = access  # "just walk/bike there" counts too
        walk_cap = min(max_min, MAX_ACCESS_MIN) if transit else max_min
        o_ids = jpype.JArray(jpype.JString)([str(i) for i in range(len(origins[0]))])
        d_ids = jpype.JArray(jpype.JString)([str(i) for i in range(len(destinations[0]))])
        with self._lock:
            c = self._core
            self._settings(c)
            before = c.getNumberOfThreads()
            if threads:
                c.setNumberOfThreads(int(threads))
            try:
                out = c.travelTimeMatrix(o_ids, _doubles(origins[0]), _doubles(origins[1]),
                                         d_ids, _doubles(destinations[0]), _doubles(destinations[1]),
                                         direct, transit, access, egress,
                                         departure.strftime("%Y-%m-%d"), departure.strftime("%H:%M:%S"),
                                         walk_cap, walk_cap, max_min, max_min)
            finally:
                c.setNumberOfThreads(before)
            if out is None or out.nRow() == 0:
                empty = np.empty(0, dtype=np.int32)
                return empty, empty, empty
            fi, ti = _int_column(out.get("from_id")), _int_column(out.get("to_id"))
            tt = np.array(out.get("travel_time_p50"), dtype=np.int32)
        ok = (tt >= 0) & (tt <= max_min)
        return fi[ok], ti[ok], tt[ok]

    def _extents(self, origin, ui_mode: str, max_min: int, zoom: int):
        """Map-grid box for a reach map: only as far as this mode could possibly get in max_min, clipped to the
        network. Statewide, the whole network at zoom 10 is ~17 million squares (R5 refuses over 5 million), so
        the box keeps reach maps as small and fast as Durham's; a coarser zoom only when the box is still big."""
        from com.conveyal.r5.analyst import WebMercatorExtents
        kmh = REACH_SPEED_KMH[ui_mode]
        radius_m = kmh * 1000 * max_min / 60 + 1000
        env = list(self._core.getNetworkEnvelopeAsArray())  # [min_lon, max_lon, min_lat, max_lat]
        lat = float(origin[0])
        for z in range(zoom, 8, -1):  # R5 accepts zoom 9-12
            n = 256 * 2 ** z
            def px(la, lo):
                return (lo + 180) / 360 * n, (1 - math.asinh(math.tan(math.radians(la))) / math.pi) / 2 * n
            m_per_px = 156543.03392 * math.cos(math.radians(lat)) / 2 ** z
            cx, cy = px(lat, float(origin[1]))
            half = radius_m / m_per_px
            ex0, ey1 = px(env[2], env[0])
            ex1, ey0 = px(env[3], env[1])
            if half > REACH_TILE:  # big box (bus, car): decided only by the tile clicked in, plus k tiles around it
                t, k = REACH_TILE, math.ceil(half / REACH_TILE)
                ix, iy = math.floor(cx / t), math.floor(cy / t)
                x0, x1, y0, y1 = (ix - k) * t, (ix + 1 + k) * t, (iy - k) * t, (iy + 1 + k) * t
            else:  # walk/bike: small, cheap to link, so just the circle's box
                x0, x1, y0, y1 = cx - half, cx + half, cy - half, cy + half
            west, east = int(max(x0, ex0)), int(min(x1, ex1)) + 1
            north, south = int(max(y0, ey0)), int(min(y1, ey1)) + 1
            if (east - west) * (south - north) <= MAX_REACH_SQUARES or z == 9:
                return WebMercatorExtents(west, north, max(east - west, 1), max(south - north, 1), z)

    def _bounded_surface(self, c, origin, direct, transit, access, egress, departure, walk_cap, max_min, ext):
        """r5r's travelTimeSurfaces with our own map box: r5r always uses the whole network's box, so build its
        RegularGridProcess the same way it does (R5RCore.travelTimeSurfaces) and swap in the smaller box."""
        from org.ipea.r5r.Process import RegularGridProcess
        from java.lang import Class
        pool, props, run_m = self._internals(c)
        # its constructor sizes a grid for the whole network and refuses one that's too big, so make it at R5's
        # coarsest zoom (9; all of NC is ~4.2M squares, under the 5M limit) and then put our box in its place
        proc = RegularGridProcess(pool, props, 9)
        ext_f = Class.forName("org.ipea.r5r.Process.RegularGridProcess").getField("extents"); ext_f.setAccessible(True)
        ext_f.set(proc, ext)
        proc.setOrigins(jpype.JArray(jpype.JString)(["o"]), _doubles([origin[0]]), _doubles([origin[1]]))
        proc.setModes(direct, access, transit, egress)  # r5r's argument order
        proc.setDepartureDateTime(departure.strftime("%Y-%m-%d"), departure.strftime("%H:%M:%S"))
        proc.setTripDuration(walk_cap, walk_cap, max_min, max_min)
        return run_m.invoke(c, proc)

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
