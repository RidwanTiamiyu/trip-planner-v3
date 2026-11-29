#!/usr/bin/env python3
"""Crop a USGS 1/3 arc-second DEM tile to the planner's coverage box.

usage: python scripts/crop_dem.py USGS_13_n37w079.tif data/dem_n37w079.tif [min_lon,min_lat,max_lon,max_lat]
Exits 3 (and writes nothing) if the tile doesn't overlap the box."""
import sys

import rasterio
from rasterio.windows import from_bounds

src_path, dst_path = sys.argv[1], sys.argv[2]
bbox = [float(v) for v in (sys.argv[3] if len(sys.argv) > 3 else "-79.10,35.80,-78.70,36.20").split(",")]

with rasterio.open(src_path) as src:
    b = src.bounds
    left, bottom, right, top = max(bbox[0], b.left), max(bbox[1], b.bottom), min(bbox[2], b.right), min(bbox[3], b.top)
    if left >= right or bottom >= top:
        print(f"{src_path}: no overlap with {bbox}")
        sys.exit(3)
    win = from_bounds(left, bottom, right, top, src.transform).round_offsets().round_lengths()
    data = src.read(1, window=win)
    profile = src.profile | {"height": data.shape[0], "width": data.shape[1], "transform": src.window_transform(win),
                             "compress": "deflate", "tiled": True, "blockxsize": 256, "blockysize": 256}
    with rasterio.open(dst_path, "w", **profile) as dst:
        dst.write(data, 1)
print(f"wrote {dst_path}: {data.shape[1]}x{data.shape[0]} px, bounds {left:.3f},{bottom:.3f},{right:.3f},{top:.3f}")
