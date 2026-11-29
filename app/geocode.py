"""Address search via Photon (OpenStreetMap data, https://photon.komoot.io).

The public Photon server is free for reasonable volumes; results are cached in-process and only
searched after 3+ characters, so a typical lookup is a handful of requests. Set PHOTON_URL to a
self-hosted instance if traffic ever grows."""
from __future__ import annotations

import json
import logging
import os
import urllib.parse
import urllib.request
from functools import lru_cache

log = logging.getLogger(__name__)

PHOTON_URL = os.environ.get("PHOTON_URL", "https://photon.komoot.io/api/")
USER_AGENT = "durham-trip-planner/3 (+https://github.com/tml-ncat/Multimodal-Trip-Planner)"


def label_for(props: dict) -> str:
    """'Durham Station, 515 W Pettigrew St, Durham' style label from Photon properties."""
    street = " ".join(p for p in (props.get("housenumber"), props.get("street")) if p)
    parts = [props.get("name"), street, props.get("city") or props.get("county")]
    seen, out = set(), []
    for p in parts:
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return ", ".join(out) or "Unnamed place"


def parse(payload: dict, bbox) -> list[dict]:
    """Photon GeoJSON -> [{'label', 'lat', 'lon'}], keeping only points inside the coverage box."""
    min_lon, min_lat, max_lon, max_lat = bbox
    out, seen = [], set()
    for f in payload.get("features", []):
        lon, lat = f.get("geometry", {}).get("coordinates", [None, None])[:2]
        if lat is None or not (min_lat <= lat <= max_lat and min_lon <= lon <= max_lon):
            continue
        label = label_for(f.get("properties", {}))
        if label in seen:
            continue
        seen.add(label)
        out.append({"label": label, "lat": round(lat, 6), "lon": round(lon, 6)})
    return out


@lru_cache(maxsize=2048)
def _fetch(query: str, bbox: tuple, focus: tuple) -> str:
    params = {"q": query, "limit": 8, "lang": "en", "bbox": ",".join(map(str, bbox)), "lat": focus[0], "lon": focus[1]}
    req = urllib.request.Request(f"{PHOTON_URL}?{urllib.parse.urlencode(params)}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=6) as r:
        return r.read().decode("utf-8")


@lru_cache(maxsize=4096)
def _fetch_reverse(lat: float, lon: float) -> str:
    url = PHOTON_URL.rstrip("/").rsplit("/", 1)[0] + "/reverse"
    params = {"lat": lat, "lon": lon, "limit": 1, "lang": "en"}
    req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=4) as r:
        return r.read().decode("utf-8")


def reverse(lat: float, lon: float) -> str | None:
    """Nearest address/place for a dropped pin, e.g. '515 West Pettigrew Street, Durham'. None if unavailable."""
    try:
        feats = json.loads(_fetch_reverse(round(lat, 5), round(lon, 5))).get("features", [])
        return label_for(feats[0].get("properties", {})) if feats else None
    except Exception as e:
        log.warning("Reverse geocode failed for %s,%s: %s", lat, lon, e)
        return None


def search(query: str, bbox: tuple, focus: tuple) -> list[dict]:
    query = (query or "").strip()
    if len(query) < 3:
        return []
    try:
        return parse(json.loads(_fetch(query.lower(), tuple(bbox), tuple(focus))), bbox)
    except Exception as e:  # network hiccup: no suggestions rather than a crash
        log.warning("Geocoder failed for %r: %s", query, e)
        return []
