"""Address search and "nearest address" for map pins, from our own map data: no outside service, so nothing
can rate-limit or block it, and it covers exactly the area we route in.

scripts/build_search.py turns the Durham map file into data/search_places.csv.gz (addresses, named places,
streets; ~185k rows, rebuilt with the yearly map refresh as data/search_places_latest.csv.gz). On first start
this module loads it into a SQLite full-text index (Python's built-in sqlite3, FTS5 or FTS4) under
data/search/, which takes a few seconds once and is reused after that. Typing is matched word by word as
prefixes ("515 w pett" finds 515 West Pettigrew Street; short forms like st, rd, w are indexed too) and
results are ranked by kind, exact matches and distance from the map centre.

Photon (https://photon.komoot.io) was used before, but its free public server refused our server's
connections (Dec 2026). Set PHOTON_URL to a Photon server you run yourself to add its results after ours.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import threading
import unicodedata
import urllib.parse
import urllib.request
from functools import lru_cache
from pathlib import Path

import numpy as np

import airports

log = logging.getLogger(__name__)

DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parents[1] / "data"))
CACHE_DIR = DATA_DIR / "search"
PHOTON_URL = os.environ.get("PHOTON_URL", "")  # off unless you run your own Photon
USER_AGENT = "durham-trip-planner/3 (+https://github.com/tml-ncat/Multimodal-Trip-Planner)"
MAX_RESULTS = 8
REVERSE_M = {"address": 60, "place": 60, "street": 250}  # how far a pin may be from what it's named after
KIND_SCORE = {"place": 2.0, "street": 2.2, "address": 1.5}
# short forms people type; scripts/build_search.py indexes both forms, and ranking treats them as equal
ABBREV = {
    "street": "st", "road": "rd", "avenue": "ave", "boulevard": "blvd", "drive": "dr", "lane": "ln",
    "court": "ct", "circle": "cir", "parkway": "pkwy", "highway": "hwy", "expressway": "expy",
    "freeway": "fwy", "place": "pl", "terrace": "ter", "trail": "trl", "square": "sq", "way": "wy",
    "north": "n", "south": "s", "east": "e", "west": "w", "northeast": "ne", "northwest": "nw",
    "southeast": "se", "southwest": "sw", "saint": "st", "mount": "mt", "fort": "ft", "loop": "lp",
    "junior": "jr", "hospital": "hosp", "university": "univ",
}
SHORT = set(ABBREV.values())
# local names that aren't in the map's own tags (phrase in a name -> extra word to match)
ALIASES = {
    "martin luther king": "mlk", "university of north carolina": "unc", "north carolina central university": "nccu",
    "research triangle park": "rtp", "unc medical center": "unc hospitals", "raleigh durham international": "rdu", "durham technical community": "durham tech",
    "north carolina": "nc", "us highway": "us", "interstate": "i",
}
STREET_WORDS = {"st", "street", "rd", "road", "ave", "avenue", "blvd", "boulevard", "dr", "drive", "ln", "lane",
                "ct", "court", "cir", "circle", "pkwy", "parkway", "hwy", "highway", "pl", "place", "way", "trl",
                "trail", "ter", "terrace", "expy", "fwy", "loop", "run", "xing", "crossing", "pike"}

_lock = threading.Lock()
_state: dict = {}  # db path, fts flavour, and arrays for pin lookups, once loaded


# ------------------------------------------------------------------------------------------- text
def _norm(text: str) -> str:
    """'O'Kelly St & Main' -> 'okelly st and main' (lower case, no accents or punctuation)."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    text = re.sub(r"['\u2019`]", "", text.replace("&", " and "))
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _aliases(normed: str) -> str:
    """Extra words for a normalized name: 'martin luther king jr parkway' -> 'mlk'."""
    return " ".join(v for k, v in ALIASES.items() if re.search(rf"\b{k}\b", normed))


def short_forms(text: str) -> str:
    """'West Pettigrew Street' -> 'w pettigrew st' (empty if no word has a short form)."""
    words = _norm(text).split()
    out = [ABBREV.get(w, w) for w in words]
    return " ".join(out) if out != words else ""


def _source() -> Path:
    latest = DATA_DIR / "search_places_latest.csv.gz"
    return latest if latest.exists() else DATA_DIR / "search_places.csv.gz"


# ------------------------------------------------------------------------------------------- index
def _build_db(src: Path, db: Path) -> str:
    """CSV -> SQLite with a full-text table. Returns which full-text flavour was available."""
    tmp = db.with_name(db.name + ".part")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    con.execute("CREATE TABLE places (id INTEGER PRIMARY KEY, kind TEXT, label TEXT, lat REAL, lon REAL, weight REAL)")
    try:  # 'main' = the label without its city + extra words; 'city' kept apart so "dur" doesn't match every row
        con.execute("CREATE VIRTUAL TABLE fts USING fts5(main, city, content='', prefix='1 2 3', "
                    "tokenize='unicode61 remove_diacritics 2')")
        flavour = "fts5"
    except sqlite3.OperationalError:
        con.execute('CREATE VIRTUAL TABLE fts USING fts4(main, city, content="", prefix="1,2,3")')
        flavour = "fts4"
    with gzip.open(src, "rt", encoding="utf-8", newline="") as f:
        rows, texts = [], []
        for i, r in enumerate(csv.DictReader(f), start=1):
            label, city = r["label"], r["city"]
            main = label[: -len(city) - 2] if city and label.endswith(", " + city) else label
            rows.append((i, r["kind"], label, float(r["lat"]), float(r["lon"]), float(r["weight"])))
            texts.append((i, _norm(main + " " + r["search"]), _norm(city)))
    con.executemany("INSERT INTO places VALUES (?,?,?,?,?,?)", rows)
    con.executemany("INSERT INTO fts (rowid, main, city) VALUES (?,?,?)", texts)
    con.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
    con.execute("INSERT INTO meta VALUES ('flavour', ?)", (flavour,))
    con.commit()
    con.close()
    os.replace(tmp, db)
    return flavour


def _ensure() -> dict:
    """Load (building once if needed) the index for the current search list; safe to call from any thread."""
    src = _source()
    stamp = f"{src.name}|{src.stat().st_size}|{int(src.stat().st_mtime)}" if src.exists() else ""
    if _state.get("stamp") == stamp:
        return _state
    with _lock:
        if _state.get("stamp") == stamp:
            return _state
        if not src.exists():
            log.warning("No address-search list at %s; run scripts/build_search.py", src)
            _state.clear()
            return _state
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        db = CACHE_DIR / f"search-{hashlib.md5(stamp.encode()).hexdigest()[:12]}.sqlite"
        if not db.exists():
            import time
            t = time.time()
            flavour = _build_db(src, db)
            log.info("Address search index built from %s (%s) in %.1f s", src.name, flavour, time.time() - t)
            for old in CACHE_DIR.glob("search-*.sqlite"):
                if old != db:
                    old.unlink(missing_ok=True)
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        flavour = con.execute("SELECT v FROM meta WHERE k='flavour'").fetchone()[0]
        rows = con.execute("SELECT kind, label, lat, lon FROM places ORDER BY id").fetchall()
        con.close()
        _state.clear()
        _state.update(stamp=stamp, db=db, flavour=flavour,
                      kind=np.array([r[0] for r in rows]), label=[r[1] for r in rows],
                      lat=np.array([r[2] for r in rows]), lon=np.array([r[3] for r in rows]))
        log.info("Address search ready: %d entries", len(rows))
        return _state


def warm_up():
    """Build/load the index in the background at startup so the first visitor doesn't wait."""
    threading.Thread(target=lambda: _safe(_ensure), daemon=True, name="search-index").start()


def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception:
        log.exception("Address search index failed")


# ------------------------------------------------------------------------------------------- search
def _local(query: str, focus: tuple) -> list[dict]:
    st = _ensure()
    if not st:
        return []
    words = _norm(query).split()
    if not words:
        return []
    prefixes = " ".join(f"{w}*" for w in words)
    con = sqlite3.connect(f"file:{st['db']}?mode=ro", uri=True)
    try:
        sql = ("SELECT p.kind, p.label, p.lat, p.lon, p.weight FROM fts JOIN places p ON p.id = fts.rowid "
               "WHERE fts MATCH ? LIMIT 3000")
        # words in the name/street first; with 2+ words also let one be the city ("franklin st chapel hill").
        # A single word isn't matched against cities, or "dur" would match every address in Durham.
        main_only = " ".join(f"main:{w}*" for w in words) if st["flavour"] == "fts4" else f"main : ({prefixes})"
        found = con.execute(sql, (main_only,)).fetchall()
        if len(words) > 1 or not found:
            have = {r[1] for r in found}
            found += [r for r in con.execute(sql, (prefixes,)).fetchall() if r[1] not in have]
    finally:
        con.close()
    qn = " ".join(words)
    numbers = {w for w in words if w.isdigit()}
    street_query = not numbers and any(w in STREET_WORDS for w in words)  # "main st", "franklin st chapel hill"
    typed_short = any(w in SHORT for w in words)  # only then compare against short forms (saves time)
    flat, flon = focus
    scored = []
    for kind, label, lat, lon, weight in found:
        ln = _norm(label)
        lwords = set(ln.split())
        name = _norm(label.split(",", 1)[0]).split()  # the name part: "The Streets at Southpoint"
        name = name + [ABBREV[w] for w in name if w in ABBREV] + _aliases(" ".join(name)).split()
        s = KIND_SCORE.get(kind, 1.0) + (1.5 * weight if kind == "place" else 0.0)
        if kind == "address" and numbers and ln.split(" ", 1)[0] in numbers:
            s += 3.0  # the house number they typed
        # typed words found in the name itself (last one may still be half-typed), not only in its street address
        if all(w in name for w in words[:-1]) and any(n.startswith(words[-1]) for n in name):
            s += 1.0
        name_txt = _norm(label.split(",", 1)[0])
        if qn == name_txt or (typed_short and qn == short_forms(name_txt)):
            s += 1.0  # exactly the name: "Chapel Hill" the town before "Chapel Hill Road Park"
        if ln.startswith(qn) or (typed_short and (short_forms(ln) or ln).startswith(qn)):
            s += 0.5
        if street_query and kind == "street":
            s += 1.5
        s += 0.5 * sum(w in lwords for w in words) / len(words)  # whole words, not just prefixes
        d_km = math.hypot(lat - flat, (lon - flon) * math.cos(math.radians(flat))) * 111.0
        s -= min(d_km, 40.0) / 20.0
        s -= len(label) / 200.0
        scored.append((s, kind, label, lat, lon))
    scored.sort(key=lambda x: -x[0])
    out, kept, points = [], [], set()
    for _, kind, label, lat, lon in scored:
        # the same spot mapped twice (e.g. a station's node and its building): keep the better-ranked one.
        # Exactly the same point (a business mapped with its street address) is one option whatever the kind:
        # the app keys dropdown options by location, so a second one would be dropped there anyway.
        point = (round(lat, 6), round(lon, 6))
        if point in points or any(k == kind and abs(a - lat) < 0.00025 and abs(b - lon) < 0.0003 for k, a, b in kept):
            continue
        points.add(point)
        kept.append((kind, lat, lon))
        out.append({"label": label, "lat": round(lat, 6), "lon": round(lon, 6)})
        if len(out) >= MAX_RESULTS * 2:
            break
    return out


def search(query: str, bbox: tuple, focus: tuple) -> list[dict]:
    query = (query or "").strip()
    if len(query) < 3:
        return []
    out, seen = [], set()
    _add(out, seen, airports.for_query(query), bbox)  # "RDU", "CLT airport": the terminals first
    try:
        _add(out, seen, _swap_airports(_local(query, tuple(focus))), bbox)
    except Exception as e:
        log.warning("Address search failed for %r: %s", query, e)
    if PHOTON_URL and len(out) < MAX_RESULTS:
        try:
            _add(out, seen, parse(json.loads(_fetch(query.lower(), tuple(bbox), tuple(focus))), bbox), bbox)
        except Exception as e:
            log.warning("Photon failed for %r: %s", query, e)
    return out[:MAX_RESULTS]


def _swap_airports(results: list[dict]) -> list[dict]:
    """The map's own entry for an airport (typed by name, e.g. "Raleigh-Durham International") is one point for
    the whole airport: offer its passenger terminals instead, like a search for "RDU" does."""
    names = {_norm(name): code for code, (name, _osm, _t) in airports.AIRPORTS.items()}
    out = []
    for r in results:
        code = next((c for n, c in names.items() if _norm(r["label"]).startswith(n)), None)
        out += airports.terminals(code) if code else [r]
    return out


def reverse(lat: float, lon: float) -> str | None:
    """Name for a dropped pin: the address within 60 m, else a named place within 60 m, else 'Near <street>'
    within 250 m. None if nothing is close (the app then shows the coordinates)."""
    for code in airports.AIRPORTS:  # a pin at an airport terminal: same label the search shows
        for t in airports.terminals(code):
            if math.hypot(t["lat"] - lat, (t["lon"] - lon) * math.cos(math.radians(lat))) * 111_000.0 <= 150:
                return t["label"]
    try:
        st = _ensure()
        if st:
            d = np.hypot(st["lat"] - lat, (st["lon"] - lon) * math.cos(math.radians(lat))) * 111_000.0
            for kind, limit in REVERSE_M.items():
                m = np.where(st["kind"] == kind, d, np.inf)
                i = int(np.argmin(m))
                if m[i] <= limit:
                    return st["label"][i] if kind != "street" else f"Near {st['label'][i]}"
    except Exception as e:
        log.warning("Pin lookup failed for %s,%s: %s", lat, lon, e)
    if PHOTON_URL:
        try:
            feats = json.loads(_fetch_reverse(round(lat, 5), round(lon, 5))).get("features", [])
            return label_for(feats[0].get("properties", {})) if feats else None
        except Exception as e:
            log.warning("Photon reverse failed for %s,%s: %s", lat, lon, e)
    return None


def _add(out: list, seen: set, items: list[dict], bbox) -> None:
    """Append results that are inside the coverage box and not already listed."""
    min_lon, min_lat, max_lon, max_lat = bbox
    for it in items:
        if len(out) >= MAX_RESULTS:
            return
        if it["label"] not in seen and min_lat <= it["lat"] <= max_lat and min_lon <= it["lon"] <= max_lon:
            seen.add(it["label"])
            out.append(it)


# ------------------------------------------------------------------- optional: your own Photon server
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
