#!/usr/bin/env python3
"""Pull everyday destinations out of the OpenStreetMap extract into data/places.csv, for the Access tab.

usage: pip install osmium && python scripts/extract_places.py [data/durham.osm.pbf] [data/places.csv]
Run again after an OSM refresh. Areas (a hospital campus, a park) become one point at their centre.

Categories and the rules used (OSM tags):
  hospital     amenity/healthcare=hospital with an emergency room (emergency!=no, not psychiatric)
  urgent_care  name contains "urgent care"
  grocery      shop=supermarket (gas-station convenience stores are left out)
  pharmacy     amenity=pharmacy or healthcare=pharmacy
  school       amenity=school (K-12)
  park         leisure=park, named
  library      amenity=library, except Little Free Libraries
"""
import csv
import math
import os
import sys

import osmium
import shapely.wkb

SRC = sys.argv[1] if len(sys.argv) > 1 else "data/durham.osm.pbf"
OUT = sys.argv[2] if len(sys.argv) > 2 else "data/places.csv"
BBOX = [float(v) for v in os.environ.get("COVERAGE_BBOX", "-79.10,35.80,-78.70,36.20").split(",")]


def category(t: dict) -> str | None:
    name = t.get("name", "")
    low = name.lower()
    if "urgent care" in low:
        return "urgent_care"
    if (t.get("amenity") == "hospital" or t.get("healthcare") == "hospital") and t.get("emergency") != "no" \
            and t.get("healthcare:speciality") != "psychiatry":
        return "hospital"
    if t.get("shop") == "supermarket":
        return "grocery"
    if t.get("amenity") == "pharmacy" or t.get("healthcare") == "pharmacy":
        return "pharmacy"
    if t.get("amenity") == "school":
        return "school"
    if t.get("leisure") == "park" and name:
        return "park"
    if t.get("amenity") == "library" and "little free library" not in low:
        return "library"
    return None


class Places(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.wkb = osmium.geom.WKBFactory()

    def _add(self, tags, lat, lon):
        t = {k.k: k.v for k in tags}
        cat = category(t)
        if cat and BBOX[0] <= lon <= BBOX[2] and BBOX[1] <= lat <= BBOX[3]:
            self.rows.append({"category": cat, "name": t.get("name") or cat.replace("_", " ").title(),
                              "lat": round(lat, 6), "lon": round(lon, 6)})

    def node(self, n):
        if n.location.valid():
            self._add(n.tags, n.location.lat, n.location.lon)

    def area(self, a):  # closed ways and multipolygon relations
        try:
            c = shapely.wkb.loads(self.wkb.create_multipolygon(a), hex=True).representative_point()
        except Exception:
            return
        self._add(a.tags, c.y, c.x)


def km(a, b):
    return math.hypot((a["lat"] - b["lat"]) * 111.0, (a["lon"] - b["lon"]) * 111.0 * math.cos(math.radians(a["lat"])))


h = Places()
h.apply_file(SRC, locations=True)
# the same place is often mapped twice (a point and a building outline): keep one per name and category within 200 m
rows = []
for r in h.rows:
    if not any(q["category"] == r["category"] and q["name"] == r["name"] and km(q, r) < 0.2 for q in rows):
        rows.append(r)
rows.sort(key=lambda r: (r["category"], r["name"]))
with open(OUT, "w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=["category", "name", "lat", "lon"])
    w.writeheader()
    w.writerows(rows)
counts = {}
for r in rows:
    counts[r["category"]] = counts.get(r["category"], 0) + 1
print(f"wrote {OUT}: {len(rows)} places", counts)
