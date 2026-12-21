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

import airports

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
    out, seen = [], set()
    for f in payload.get("features", []):
        props = f.get("properties", {})
        swap = airports.for_feature(props)  # an airport -> its passenger terminal(s), not the middle of the airfield
        if swap:
            _add(out, seen, swap, bbox)
            continue
        lon, lat = f.get("geometry", {}).get("coordinates", [None, None])[:2]
        if lat is not None:
            _add(out, seen, [{"label": label_for(props), "lat": round(lat, 6), "lon": round(lon, 6)}], bbox)
    return out


def _add(out: list, seen: set, items: list[dict], bbox) -> None:
    """Append results that are inside the coverage box and not already listed."""
    min_lon, min_lat, max_lon, max_lat = bbox
    for it in items:
        if it["label"] not in seen and min_lat <= it["lat"] <= max_lat and min_lon <= it["lon"] <= max_lon:
            seen.add(it["label"])
            out.append(it)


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
    out, seen = [], set()
    _add(out, seen, airports.for_query(query), bbox)  # "RDU", "CLT airport": the terminals first
    try:
        found = parse(json.loads(_fetch(query.lower(), tuple(bbox), tuple(focus))), bbox)
    except Exception as e:  # network hiccup: no suggestions (apart from airports) rather than a crash
        log.warning("Geocoder failed for %r: %s", query, e)
        found = []
    _add(out, seen, found, bbox)
    return out
