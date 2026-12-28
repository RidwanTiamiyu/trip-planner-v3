"""Durham access map page at /access-map/: a second Dash app on the same server as the planner.
Colours every ~250 m block of the coverage area by access to everyday places, from the precomputed
tables in heatmap.py, with a click-a-block card and downloads for GIS / spreadsheets."""
from datetime import datetime, timedelta

from dash import Dash, Input, Output, State, ctx, dcc, html, no_update
import dash_leaflet as dl

import heatmap
import routing

MODES = [("bus", "Bus + walk"), ("walk", "Walk"), ("bike", "Bike"), ("drive", "Drive (no traffic)")]
MODE_LABEL = dict(MODES)
WHEN = [("weekday_am", "Weekday 8 AM"), ("saturday", "Saturday noon")]
BLANK = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


def combo_key(mode: str, when: str) -> str:
    return mode if mode in ("walk", "bike", "drive") else ("bus_saturday" if when == "saturday" else "bus_weekday")


def _layout(base_layers):
    b = heatmap.bounds()
    return html.Div(className="page", children=[
        dcc.Interval(id="r-poll", interval=3000),
        dcc.Store(id="r-shown"),
        dcc.Download(id="r-download"),
        html.Header(className="header", children=[
            html.H1("Durham access map"),
            html.P(["How long it takes to reach everyday places from every block of Durham and nearby areas "
                    "(squares of about 250 m), by bus, on foot, by bike and by car. Click any block for its "
                    "numbers, or download the data below. ", html.A("Back to the trip planner", href="/")], className="sub")]),
        html.Div(className="main", children=[
            html.Div(className="left-col", children=[
                html.Section(className="panel controls", children=[
                    html.Label("Places", className="lbl"),
                    dcc.RadioItems(id="r-group", value="grocery", className="radios",
                                   options=[{"label": lbl, "value": g} for g, lbl, _ in heatmap.GROUPS]),
                    html.Label("Get around by", className="lbl"),
                    dcc.RadioItems(id="r-mode", value="bus", className="radios",
                                   options=[{"label": lbl, "value": m} for m, lbl in MODES]),
                    html.Div(id="r-when-wrap", children=[
                        html.Label("When", className="lbl"),
                        dcc.RadioItems(id="r-when", value="weekday_am", className="radios",
                                       options=[{"label": lbl, "value": v} for v, lbl in WHEN])]),
                    html.Label("Colour the map by", className="lbl"),
                    dcc.RadioItems(id="r-measure", value="nearest", className="radios",
                                   options=[{"label": "Minutes to the nearest", "value": "nearest"},
                                            {"label": "How many are within…", "value": "count"}]),
                    html.Div(id="r-cut-wrap", style={"display": "none"}, children=[
                        dcc.RadioItems(id="r-cut", value=30, className="radios",
                                       options=[{"label": f"{m} min", "value": m} for m in heatmap.CUTS])]),
                ]),
                html.Div(id="r-status"),
                html.Section(id="r-summary", className="panel"),
                html.Section(id="r-card", className="panel", children=html.P(
                    "Click any block on the map to see its numbers for every type of place.", className="hint")),
                html.Section(className="panel", children=[
                    html.H3("Download the data", className="r-h3"),
                    html.Div(className="actions", children=[
                        html.Button("This mode as CSV", id="r-dl-csv", n_clicks=0, className="btn"),
                        html.Button("All modes as GeoPackage", id="r-dl-gpkg", n_clicks=0, className="btn")]),
                    html.P("CSV: one row per block, for Excel, R or Python. GeoPackage: one map layer of block "
                           "squares per way of getting around, for QGIS or ArcGIS. Columns: for each place type, "
                           "minutes to the nearest (blank if over an hour), its name, and how many are within "
                           "15, 30, 45 and 60 minutes.", className="hint"),
                    html.Div(id="r-dl-msg", className="msg"),
                    html.Details(className="r-methods", children=[
                        html.Summary("How this was worked out"), html.Div(id="r-methods")]),
                ]),
            ]),
            html.Div(className="right-col", children=[html.Div(className="map-wrap", children=[
                dl.Map(id="r-map", center=[(b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2], zoom=11,
                       viewport={"bounds": b, "transition": "fitBounds"}, doubleClickZoom=False,
                       style={"width": "100%", "height": "100%"}, children=[
                           base_layers(),
                           dl.ImageOverlay(id="r-overlay", url=BLANK, bounds=b, opacity=0.75, interactive=False,
                                           className="blocks-img"),
                           dl.LayerGroup(id="r-pick")]),
                html.Div(id="r-legend", className="legend r-legend")])]),
        ]),
        html.Footer(className="footer", children=[
            "Map data © ", html.A("OpenStreetMap contributors", href="https://www.openstreetmap.org/copyright",
                                  target="_blank"),
            f". Bus schedules: {routing.agency_list()}. Routing: R5 via r5r. Places: OpenStreetMap; some may be missing or out of date."]),
    ])


def _status_notice(st: dict):
    if st["phase"] == "ready":
        return None
    if st["phase"] == "failed":
        return html.Div(f"The access map couldn't be worked out: {st['error']}", className="notice error")
    if st["phase"] == "off":
        return html.Div("The access map is switched off on this server (HEATMAP=0).", className="notice warn")
    ready = "; ".join(heatmap.COMBO_LABEL[k] for k in st["ready"]) or "none yet"
    doing = st["combo"] or st["phase"]
    pct = f" ({st['done'] * 100 // st['total']}%)" if st.get("total") else ""
    return html.Div(className="notice info", children=[
        html.Span(f"Still working this out: {doing}{pct}. Ready: {ready}. This runs after the app starts with new "
                  "data (about an hour for everything); each mode appears as soon as it's done.")])


def _legend(group, measure, cut, items):
    noun = heatmap.GROUP_NOUN[group]
    title = f"Minutes to the nearest {noun}" if measure == "nearest" else f"{heatmap.GROUP_LABEL[group]} within {cut} min"
    return [html.Div(title, className="legend-title")] + [
        html.Div(className="legend-row", children=[html.Span(className="swatch block", style={"background": c}),
                                                   html.Span(label)]) for label, c in items
    ] + [html.Div("Blank: no street within 250 m", className="legend-note")]


def _summary(key, group, measure, cut, s):
    head = f"{heatmap.GROUP_LABEL[group]} {heatmap.COMBO_PHRASE[key]}"
    return [
        html.H3(head, className="r-h3"),
        html.Div(className="r-stats", children=[
            html.Div(className="r-stat", children=[html.Div(big, className="r-big"), html.Div(text, className="r-small")])
            for big, text in s["headline"]]),
        html.P(f"{s['median']}. Shares are of the {s['blocks']:,} blocks with a street, not of people "
               "(population weighting needs the census layer).", className="hint"),
    ]


def _card(key, k):
    rows = heatmap.block_card(key, k)
    if not rows:
        return html.P("This mode is still being worked out.", className="hint")
    head = html.Tr([html.Th("Place"), html.Th("Nearest")] + [html.Th(f"≤{c}") for c in heatmap.CUTS])
    body = []
    for r in rows:
        near = f"{r['nearest']} min" if r["nearest"] is not None else "over 1 h"
        body.append(html.Tr([
            html.Td([html.Div(r["label"]), html.Div(r["place"] or "", className="r-place")]),
            html.Td(near, className="num")] + [html.Td(str(r["counts"][c]), className="num") for c in heatmap.CUTS]))
    return [html.H3(f"This block, {heatmap.COMBO_PHRASE[key]}", className="r-h3"),
            html.Table(className="r-table", children=[html.Thead(head), html.Tbody(body)]),
            html.P("Nearest: minutes to the closest one (its name below). ≤15 … ≤60: how many can be reached "
                   "within that many minutes.", className="hint")]


def _methods(key):
    m = heatmap.methods(key)
    meta = m["meta"]
    when = ""
    if meta.get("departure"):
        d = datetime.fromisoformat(meta["departure"])
        e = d + timedelta(minutes=10)
        clock = lambda t: f"{t.hour % 12 or 12}:{t.minute:02d}"  # noqa: E731  (%-I isn't available on Windows)
        when = (f" Bus times: leaving between {clock(d)} and {clock(e)} {'AM' if e.hour < 12 else 'PM'} on "
                f"{d:%a %b} {d.day}, {d.year}, using the {routing.agency_list()} schedules on file.")
    hills = "on (climbs slow walkers and bikers; R5's Tobler setting)" if routing.USE_DEM_FOR_ROUTING else "off (flat streets)"
    built = f" This mode was worked out on {meta['built'][:10]} in {meta['seconds'] / 60:.0f} min." if meta else ""
    items = [
        f"Blocks: web-map squares of about 250 m. {m['blocks']:,} of them have a street within 250 m of their centre; "
        "the rest are left blank.",
        f"Places: {m['places']} from OpenStreetMap: hospitals with an emergency department, urgent care, supermarkets, "
        "pharmacies, schools, named parks and libraries (not Little Free Libraries). Some may be missing or out of date.",
        "Times: the R5 routing engine (via r5r) on OpenStreetMap streets, from the centre of each block to each place, "
        "the median over a 10-minute departure window." + when,
        "Speeds: walking 3 mph, biking 10 mph on low-stress streets, up to 3 bus rides. Driving uses free-flow road "
        "speeds, so it has no traffic delay, and is worked out from each place outward (one-way streets change "
        "under 2 minutes for 90% of trips).",
        f"Hills: {hills}. Anything over 60 minutes counts as out of reach.",
        "Same settings as the planner's 'What can I reach?' tab, so a block's numbers match clicking it there." + built,
    ]
    return html.Ul([html.Li(t) for t in items], className="r-list")


def init(server, base_layers, assets_folder: str) -> Dash:
    app = Dash("access_map", server=server, url_base_pathname="/access-map/", assets_folder=assets_folder,
               title="Durham access map",
               meta_tags=[{"name": "viewport", "content": "width=device-width, initial-scale=1"}])
    app.layout = lambda: _layout(base_layers)

    @app.callback(Output("r-when-wrap", "style"), Output("r-cut-wrap", "style"),
                  Input("r-mode", "value"), Input("r-measure", "value"))
    def toggles(mode, measure):
        return ({} if mode == "bus" else {"display": "none"}), ({} if measure == "count" else {"display": "none"})

    @app.callback(Output("r-overlay", "url"), Output("r-legend", "children"), Output("r-summary", "children"),
                  Output("r-status", "children"), Output("r-poll", "disabled"), Output("r-shown", "data"),
                  Output("r-methods", "children"),
                  Input("r-group", "value"), Input("r-mode", "value"), Input("r-when", "value"),
                  Input("r-measure", "value"), Input("r-cut", "value"), Input("r-poll", "n_intervals"),
                  State("r-shown", "data"))
    def render(group, mode, when, measure, cut, _n, shown):
        key = combo_key(mode, when)
        st = heatmap.status()
        done = st["phase"] in ("ready", "failed", "off")
        sel = [key, group, measure, cut]
        if ctx.triggered_id == "r-poll" and shown == sel:  # nothing new to draw, just the progress line
            return no_update, no_update, no_update, _status_notice(st), done, no_update, no_update
        lay = heatmap.layer(key, group, measure, cut)
        if lay is None:
            wait = html.P(f"{heatmap.COMBO_LABEL[key]} is still being worked out; it appears here when it's done.",
                          className="hint")
            return BLANK, [], wait, _status_notice(st), done, None, no_update
        return (lay["url"], _legend(group, measure, cut, lay["legend"]),
                _summary(key, group, measure, cut, lay["summary"]), _status_notice(st), done, sel, _methods(key))

    @app.callback(Output("r-card", "children"), Output("r-pick", "children"),
                  Input("r-map", "clickData"), Input("r-mode", "value"), Input("r-when", "value"),
                  Input("r-shown", "data"), prevent_initial_call=True)
    def card(click, mode, when, _shown):
        if not click or not click.get("latlng"):
            return no_update, no_update
        ll = click["latlng"]
        k = heatmap.block_at(ll["lat"], ll["lng"])
        if k is None:
            return html.P("No street within 250 m of that spot. Try a block that's coloured in.", className="hint"), []
        outline = dl.Polygon(positions=heatmap.block_polygon(k), color="#111827", weight=2.5, fill=False,
                             interactive=False)
        return _card(combo_key(mode, when), k), [outline]

    @app.callback(Output("r-download", "data"), Output("r-dl-msg", "children"),
                  Input("r-dl-csv", "n_clicks"), Input("r-dl-gpkg", "n_clicks"),
                  State("r-mode", "value"), State("r-when", "value"), prevent_initial_call=True)
    def download(_a, _b, mode, when):
        if ctx.triggered_id == "r-dl-csv":
            key = combo_key(mode, when)
            if key not in heatmap.status()["ready"]:
                return no_update, "This mode is still being worked out."
            return dcc.send_bytes(heatmap.csv_bytes(key), f"durham_access_{key}.csv"), ""
        path = heatmap.gpkg_path()
        if path is None:
            return no_update, "Nothing is ready to download yet."
        return dcc.send_file(str(path), filename="durham_access_blocks.gpkg"), ""

    return app
