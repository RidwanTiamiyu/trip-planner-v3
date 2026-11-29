"""Slope warnings from a DEM GeoTIFF. Optional: if the DEM is missing, callers skip this."""
from __future__ import annotations

import numpy as np
import rasterio
from shapely.geometry import LineString

from routing import DEM_PATHS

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
    elev = sample_elevation(coords)
    bad = np.isnan(elev)
    lon, lat = coords[:, 0], coords[:, 1]
    dlat = np.diff(lat) * 111_320
    dlon = np.diff(lon) * 111_320 * np.cos(np.radians(lat[:-1]))
    run = np.hypot(dlat, dlon)
    rise = np.diff(elev)
    valid = (run > 0) & ~bad[:-1] & ~bad[1:]
    with np.errstate(divide="ignore", invalid="ignore"):
        slope = np.where(valid, rise / run, np.nan)
    return slope[~np.isnan(slope)]


def _valid(elev: np.ndarray, nodata) -> np.ndarray:
    ok = np.isfinite(elev) & (elev > -1000)  # USGS tiles use -999999 outside coverage
    if nodata is not None:
        ok &= ~np.isclose(elev, nodata)
    return ok


def sample_elevation(coords: np.ndarray) -> np.ndarray:
    """Elevation at each lon/lat; tries every DEM tile in turn, NaN where none covers the point."""
    elev = np.full(len(coords), np.nan)
    for path in DEM_PATHS:
        todo = np.isnan(elev)
        if not todo.any():
            break
        with rasterio.open(path) as dem:
            b = dem.bounds
            pts = coords[todo]
            inside = (pts[:, 0] >= b.left) & (pts[:, 0] <= b.right) & (pts[:, 1] >= b.bottom) & (pts[:, 1] <= b.top)
            if not inside.any():
                continue
            vals = np.array([v[0] for v in dem.sample(pts[inside])], dtype=float)
            vals[~_valid(vals, dem.nodata)] = np.nan
            idx = np.flatnonzero(todo)[inside]
            elev[idx] = vals
    return elev


def summarize(slopes: np.ndarray):
    if slopes.size == 0:
        return 0.0, 0.0
    return float(np.mean(np.abs(slopes))), float(np.max(np.abs(slopes)))


def coverage(line: LineString) -> float:
    """Share of route vertices that fall inside the DEM's coverage (0..1)."""
    coords = np.asarray(line.coords)[:, :2]
    if not len(coords):
        return 0.0
    return float(np.isfinite(sample_elevation(coords)).mean())


def warning(max_slope: float, threshold: float = WALK_SLOPE_THRESHOLD) -> str:
    if max_slope > threshold:
        return f"Warning: slope as high as {max_slope:.1%} on some segments"
    return "Slope is comfortable for walking"
