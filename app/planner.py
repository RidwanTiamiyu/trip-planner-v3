"""Turns stops + modes into plain-dict trip plans the UI can render (and keep in a dcc.Store)."""
from __future__ import annotations

import logging
import os
import urllib.parse
from datetime import datetime, timedelta

import pandas as pd
from shapely.geometry import LineString

import routing
import schedule
import slopes

log = logging.getLogger(__name__)

# GoDurham has been fare-free since 2020 (currently through June 2027). Set TRANSIT_FARE_PER_RIDE if that changes.
TRANSIT_FARE_PER_RIDE = float(os.environ.get("TRANSIT_FARE_PER_RIDE", "0"))
# Ride-hail estimate: UberX-style formula, roughly Durham-area rates. An estimate, not a quote.
SHARED_RIDE_PRICING = dict(base_fare=2.36, cost_per_mile=0.76, cost_per_minute=0.25, service_fee=3.58)

MODE_LABEL = {
    "TRANSIT_WALK": "Bus + walk",
    "TRANSIT_BIKE": "Bus + bike",
    "CAR": "Drive",
    "BICYCLE": "Bike",
    "SHARED_RIDE": "Ride-hail",
    "WALK": "Walk",
}
COMPARE_ORDER = ["TRANSIT_WALK", "TRANSIT_BIKE", "CAR", "SHARED_RIDE", "BICYCLE", "WALK"]
TRANSIT_MODES = ("TRANSIT_WALK", "TRANSIT_BIKE")
COLORS = {"walk": "#6b7280", "bike": "#16a34a", "drive": "#7c3aed", "ride": "#ea580c", "bus": "#1f6fd1"}
GMAPS_TRAVELMODE = {"TRANSIT_WALK": "transit", "TRANSIT_BIKE": "transit", "CAR": "driving",
                    "SHARED_RIDE": "driving", "BICYCLE": "bicycling", "WALK": "walking"}


def _itineraries(network, o, d, ui_mode, departure, cache=None):
    """routing.itineraries is memoised; `cache` is kept for call-site compatibility."""
    return routing.itineraries(network, o, d, ui_mode, departure)


class NoRoute(Exception):
    """Raised with a message that is safe to show to users."""


# ---------------------------------------------------------------- formatting helpers
def fmt_dur(seconds: float) -> str:
    m = int(round(seconds / 60))
    if m < 1:
        return "<1 min"
    return f"{m} min" if m < 60 else f"{m // 60} hr {m % 60} min" if m % 60 else f"{m // 60} hr"


def fmt_clock(dt: datetime) -> str:
    """'6:45 AM' (portable: '%-I' only works on Linux/Mac, not Windows)."""
    return f"{dt.hour % 12 or 12}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"


def fmt_date(d, weekday: bool = False, year: bool = False) -> str:
    """'Sun, Nov 29' / 'Nov 29, 2026' without platform-specific strftime flags."""
    txt = f"{d:%b} {d.day}"
    if weekday:
        txt = f"{d:%a}, {txt}"
    return f"{txt}, {d.year}" if year else txt


def fmt_money(x: float | None) -> str:
    if x is None:
        return "n/a"
    return "Free" if x == 0 else f"${x:,.2f}"


def gmaps_url(o, d, ui_mode: str) -> str:
    """Google Maps directions link (documented 'Maps URLs' format). Google recomputes the route itself."""
    q = {"api": 1, "origin": f"{o[0]},{o[1]}", "destination": f"{d[0]},{d[1]}", "travelmode": GMAPS_TRAVELMODE[ui_mode]}
    return "https://www.google.com/maps/dir/?" + urllib.parse.urlencode(q)


def _coords(geoms):
    lons, lats = [], []
    for g in geoms:
        if g is None or g.is_empty:
            continue
        for part in getattr(g, "geoms", [g]):
            xs, ys = part.xy
            lons += [round(x, 5) for x in xs] + [None]
            lats += [round(y, 5) for y in ys] + [None]
    return lons, lats


def _line(geoms, name, color):
    lons, lats = _coords(geoms)
    return {"name": name, "color": color, "lons": lons, "lats": lats} if lons else None


def _slope_facts(geoms):
    if not routing.dem_available():
        return []
    try:
        line = LineString([c for g in geoms for part in getattr(g, "geoms", [g]) for c in part.coords])
        cov = slopes.coverage(line)
        if cov == 0:
            return [["Hills", "No elevation data for this area"]]
        mean_s, max_s = slopes.summarize(slopes.route_slopes(line))
        txt = f"Average {mean_s:.1%}, steepest {max_s:.1%}"
        if cov < 0.95:
            txt += f" (elevation known for {cov:.0%} of route)"
        facts = [["Hills", txt]]
        if max_s > slopes.WALK_SLOPE_THRESHOLD:
            facts.append(["Heads up", "Some steep stretches"])
        return facts
    except Exception as e:  # slope is a nice-to-have, never fail the trip
        log.warning("Slope calculation failed: %s", e)
        return []


# ---------------------------------------------------------------- one leg
def _transit_leg(network, sched, o, d, ui_mode, departure, criteria, cache=None):
    df = _itineraries(network, o, d, ui_mode, departure, cache)
    access = "bike" if ui_mode == "TRANSIT_BIKE" else "walk"
    if df.empty:
        # R5 found nothing at all (e.g. a date with no bus service): fall back to walking/biking the whole way
        leg = _street_leg(network, o, d, "BICYCLE" if access == "bike" else "WALK", departure, cache)
        leg.update(mode=ui_mode, gmaps=gmaps_url(o, d, ui_mode))
        return _no_transit(leg, sched, o, departure, access)
    summary = routing.summarize_transit_options(df)
    has_bus = bool((summary["num_rides"] > 0).any())
    best = routing.best_option(summary, criteria)
    opt = df[df["option"] == best["option"]].sort_values("segment")
    is_bus = opt["transport_mode"].isin(routing.TRANSIT_SEGMENT_MODES)

    lines = [_line(opt.loc[~is_bus, "geometry"], access.title(), COLORS[access])]
    names = []
    for rid, grp in opt[is_bus].groupby("route_id", sort=False):
        name = f"Bus {sched.route_name.get(str(rid), rid)}" if sched else f"Bus {rid}"
        names.append(name.replace("Bus ", ""))
        lines.append(_line(grp["geometry"], name, sched.route_color.get(str(rid), COLORS["bus"]) if sched else COLORS["bus"]))

    secs = best["total_time"].total_seconds()
    rides = int(best["num_rides"])
    cost = TRANSIT_FARE_PER_RIDE * rides
    start = pd.Timestamp(opt["departure_time"].iloc[0]).to_pydatetime() if "departure_time" in opt else departure
    leg = {
        "mode": ui_mode, "seconds": secs, "miles": best["distance"] * routing.METERS_TO_MILES, "cost": cost,
        "lines": [x for x in lines if x], "gmaps": gmaps_url(o, d, ui_mode), "status": "ok",
        "facts": [], "arrive": (start + timedelta(seconds=secs)).isoformat(),
    }
    if has_bus and rides > 0:
        leg["facts"] = [
            ["When", f"Leave {fmt_clock(start)}, arrive {fmt_clock(start + timedelta(seconds=secs))}"],
            ["Buses", " then ".join(f"Route {n}" for n in names)],
            ["Transfers", str(int(best["num_transfers"]))],
            ["Walking" if access == "walk" else "Biking", f"{best['walking_biking_distance'] * routing.METERS_TO_MILES:.1f} mi, "
                                    f"{fmt_dur(best['walking_biking_time'].total_seconds())}"],
            ["Waiting", fmt_dur(best["wait_time"].total_seconds())],
            ["Fare", "Free (GoDurham is fare-free)" if cost == 0 else fmt_money(cost)],
        ]
        return leg

    # no bus at this time: keep the walk/bike fallback R5 returned, explain why, and find the next bus
    leg["facts"] = [["Distance", f"{best['distance'] * routing.METERS_TO_MILES:.1f} mi"]]
    return _no_transit(leg, sched, o, departure, access)


def _no_transit(leg, sched, o, departure, access):
    """Explain why a bus trip came back as walk/bike only, and offer the next bus when that helps."""
    leg["status"] = "no_transit"
    other = "walking" if access == "walk" else "biking"
    leg["facts"] = [[f"{access.title()} the whole way instead", fmt_dur(leg["seconds"])]] + \
        [f for f in leg["facts"] if f[0] == "Distance"]
    if not sched:
        leg["no_transit"] = {"text": "No bus option found for this trip."}
        return leg
    if not sched.in_range(departure.date()):
        leg["no_transit"] = {"text": f"Bus schedules on file cover {fmt_date(sched.start, year=True)} to "
                                     f"{fmt_date(sched.end, year=True)}. Pick a date in that range."}
        return leg
    radius = schedule.NEARBY_STOP_M if access == "walk" else schedule.NEARBY_STOP_M * 2.5
    if sched.stops_near(o[0], o[1], radius).empty:
        leg["no_transit"] = {"text": f"No bus stops within a 10-minute {access} of your start."}
        return leg
    soon = sched.next_departure(o[0], o[1], departure, radius_m=radius)
    if soon and soon[0] - departure <= timedelta(minutes=30):
        # buses are running nearby: the bus just isn't worth it for this trip
        leg["no_transit"] = {"text": f"Buses are running near you, but none gets you there faster than {other} "
                                     "the whole way (or the bus trip would take over 2 hours)."}
        return leg
    # look a little ahead: a bus leaving in the next few minutes is usually one you can't reach in time
    nxt = sched.next_departure(o[0], o[1], departure + timedelta(minutes=15), radius_m=radius)
    if nxt:
        when, stop, route = nxt
        day = "" if when.date() == departure.date() else f" on {fmt_date(when, weekday=True)}"
        leg["no_transit"] = {"text": f"No buses near your start at this time. Next bus: Route {route} at "
                                     f"{fmt_clock(when)}{day}, from {stop}.", "next": when.isoformat()}
    else:
        leg["no_transit"] = {"text": "No bus service near your start in the next week."}
    return leg


def _street_leg(network, o, d, ui_mode, departure, cache=None):
    df = _itineraries(network, o, d, ui_mode, departure, cache)
    if df.empty:
        raise NoRoute("We couldn't find a route between these points. Try moving the pin closer to a street.")
    per_option = df.groupby("option").agg(travel_time=("travel_time", "sum"), distance=("distance", "sum"))
    best_opt = per_option["travel_time"].idxmin()
    geoms = df.loc[df["option"] == best_opt, "geometry"]
    secs = per_option.loc[best_opt, "travel_time"].total_seconds()
    miles = per_option.loc[best_opt, "distance"] * routing.METERS_TO_MILES
    kind = {"CAR": "drive", "SHARED_RIDE": "ride", "BICYCLE": "bike", "WALK": "walk"}[ui_mode]
    cost, facts = None, [["Distance", f"{miles:.1f} mi"]]
    if ui_mode == "CAR":
        facts.append(["Cost", "Gas and parking not estimated"])
    elif ui_mode == "SHARED_RIDE":
        wait, detour = routing.shared_ride_adjustment()
        drive = secs
        secs += (wait + detour) * 60
        cost = routing.fare(**SHARED_RIDE_PRICING, distance_miles=miles, duration_minutes=secs / 60)
        facts += [["Pickup wait", f"about {wait:.0f} min"], ["Detour for other riders", f"about {detour:.0f} min"],
                  ["Drive time", fmt_dur(drive)], ["Estimated fare", f"{fmt_money(cost)} (typical Uber/Lyft-style pricing)"]]
    else:
        cost = 0.0
        facts += _slope_facts(geoms)
    return {"mode": ui_mode, "seconds": secs, "miles": miles, "cost": cost, "status": "ok", "facts": facts,
            "lines": [x for x in [_line(geoms, MODE_LABEL[ui_mode], COLORS[kind])] if x],
            "gmaps": gmaps_url(o, d, ui_mode)}


# ---------------------------------------------------------------- whole trips
def plan(network, sched, stops, leg_modes, departure, criteria, cache=None) -> dict:
    """stops: [(lat, lon), ...] (2+). leg_modes: one ui mode per leg."""
    legs, t = [], departure
    for i, (o, d) in enumerate(zip(stops, stops[1:])):
        mode = leg_modes[i]
        try:
            if mode in ("TRANSIT_WALK", "TRANSIT_BIKE"):
                leg = _transit_leg(network, sched, o, d, mode, t, criteria, cache)
            else:
                leg = _street_leg(network, o, d, mode, t, cache)
        except NoRoute as e:
            return {"modes": leg_modes, "stops": [list(x) for x in stops], "status": "error",
                    "error": f"Segment {i + 1}: {e}" if len(stops) > 2 else str(e)}
        except Exception:
            log.exception("Routing failed for %s leg %d", mode, i + 1)
            return {"modes": leg_modes, "stops": [list(x) for x in stops], "status": "error",
                    "error": "Something went wrong working out this route. Try again, or move a pin slightly."}
        legs.append(leg)
        # next leg leaves when this one arrives (a bus leg may start a few minutes after the requested time)
        t = datetime.fromisoformat(leg["arrive"]) if leg.get("arrive") else t + timedelta(seconds=leg["seconds"])
    costs = [lg["cost"] for lg in legs]
    status = "no_transit" if any(lg["status"] == "no_transit" for lg in legs) else "ok"
    return {
        "modes": leg_modes, "stops": [list(x) for x in stops], "legs": legs, "status": status,
        "seconds": sum(lg["seconds"] for lg in legs),
        "miles": sum(lg["miles"] for lg in legs),
        "cost": None if any(c is None for c in costs) else sum(costs),
        "label": MODE_LABEL[leg_modes[0]] if len(set(leg_modes)) == 1 else " / ".join(MODE_LABEL[m] for m in leg_modes),
    }


def pending(stops, mode) -> dict:
    return {"modes": [mode] * (len(stops) - 1), "stops": [list(x) for x in stops], "status": "pending",
            "label": MODE_LABEL[mode]}


def compare_fast(network, sched, stops, departure, criteria) -> list[dict]:
    """Street modes now (they take milliseconds); bus modes come back as placeholders for the UI to fill in."""
    return [pending(stops, m) if m in TRANSIT_MODES else plan(network, sched, stops, [m] * (len(stops) - 1), departure, criteria)
            for m in COMPARE_ORDER]


def compare(network, sched, stops, departure, criteria) -> list[dict]:
    """Every mode for the whole trip. Ride-hail reuses the drive route, so that's 5 R5 calls, not 6."""
    cache: dict = {}
    return [plan(network, sched, stops, [mode] * (len(stops) - 1), departure, criteria, cache) for mode in COMPARE_ORDER]
