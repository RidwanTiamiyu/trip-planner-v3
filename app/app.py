"""Durham, NC Multimodal Trip Planner: Dash UI over r5py (R5)."""
from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timedelta

import numpy as np
from dash import ALL, Dash, Input, Output, State, ctx, dcc, html, no_update
from dash.exceptions import PreventUpdate

import geocode
import planner
import routing
import schedule

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("trip-planner")

# ---------------------------------------------------------------- data (loaded once at startup)
network = routing.load_network()
try:
    sched = schedule.Schedule(routing.GTFS_PATH)
except Exception:  # the planner still works without it, just without route names / next-bus hints
    log.exception("Could not read GTFS for schedule lookups")
    sched = None
log.info("Network ready. DEM tiles: %s", [p.name for p in routing.DEM_PATHS])

MIN_LON, MIN_LAT, MAX_LON, MAX_LAT = routing.BBOX
CENTER = {"lat": 35.9940, "lon": -78.8986}
MAP_STYLE = os.environ.get("MAP_STYLE", "carto-positron")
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


# ---------------------------------------------------------------- map
def _click_grid():
    """Invisible points: Plotly only reports clicks on data points, so we blanket the area with them.
    Dense inside the coverage box, sparse just outside (so we can say 'that's outside our area')."""
    step = 0.003
    lat, lon = np.meshgrid(np.arange(MIN_LAT, MAX_LAT + step, step), np.arange(MIN_LON, MAX_LON + step, step))
    olat, olon = np.meshgrid(np.arange(MIN_LAT - 0.15, MAX_LAT + 0.15, 0.02), np.arange(MIN_LON - 0.2, MAX_LON + 0.2, 0.02))
    outside = ~((olat >= MIN_LAT) & (olat <= MAX_LAT) & (olon >= MIN_LON) & (olon <= MAX_LON))
    lats = np.concatenate([lat.ravel(), olat[outside]]).round(4)
    lons = np.concatenate([lon.ravel(), olon[outside]]).round(4)
    return {"type": "scattermap", "mode": "markers", "lat": lats.tolist(), "lon": lons.tolist(),
            "marker": {"size": 8, "opacity": 0}, "hoverinfo": "none", "showlegend": False, "name": "grid"}


GRID = _click_grid()
OUTLINE = {"type": "scattermap", "mode": "lines", "name": "Coverage area", "showlegend": False, "hoverinfo": "skip",
           "lon": [MIN_LON, MAX_LON, MAX_LON, MIN_LON, MIN_LON], "lat": [MIN_LAT, MIN_LAT, MAX_LAT, MAX_LAT, MIN_LAT],
           "line": {"color": "#94a3b8", "width": 2}}


def fit_view(lats, lons, size=(1300, 700)):
    """Center/zoom that fits the points in a map of `size` px. Plotly's maplibre maps use 512 px tiles."""
    lats = [x for x in lats if x is not None]
    lons = [x for x in lons if x is not None]
    if not lats:
        lats, lons = [MIN_LAT, MAX_LAT], [MIN_LON, MAX_LON]
    w, h = size
    lat_span = max(max(lats) - min(lats), 0.004)
    lon_span = max(max(lons) - min(lons), 0.004)
    px_per_deg = 512 / 360
    zoom_w = np.log2(w / (lon_span * px_per_deg))
    zoom_h = np.log2(h / (lat_span * px_per_deg / np.cos(np.radians(np.mean(lats)))))
    return {"lat": (max(lats) + min(lats)) / 2, "lon": (max(lons) + min(lons)) / 2}, float(np.clip(min(zoom_w, zoom_h) - 0.25, 8, 16))


def map_size(vw):
    """Approximate map size in px from the browser window (sent by a clientside callback)."""
    if not vw:
        return 1300, 700
    w, h = vw
    return (min(w, 1500) - 26, max(0.72 * h, 420)) if w > 900 else (w - 18, max(0.6 * h, 340))


def stop_labels(n):
    if n <= 2:
        return ["Start", "Destination"][:n]
    return ["Start"] + [f"Stop {k}" for k in range(1, n - 1)] + ["End"]


def build_figure(points, plan, revision, size=(1300, 700)):
    data = [GRID, OUTLINE]
    lats, lons = [], []
    if plan and plan.get("legs"):
        multi = len(plan["legs"]) > 1
        for k, leg in enumerate(plan["legs"]):
            for ln in leg["lines"]:
                name = f"Segment {k + 1}: {ln['name']}" if multi else ln["name"]
                data.append({"type": "scattermap", "mode": "lines", "lon": ln["lons"], "lat": ln["lats"], "name": name,
                             "line": {"width": 4, "color": ln["color"]}, "hoverinfo": "name"})
                lats += ln["lats"]
                lons += ln["lons"]
    if points:
        colors = ["#16a34a"] + ["#6b7280"] * (len(points) - 2) + ["#dc2626"] if len(points) > 1 else ["#16a34a"]
        data.append({"type": "scattermap", "mode": "markers+text", "lat": [p[0] for p in points], "lon": [p[1] for p in points],
                     "text": stop_labels(len(points)), "textposition": "top right", "showlegend": False, "hoverinfo": "text",
                     "marker": {"size": 13, "color": colors[:len(points)]}, "textfont": {"size": 13, "color": "#111827"}})
        lats += [p[0] for p in points]
        lons += [p[1] for p in points]
    center, zoom = fit_view(lats, lons, size) if (plan and plan.get("legs")) else fit_view([], [], size)
    return {"data": data, "layout": {
        "map": {"style": MAP_STYLE, "center": center, "zoom": zoom},
        "margin": {"l": 0, "r": 0, "t": 0, "b": 0}, "clickmode": "event", "hoverdistance": -1,
        "legend": {"x": 0.01, "y": 0.99, "bgcolor": "rgba(255,255,255,0.9)", "font": {"size": 13}},
        "uirevision": revision,
    }}


# ---------------------------------------------------------------- layout
app = Dash(__name__, title="Durham Multimodal Trip Planner", suppress_callback_exceptions=True,
           meta_tags=[{"name": "viewport", "content": "width=device-width, initial-scale=1"}])
server = app.server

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
    feed = f" Bus schedules (GoDurham) on file through {planner.fmt_date(sched.end, year=True)}." if sched else ""
    return ("Compare bus, bike, walking, driving and ride-hail trips within Durham and nearby areas "
            f"(the outlined box on the map).{feed}")


def serve_layout():
    today = routing.local_now().date()
    return html.Div(className="page", children=[
        dcc.Store(id="selected-mode", data="COMPARE"),
        dcc.Store(id="selected-plan", data=0),
        dcc.Store(id="n-stops", data=2),
        dcc.Store(id="suggest"),
        dcc.Store(id="recalc", data=0),
        dcc.Store(id="vw"),
        html.Header(className="header", children=[
            html.H1("Durham, NC Multimodal Trip Planner"),
            html.P(subtitle(), className="sub")]),
        html.Div(className="main", children=[
            html.Section(className="panel controls", children=[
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
                                         max_date_allowed=(sched.end if sched else None), display_format="ddd, MMM D"),
                    dcc.Dropdown(id="dep-hour", options=HOURS, value=8, clearable=False, className="time-dd"),
                    dcc.Dropdown(id="dep-minute", options=MINUTES, value=0, clearable=False, className="time-dd"),
                ]),
                html.Label("Bus trips: prefer", className="lbl"),
                dcc.Dropdown(id="criteria", options=CRITERIA, value="total_time", clearable=False),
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
                dcc.Loading(type="circle", children=[dcc.Store(id="result"), html.Div(id="results", className="results-body", children=html.P(
                    "Pick a start and a destination, then press Plan trip.", className="hint"))]),
            ]),
        ]),
        dcc.Graph(id="map", figure=build_figure([], None, "start"), className="map",
                  config={"scrollZoom": True, "displaylogo": False, "modeBarButtonsToRemove": ["select2d", "lasso2d"]}),
        html.Footer(className="footer", children=[
            "Map data © ", html.A("OpenStreetMap contributors", href="https://www.openstreetmap.org/copyright", target="_blank"),
            ". Bus schedules: GoDurham. Routing: R5 via r5py. Address search: Photon by komoot. "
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
    [State(s, "value") for s in STOP_IDS] + [State(s, "options") for s in STOP_IDS] + [State("n-stops", "data")],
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
                     for r in geocode.search(q, routing.BBOX, (CENTER["lat"], CENTER["lon"]))]
            if not found and len(q.strip()) >= 3:
                found = [{"label": f"No matches in the Durham area for “{q}”", "value": "none", "disabled": True, "search": q}]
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
        p = click["points"][0]
        lat, lon = p["lat"], p["lon"]
        if not routing.in_coverage(lat, lon):
            return out(message="That spot is outside the area this planner covers. Pick a point inside the outlined box.")
        empty = [i for i in range(n) if not values[i]]
        if not empty:
            return out(message="All stops are filled. Clear one (×) or add a stop to drop a new pin.")
        i = empty[0]
        v = to_value(lat, lon)
        opts, vals = list(keep_opts), [no_update] * k
        opts[i] = [{"label": f"Pin at {lat:.5f}, {lon:.5f}", "value": v}]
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
       State("dep-minute", "value"), State("selected-mode", "data")],
    prevent_initial_call=True,
)
def plan_cb(_calc, criteria, _recalc, _reset, *args):
    rest = args[len(MODE_IDS):]
    values = rest[:MAX_STOPS]
    n = rest[MAX_STOPS] or 2
    leg_modes = list(rest[MAX_STOPS + 1: MAX_STOPS + 1 + MAX_STOPS - 1])
    trip_mode, dep_radio, dep_date, dep_hour, dep_minute, selected = rest[2 * MAX_STOPS:]
    trig = ctx.triggered_id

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

    n_legs = len(stops) - 1
    if trip_mode == "different":
        plans = [planner.plan(network, sched, stops, [m or "TRANSIT_WALK" for m in leg_modes[:n_legs]], departure, criteria)]
        kind = "single"
    elif selected == "COMPARE":
        plans = planner.compare(network, sched, stops, departure, criteria)
        kind = "compare"
    else:
        plans = [planner.plan(network, sched, stops, [selected] * n_legs, departure, criteria)]
        kind = "single"

    # default selection: fastest plan that actually works as asked
    ok = [k for k, p in enumerate(plans) if p["status"] == "ok"]
    best = min(ok, key=lambda k: plans[k]["seconds"]) if ok else 0
    result = {"kind": kind, "plans": plans, "departure": departure.isoformat(), "id": f"{datetime.now().timestamp()}"}
    return [result, best, selected, ""] + classes(selected)


@app.callback(Output("selected-plan", "data", allow_duplicate=True),
              Input({"type": "plan-row", "index": ALL}, "n_clicks"), prevent_initial_call=True)
def pick_row(clicks):
    if not ctx.triggered_id or not any(clicks):
        raise PreventUpdate
    return ctx.triggered_id["index"]


# ---------------------------------------------------------------- rendering
def facts_list(facts):
    return html.Dl(className="facts", children=[c for k, v in facts for c in (html.Dt(k), html.Dd(v))])


def plan_details(plan, departure):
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
        if leg["status"] == "no_transit":
            nt = leg.get("no_transit", {})
            note = [html.Span(nt.get("text", "No buses at this time."))]
            if nt.get("next") and suggest is None:
                when = datetime.fromisoformat(nt["next"]) - timedelta(minutes=15)  # time to walk to the stop
                when = when.replace(minute=when.minute - when.minute % 5, second=0)
                suggest = when.isoformat()
                note.append(html.Button(f"Plan for {planner.fmt_clock(when)}", id="use-next", n_clicks=0, className="btn small"))
            block.append(html.Div(note, className="notice warn"))
        block.append(facts_list(leg["facts"]))
        block.append(html.A("Open in Google Maps ↗", href=leg["gmaps"], target="_blank", className="gmaps"))
        children.append(html.Div(block, className="leg"))
    if multi:
        children.append(facts_list([["Total time", planner.fmt_dur(plan["seconds"])], ["Total distance", f"{plan['miles']:.1f} mi"],
                                    ["Total cost", planner.fmt_money(plan["cost"])]]))
    return html.Div(children), suggest


def compare_table(plans, selected):
    ok = [p for p in plans if p["status"] == "ok"]
    fastest = min(ok, key=lambda p: p["seconds"]) if ok else None
    rows = []
    for k, p in enumerate(plans):
        if p["status"] == "error":
            time_txt, cost_txt, note = "n/a", "", "No route"
        elif p["status"] == "no_transit":
            time_txt, cost_txt, note = "No bus", "", "See details"
        else:
            time_txt, cost_txt = planner.fmt_dur(p["seconds"]), planner.fmt_money(p["cost"])
            note = "Fastest" if p is fastest else ""
        label = planner.MODE_LABEL[p["modes"][0]]
        rows.append(html.Div(id={"type": "plan-row", "index": k}, n_clicks=0, role="button",
                             className="row" + (" sel" if k == selected else "") + (" dim" if p["status"] != "ok" else ""),
                             children=[html.Span(label, className="row-mode"),
                                       html.Span(note, className="badge" if note == "Fastest" else "row-note"),
                                       html.Span(time_txt, className="row-time"), html.Span(cost_txt, className="row-cost")]))
    return html.Div(rows, className="compare")


@app.callback(Output("results", "children"), Output("suggest", "data"),
              Input("result", "data"), Input("selected-plan", "data"))
def results_cb(result, selected):
    if not result:
        return html.P("Pick a start and a destination, then press Plan trip.", className="hint"), None
    plans = result["plans"]
    selected = selected if selected is not None and selected < len(plans) else 0
    details, suggest = plan_details(plans[selected], result["departure"])
    when = datetime.fromisoformat(result["departure"])
    stamp = html.P(f"Leaving {planner.fmt_date(when, weekday=True)} at {planner.fmt_clock(when)}", className="hint")
    if result["kind"] == "compare":
        return [stamp, compare_table(plans, selected), html.P("Click a row to see that route.", className="hint"),
                html.Div(details, className="detail-card")], suggest
    return [stamp, html.Div(details, className="detail-card")], suggest


app.clientside_callback("function(_) { return [window.innerWidth, window.innerHeight]; }",
                        Output("vw", "data"), Input("selected-mode", "data"))


@app.callback(Output("map", "figure"),
              [Input(s, "value") for s in STOP_IDS] + [Input("result", "data"), Input("selected-plan", "data"),
                                                       Input("n-stops", "data"), Input("vw", "data")])
def map_cb(*args):
    values, result, selected, n, vw = args[:MAX_STOPS], args[MAX_STOPS], args[MAX_STOPS + 1], args[MAX_STOPS + 2] or 2, args[MAX_STOPS + 3]
    points = [parse_value(v) for v in values[:n] if v and v != "none"]
    plan = None
    revision = "pins"
    if result and result.get("plans"):
        selected = selected if selected is not None and selected < len(result["plans"]) else 0
        plan = result["plans"][selected]
        revision = f"{result['id']}-{selected}"
        # once the stops change, the old route no longer matches: hide it
        planned = [tuple(round(c, 5) for c in p) for p in (plan.get("stops") or [])]
        if planned and planned != [tuple(round(c, 5) for c in p) for p in points]:
            plan, revision = None, "pins"
    return build_figure(points, plan, revision, map_size(vw))


@app.callback(Output("dep-radio", "value"), Output("dep-date", "date"), Output("dep-hour", "value"),
              Output("dep-minute", "value"), Output("recalc", "data"),
              Input("use-next", "n_clicks"), State("suggest", "data"), State("recalc", "data"), prevent_initial_call=True)
def use_next(n_clicks, suggest, recalc):
    if not n_clicks or not suggest:
        raise PreventUpdate
    t = datetime.fromisoformat(suggest)
    return "future", t.date().isoformat(), t.hour, t.minute, (recalc or 0) + 1


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8050)), debug=os.environ.get("DEBUG") == "1")
