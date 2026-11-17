"""Multimodal Trip Planner: Dash UI over r5py (R5). Durham, NC by default."""
from __future__ import annotations

import logging
import os
from datetime import date, datetime

import numpy as np
import plotly.graph_objs as go
from dash import ALL, Dash, Input, Output, State, callback_context, dcc, html, no_update
from shapely.geometry import LineString

import routing
import slopes

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("trip-planner")

TRANSIT_FARE_PER_RIDE = float(os.environ.get("TRANSIT_FARE_PER_RIDE", "1.00"))
SHARED_RIDE_PRICING = dict(base_fare=2.36, cost_per_mile=0.76, cost_per_minute=0.25, service_fee=3.58)

MAP_CENTER = {"lat": 35.9940, "lon": -78.8986}
LAT_RANGE = (35.88, 36.08)
LON_RANGE = (-78.98, -78.85)

# ---------------------------------------------------------------- network (built once at startup)
network = routing.load_network()
DEM_OK = routing.dem_available()
log.info("Network ready. DEM available: %s", DEM_OK)

# ---------------------------------------------------------------- styling helpers
BTN = {"margin": "5px", "background-color": "#1c293a", "color": "white"}
BTN_ACTIVE = {"margin": "5px", "background-color": "#74bf0c", "color": "black"}
LI = {"padding": "3px", "background-color": "#f4f4f9", "color": "black", "margin-bottom": "3px", "text-align": "left"}

MODES = [  # (button id, ui mode, label)
    ("mode-transit-walk", "TRANSIT_WALK", "Transit + Walk 🚶🏻🚌"),
    ("mode-transit-bike", "TRANSIT_BIKE", "Transit + Bike 🚲🚌"),
    ("mode-car", "CAR", "Car 🚗"),
    ("mode-bike", "BICYCLE", "Bike 🚲"),
    ("mode-shared-ride", "SHARED_RIDE", "Shared Ride 🚕"),
    ("mode-walk", "WALK", "Walk 🚶🏻"),
]
BTN_ID_TO_MODE = {b: m for b, m, _ in MODES}
MODE_TO_BTN_ID = {m: b for b, m, _ in MODES}
SEGMENT_OPTIONS = [{"label": lbl, "value": m} for _, m, lbl in MODES]


def hms(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 3600} hours, {(seconds % 3600) // 60} minutes, and {seconds % 60} seconds"


def mode_styles(active: str | None):
    return [BTN_ACTIVE if m == active else BTN for _, m, _ in MODES]


def base_figure() -> go.Figure:
    # invisible grid so clicks anywhere on the map register as point clicks
    lat, lon = np.meshgrid(np.linspace(*LAT_RANGE, 50), np.linspace(*LON_RANGE, 50))
    fig = go.Figure(go.Scattermap(mode="markers", lon=lon.ravel(), lat=lat.ravel(),
                                  marker={"size": 5, "opacity": 0}, hoverinfo="none", showlegend=False))
    fig.update_layout(map={"style": "carto-positron", "center": MAP_CENTER, "zoom": 11},
                      margin={"l": 0, "r": 0, "b": 0, "t": 0}, clickmode="event+select")
    return fig


def marker_trace(points, labels):
    return go.Scattermap(mode="markers+text", lon=[p[1] for p in points], lat=[p[0] for p in points],
                         marker={"size": 10, "color": ["red"] + ["#93979C"] * (len(points) - 1)},
                         text=labels, textposition="bottom right", showlegend=False)


def line_trace(geoms, name, color="blue"):
    lons, lats = [], []
    for g in geoms:
        if g is None or g.is_empty:
            continue
        parts = getattr(g, "geoms", [g])  # MultiLineString -> parts, LineString -> itself
        for part in parts:
            xs, ys = part.xy
            lons += list(xs) + [None]
            lats += list(ys) + [None]
    return go.Scattermap(mode="lines", lon=lons, lat=lats, line={"width": 3, "color": color}, name=name)


def parse_coords(s):
    try:
        lat, lon = map(float, s.split(","))
        return lat, lon
    except Exception:
        return None


# ---------------------------------------------------------------- layout
app = Dash(__name__, external_stylesheets=["https://codepen.io/chriddyp/pen/bWLwgP.css"], suppress_callback_exceptions=True)
server = app.server
app.title = "Trip Planner"

hours_options = [{"label": f"{i:02d}", "value": f"{i:02d}"} for i in range(24)]
minutes_options = [{"label": f"{i:02d}", "value": f"{i:02d}"} for i in range(0, 60, 5)]
optimization_options = [
    {"label": "Total Time", "value": "total_time"},
    {"label": "Number of Transfers", "value": "transfers"},
    {"label": "Wait Time", "value": "wait_time"},
    {"label": "Walking/Biking Distance", "value": "walking_biking_distance"},
]

PANEL = {"width": "50%", "display": "inline-block", "padding": "20px", "background-color": "#eaeaea", "boxSizing": "border-box"}
LABEL = {"margin": "5px", "color": "#555555"}

app.layout = html.Div(style={"backgroundColor": "#ffffff", "boxSizing": "border-box", "padding": "10px"}, children=[
    dcc.Store(id="selected-mode", data="TRANSIT_WALK"),
    html.H1("Trip Planner", style={"textAlign": "center", "color": "#333333", "padding": "10px", "background-color": "#f4f4f9"}),
    html.Div(id="main-content", style={"display": "flex", "flex-wrap": "wrap"}, children=[
        html.Div(style=PANEL, children=[
            html.Label("Enter your origin (lat, lon) or click the map:", style=LABEL),
            dcc.Input(id="input-origin", type="text", placeholder="35.994, -78.898", style={"width": "100%", "margin": "5px"}),
            html.Label("Enter your destination (lat, lon):", style=LABEL),
            dcc.Input(id="input-destination", type="text", placeholder="36.001, -78.938", style={"width": "100%", "margin": "5px"}),
            html.Button("Add Destination", id="add-destination-button", n_clicks=0, style={**BTN, "display": "none"}),
            html.Div(id="new-destinations-container"),
            html.Label("Select Trip Mode:", style=LABEL),
            dcc.RadioItems(id="trip-mode-radio", value="same", labelStyle={"display": "inline-block", "margin": "5px"},
                           options=[{"label": "Same Mode", "value": "same"}, {"label": "Different Mode", "value": "different"}]),
            html.Div(id="segment-mode-container", style={"display": "none"}),
            html.Label("Departure Time:", style=LABEL),
            dcc.RadioItems(id="departure-time-radio", value="now", labelStyle={"display": "inline-block", "margin": "5px"},
                           options=[{"label": "Leave Now", "value": "now"}, {"label": "Choose Time", "value": "future"}]),
            html.Div(id="departure-time-div", style={"display": "none"}, children=[
                dcc.DatePickerSingle(id="departure-date-picker", min_date_allowed=date.today(),
                                     initial_visible_month=date.today(), date=date.today(), style={"margin": "5px"}),
                html.Div([
                    dcc.Dropdown(id="departure-hour", options=hours_options, placeholder="Hour",
                                 style={"width": "48%", "display": "inline-block", "margin": "5px"}),
                    dcc.Dropdown(id="departure-minute", options=minutes_options, placeholder="Minute",
                                 style={"width": "48%", "display": "inline-block", "margin": "5px"}),
                ]),
            ]),
            html.Label("Optimization Criteria:", style=LABEL),
            dcc.Dropdown(id="optimization-criteria", options=optimization_options, value="total_time", style={"margin": "5px"}),
            html.Button("Calculate Travel Time", id="calculate-button", n_clicks=0,
                        style={"margin": "5px", "background-color": "#74bf0c", "color": "black", "font-weight": "bold"}),
            html.Button("Start Over", id="start-over-button", n_clicks=0,
                        style={"margin": "5px", "background-color": "#D9534F", "color": "white", "font-weight": "bold"}),
        ]),
        html.Div(style=PANEL, children=[
            html.Label("Select your transport mode:", style=LABEL),
            html.Div(style={"display": "flex", "flex-wrap": "wrap"},
                     children=[html.Button(lbl, id=bid, n_clicks=0, style=BTN) for bid, _, lbl in MODES]),
            dcc.Loading(html.Div(id="travel-time", style={"padding": "10px", "background-color": "#f4f4f9", "color": "#333333"})),
            html.Div(id="selected-modes-summary", style={"padding": "10px", "background-color": "#f4f4f9", "color": "#333333"}),
        ]),
    ]),
    dcc.Graph(id="map-graph", figure=base_figure(), style={"height": "80vh", "width": "100%"}),
])


# ---------------------------------------------------------------- small UI callbacks
@app.callback(Output("add-destination-button", "style"), Input("input-origin", "value"), Input("input-destination", "value"))
def toggle_add_destination_button(origin, destination):
    return BTN if origin and destination else {**BTN, "display": "none"}


@app.callback(Output("new-destinations-container", "children"), Input("add-destination-button", "n_clicks"),
              State("new-destinations-container", "children"))
def add_new_destination(n_clicks, children):
    children = children or []
    if n_clicks > 0:
        children.append(html.Div(style={"margin-top": "10px"}, children=[
            html.Label(f"Enter your destination {n_clicks} (lat, lon):", style=LABEL),
            dcc.Input(id={"type": "dynamic-destination", "index": n_clicks}, type="text",
                      placeholder=f"Enter destination {n_clicks} lat, lon", style={"width": "100%", "margin": "5px"}),
        ]))
    return children


@app.callback(Output("segment-mode-container", "style"), Input("trip-mode-radio", "value"))
def toggle_segment_mode_container(trip_mode):
    return {"display": "block" if trip_mode == "different" else "none"}


@app.callback(Output("segment-mode-container", "children"),
              Input("trip-mode-radio", "value"), Input("add-destination-button", "n_clicks"),
              State("input-origin", "value"), State("input-destination", "value"),
              State({"type": "dynamic-destination", "index": ALL}, "value"))
def update_segment_mode_dropdowns(trip_mode, n_clicks, origin, destination, dynamic_destinations):
    if trip_mode == "same" or not origin or not destination:
        return []
    return [html.Div([html.Label(f"Segment {i + 1} Mode:", style=LABEL),
                      dcc.Dropdown(id={"type": "segment-mode", "index": i}, options=SEGMENT_OPTIONS, value="CAR", style={"margin": "5px"})])
            for i in range(len(dynamic_destinations) + 1)]


@app.callback(Output("departure-time-div", "style"), Input("departure-time-radio", "value"))
def toggle_departure_time_div(radio_value):
    return {"display": "block" if radio_value == "future" else "none"}


# ---------------------------------------------------------------- trip computation
def compute_trip(coords_list, segment_modes, departure, criteria):
    """Route every leg; returns (details children, route traces)."""
    total_seconds = total_miles = total_cost = 0.0
    details, traces, slope_notes = [], [], []

    for i in range(len(coords_list) - 1):
        o, d = coords_list[i], coords_list[i + 1]
        ui_mode = segment_modes[i]
        df = routing.itineraries(network, o, d, ui_mode, departure)

        if ui_mode in ("TRANSIT_WALK", "TRANSIT_BIKE"):
            summary = routing.summarize_transit_options(df)
            best = routing.best_option(summary, criteria)
            opt = df[df["option"] == best["option"]]
            seg_seconds = best["total_time"].total_seconds()
            seg_miles = best["distance"] * routing.METERS_TO_MILES
            rides = int(best["num_rides"])
            seg_cost = TRANSIT_FARE_PER_RIDE * rides
            is_transit = opt["transport_mode"].isin(routing.TRANSIT_SEGMENT_MODES)
            traces.append(line_trace(opt[~is_transit]["geometry"], f"Segment {i + 1} walk/bike", "lightblue"))
            traces.append(line_trace(opt[is_transit]["geometry"], f"Segment {i + 1} transit", "blue"))
            routes = ", ".join(str(r) for r in opt.loc[is_transit, "route_id"].dropna().unique())
            details += [
                html.Li(f"Segment {i + 1} ({ui_mode.replace('_', ' + ').title()}) Travel Time: {hms(seg_seconds)}", style={**LI, "padding": "10px"}),
                html.Li(f"Routes: {routes or 'n/a'}; rides: {rides}; transfers: {int(best['num_transfers'])}", style=LI),
                html.Li(f"Walking/Biking Distance: {best['walking_biking_distance'] * routing.METERS_TO_MILES:.2f} miles", style=LI),
                html.Li(f"Walking/Biking Time: {hms(best['walking_biking_time'].total_seconds())}", style=LI),
                html.Li(f"Wait Time: {hms(best['wait_time'].total_seconds())}", style=LI),
                html.Li(f"Transit Fare: ${seg_cost:.2f}", style=LI),
            ]
        else:
            # single-mode: pick the fastest option
            per_option = df.groupby("option").agg(travel_time=("travel_time", "sum"), distance=("distance", "sum"))
            best_opt = per_option["travel_time"].idxmin()
            opt = df[df["option"] == best_opt]
            seg_seconds = per_option.loc[best_opt, "travel_time"].total_seconds()
            seg_miles = per_option.loc[best_opt, "distance"] * routing.METERS_TO_MILES
            seg_cost = 0.0
            extra = []
            if ui_mode == "SHARED_RIDE":
                wait, detour = routing.shared_ride_adjustment()
                base = seg_seconds
                seg_seconds += (wait + detour) * 60
                seg_cost = routing.fare(**SHARED_RIDE_PRICING, distance_miles=seg_miles, duration_minutes=seg_seconds / 60)
                extra = [html.Li(f"Base Drive Time: {hms(base)}", style=LI),
                         html.Li(f"Wait Time: {wait:.1f} minutes; Detour: {detour:.1f} minutes", style=LI),
                         html.Li(f"Shared Ride Fare: ${seg_cost:.2f}", style=LI)]
            traces.append(line_trace(opt["geometry"], f"Segment {i + 1} {ui_mode.replace('_', ' ').title()}"))
            details += [html.Li(f"Segment {i + 1} ({ui_mode.replace('_', ' ').title()}) Travel Time: {hms(seg_seconds)}", style={**LI, "padding": "10px"}),
                        html.Li(f"Distance: {seg_miles:.2f} miles", style=LI)] + extra

            if ui_mode in ("WALK", "BICYCLE") and DEM_OK:
                try:
                    line = LineString([c for g in opt["geometry"] for part in getattr(g, "geoms", [g]) for c in part.coords])
                    cov = slopes.coverage(line)
                    if cov == 0:
                        slope_notes.append(html.Li(f"Segment {i + 1}: no elevation data for this area", style=LI))
                    else:
                        mean_s, max_s = slopes.summarize(slopes.route_slopes(line))
                        note = "" if cov > 0.95 else f" (elevation data covers {cov:.0%} of the route)"
                        slope_notes += [html.Li(f"Segment {i + 1} Mean Slope: {mean_s:.1%}{note}", style=LI),
                                        html.Li(f"Segment {i + 1} Max Slope: {max_s:.1%}", style=LI),
                                        html.Li(slopes.warning(max_s), style=LI)]
                except Exception as e:  # slope is a nice-to-have, never fail the trip
                    log.warning("Slope calculation failed: %s", e)

        total_seconds += seg_seconds
        total_miles += seg_miles
        total_cost += seg_cost

    totals = [html.Li(f"Total Travel Time: {hms(total_seconds)}", style={**LI, "font-weight": "bold"}),
              html.Li(f"Total Distance: {total_miles:.2f} miles", style=LI),
              html.Li(f"Total Cost: ${total_cost:.2f}", style=LI)]
    return html.Ul(details + totals + slope_notes), traces


MODE_BTN_IDS = [bid for bid, _, _ in MODES]


@app.callback(
    [Output("input-origin", "value"), Output("input-destination", "value"), Output("map-graph", "figure"),
     Output({"type": "dynamic-destination", "index": ALL}, "value"), Output("travel-time", "children"),
     Output("selected-mode", "data")] + [Output(bid, "style") for bid in MODE_BTN_IDS] + [Output("selected-modes-summary", "children")],
    [Input("map-graph", "clickData"), Input("calculate-button", "n_clicks"), Input("start-over-button", "n_clicks"),
     Input("optimization-criteria", "value")] + [Input(bid, "n_clicks") for bid in MODE_BTN_IDS],
    [State("input-origin", "value"), State("input-destination", "value"),
     State({"type": "dynamic-destination", "index": ALL}, "value"), State({"type": "segment-mode", "index": ALL}, "value"),
     State("trip-mode-radio", "value"), State("departure-time-radio", "value"), State("departure-date-picker", "date"),
     State("departure-hour", "value"), State("departure-minute", "value"), State("map-graph", "figure"),
     State("selected-mode", "data")],
)
def main(clickData, calc_clicks, start_over_clicks, criteria, *rest):
    n_modes = len(MODE_BTN_IDS)
    (origin, destination, dynamic_destinations, segment_modes, trip_mode, dep_radio, dep_date, dep_hour, dep_minute,
     current_figure, selected_mode) = rest[n_modes:]
    trigger = callback_context.triggered[0]["prop_id"].split(".")[0]
    dynamic_destinations = list(dynamic_destinations or [])
    n_dyn = len(dynamic_destinations)

    def out(origin=origin, destination=destination, figure=no_update, dyn=None, result=no_update, mode=selected_mode, summary=no_update):
        dyn = dynamic_destinations if dyn is None else dyn
        return [origin, destination, figure, dyn, result, mode] + mode_styles(mode) + [summary]

    if trigger == "start-over-button":
        return out("", "", base_figure(), [""] * n_dyn, "", "TRANSIT_WALK", "")

    # ---- map click fills the next empty box
    if trigger == "map-graph" and clickData:
        p = clickData["points"][0]
        coords_str = f"{p['lat']:.6f}, {p['lon']:.6f}"
        if not origin:
            origin = coords_str
        elif not destination:
            destination = coords_str
        else:
            for k, v in enumerate(dynamic_destinations):
                if not v:
                    dynamic_destinations[k] = coords_str
                    break
            else:
                return out()
        points = [parse_coords(c) for c in [origin, destination] + dynamic_destinations if c and parse_coords(c)]
        labels = ["Origin", "Destination"] + [f"Destination {k + 1}" for k in range(len(points) - 2)]
        fig = go.Figure(current_figure)
        fig.data = [t for t in fig.data if t.mode != "markers+text"]
        fig.add_trace(marker_trace(points, labels[:len(points)]))
        return out(origin, destination, fig, dynamic_destinations)

    if trigger in BTN_ID_TO_MODE:
        selected_mode = BTN_ID_TO_MODE[trigger]

    if not (origin and destination):
        return out(mode=selected_mode)

    # ---- departure
    if dep_radio == "future" and dep_date and dep_hour and dep_minute:
        departure = datetime.combine(datetime.fromisoformat(dep_date).date(), datetime.strptime(f"{dep_hour}:{dep_minute}", "%H:%M").time())
    else:
        departure = datetime.now()

    coords_list = [parse_coords(c) for c in [origin, destination] + dynamic_destinations if c]
    if any(c is None for c in coords_list):
        return out(result=html.Li("Invalid coordinates. Use 'lat, lon'.", style=LI), mode=selected_mode)
    n_legs = len(coords_list) - 1
    if trip_mode == "different":
        legs = [(segment_modes[k] if k < len(segment_modes) else "CAR") for k in range(n_legs)]
        summary = "Your modes of transport are: " + ", ".join(legs)
    else:
        legs = [selected_mode] * n_legs
        summary = ""

    try:
        result, traces = compute_trip(coords_list, legs, departure, criteria)
    except Exception as e:
        log.exception("Trip computation failed")
        return out(result=html.Li(f"Error calculating travel time: {e}", style=LI), mode=selected_mode, summary="")

    fig = go.Figure(current_figure)
    fig.data = [t for t in fig.data if t.mode not in ("lines", "markers+text")]
    for t in traces:
        fig.add_trace(t)
    labels = ["Origin", "Destination"] + [f"Destination {k + 1}" for k in range(n_legs - 1)]
    fig.add_trace(marker_trace(coords_list, labels))
    return out(figure=fig, result=result, mode=selected_mode, summary=summary)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8050)), debug=os.environ.get("DEBUG") == "1")
