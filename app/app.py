"""Durham, NC Multimodal Trip Planner: Dash UI over R5 (r5r's Java core by default, or r5py)."""
from __future__ import annotations

import proj_env  # noqa: F401  (must run before rasterio/pyproj load)

import logging
import os
import re
import threading
import urllib.parse
from collections import OrderedDict
from datetime import date, datetime, timedelta

import dash_leaflet as dl
from dash import ALL, Dash, Input, Output, State, ctx, dcc, html, no_update
from dash.exceptions import PreventUpdate

import access
import geocode
import heatmap
import planner
import access_map
import routing
import schedule

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("trip-planner")

# ---------------------------------------------------------------- data (loaded once at startup)
network = routing.load_network()
try:
    sched = schedule.Schedule(routing.GTFS_PATHS)
except Exception:  # the planner still works without it, just without route names / next-bus hints
    log.exception("Could not read GTFS for schedule lookups")
    sched = None
log.info("Network ready. DEM tiles: %s", [p.name for p in routing.DEM_PATHS])


def _warm_up():
    """Plan one hidden trip per mode right after startup, in the background. The first search after a
    start pays a one-time ~1 s warm-up (Java compiling its hot code, first schedule and map lookups);
    this way no visitor does. Durham Station -> NCCU, next weekday at 8 am."""
    import time
    t0 = time.time()
    try:
        dep = routing.local_now().replace(hour=8, minute=0) + timedelta(days=1)
        while dep.weekday() >= 5:
            dep += timedelta(days=1)
        stops = [(35.996249, -78.905576), (35.970665, -78.894799)]
        for mode in ("TRANSIT_WALK", "TRANSIT_BIKE", "WALK", "BICYCLE", "CAR"):
            planner.plan(network, sched, stops, [mode], dep, "total_time")
        if hasattr(network, "reach"):  # 'What can I reach?' tab: the first grid per mode takes a few seconds
            # same 60-minute box the tab uses, so these linked grids get reused by real clicks
            for mode in ("WALK", "BICYCLE", "TRANSIT_WALK", "TRANSIT_BIKE", "CAR"):
                network.reach(stops[0], mode, dep, access.MAX_MINUTES, access.ZOOM)
            if routing.REGION == "nc":  # statewide: also the biggest other metros, for the commonest modes
                for lat, lon in ((35.7796, -78.6382), (35.2271, -80.8431), (36.0726, -79.7920)):  # Raleigh, Charlotte, Greensboro
                    for mode in ("TRANSIT_WALK", "CAR"):
                        network.reach((lat, lon), mode, dep, access.MAX_MINUTES, access.ZOOM)
        log.info("Warm-up done in %.1f s", time.time() - t0)
    except Exception:  # never let the warm-up take the app down
        log.exception("Warm-up trip failed (the app still works)")
    heatmap.start(network)  # Durham access map: load it, or work it out in the background


if os.environ.get("WARM_UP", "1") != "0":
    threading.Thread(target=_warm_up, name="warm-up", daemon=True).start()
else:
    heatmap.start(network)

MIN_LON, MIN_LAT, MAX_LON, MAX_LAT = routing.BBOX
COVER = [[MIN_LAT, MIN_LON], [MAX_LAT, MAX_LON]]
STATEWIDE = routing.REGION == "nc"
# REGION=nc: an area picker moves the map and steers address search; trips work anywhere in the state.
# (key, label, [[south, west], [north, east]])
AREAS = [
    ("triangle", "Triangle (Durham, Raleigh, Chapel Hill)", [[35.62, -79.20], [36.15, -78.45]]),
    ("charlotte", "Charlotte area (with Concord, Kannapolis)", [[35.00, -81.10], [35.55, -80.45]]),
    ("triad", "Triad (Greensboro, Winston-Salem, High Point)", [[35.85, -80.45], [36.25, -79.65]]),
    ("asheville", "Asheville", [[35.45, -82.75], [35.70, -82.40]]),
    ("wilmington", "Wilmington", [[34.10, -78.00], [34.35, -77.75]]),
    ("burlington", "Burlington", [[36.03, -79.52], [36.13, -79.38]]),
    ("rocky_mount", "Rocky Mount", [[35.88, -77.88], [36.02, -77.70]]),
    ("jacksonville", "Jacksonville", [[34.70, -77.50], [34.82, -77.33]]),
    ("fayetteville", "Fayetteville (no bus schedule on file)", [[34.95, -79.05], [35.15, -78.80]]),
    ("state", "All of North Carolina", COVER),
]
AREA_BOUNDS = {k: b for k, _, b in AREAS}
DEFAULT_AREA = "triangle"


def area_center(key: str | None) -> dict:
    (s_, w_), (n_, e_) = AREA_BOUNDS.get(key or DEFAULT_AREA, COVER)
    return {"lat": (s_ + n_) / 2, "lon": (w_ + e_) / 2}


CENTER = area_center(DEFAULT_AREA) if STATEWIDE else {"lat": 35.9940, "lon": -78.8986}
START_BOUNDS = AREA_BOUNDS[DEFAULT_AREA] if STATEWIDE else COVER
OUTSIDE_MSG = ("That spot is outside North Carolina." if STATEWIDE else
               "That spot is outside the area this planner covers. Pick a point inside the outlined box.")
TITLE = "North Carolina Multimodal Trip Planner" if STATEWIDE else "Durham, NC Multimodal Trip Planner"
# OpenStreetMap's own tiles: free, no key, fine for light traffic with attribution
# (https://operations.osmfoundation.org/policies/tiles/). Carto's raster tiles now need an API key.
TILE_URL = os.environ.get("MAP_TILES", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
TILE_ATTR = os.environ.get("MAP_TILES_ATTRIBUTION",
                           '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors')
# Light map (default): the same OpenStreetMap tiles shown in grey (styles.css .tiles-light), so routes and
# reach areas stand out. With a free CARTO key in CARTO_KEY (.env on the server, never in git) it switches
# to CARTO's Positron, a map drawn light on purpose (https://carto.com/basemaps).
CARTO_KEY = os.environ.get("CARTO_KEY", "").strip()


def base_layers():
    if CARTO_KEY:
        light = dl.TileLayer(url="https://basemaps.cartocdn.com/rastertiles/light_all/{z}/{x}/{y}.png?key=" + CARTO_KEY,
                             attribution=TILE_ATTR + ' &copy; <a href="https://carto.com/attributions">CARTO</a>',
                             maxZoom=19)
    else:
        light = dl.TileLayer(url=TILE_URL, attribution=TILE_ATTR, maxZoom=19, className="tiles-light")
    return dl.LayersControl(position="topright", children=[
        dl.BaseLayer(light, name="Light map", checked=True),
        dl.BaseLayer(dl.TileLayer(url=TILE_URL, attribution=TILE_ATTR, maxZoom=19), name="Standard map"),
    ])
MAX_STOPS = 5  # start + up to 4 destinations
MODES = [  # (id suffix, label)
    ("COMPARE", "Compare all"),
    ("TRANSIT_WALK", "Bus + walk 🚶🚌"),
    ("TRANSIT_BIKE", "Bus + bike 🚲🚌"),
    ("CAR", "Drive 🚗"),
    ("SHARED_RIDE", "Ride-hail 🚕"),
    ("BICYCLE", "Bike 🚲"),
    ("WALK", "Walk 🚶"),
]
LEG_OPTIONS = [{"label": lbl, "value": m} for m, lbl in MODES[1:]]
COORD_RE = re.compile(r"^\s*(-?\d{1,3}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")


def parse_value(v):
    """Dropdown values are 'lat,lon' strings."""
    if not v:
        return None
    lat, lon = map(float, v.split(","))
    return lat, lon


def to_value(lat, lon):
    return f"{lat:.6f},{lon:.6f}"


# ---------------------------------------------------------------- map (Leaflet: clicks give the exact point)
def stop_labels(n):
    if n <= 2:
        return ["Start", "Destination"][:n]
    return ["Start"] + [f"Stop {k}" for k in range(1, n - 1)] + ["End"]


def map_component():
    return html.Div(className="map-wrap", children=[
        dl.Map(id="map", center=[CENTER["lat"], CENTER["lon"]], zoom=11, doubleClickZoom=False,
               viewport={"bounds": START_BOUNDS, "transition": "fitBounds"}, style={"width": "100%", "height": "100%"},
               children=[
                   base_layers(),
                   *([] if STATEWIDE else [dl.Rectangle(bounds=COVER, fill=False, color="#94a3b8", weight=2,
                                                        dashArray="6 6", interactive=False)]),
                   dl.LayerGroup(id="reach-layer"),
                   dl.LayerGroup(id="route-layer"),
                   dl.LayerGroup(id="pin-layer"),
                   dl.LayerGroup(id="acc-pin-layer"),
               ]),
        html.Div(id="legend", className="legend"),
    ])


def segments(lons, lats):
    """Our lines are lon/lat lists with None between pieces; Leaflet wants [[lat, lon], ...] per piece."""
    out, cur = [], []
    for x, y in zip(lons, lats):
        if x is None or y is None:
            if len(cur) > 1:
                out.append(cur)
            cur = []
        else:
            cur.append([y, x])
    if len(cur) > 1:
        out.append(cur)
    return out


def padded_bounds(lats, lons, pad=0.12):
    s_, n_, w_, e_ = min(lats), max(lats), min(lons), max(lons)
    dy, dx = max(n_ - s_, 0.004) * pad, max(e_ - w_, 0.004) * pad
    return [[s_ - dy, w_ - dx], [n_ + dy, e_ + dx]]


# ---------------------------------------------------------------- layout
app = Dash(__name__, title=TITLE.replace(", NC", ""), suppress_callback_exceptions=True,
           meta_tags=[{"name": "viewport", "content": "width=device-width, initial-scale=1"}])
server = app.server
# Durham access map: its own page at /access-map/ on the same server
access_map.init(server, base_layers, os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets"))

HOURS = [{"label": f"{h % 12 or 12} {'AM' if h < 12 else 'PM'}", "value": h} for h in range(24)]
MINUTES = [{"label": f"{m:02d}", "value": m} for m in range(0, 60, 5)]
CRITERIA = [
    {"label": "Fastest", "value": "total_time"},
    {"label": "Fewest transfers", "value": "transfers"},
    {"label": "Least waiting", "value": "wait_time"},
    {"label": "Least walking or biking", "value": "walking_biking_distance"},
]
SLOT_LABELS = ["From", "To"] + ["Then to"] * (MAX_STOPS - 2)


def slot(i):
    children = [dcc.Dropdown(id=f"stop-{i}", options=[], value=None, searchable=True, clearable=True,
                             placeholder="Search a place or address, or click the map", className="stop-dd")]
    if i >= 2:
        children.append(html.Button("×", id=f"remove-{i}", n_clicks=0, className="icon-btn", title="Remove this stop"))
    return html.Div(id=f"slot-{i}", className="slot", style={} if i < 2 else {"display": "none"}, children=[
        html.Label(SLOT_LABELS[i], className="lbl"), html.Div(children, className="slot-row")])


def leg_mode(i):
    return html.Div(id=f"leg-wrap-{i}", style={"display": "none"}, className="leg-mode", children=[
        html.Label(f"Segment {i + 1} mode", className="lbl small"),
        dcc.Dropdown(id=f"leg-mode-{i}", options=LEG_OPTIONS, value="TRANSIT_WALK", clearable=False)])


def subtitle():
    if STATEWIDE:
        feed = (f" Bus schedules from {len(sched.feeds)} NC transit agencies; each has its own dates (the soonest "
                f"runs through {planner.fmt_date(sched.first_end, year=True)})." if sched and sched.feeds else "")
        return f"Compare bus, bike, walking, driving and ride-hail trips anywhere in North Carolina.{feed}"
    feed = f" Bus schedules (GoDurham) on file through {planner.fmt_date(sched.end, year=True)}." if sched else ""
    return ("Compare bus, bike, walking, driving and ride-hail trips within Durham and nearby areas "
            f"(the outlined box on the map).{feed}")


ACC_MODES = [("TRANSIT_WALK", "Bus + walk"), ("TRANSIT_BIKE", "Bus + bike"), ("WALK", "Walk"), ("BICYCLE", "Bike"),
             ("CAR", "Drive")]
ACC_MODE_WORDS = {"TRANSIT_WALK": "bus + walking", "TRANSIT_BIKE": "bus + biking", "WALK": "walking", "BICYCLE": "bike",
                  "CAR": "car"}
ACC_WHEN = [("weekday_am", "Weekday 8 AM"), ("saturday", "Saturday noon"), ("now", "Leave now")]
REACH_COLOR = "#2563eb"
MAX_PINS = 400  # map pins on the Access tab (statewide drives can reach thousands of places)
# the starting spot: a dark map pin, unlike any place colour
START_ICON = {"className": "start-pin", "iconSize": [30, 40], "iconAnchor": [15, 39], "popupAnchor": [0, -36],
              "html": '<svg width="30" height="40" viewBox="0 0 30 40"><path d="M15 39C15 39 28 24 28 14A13 13 0 0 0 2 14'
                      'C2 24 15 39 15 39Z" fill="#111827" stroke="#fff" stroke-width="2.5"/>'
                      '<circle cx="15" cy="14" r="5" fill="#fff"/></svg>'}


def place_icon(cat: str) -> dict:
    """Round white badge with the category's emoji and a ring in its colour."""
    return {"className": "place-marker", "iconSize": [26, 26], "iconAnchor": [13, 13], "popupAnchor": [0, -13],
            "html": f'<div class="place-icon" style="border-color:{access.CAT_COLOR[cat]}">{access.CAT_ICON[cat]}</div>'}


def place_badge(cat: str):
    return html.Span(access.CAT_ICON[cat], className="place-badge", title=access.CAT_LABEL[cat],
                     style={"borderColor": access.CAT_COLOR[cat]})


def access_panel():
    return [
        html.Section(className="panel controls", children=[
            html.Label("From", className="lbl"),
            dcc.Dropdown(id="acc-from", options=[], value=None, searchable=True, clearable=True,
                         placeholder="Search a place or address, or click the map", className="stop-dd"),
            html.Div(id="acc-msg", className="msg"),
            html.Label("Get around by", className="lbl"),
            dcc.RadioItems(id="acc-mode", value="TRANSIT_WALK", className="radios",
                           options=[{"label": lbl, "value": m} for m, lbl in ACC_MODES]),
            html.Label("Within", className="lbl"),
            dcc.RadioItems(id="acc-minutes", value=30, className="radios",
                           options=[{"label": f"{m} min", "value": m} for m in (15, 30, 45, 60)]),
            html.Label("When (matters for buses)", className="lbl"),
            dcc.RadioItems(id="acc-when", value="weekday_am", className="radios",
                           options=[{"label": lbl, "value": v} for v, lbl in ACC_WHEN]),
            html.Label("Show", className="lbl"),
            dcc.Checklist(id="acc-groups", value=["health", "grocery", "pharmacy"], className="radios",
                          options=[{"label": lbl, "value": g} for g, lbl, _ in access.GROUPS]),
            html.Div(className="actions", children=[
                html.Button("Show what I can reach", id="acc-go", n_clicks=0, className="btn primary")]),
        ]),
        html.Section(className="panel results", children=[
            dcc.Loading(type="circle", delay_show=700, overlay_style={"visibility": "visible", "opacity": 0.55},
                        children=html.Div(id="acc-results", className="results-body", children=html.P(
                            "Pick a starting point (search or click the map) to see everywhere you can get to, "
                            "and the hospitals, grocery stores and other places inside that area."
                            + (" The first map in a new part of the state takes about 15 seconds to set up; "
                               "nearby starting points after that take a second or two." if STATEWIDE else ""),
                            className="hint"))),
        ]),
    ]


def serve_layout():
    today = routing.local_now().date()
    return html.Div(className="page", children=[
        dcc.Store(id="selected-mode", data="COMPARE"),
        dcc.Store(id="selected-plan", data=0),
        dcc.Store(id="n-stops", data=2),
        dcc.Store(id="suggest"),
        dcc.Store(id="recalc", data=0),
        dcc.Location(id="url", refresh=False),
        dcc.Store(id="prefer-row"),
        dcc.Store(id="share-query"),
        dcc.Store(id="tw-done"),
        dcc.Store(id="tb-done"),
        dcc.Store(id="render-key"),
        dcc.Store(id="map-key"),
        dcc.Interval(id="poll", interval=700, disabled=True),
        dcc.Store(id="view", data="trip"),
        html.Header(className="header", children=[
            html.H1(TITLE),
            html.P(subtitle(), className="sub")]),
        html.Div(className="main", children=[
          html.Div(className="left-col", children=[
            html.Div(className="tabs", children=[
                html.Button("Plan a trip", id="tab-trip", n_clicks=0, className="mode-btn active"),
                html.Button("What can I reach?", id="tab-access", n_clicks=0, className="mode-btn"),
                html.A("Durham access map", href="/access-map/", className="tab-link",
                       title="Every block of Durham coloured by how easy it is to reach everyday places; data downloadable"),
            ]),
            html.Div(id="access-view", style={"display": "none"}, children=access_panel()),
            html.Div(id="trip-view", children=[
            html.Section(className="panel controls", children=[
                html.Div(style={} if STATEWIDE else {"display": "none"}, children=[
                    html.Label("Area", className="lbl"),
                    dcc.Dropdown(id="area", options=[{"label": lbl, "value": k} for k, lbl, _ in AREAS],
                                 value=DEFAULT_AREA, clearable=False, searchable=False, className="area-dd"),
                    html.P("Moves the map and steers address search. Trips can start and end anywhere in NC.",
                           className="hint")]),
                *[slot(i) for i in range(MAX_STOPS)],
                html.Button("+ Add a stop", id="add-stop", n_clicks=0, className="link-btn"),
                html.Div(id="map-msg", className="msg"),
                html.Label("Modes", className="lbl"),
                dcc.RadioItems(id="trip-mode", value="same", className="radios", options=[
                    {"label": "Same mode for the whole trip", "value": "same"},
                    {"label": "Different mode per segment", "value": "different"}]),
                *[leg_mode(i) for i in range(MAX_STOPS - 1)],
                html.Label("When", className="lbl"),
                dcc.RadioItems(id="dep-radio", value="now", className="radios", options=[
                    {"label": "Leave now", "value": "now"}, {"label": "Choose a time", "value": "future"}]),
                html.Div(id="dep-div", style={"display": "none"}, className="dep-row", children=[
                    dcc.DatePickerSingle(id="dep-date", date=today, min_date_allowed=today - timedelta(days=1),
                                         max_date_allowed=((min(sched.end, today + timedelta(days=365)) if STATEWIDE else sched.end)
                                                           if sched else None), display_format="ddd, MMM D"),
                    dcc.Dropdown(id="dep-hour", options=HOURS, value=8, clearable=False, className="time-dd"),
                    dcc.Dropdown(id="dep-minute", options=MINUTES, value=0, clearable=False, className="time-dd"),
                ]),
                html.Label("Bus trips: prefer", className="lbl"),
                dcc.Dropdown(id="criteria", options=CRITERIA, value="total_time", clearable=False),
                html.Label("Your weight, for calories (lb)", className="lbl", htmlFor="weight"),
                html.Div(className="weight-row", children=[
                    dcc.Input(id="weight", type="number", min=60, max=500, step=1, value=planner.DEFAULT_WEIGHT_LB,
                              debounce=True, persistence=True, persistence_type="local", className="weight-input"),
                    html.Span(f"{planner.DEFAULT_WEIGHT_LB} lb is an average adult. Change it to yours; "
                              "it stays in this browser only.", className="hint small"),
                ]),
                html.Div(className="actions", children=[
                    html.Button("Plan trip", id="calc", n_clicks=0, className="btn primary"),
                    html.Button("Start over", id="start-over", n_clicks=0, className="btn"),
                ]),
            ]),
            html.Section(className="panel results", children=[
                html.Div(id="mode-bar", className="mode-bar", children=[
                    html.Button(lbl, id=f"mode-{m}", n_clicks=0, className="mode-btn active" if m == "COMPARE" else "mode-btn")
                    for m, lbl in MODES]),
                html.Div(id="calc-msg", className="msg"),
                html.Div(id="share-row", className="share-row", style={"display": "none"}, children=[
                    html.Span("Share this trip", className="lbl small"),
                    dcc.Input(id="share-url", type="text", readOnly=True, className="share-input"),
                    dcc.Clipboard(target_id="share-url", title="Copy link", className="copy-btn"),
                ]),
                dcc.Loading(type="circle", delay_show=700, overlay_style={"visibility": "visible", "opacity": 0.55},
                            children=[dcc.Store(id="result"), html.Div(id="results", className="results-body", children=html.P(
                    "Pick a start and a destination, then press Plan trip.", className="hint"))]),
            ]),
            ]),
          ]),
          html.Div(className="right-col", children=[map_component()]),
        ]),
        html.Footer(className="footer", children=[
            "Map data © ", html.A("OpenStreetMap contributors", href="https://www.openstreetmap.org/copyright", target="_blank"),
            ". Bus schedules: " + (f"{len(sched.feeds)} NC agencies via the Mobility Database" if STATEWIDE and sched
                                   else "GoDurham") + ". Routing: R5 via " + ("r5py" if routing.ENGINE == "r5py" else "r5r") + ". Address search: Photon by komoot. "
            "Times and ride-hail fares are estimates."]),
    ])


app.layout = serve_layout


# ---------------------------------------------------------------- stops: search, map clicks, add/remove
STOP_IDS = [f"stop-{i}" for i in range(MAX_STOPS)]


@app.callback(
    [Output(s, "options") for s in STOP_IDS] + [Output(s, "value") for s in STOP_IDS]
    + [Output(f"slot-{i}", "style") for i in range(2, MAX_STOPS)] + [Output("map-msg", "children"), Output("n-stops", "data")],
    [Input("map", "clickData")] + [Input(s, "search_value") for s in STOP_IDS]
    + [Input("add-stop", "n_clicks")] + [Input(f"remove-{i}", "n_clicks") for i in range(2, MAX_STOPS)]
    + [Input("start-over", "n_clicks")],
    [State(s, "value") for s in STOP_IDS] + [State(s, "options") for s in STOP_IDS] + [State("n-stops", "data"),
                                                                                       State("view", "data"),
                                                                                       State("area", "value")],
    prevent_initial_call=True,
)
def stops_cb(click, *args):
    k = MAX_STOPS
    # args: k searches, add-stop, (k-2) removes, start-over | k values, k options, n-stops
    searches = args[:k]
    values = list(args[2 * k: 3 * k])
    options = list(args[3 * k: 4 * k])
    n = args[4 * k] or 2
    trig = ctx.triggered_id
    msg = no_update
    keep_opts = [no_update] * k

    def out(opts=None, vals=None, n_new=n, message=msg):
        styles = [{} if i < n_new else {"display": "none"} for i in range(2, k)]
        return (opts or keep_opts) + (vals or [no_update] * k) + styles + [message, n_new]

    if trig == "start-over":
        return out([[] for _ in range(k)], [None] * k, 2, "")

    if trig in STOP_IDS:  # typing in a stop box
        i = STOP_IDS.index(trig)
        q = searches[i] or ""
        if not q.strip():
            raise PreventUpdate
        current = [o for o in (options[i] or []) if o["value"] == values[i]]
        m = COORD_RE.match(q)
        if m:
            lat, lon = float(m.group(1)), float(m.group(2))
            found = [{"label": f"{lat:.5f}, {lon:.5f}", "value": to_value(lat, lon), "search": q}]
        else:
            found = [{"label": r["label"], "value": to_value(r["lat"], r["lon"]), "search": f"{q} {r['label']}"}
                     for r in geocode.search(q, routing.BBOX, tuple(area_center(args[-1]).values()))]
            if not found and len(q.strip()) >= 3:
                found = [{"label": f"No matches in {routing.AREA_NAME} for “{q}”", "value": "none", "disabled": True, "search": q}]
        opts = list(keep_opts)
        opts[i] = current + [o for o in found if o["value"] not in {c["value"] for c in current}]
        return out(opts)

    if trig == "add-stop":
        if n >= k:
            return out(message="You can plan up to 4 stops after your start.")
        return out(n_new=n + 1, message="")

    if isinstance(trig, str) and trig.startswith("remove-"):
        i = int(trig.split("-")[1])
        vals = values[:i] + values[i + 1:] + [None]
        opts = options[:i] + options[i + 1:] + [[]]
        return out(opts, vals, n - 1, "")

    if trig == "map" and click:
        if args[-2] == "access":
            raise PreventUpdate  # the reach tab handles map clicks while it is open
        ll = click.get("latlng")
        lat, lon = (ll["lat"], ll["lng"]) if isinstance(ll, dict) else (ll[0], ll[1])
        if not routing.in_coverage(lat, lon):
            return out(message=OUTSIDE_MSG)
        empty = [i for i in range(n) if not values[i]]
        if not empty:
            return out(message="All stops are filled. Clear one (×) or add a stop to drop a new pin.")
        i = empty[0]
        v = to_value(lat, lon)
        opts, vals = list(keep_opts), [no_update] * k
        label = geocode.reverse(lat, lon) or f"Pin at {lat:.5f}, {lon:.5f}"
        opts[i] = [{"label": label, "value": v}]
        vals[i] = v
        return out(opts, vals, n, "")
    raise PreventUpdate


@app.callback([Output(f"leg-wrap-{i}", "style") for i in range(MAX_STOPS - 1)] + [Output("mode-bar", "style")],
              Input("trip-mode", "value"), Input("n-stops", "data"))
def leg_modes_cb(trip_mode, n):
    diff = trip_mode == "different"
    return [{} if diff and i < (n or 2) - 1 else {"display": "none"} for i in range(MAX_STOPS - 1)] + \
        [{"display": "none"} if diff else {}]


@app.callback(Output("dep-div", "style"), Input("dep-radio", "value"))
def dep_cb(v):
    return {} if v == "future" else {"display": "none"}


# ---------------------------------------------------------------- planning
MODE_IDS = [f"mode-{m}" for m, _ in MODES]


@app.callback(
    [Output("result", "data"), Output("selected-plan", "data"), Output("selected-mode", "data"), Output("calc-msg", "children")]
    + [Output(b, "className") for b in MODE_IDS],
    [Input("calc", "n_clicks"), Input("criteria", "value"), Input("recalc", "data"), Input("start-over", "n_clicks")]
    + [Input(b, "n_clicks") for b in MODE_IDS],
    [State(s, "value") for s in STOP_IDS] + [State("n-stops", "data")] + [State(f"leg-mode-{i}", "value") for i in range(MAX_STOPS - 1)]
    + [State("trip-mode", "value"), State("dep-radio", "value"), State("dep-date", "date"), State("dep-hour", "value"),
       State("dep-minute", "value"), State("selected-mode", "data"), State("result", "data"),
       State("selected-plan", "data"), State("prefer-row", "data")],
    prevent_initial_call=True,
)
def plan_cb(_calc, criteria, _recalc, _reset, *args):
    rest = args[len(MODE_IDS):]
    values = rest[:MAX_STOPS]
    n = rest[MAX_STOPS] or 2
    leg_modes = list(rest[MAX_STOPS + 1: MAX_STOPS + 1 + MAX_STOPS - 1])
    trip_mode, dep_radio, dep_date, dep_hour, dep_minute, selected, prev, prev_sel, prefer_row = rest[2 * MAX_STOPS:]
    trig = ctx.triggered_id
    trigs = {t["prop_id"].split(".")[0] for t in ctx.triggered}

    def classes(sel):
        return ["mode-btn active" if b == f"mode-{sel}" else "mode-btn" for b in MODE_IDS]

    if trig == "start-over":
        return [None, 0, "COMPARE", ""] + classes("COMPARE")
    if trig in MODE_IDS:
        selected = trig.removeprefix("mode-")

    stops = [parse_value(v) for v in values[:n] if v and v != "none"]
    if len(stops) < 2 or not values[0] or not values[1]:
        msg = "Pick a start and a destination: search for a place or click the map." if trig == "calc" else ""
        return [no_update, no_update, selected, msg] + classes(selected)
    outside = [stop_labels(len(stops))[k] for k, s in enumerate(stops) if not routing.in_coverage(*s)]
    if outside:
        return [no_update, no_update, selected, f"{', '.join(outside)} is outside the area this planner covers."] + classes(selected)

    if dep_radio == "future" and dep_date and dep_hour is not None and dep_minute is not None:
        departure = datetime.combine(date.fromisoformat(dep_date[:10]), datetime.min.time()).replace(hour=int(dep_hour), minute=int(dep_minute))
    else:
        departure = routing.local_now()
        # switching mode or bus preference for the same trip a moment later: keep the same "now" so cached results
        # are reused (R5 is only asked again when the trip or time really changes)
        if prev and trig != "calc":
            before = datetime.fromisoformat(prev["departure"])
            same_stops = prev["plans"] and prev["plans"][0].get("stops") == [list(s) for s in stops]
            if same_stops and timedelta(0) <= departure - before <= timedelta(minutes=10):
                departure = before

    n_legs = len(stops) - 1
    if trip_mode == "different":
        plans = [planner.plan(network, sched, stops, [m or "TRANSIT_WALK" for m in leg_modes[:n_legs]], departure, criteria)]
        kind = "single"
    elif selected == "COMPARE":
        plans = planner.compare_fast(network, sched, stops, departure, criteria)  # bus rows filled in by fill_* below
        kind = "compare"
    else:
        plans = [planner.plan(network, sched, stops, [selected] * n_legs, departure, criteria)]
        kind = "single"

    # default selection: fastest plan that actually works as asked...
    ok = [k for k, p in enumerate(plans) if p["status"] == "ok"]
    best = min(ok, key=lambda k: plans[k]["seconds"]) if ok else 0
    same_trip = bool(prev and prev.get("plans") and prev["plans"][0].get("stops") == [list(s) for s in stops])
    if kind == "compare" and "criteria" in trigs and same_trip and prev.get("kind") == "compare" \
            and prev_sel is not None and prev_sel < len(plans):
        best = prev_sel  # ...but changing the bus preference keeps you on the row you were looking at
    if kind == "compare" and "recalc" in trigs and prefer_row:  # opened from a share link
        best = next((k for k, p in enumerate(plans) if p["modes"][0] == prefer_row), best)
    result = {"kind": kind, "plans": plans, "departure": departure.isoformat(), "criteria": criteria,
              "id": f"{datetime.now().timestamp()}"}
    return [result, best, selected, ""] + classes(selected)


# Bus rows of Compare all are computed by separate callbacks after the fast modes are on screen. Their results go
# into this in-process store (one gunicorn worker) and the page polls for them: if the bus results were Dash
# outputs feeding the results panel, Dash would hold the whole panel back until the slowest bus query finished.
FILLS: OrderedDict = OrderedDict()
FILLS_LOCK = threading.Lock()


def _fill(result, mode):
    if not result or result.get("kind") != "compare":
        raise PreventUpdate
    idx = next((k for k, p in enumerate(result["plans"]) if p["status"] == "pending" and p["modes"][0] == mode), None)
    if idx is None:
        raise PreventUpdate
    stops = [tuple(x) for x in result["plans"][idx]["stops"]]
    plan = planner.plan(network, sched, stops, [mode] * (len(stops) - 1),
                        datetime.fromisoformat(result["departure"]), result.get("criteria", "total_time"))
    with FILLS_LOCK:
        FILLS.setdefault(result["id"], {})[idx] = plan
        FILLS.move_to_end(result["id"])
        while len(FILLS) > 200:
            FILLS.popitem(last=False)
    return idx


@app.callback(Output("tw-done", "data"), Input("result", "data"), prevent_initial_call=True)
def fill_transit_walk(result):
    return _fill(result, "TRANSIT_WALK")


@app.callback(Output("tb-done", "data"), Input("result", "data"), prevent_initial_call=True)
def fill_transit_bike(result):
    return _fill(result, "TRANSIT_BIKE")


def merged_plans(result):
    plans = list(result["plans"])
    with FILLS_LOCK:
        for idx, plan in FILLS.get(result["id"], {}).items():
            if idx < len(plans):
                plans[idx] = plan
    return plans


@app.callback(Output("selected-plan", "data", allow_duplicate=True),
              Input({"type": "plan-row", "index": ALL}, "n_clicks"), prevent_initial_call=True)
def pick_row(clicks):
    if not ctx.triggered_id or not any(clicks):
        raise PreventUpdate
    return ctx.triggered_id["index"]


# ---------------------------------------------------------------- rendering
def _weight(value):
    """The weight box's value, or the default when it's empty or out of range."""
    try:
        w = float(value)
    except (TypeError, ValueError):
        return planner.DEFAULT_WEIGHT_LB
    return w if 60 <= w <= 500 else planner.DEFAULT_WEIGHT_LB


def kcal_text(active, weight, long=False):
    """'≈ 82 kcal' for the walking/biking in a leg or trip; '' when there is none."""
    k = planner.calories(active, weight)
    if k < 1:
        return ""
    return f"≈ {k:.0f} kcal" + (f" (estimate for {weight:.0f} lb)" if long else "")


def facts_list(facts):
    return html.Dl(className="facts", children=[c for k, v in facts for c in (html.Dt(k), html.Dd(v))])


def plan_details(plan, departure, weight=planner.DEFAULT_WEIGHT_LB):
    if plan["status"] == "pending":
        return html.P(f"Working out {plan['label'].lower()} options…", className="hint"), None
    if plan["status"] == "error":
        return html.Div(className="notice error", children=plan["error"]), None
    legs = plan["legs"]
    multi = len(legs) > 1
    children, suggest = [], None
    head = f"{plan['label']} · {planner.fmt_dur(plan['seconds'])}"
    if plan["cost"] is not None:
        head += f" · {planner.fmt_money(plan['cost'])}"
    children.append(html.H3(head, className="plan-head"))
    for k, leg in enumerate(legs):
        block = []
        if multi:
            block.append(html.H4(f"Segment {k + 1}: {planner.MODE_LABEL[leg['mode']]} · {planner.fmt_dur(leg['seconds'])}"))
        if leg.get("note"):
            block.append(html.Div(leg["note"], className="notice info"))
        if leg["status"] == "no_transit":
            nt = leg.get("no_transit", {})
            note = [html.Span(nt.get("text", "No buses at this time."))]
            if nt.get("next") and suggest is None:
                when = datetime.fromisoformat(nt["next"]) - timedelta(minutes=15)  # time to walk to the stop
                when = when.replace(minute=when.minute - when.minute % 5, second=0)
                suggest = when.isoformat()
                note.append(html.Button(f"Plan for {planner.fmt_clock(when)}", id="use-next", n_clicks=0, className="btn small"))
            block.append(html.Div(note, className="notice warn"))
        kcal = kcal_text(leg.get("active"), weight, long=True)
        block.append(facts_list(leg["facts"] + ([["Calories", kcal]] if kcal else [])))
        block.append(html.A("Open in Google Maps ↗", href=leg["gmaps"], target="_blank", className="gmaps"))
        children.append(html.Div(block, className="leg"))
    if multi:
        total_kcal = kcal_text(plan.get("active"), weight, long=True)
        children.append(facts_list([["Total time", planner.fmt_dur(plan["seconds"])], ["Total distance", f"{plan['miles']:.1f} mi"],
                                    ["Total cost", planner.fmt_money(plan["cost"])]]
                                   + ([["Total calories", total_kcal]] if total_kcal else [])))
    return html.Div(children), suggest


def compare_table(plans, selected, weight=planner.DEFAULT_WEIGHT_LB):
    ok = [p for p in plans if p["status"] == "ok"]
    fastest = min(ok, key=lambda p: p["seconds"]) if ok else None
    rows = []
    for k, p in enumerate(plans):
        if p["status"] == "pending":
            time_txt, cost_txt, note = "…", "", "Calculating…"
        elif p["status"] == "error":
            time_txt, cost_txt, note = "n/a", "", "No route"
        elif p["status"] == "no_transit":
            time_txt, cost_txt, note = "No bus", "", "See details"
        else:
            time_txt = planner.fmt_dur(p["seconds"])
            cost_txt = "fare varies" if p["cost"] is None and STATEWIDE else planner.fmt_money(p["cost"])
            note = "Fastest" if p is fastest else ""
        label = planner.MODE_LABEL[p["modes"][0]]
        kcal = kcal_text(p.get("active"), weight) if p["status"] in ("ok", "no_transit") else ""
        rows.append(html.Div(id={"type": "plan-row", "index": k}, n_clicks=0, role="button",
                             className="row" + (" sel" if k == selected else "") + (" dim" if p["status"] != "ok" else "")
                             + (" pending" if p["status"] == "pending" else ""),
                             children=[html.Span([label, html.Span(f" · {kcal}", className="row-kcal") if kcal else None],
                                                 className="row-mode"),
                                       html.Span(note, className="badge" if note == "Fastest" else "row-note"),
                                       html.Span(time_txt, className="row-time"), html.Span(cost_txt, className="row-cost")]))
    return html.Div(rows, className="compare")


@app.callback(Output("results", "children"), Output("suggest", "data"), Output("poll", "disabled"), Output("render-key", "data"),
              Input("result", "data"), Input("selected-plan", "data"), Input("poll", "n_intervals"), Input("weight", "value"),
              State("render-key", "data"))
def results_cb(result, selected, _tick, weight, last_key):
    if not result:
        return html.P("Pick a start and a destination, then press Plan trip.", className="hint"), None, True, None
    plans = merged_plans(result)
    waiting = any(p["status"] == "pending" for p in plans)
    weight = _weight(weight)
    key = [result["id"], selected, [p["status"] for p in plans], weight]
    if ctx.triggered_id == "poll" and key == last_key:
        return no_update, no_update, not waiting, no_update  # nothing new yet
    selected = selected if selected is not None and selected < len(plans) else 0
    details, suggest = plan_details(plans[selected], result["departure"], weight)
    when = datetime.fromisoformat(result["departure"])
    stamp = html.P(f"Leaving {planner.fmt_date(when, weekday=True)} at {planner.fmt_clock(when)}", className="hint")
    if result["kind"] == "compare":
        return [stamp, compare_table(plans, selected, weight), html.P("Click a row to see that route.", className="hint"),
                html.Div(details, className="detail-card")], suggest, not waiting, key
    return [stamp, html.Div(details, className="detail-card")], suggest, not waiting, key


@app.callback(Output("route-layer", "children"), Output("pin-layer", "children"), Output("legend", "children"),
              Output("map", "viewport"), Output("map-key", "data"),
              [Input(s, "value") for s in STOP_IDS] + [Input("result", "data"), Input("selected-plan", "data"),
                                                       Input("n-stops", "data"), Input("poll", "n_intervals"),
                                                       Input("view", "data")],
              State("map-key", "data"))
def map_cb(*args):
    values = args[:MAX_STOPS]
    result, selected, n, _tick, view, last_key = args[MAX_STOPS:MAX_STOPS + 6]
    if view == "access":
        return [], [], [], no_update, None
    n = n or 2
    points = [parse_value(v) for v in values[:n] if v and v != "none"]
    plan = None
    key = None
    if result and result.get("plans"):
        plans = merged_plans(result)
        selected = selected if selected is not None and selected < len(plans) else 0
        plan = plans[selected]
        key = [result["id"], selected, plan["status"]]
        if ctx.triggered_id == "poll" and key == last_key:
            raise PreventUpdate  # the route on screen is already up to date
        planned = [tuple(round(c, 5) for c in p) for p in (plan.get("stops") or [])]
        if planned != [tuple(round(c, 5) for c in p) for p in points]:
            plan = None  # the stops changed since this was planned: hide the stale route

    lines, legend, lats, lons = [], [], [], []
    if plan and plan.get("legs"):
        multi = len(plan["legs"]) > 1
        seen = set()
        for k, leg in enumerate(plan["legs"]):
            for ln in leg["lines"]:
                walkish = ln["name"] in ("Walk", "Walk instead")
                for seg in segments(ln["lons"], ln["lats"]):
                    # style goes in pathOptions: Leaflet only updates that one in place (plain color= sticks
                    # to whatever the line was first drawn with when the route changes)
                    lines.append(dl.Polyline(positions=seg, interactive=False, pathOptions={
                        "color": ln["color"], "weight": 5, "opacity": 0.9, "dashArray": "2 9" if walkish else None}))
                lats += [y for y in ln["lats"] if y is not None]
                lons += [x for x in ln["lons"] if x is not None]
                name = f"Segment {k + 1}: {ln['name']}" if multi else ln["name"]
                if name not in seen:
                    seen.add(name)
                    legend.append(html.Div([html.Span(className="swatch", style={"background": ln["color"]}), name]))

    colors = ["#16a34a"] + ["#6b7280"] * max(len(points) - 2, 0) + (["#dc2626"] if len(points) > 1 else [])
    pins = [dl.CircleMarker(center=[p[0], p[1]], radius=9, interactive=False,
                            pathOptions={"color": "#ffffff", "weight": 3, "fillColor": c, "fillOpacity": 1},
                            children=dl.Tooltip(lbl, permanent=True, direction="right", className="pin-label"))
            for p, c, lbl in zip(points, colors, stop_labels(len(points)))]

    trig = ctx.triggered_id
    viewport = no_update
    if lines and trig in ("result", "poll", "selected-plan", "view"):
        viewport = {"bounds": padded_bounds(lats + [p[0] for p in points], lons + [p[1] for p in points]),
                    "transition": "flyToBounds"}
    elif trig is None:
        viewport = {"bounds": COVER, "transition": "fitBounds"}
    return lines, pins, legend, viewport, key


# ---------------------------------------------------------------- share links
@app.callback(Output("share-query", "data"),
              Input("result", "data"), Input("selected-plan", "data"),
              [State(s, "value") for s in STOP_IDS] + [State(s, "options") for s in STOP_IDS]
              + [State("trip-mode", "value")] + [State(f"leg-mode-{i}", "value") for i in range(MAX_STOPS - 1)]
              + [State("dep-radio", "value"), State("criteria", "value"), State("selected-mode", "data")])
def share_cb(result, selected, *args):
    """Query string that reopens this exact trip: stops (with names), modes, time, preference and the row shown."""
    if not result or not result.get("plans"):
        return None
    values, options = args[:MAX_STOPS], args[MAX_STOPS:2 * MAX_STOPS]
    trip_mode = args[2 * MAX_STOPS]
    leg_modes = args[2 * MAX_STOPS + 1: 2 * MAX_STOPS + MAX_STOPS]
    dep_radio, criteria, mode = args[-3:]
    labels = {}
    for v, opts in zip(values, options):
        for o in opts or []:
            if o.get("value") == v and v:
                labels[v] = o["label"]
    q = []
    stops = result["plans"][0]["stops"]
    for lat, lon in stops:
        v = to_value(lat, lon)
        q.append(("s", f"{lat:.6f},{lon:.6f},{labels.get(v, '')}"))
    if trip_mode == "different":
        q.append(("legs", ",".join(m or "TRANSIT_WALK" for m in leg_modes[:len(stops) - 1])))
    else:
        q.append(("m", mode or "COMPARE"))
    if dep_radio == "future":
        q.append(("t", result["departure"][:16]))
    if criteria and criteria != "total_time":
        q.append(("c", criteria))
    plans = result["plans"]
    if result["kind"] == "compare" and selected is not None and selected < len(plans):
        q.append(("r", plans[selected]["modes"][0]))
    return "?" + urllib.parse.urlencode(q)


app.clientside_callback(
    """function(q) {
        if (!q) { return ["", {"display": "none"}]; }
        return [window.location.origin + window.location.pathname + q, {}];
    }""",
    Output("share-url", "value"), Output("share-row", "style"), Input("share-query", "data"))


@app.callback(
    [Output(s, "value", allow_duplicate=True) for s in STOP_IDS] + [Output(s, "options", allow_duplicate=True) for s in STOP_IDS]
    + [Output(f"slot-{i}", "style", allow_duplicate=True) for i in range(2, MAX_STOPS)] + [Output("n-stops", "data", allow_duplicate=True)]
    + [Output("trip-mode", "value")] + [Output(f"leg-mode-{i}", "value") for i in range(MAX_STOPS - 1)]
    + [Output("dep-radio", "value", allow_duplicate=True), Output("dep-date", "date", allow_duplicate=True),
       Output("dep-hour", "value", allow_duplicate=True), Output("dep-minute", "value", allow_duplicate=True),
       Output("criteria", "value"), Output("selected-mode", "data", allow_duplicate=True),
       Output("recalc", "data", allow_duplicate=True), Output("prefer-row", "data")],
    Input("url", "search"), State("recalc", "data"), prevent_initial_call="initial_duplicate")
def open_share_link(search, recalc):
    """Opening a shared link: fill in the stops and settings, then plan the trip."""
    q = urllib.parse.parse_qs((search or "").lstrip("?"))
    stops = []
    for raw in q.get("s", [])[:MAX_STOPS]:
        parts = raw.split(",", 2)
        try:
            lat, lon = float(parts[0]), float(parts[1])
        except (ValueError, IndexError):
            continue
        if routing.in_coverage(lat, lon):
            stops.append((lat, lon, (parts[2] if len(parts) > 2 else "").strip() or f"{lat:.5f}, {lon:.5f}"))
    if len(stops) < 2:
        raise PreventUpdate
    n = len(stops)
    values = [to_value(la, lo) for la, lo, _ in stops] + [None] * (MAX_STOPS - n)
    options = [[{"label": lbl, "value": to_value(la, lo)}] for la, lo, lbl in stops] + [[] for _ in range(MAX_STOPS - n)]
    styles = [{} if i < n else {"display": "none"} for i in range(2, MAX_STOPS)]
    valid = {m for m, _ in MODES}
    legs = [m for m in (q.get("legs", [""])[0].split(",")) if m in valid and m != "COMPARE"]
    trip_mode = "different" if legs else "same"
    leg_vals = (legs + ["TRANSIT_WALK"] * MAX_STOPS)[:MAX_STOPS - 1]
    mode = q.get("m", ["COMPARE"])[0]
    mode = mode if mode in valid else "COMPARE"
    criteria = q.get("c", ["total_time"])[0]
    criteria = criteria if criteria in {c["value"] for c in CRITERIA} else "total_time"
    dep = [no_update] * 4
    t = q.get("t", [None])[0]
    if t:
        try:
            when = datetime.fromisoformat(t)
            dep = ["future", when.date().isoformat(), when.hour, when.minute - when.minute % 5]
        except ValueError:
            pass
    row = q.get("r", [None])[0]
    return (values + options + styles + [n, trip_mode] + leg_vals + dep
            + [criteria, mode, (recalc or 0) + 1, row if row in valid else None])


@app.callback(Output("dep-radio", "value"), Output("dep-date", "date"), Output("dep-hour", "value"),
              Output("dep-minute", "value"), Output("recalc", "data"),
              Input("use-next", "n_clicks"), State("suggest", "data"), State("recalc", "data"), prevent_initial_call=True)
def use_next(n_clicks, suggest, recalc):
    if not n_clicks or not suggest:
        raise PreventUpdate
    t = datetime.fromisoformat(suggest)
    return "future", t.date().isoformat(), t.hour, t.minute, (recalc or 0) + 1


# ---------------------------------------------------------------- 'What can I reach?' tab
@app.callback(Output("view", "data"), Output("tab-trip", "className"), Output("tab-access", "className"),
              Output("trip-view", "style"), Output("access-view", "style"),
              Input("tab-trip", "n_clicks"), Input("tab-access", "n_clicks"), prevent_initial_call=True)
def switch_view(_a, _b):
    access_on = ctx.triggered_id == "tab-access"
    return ("access" if access_on else "trip", "mode-btn" if access_on else "mode-btn active",
            "mode-btn active" if access_on else "mode-btn", {"display": "none"} if access_on else {},
            {} if access_on else {"display": "none"})


@app.callback(Output("map", "viewport", allow_duplicate=True), Input("area", "value"), prevent_initial_call=True)
def area_cb(area):
    """Area picker (statewide only): fly the map to that part of the state."""
    if not STATEWIDE or area not in AREA_BOUNDS:
        raise PreventUpdate
    return {"bounds": AREA_BOUNDS[area], "transition": "flyToBounds"}


@app.callback(Output("acc-from", "options"), Output("acc-from", "value"), Output("acc-msg", "children"),
              Input("map", "clickData"), Input("acc-from", "search_value"),
              State("view", "data"), State("acc-from", "value"), State("acc-from", "options"), State("area", "value"),
              prevent_initial_call=True)
def acc_from_cb(click, search, view, value, options, area):
    """Starting point for the reach tab: typed search, 'lat, lon', or a click on the map."""
    if ctx.triggered_id == "map":
        if view != "access" or not click:
            raise PreventUpdate
        ll = click.get("latlng")
        lat, lon = (ll["lat"], ll["lng"]) if isinstance(ll, dict) else (ll[0], ll[1])
        if not routing.in_coverage(lat, lon):
            return no_update, no_update, OUTSIDE_MSG
        v = to_value(lat, lon)
        return [{"label": geocode.reverse(lat, lon) or f"Pin at {lat:.5f}, {lon:.5f}", "value": v}], v, ""
    q = search or ""
    if not q.strip():
        raise PreventUpdate
    current = [o for o in (options or []) if o["value"] == value]
    m = COORD_RE.match(q)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        found = [{"label": f"{lat:.5f}, {lon:.5f}", "value": to_value(lat, lon), "search": q}]
    else:
        found = [{"label": r["label"], "value": to_value(r["lat"], r["lon"]), "search": f"{q} {r['label']}"}
                 for r in geocode.search(q, routing.BBOX, tuple(area_center(area).values()))]
        if not found and len(q.strip()) >= 3:
            found = [{"label": f"No matches in {routing.AREA_NAME} for “{q}”", "value": "none", "disabled": True, "search": q}]
    return current + [o for o in found if o["value"] not in {c["value"] for c in current}], no_update, no_update


def _access_view(origin_label, mode, minutes, when, groups, rings, found):
    """Results panel for the reach tab."""
    by_cat: dict = {}
    for f in found:
        by_cat.setdefault(f["category"], []).append(f)
    area = rings[-1]["sq_mi"] if rings else 0.0
    when_txt = f"{planner.fmt_date(when, weekday=True)} at {planner.fmt_clock(when)}"
    children = [
        html.H3(f"Within {minutes} min by {ACC_MODE_WORDS[mode]}", className="plan-head"),
        html.P(f"From {origin_label}. Leaving {when_txt}. You can reach about {area:.1f} sq mi.", className="hint"),
    ]
    for g, label, cats in access.GROUPS:
        if g not in groups:
            continue
        items = [f for c in cats for f in by_cat.get(c, [])]
        items.sort(key=lambda f: (f["minutes"], f["name"]))
        dots = [place_badge(c) for c in cats]
        if not items:
            children.append(html.Div(className="acc-group", children=[
                html.H4([*dots, f"{label}: none within {minutes} min"])]))
            continue
        first = items[0]
        rows = [html.Li([place_badge(f["category"]),
                         f"{f['name']}", html.Span(f" · {f['minutes']} min", className="muted"),
                         html.Span(f" · {access.CAT_LABEL[f['category']]}", className="muted") if len(cats) > 1 else None])
                for f in items[:25]]
        more = f" (nearest 25 shown)" if len(items) > 25 else ""
        children.append(html.Div(className="acc-group", children=[
            html.H4([*dots, f"{label}: {len(items)}"]),
            html.P(f"Nearest: {first['name']}, about {first['minutes']} min", className="acc-nearest"),
            html.Details([html.Summary(f"Show all{more}"), html.Ul(rows, className="acc-list")]),
        ]))
    shades = [html.Span(className="swatch wide", style={"background": REACH_COLOR, "opacity": op}) for op in (0.55, 0.3)]
    children.append(html.P([*shades, f" Shaded area: where you can get within {minutes} min; darker = closer "
                            f"(rings every {access.BAND_STEP} min)."], className="hint"))
    children.append(html.P("Times are typical, not best-case: the middle value over a 10-minute departure window, read "
                           "from ~120 m squares, so allow a couple of minutes either way. Places come from OpenStreetMap "
                           "and can be missing or out of date.", className="hint small"))
    return children


@app.callback(Output("acc-results", "children"), Output("reach-layer", "children"), Output("acc-pin-layer", "children"),
              Output("map", "viewport", allow_duplicate=True),
              Input("acc-go", "n_clicks"), Input("acc-from", "value"), Input("acc-mode", "value"),
              Input("acc-minutes", "value"), Input("acc-when", "value"), Input("acc-groups", "value"),
              Input("view", "data"), State("acc-from", "options"), prevent_initial_call=True)
def acc_run(_go, origin_v, mode, minutes, when_key, groups, view, options):
    if view != "access":
        return no_update, [], [], no_update  # hide the reach area on the trip tab
    if not origin_v or origin_v == "none":
        return (html.P("Pick a starting point: search above or click the map.", className="hint"), [], [], no_update)
    if not hasattr(network, "reach"):
        return (html.Div("This tab needs the r5r routing engine (ROUTING_ENGINE=r5r).", className="notice error"),
                [], [], no_update)
    origin = parse_value(origin_v)
    label = next((o["label"] for o in (options or []) if o["value"] == origin_v), "your pin")
    when = access.departure_for(when_key)
    minutes = int(minutes or 30)
    try:
        res = access.reach(network, origin, mode, when)
        rings = [r for r in res["rings"] if r["minutes"] <= minutes]
        found = access.places_within(res["grid"], minutes, groups or [])
    except Exception:
        log.exception("Reach failed for %s %s", origin, mode)
        return (html.Div("Something went wrong working out this area. Try again, or move the pin slightly.",
                         className="notice error"), [], [], no_update)
    if not rings:
        return (html.Div("Nothing is reachable from here in that time. Try moving the pin onto a street.",
                         className="notice warn"), [], [], no_update)
    # outer ring first, so the darker (closer) rings draw on top
    shapes = []
    for k, ring in enumerate(reversed(rings)):
        opacity = 0.12 + 0.13 * k
        for poly in ring["leaflet"]:
            shapes.append(dl.Polygon(positions=poly, interactive=False, pathOptions={
                "color": REACH_COLOR, "weight": 1, "opacity": 0.5, "fillColor": REACH_COLOR, "fillOpacity": opacity}))
    # every marker gets a fixed id: the map then matches markers by id, not by list position. Without it a
    # shorter list reused old markers, and a DivMarker keeps its first icon (the start pin showed a pharmacy).
    pins = [dl.DivMarker(id=f"acc-place-{f['idx']}", position=[f["lat"], f["lon"]], iconOptions=place_icon(f["category"]),
                         children=dl.Tooltip(f"{f['name']} · {f['minutes']} min"))
            for f in found[:MAX_PINS]]  # nearest first; the counts and lists still cover all of them
    pins.append(dl.DivMarker(id="acc-start", position=list(origin), iconOptions=START_ICON, interactive=False, zIndexOffset=1000,
                             children=dl.Tooltip("Start", permanent=True, direction="right", offset=[12, -22],
                                                 className="pin-label")))
    b = rings[-1]["polygon"].bounds  # lon/lat
    viewport = {"bounds": padded_bounds([b[1], b[3], origin[0]], [b[0], b[2], origin[1]]), "transition": "flyToBounds"}
    return _access_view(label, mode, minutes, when, groups or [], rings, found), shapes, pins, viewport


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8050)), debug=os.environ.get("DEBUG") == "1")
