#!/usr/bin/env python3
"""Join elevation tiles into one GeoTIFF covering the planner's area.

usage: python scripts/merge_dem.py OUT.tif IN1.tif IN2.tif ...
One file is simpler and safer than several: the hill facts and hill-aware routing both read it,
and there is no gap or overlap between tiles to get wrong. Where tiles overlap, the first one listed wins."""
import sys

import rasterio
from rasterio.merge import merge

out_path, inputs = sys.argv[1], sys.argv[2:]
if not inputs:
    sys.exit("usage: merge_dem.py OUT.tif IN1.tif [IN2.tif ...]")

sources = [rasterio.open(p) for p in inputs]
crs = {str(s.crs) for s in sources}
if len(crs) > 1:
    sys.exit(f"tiles use different coordinate systems: {crs}")
nodata = sources[0].nodata if sources[0].nodata is not None else -999999.0
mosaic, transform = merge(sources, nodata=nodata)
profile = sources[0].profile | {
    "height": mosaic.shape[1], "width": mosaic.shape[2], "transform": transform, "nodata": nodata,
    "compress": "deflate", "tiled": True, "blockxsize": 256, "blockysize": 256,
}
with rasterio.open(out_path, "w", **profile) as dst:
    dst.write(mosaic)
b = rasterio.transform.array_bounds(mosaic.shape[1], mosaic.shape[2], transform)
print(f"wrote {out_path}: {mosaic.shape[2]}x{mosaic.shape[1]} px from {len(inputs)} tiles, "
      f"bounds {b[0]:.3f},{b[1]:.3f},{b[2]:.3f},{b[3]:.3f} (W,S,E,N)")
