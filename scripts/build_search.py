#!/usr/bin/env python3
"""Build the address-search list from the Durham map file, so address search needs no outside service.

Reads data/durham.osm.pbf (or the given file) and writes a gzipped CSV with one row per:
  - address  (house number + street, e.g. "515 West Pettigrew Street, Durham")
  - place    (named shops, schools, hospitals, stations, parks, neighbourhoods, named buildings...)
  - street   (one row per named street per ~2 km stretch, so "Broad Street" finds Durham's and Chapel Hill's)
Columns: kind, label, search (extra words to match, incl. short forms like "w", "st", "rd"), city, lat, lon, weight.
app/geocode.py turns it into a SQLite full-text index on first start. Re-run when the map changes;
deploy/refresh-osm.sh does that with the yearly map refresh.

usage: python scripts/build_search.py [data/durham.osm.pbf] [data/search_places.csv.gz]
Requires: pip install osmium
"""
import csv
import gzip
import io
import sys
from collections import defaultdict
from pathlib import Path

import osmium

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
from geocode import _aliases, _norm, short_forms  # noqa: E402  (one list of short forms and aliases)

PLACE_KEYS = ("amenity", "shop", "tourism", "leisure", "office", "healthcare", "craft", "historic", "club",
              "public_transport", "railway", "aeroway", "place", "man_made", "emergency", "sport", "building")
SKIP_VALUES = {("public_transport", "platform"), ("public_transport", "stop_position"), ("railway", "platform"),
               ("amenity", "parking_space"), ("amenity", "bench"), ("amenity", "waste_basket"),
               ("leisure", "pitch"), ("leisure", "swimming_pool"), ("man_made", "pipeline")}
BIG = {("amenity", "university"), ("amenity", "college"), ("amenity", "hospital"), ("public_transport", "station"),
       ("railway", "station"), ("aeroway", "aerodrome"), ("aeroway", "terminal"), ("shop", "mall"),
       ("leisure", "park"), ("leisure", "stadium"), ("tourism", "museum"), ("tourism", "attraction"),
       ("amenity", "school"), ("amenity", "library"), ("amenity", "townhall"), ("amenity", "bus_station"),
       ("place", "city"), ("place", "town"), ("place", "village"), ("place", "suburb"), ("place", "neighbourhood"),
       ("shop", "supermarket"), ("amenity", "clinic"), ("healthcare", "hospital"), ("leisure", "nature_reserve")}
NO_STREET = {"footway", "path", "steps", "corridor", "platform", "proposed", "construction", "elevator", "via_ferrata"}
CELL = 0.02  # ~2 km: one street row per name per cell


class Collect(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.addresses, self.places, self.streets = [], [], defaultdict(list)

    def _point(self, o, lat, lon):
        t = {k: v for k, v in o.tags}
        if "addr:housenumber" in t and "addr:street" in t:
            self.addresses.append((t["addr:housenumber"], t["addr:street"], t.get("addr:city", ""),
                                   t.get("addr:postcode", ""), lat, lon))
        name = t.get("name")
        if not name:
            return
        tags = [(k, t[k]) for k in PLACE_KEYS if k in t]
        tags = [kv for kv in tags if kv not in SKIP_VALUES and kv[1] != "no"]
        if not tags:
            return
        weight = 1.0 if any(kv in BIG for kv in tags) else (0.3 if [k for k, _ in tags] == ["building"] else 0.6)
        extra = " ".join(t[k] for k in ("alt_name", "short_name", "official_name", "old_name", "brand") if k in t)
        self.places.append((name, extra, t.get("addr:housenumber", ""), t.get("addr:street", ""),
                            t.get("addr:city", ""), lat, lon, weight))

    def node(self, n):
        if n.location.valid() and len(n.tags):
            self._point(n, n.location.lat, n.location.lon)

    def area(self, a):
        if not len(a.tags):
            return
        pts = [(nd.lat, nd.lon) for ring in a.outer_rings() for nd in ring if nd.location.valid()]
        if pts:
            self._point(a, sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))

    def way(self, w):
        name, hw = w.tags.get("name"), w.tags.get("highway")
        if not name or not hw or hw in NO_STREET:
            return
        for nd in w.nodes:
            if nd.location.valid():
                self.streets[name].append((nd.lat, nd.lon))


class CityLookup:
    """Nearest address's city (addr:city) for places and streets that don't say which city they're in."""

    def __init__(self, addresses):
        self.grid = defaultdict(list)
        for _, _, city, _, lat, lon in addresses:
            if city:
                self.grid[(int(lat / 0.01), int(lon / 0.01))].append((lat, lon, city))

    def __call__(self, lat, lon):
        gi, gj = int(lat / 0.01), int(lon / 0.01)
        best, best_d = "", 9e9
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for a, b, city in self.grid.get((gi + di, gj + dj), ()):
                    d = (a - lat) ** 2 + ((b - lon) * 0.81) ** 2
                    if d < best_d:
                        best, best_d = city, d
        return best


def build(src: Path, dst: Path) -> dict:
    h = Collect()
    h.apply_file(str(src), locations=True)
    city_of = CityLookup(h.addresses)
    rows, seen = [], set()

    def add(kind, label, search, city, lat, lon, weight):
        key = (kind, label.lower())
        if key in seen:
            return
        seen.add(key)
        rows.append((kind, label, search, city, f"{lat:.6f}", f"{lon:.6f}", f"{weight:.2f}"))

    for name, extra, hn, street, city, lat, lon, weight in h.places:
        city = city or city_of(lat, lon)
        addr = " ".join(p for p in (hn, street) if p)
        label = ", ".join(p for p in (name, addr, "" if city.lower() == name.lower() else city) if p)  # not "Durham, Durham"
        words = (extra, short_forms(name), short_forms(street), _aliases(_norm(name)))
        add("place", label, " ".join(p for p in words if p), city, lat, lon, weight)
    for hn, street, city, postcode, lat, lon in h.addresses:
        city = city or city_of(lat, lon)
        label = ", ".join(p for p in (f"{hn} {street}", city) if p)
        add("address", label, " ".join(p for p in (short_forms(street), _aliases(_norm(street)), postcode) if p), city,
            lat, lon, 0.5)
    for name, pts in h.streets.items():
        cells = defaultdict(list)
        for lat, lon in pts:
            cells[(int(lat / CELL), int(lon / CELL))].append((lat, lon))
        for cpts in cells.values():
            mlat, mlon = sum(p[0] for p in cpts) / len(cpts), sum(p[1] for p in cpts) / len(cpts)
            lat, lon = min(cpts, key=lambda p: (p[0] - mlat) ** 2 + (p[1] - mlon) ** 2)  # a real point on the street
            city = city_of(lat, lon)
            words = (short_forms(name), _aliases(_norm(name)))
            add("street", ", ".join(p for p in (name, city) if p), " ".join(p for p in words if p), city, lat, lon, 0.7)

    dst.parent.mkdir(parents=True, exist_ok=True)
    # mtime=0: the same map builds to the same bytes, so a rebuild with no map change shows no git diff
    with open(dst, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        with _text(gz) as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(["kind", "label", "search", "city", "lat", "lon", "weight"])
            w.writerows(sorted(rows))
    counts = defaultdict(int)
    for r in rows:
        counts[r[0]] += 1
    return dict(counts)


class _text:
    """Text wrapper around a binary gzip stream that leaves the stream open for GzipFile to close."""

    def __init__(self, gz):
        self.f = io.TextIOWrapper(gz, encoding="utf-8", newline="")

    def __enter__(self):
        return self.f

    def __exit__(self, *exc):
        self.f.flush()
        self.f.detach()


if __name__ == "__main__":
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "durham.osm.pbf"
    dst = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "data" / "search_places.csv.gz"
    print(f"{dst}: {build(src, dst)}")
