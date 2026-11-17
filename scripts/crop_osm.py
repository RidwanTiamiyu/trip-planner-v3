#!/usr/bin/env python3
"""Crop a large .osm.pbf (e.g. Geofabrik north-carolina-latest) to the Durham study area.

usage: python scripts/crop_osm.py north-carolina-latest.osm.pbf data/durham.osm.pbf
Requires: pip install osmium   (if you have osmium-tool installed, `osmium extract -b ... ` does the same thing)
"""
import sys

import osmium

# Durham County + margin so routes near the edge still snap to roads (lon_min, lat_min, lon_max, lat_max)
BBOX = (-79.10, 35.80, -78.70, 36.20)


def crop(src: str, dst: str, bbox=BBOX):
    box = osmium.osm.Box(osmium.osm.Location(bbox[0], bbox[1]), osmium.osm.Location(bbox[2], bbox[3]))

    # pass 1: nodes inside the box
    keep_nodes = {o.id for o in osmium.FileProcessor(src, osmium.osm.NODE)
                  if o.location.valid() and box.contains(o.location)}
    # pass 2: ways touching those nodes, and complete them so no way is cut
    keep_ways = set()
    for o in osmium.FileProcessor(src, osmium.osm.WAY):
        refs = [n.ref for n in o.nodes]
        if any(r in keep_nodes for r in refs):
            keep_ways.add(o.id)
            keep_nodes.update(refs)

    with osmium.SimpleWriter(dst, overwrite=True) as w:
        for o in osmium.FileProcessor(src, osmium.osm.NODE):
            if o.id in keep_nodes:
                w.add(o)
        for o in osmium.FileProcessor(src, osmium.osm.WAY):
            if o.id in keep_ways:
                w.add(o)
        for o in osmium.FileProcessor(src, osmium.osm.RELATION):
            if any(m.type == "w" and m.ref in keep_ways for m in o.members):
                w.add(o)
    print(f"wrote {dst}: {len(keep_nodes)} nodes, {len(keep_ways)} ways")


if __name__ == "__main__":
    crop(sys.argv[1], sys.argv[2])
