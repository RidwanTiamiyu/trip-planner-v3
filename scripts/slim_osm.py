#!/usr/bin/env python3
"""Keep only what R5 routes on: ways with a highway tag (plus the nodes they use) and turn restrictions.
Usage: python slim_osm.py in.osm.pbf out.osm.pbf"""
import sys
import time

import osmium

src, dst = sys.argv[1], sys.argv[2]
t, n_way, n_rel = time.time(), 0, 0
with osmium.BackReferenceWriter(dst, ref_src=src, overwrite=True) as writer:
    fp = osmium.FileProcessor(src, osmium.osm.WAY | osmium.osm.RELATION).with_filter(osmium.filter.KeyFilter("highway", "type"))
    for o in fp:
        kind = o.type_str()
        if kind == "w" and "highway" in o.tags:
            writer.add(o); n_way += 1
        elif kind == "r" and o.tags.get("type") == "restriction":
            writer.add(o); n_rel += 1
print(f"kept {n_way:,} ways and {n_rel:,} turn restrictions in {time.time() - t:.0f} s")
