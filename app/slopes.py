"""Slope warnings from a DEM GeoTIFF. Optional: if the DEM is missing, callers skip this."""
from __future__ import annotations

import numpy as np
import rasterio
from shapely.geometry import LineString

from routing import DEM_PATH

WALK_SLOPE_THRESHOLD = 0.07


STEP_M = 30.0  # measure slope over 30 m steps, not raw vertices a metre apart


def resample(coords: np.ndarray, step_m: float = STEP_M) -> np.ndarray:
    """Return points every `step_m` metres along the polyline (lon/lat in, lon/lat out)."""
    lon, lat = coords[:, 0], coords[:, 1]
    dlat = np.diff(lat) * 111_320
    dlon = np.diff(lon) * 111_320 * np.cos(np.radians(lat[:-1]))
    cum = np.concatenate([[0.0], np.cumsum(np.hypot(dlat, dlon))])
    if cum[-1] < step_m:
        return coords
    targets = np.arange(0.0, cum[-1], step_m)
    targets = np.append(targets, cum[-1])
    return np.column_stack([np.interp(targets, cum, lon), np.interp(targets, cum, lat)])


def route_slopes(line: LineString) -> np.ndarray:
    """Slope (rise/run) between successive 30 m samples along the route, read from the DEM in one pass."""
    coords = np.asarray(line.coords)[:, :2]  # (n, 2) lon, lat
    if len(coords) < 2:
        return np.array([])
    coords = resample(coords)
    with rasterio.open(DEM_PATH) as dem:
        elev = np.array([v[0] for v in dem.sample(coords[:, :2])], dtype=float)
        nodata = dem.nodata
    # points outside the DEM tile (or on nodata) can't give a slope
    bad = ~np.isfinite(elev)
    if nodata is not None:
        bad |= np.isclose(elev, nodata)
    bad |= elev < -1000  # USGS tiles use -999999 outside coverage
    lon, lat = coords[:, 0], coords[:, 1]
    dlat = np.diff(lat) * 111_320
    dlon = np.diff(lon) * 111_320 * np.cos(np.radians(lat[:-1]))
    run = np.hypot(dlat, dlon)
    rise = np.diff(elev)
    valid = (run > 0) & ~bad[:-1] & ~bad[1:]
    with np.errstate(divide="ignore", invalid="ignore"):
        slope = np.where(valid, rise / run, np.nan)
    return slope[~np.isnan(slope)]


def summarize(slopes: np.ndarray):
    if slopes.size == 0:
        return 0.0, 0.0
    return float(np.mean(np.abs(slopes))), float(np.max(np.abs(slopes)))


def coverage(line: LineString) -> float:
    """Share of route vertices that fall inside the DEM's coverage (0..1)."""
    coords = np.asarray(line.coords)
    with rasterio.open(DEM_PATH) as dem:
        b = dem.bounds
    inside = (coords[:, 0] >= b.left) & (coords[:, 0] <= b.right) & (coords[:, 1] >= b.bottom) & (coords[:, 1] <= b.top)
    return float(inside.mean()) if len(coords) else 0.0


def warning(max_slope: float, threshold: float = WALK_SLOPE_THRESHOLD) -> str:
    if max_slope > threshold:
        return f"Warning: slope as high as {max_slope:.1%} on some segments"
    return "Slope is comfortable for walking"
