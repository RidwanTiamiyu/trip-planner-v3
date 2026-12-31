"""Turns stops + modes into plain-dict trip plans the UI can render (and keep in a dcc.Store)."""
from __future__ import annotations

import logging
import math
import os
import threading
import urllib.parse
from collections import OrderedDict
from datetime import datetime, timedelta

import geopandas as gpd
import pandas as pd
from shapely.geometry import LineString

import routing
import schedule
import slopes

log = logging.getLogger(__name__)

# Bus fares by agency (routing.FEEDS): GoDurham and Chapel Hill Transit are fare-free; GoTriangle is $2.50 a trip,
# with two transfers within two hours included and a $5 daily cap (gotriangle.org/fare-faqs, Dec 2026).
AGENCY_FARE = {f["agency"]: f["fare"] for f in routing.FEEDS}
GOTRIANGLE_RIDES_PER_FARE = 3  # one fare + two transfers
GOTRIANGLE_DAILY_CAP = 5.00
# A change of buses with less than this to spare is flagged: schedules assume every bus runs on time.
TIGHT_TRANSFER_S = int(os.environ.get("TIGHT_TRANSFER_MIN", "3")) * 60
# Driving: gas only (parking, wear and insurance not included). NC regular was ~$3.08/gal in mid-Nov 2026 during a
# gas-tax holiday that ended Nov 30 (+41c), so default $3.50; ~25 mpg is a typical car on the road.
GAS_PRICE = float(os.environ.get("GAS_PRICE_PER_GALLON", "3.50"))
CAR_MPG = float(os.environ.get("CAR_MPG", "25"))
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
# R5 drives on free-flow speeds, so drive and ride-hail times leave out traffic; the app says so.
NO_TRAFFIC_MODES = ("CAR", "SHARED_RIDE")
NO_TRAFFIC_FACT = ["Traffic", "Not included. Times assume free-flowing roads, so rush hour can take longer."]
COLORS = {"walk": "#6b7280", "bike": "#16a34a", "drive": "#7c3aed", "ride": "#ea580c", "bus": "#1f6fd1"}
GMAPS_TRAVELMODE = {"TRANSIT_WALK": "transit", "TRANSIT_BIKE": "transit", "CAR": "driving",
                    "SHARED_RIDE": "driving", "BICYCLE": "bicycling", "WALK": "walking"}


WIDE_CRITERIA = ("wait_time", "walking_biking_distance")
FAR_FROM_STOP_M = 1500  # straight-line; R5 won't plan walks much past ~2 km to/from a bus by itself
MAX_BUS_TRIP_H = 2  # bus trips are capped at 2 hours (engine_r5r.MAX_TRIP_MIN)
MAX_STREET_H = 6  # walk/bike-only trips are capped at 6 hours (engine_r5r.MAX_STREET_MIN)


def _merge(df, extra):
    """Append another R5 result's options, renumbered so option ids stay unique."""
    if extra.empty:
        return df
    extra = extra.copy()
    extra["option"] = extra["option"] + (int(df["option"].max()) + 1 if not df.empty else 0)
    return gpd.GeoDataFrame(pd.concat([df, extra], ignore_index=True), crs=extra.crs)


def _itineraries(network, o, d, ui_mode, departure, cache=None, criteria=None):
    """routing.itineraries is memoised. Bus trips with a waiting/walking preference get extra searches merged in:
    R5 ranks by arrival time and number of rides, so on its own it rarely returns the slower-but-less-walking routes."""
    # "Fastest" needs only the fastest bus trip (RAPTOR in the r5r engine); other preferences compare options
    df = routing.itineraries(network, o, d, ui_mode, departure, fastest=criteria in (None, "total_time"))
    if ui_mode not in TRANSIT_MODES or criteria not in WIDE_CRITERIA:
        return df
    if df.empty or not (routing.summarize_transit_options(df)["num_rides"] > 0).any():
        return df  # no bus at all from the quick search: the wider ones won't find one either, skip the cost
    df = _merge(df, routing.itineraries(network, o, d, ui_mode, departure, wide=True))
    if criteria == "walking_biking_distance":
        # ask again with each walk/bike stretch capped a bit shorter than the current least-walking route's longest one,
        # which forces R5 onto stops closer to you (if any bus route works from them)
        tried = set()
        for _ in range(4):
            if df.empty:
                break
            s = routing.summarize_transit_options(df)
            bus = s[s["num_rides"] > 0]
            if bus.empty:
                break
            opt = bus.loc[bus["walking_biking_distance"].idxmin(), "option"]
            seg = df[(df["option"] == opt) & ~df["transport_mode"].isin(routing.TRANSIT_SEGMENT_MODES)]
            longest = seg["travel_time"].max().total_seconds() / 60 if not seg.empty else 0
            cap = min(int(longest) - 3, int(longest * 0.75))
            if cap < 4 or cap in tried:
                break
            tried.add(cap)
            extra = routing.itineraries(network, o, d, ui_mode, departure, max_access_min=cap)
            if extra.empty:  # too tight for any bus route: try halfway once
                cap = (cap + int(longest)) // 2
                if cap in tried or cap >= int(longest) - 1:
                    break
                tried.add(cap)
                extra = routing.itineraries(network, o, d, ui_mode, departure, max_access_min=cap)
                if extra.empty:
                    break
            df = _merge(df, extra)
    return df


def _nearest_stop(sched, lat, lon):
    near = sched.stops_near(lat, lon, 40_000)
    if near.empty:
        return None
    r = near.sort_values("dist_m").iloc[0]
    return (float(r["stop_lat"]), float(r["stop_lon"])), r["stop_name"], float(r["dist_m"])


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
def _transit_leg(network, sched, o, d, ui_mode, departure, criteria, cache=None, extend=True):
    df = _itineraries(network, o, d, ui_mode, departure, cache, criteria)
    access = "bike" if ui_mode == "TRANSIT_BIKE" else "walk"
    no_bus = df.empty or not (routing.summarize_transit_options(df)["num_rides"] > 0).any()
    if no_bus and extend and sched:
        longer = _long_access_leg(network, sched, o, d, ui_mode, departure, criteria, access)
        if longer:
            return longer
    if df.empty:
        # R5 found nothing at all (e.g. a date with no bus service): fall back to walking/biking the whole way
        try:
            leg = _street_leg(network, o, d, "BICYCLE" if access == "bike" else "WALK", departure, cache)
        except NoRoute:  # too far to walk/bike the whole way as well: say why instead of blaming the pin
            raise NoRoute(_no_bus_message(sched, o, d, departure, access)) from None
        leg.update(mode=ui_mode, gmaps=gmaps_url(o, d, ui_mode))
        return _no_transit(leg, sched, o, departure, access)
    # R5 works back from the bus time, so some options "leave" a few minutes before you asked to: drop those
    starts = df.groupby("option")["departure_time"].min()
    late_enough = starts[pd.to_datetime(starts) >= pd.Timestamp(departure) - pd.Timedelta(minutes=1)].index
    if len(late_enough) and len(late_enough) < len(starts):
        df = df[df["option"].isin(late_enough)]
    summary = routing.summarize_transit_options(df)
    has_bus = bool((summary["num_rides"] > 0).any())
    best = routing.best_option(summary, criteria)
    opt = df[df["option"] == best["option"]].sort_values("segment")
    is_bus = opt["transport_mode"].isin(routing.TRANSIT_SEGMENT_MODES)

    lines = [_line(opt.loc[~is_bus, "geometry"], access.title(), COLORS[access])]
    for rid, grp in opt[is_bus].groupby("route_id", sort=False):
        name = f"Bus {sched.route_name.get(str(rid), rid)}" if sched else f"Bus {rid}"
        lines.append(_line(grp["geometry"], name, sched.route_color.get(str(rid), COLORS["bus"]) if sched else COLORS["bus"]))
    rides_df = opt[is_bus]
    ride_ids = [str(r) for r in rides_df["route_id"]]  # one per ride, in order (a route can be ridden twice)
    names = [_route_label(sched, r) for r in ride_ids]

    secs = best["total_time"].total_seconds()
    rides = int(best["num_rides"])
    cost, fare_txt = _fare(sched, ride_ids)
    start = pd.Timestamp(opt["departure_time"].iloc[0]).to_pydatetime() if "departure_time" in opt else departure
    leg = {
        "mode": ui_mode, "seconds": secs, "miles": best["distance"] * routing.METERS_TO_MILES, "cost": cost,
        "lines": [x for x in lines if x], "gmaps": gmaps_url(o, d, ui_mode), "status": "ok",
        "facts": [], "arrive": (start + timedelta(seconds=secs)).isoformat(),
    }
    if has_bus and rides > 0:
        leg["access_mi"] = best["walking_biking_distance"] * routing.METERS_TO_MILES
        leg["access_s"] = best["walking_biking_time"].total_seconds()
        leg["active"] = _active(**{("bike_s" if access == "bike" else "walk_s"): leg["access_s"]})
        try:  # is skipping the bus quicker? (cheap: street routes take milliseconds and are cached)
            direct = _street_leg(network, o, d, "BICYCLE" if access == "bike" else "WALK", departure)
            if direct["seconds"] < secs - 60:
                verb = "Biking" if access == "bike" else "Walking"
                leg["note"] = f"{verb} the whole way is faster: {fmt_dur(direct['seconds'])} ({direct['miles']:.1f} mi)."
        except NoRoute:
            pass
        leg["facts"] = [
            ["When", f"Leave {fmt_clock(start)}, arrive {fmt_clock(start + timedelta(seconds=secs))}"],
            ["Buses", " then ".join(names)],
            ["Transfers", str(int(best["num_transfers"]))],
            ["Walking" if access == "walk" else "Biking", f"{best['walking_biking_distance'] * routing.METERS_TO_MILES:.1f} mi, "
                                    f"{fmt_dur(best['walking_biking_time'].total_seconds())}"],
            ["Waiting", fmt_dur(best["wait_time"].total_seconds())],
            ["Fare", fare_txt],
        ]
        leg["facts"] += _tight_transfers(rides_df, names)
        return leg

    # no bus at this time: keep the walk/bike fallback R5 returned, explain why, and find the next bus
    leg["facts"] = [["Distance", f"{best['distance'] * routing.METERS_TO_MILES:.1f} mi"]]
    leg["active"] = _active(**{("bike_s" if access == "bike" else "walk_s"): secs})
    return _no_transit(leg, sched, o, departure, access)


def _route_label(sched, rid: str) -> str:
    """'GoTriangle 700', or 'Route 700' when only one agency is loaded."""
    if not sched:
        return rid
    name = sched.route_name.get(rid, rid)
    agency = sched.route_agency.get(rid)
    return f"{agency} {name}" if agency and len(sched.agencies) > 1 else f"Route {name}"


def _fare(sched, ride_ids: list[str]) -> tuple[float, str]:
    """Full adult fare for the rides of one trip, and how to say it."""
    agencies = [sched.route_agency.get(r, "") if sched else "" for r in ride_ids]
    gt = [r for r, a in zip(ride_ids, agencies) if a == "GoTriangle"]
    cost = 0.0
    if gt:
        fares = -(-len(gt) // GOTRIANGLE_RIDES_PER_FARE)
        cost = min(fares * AGENCY_FARE.get("GoTriangle", 0.0), GOTRIANGLE_DAILY_CAP)
    others = sorted({a for a in agencies if a and a != "GoTriangle" and AGENCY_FARE.get(a, 0.0) == 0})
    free_txt = f"{routing.agency_list(others)} {'is' if len(others) == 1 else 'are'} fare-free" if others else ""
    if cost == 0:
        return 0.0, f"Free ({free_txt})" if free_txt else "Free"
    express = any(sched.route_name.get(r, "").upper().endswith("X") for r in gt)
    notes = ["GoTriangle full fare, transfers within 2 hours included"]
    if express:
        notes.append("express routes (ending in X) may cost more")
    if free_txt:
        notes.append(free_txt)
    notes.append("free for ages 13 to 18 and 65+ with a GoPass")
    return cost, f"{fmt_money(cost)} ({'; '.join(notes)})"


def _tight_transfers(rides_df, names: list[str]) -> list[list[str]]:
    """Flag changes of bus with under TIGHT_TRANSFER_S to spare (R5 allows as little as 1 minute)."""
    out = []
    waits = [w.total_seconds() for w in rides_df["wait_time"]]
    for k in range(1, len(waits)):
        if waits[k] < TIGHT_TRANSFER_S:
            mins = max(1, round(waits[k] / 60))
            out.append(["Tight transfer", f"{mins} min to change to {names[k]}. Schedules assume buses run on time; "
                                          "if the first one is late, you may have to wait for the next bus."])
    return out


def _long_access_leg(network, sched, o, d, ui_mode, departure, criteria, access):
    """Start or end is too far from any bus stop for R5 to plan the walk/bike itself: go to the nearest stop
    first (and/or from the nearest stop at the end), with the bus in between. Returns None if that doesn't help."""
    near_o = _nearest_stop(sched, *o)
    near_d = _nearest_stop(sched, *d)
    o_far = near_o and near_o[2] > FAR_FROM_STOP_M
    d_far = near_d and near_d[2] > FAR_FROM_STOP_M
    if not (o_far or d_far):
        return None
    street = "BICYCLE" if access == "bike" else "WALK"
    verb = "Bike" if access == "bike" else "Walk"
    try:
        t = departure
        first = _street_leg(network, o, near_o[0], street, t) if o_far else None
        if first:
            t += timedelta(seconds=first["seconds"])
        mid_o = near_o[0] if o_far else o
        mid_d = near_d[0] if d_far else d
        mid = _transit_leg(network, sched, mid_o, mid_d, ui_mode, t, criteria, extend=False)
        if mid["status"] != "ok":
            return None
        t_end = datetime.fromisoformat(mid["arrive"])
        last = _street_leg(network, near_d[0], d, street, t_end) if d_far else None
    except NoRoute:
        return None
    parts = [x for x in (first, mid, last) if x]
    start = departure
    arrive = t_end + timedelta(seconds=last["seconds"] if last else 0)
    secs = (arrive - start).total_seconds()  # door to door, including any wait for the first bus
    extra = []
    notes = []
    if first:
        extra.append([f"{verb} to the bus", f"{first['miles']:.1f} mi, {fmt_dur(first['seconds'])} to {near_o[1]}"])
        notes.append(f"your start is {near_o[2] * routing.METERS_TO_MILES:.1f} mi from the nearest bus stop")
    if last:
        extra.append([f"{verb} from the bus", f"{last['miles']:.1f} mi, {fmt_dur(last['seconds'])} from {near_d[1]}"])
        notes.append(f"your destination is {near_d[2] * routing.METERS_TO_MILES:.1f} mi from the nearest bus stop")
    label = "Walking" if access == "walk" else "Biking"
    total_mi = mid.get("access_mi", 0) + sum(x["miles"] for x in (first, last) if x)
    total_s = mid.get("access_s", 0) + sum(x["seconds"] for x in (first, last) if x)
    facts = [["When", f"Leave {fmt_clock(start)}, arrive {fmt_clock(arrive)}"]] + \
        [[label + " in total", f"{total_mi:.1f} mi, {fmt_dur(total_s)}"] if f[0] == label else f
         for f in mid["facts"] if f[0] != "When"] + extra
    lines = []
    for x in parts:
        for ln in x["lines"]:
            if x is not mid:
                ln = dict(ln, name=verb, color=COLORS[access])
            lines.append(ln)
    return {"mode": ui_mode, "seconds": secs, "miles": sum(x["miles"] for x in parts), "cost": mid["cost"],
            "status": "ok", "facts": facts, "lines": lines, "gmaps": gmaps_url(o, d, ui_mode), "arrive": arrive.isoformat(),
            "active": _active(**{("bike_s" if access == "bike" else "walk_s"): total_s}),
            "note": f"Long {access} to the bus: {' and '.join(notes)}. Shown anyway so you can decide."}


def _street_fail_message(o, d, ui_mode) -> str:
    """Too long a trip for the walk/bike time limit, or a pin the streets can't reach."""
    speed = {"WALK": routing.WALK_SPEED_KMH, "BICYCLE": routing.BIKE_SPEED_KMH}.get(ui_mode)
    km = math.hypot(d[0] - o[0], (d[1] - o[1]) * math.cos(math.radians(o[0]))) * 111.0
    limit_h = MAX_STREET_H
    if speed and km * 1.3 / speed > 0.8 * limit_h:  # roads add ~30% to the straight line
        verb = "walk" if ui_mode == "WALK" else "bike"
        return (f"Too far to {verb}: about {km / 1.609:.0f} mi in a straight line, more than the {limit_h:.0f}-hour "
                f"{verb} the planner will plan.")
    return "We couldn't find a route between these points. Try moving the pin closer to a street."


def _no_bus_message(sched, o, d, departure, access) -> str:
    """Why a bus trip failed when walking/biking the whole way is too far as well."""
    verb = "bike" if access == "bike" else "walk"
    parts = [f"No bus trip under {MAX_BUS_TRIP_H} hours found for this time, and it's too far to {verb} the whole way."]
    if sched and not sched.in_range(departure.date()):
        return parts[0] + (f" Bus schedules on file cover {fmt_date(sched.start, year=True)} to "
                           f"{fmt_date(sched.end, year=True)}.")
    for label, pt in (("start", o), ("destination", d)):
        near = _nearest_stop(sched, *pt) if sched else None
        if near and near[2] > FAR_FROM_STOP_M:
            parts.append(f"Your {label} is {near[2] * routing.METERS_TO_MILES:.1f} mi from the nearest bus stop ({near[1]}).")
    if departure.hour >= 20 or departure.hour < 6:
        parts.append("Buses run less often in the evening, so waits between buses get long.")
    parts.append("Try an earlier time" + (", or Bus + bike." if access == "walk" else "."))
    return " ".join(parts)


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
        near = _nearest_stop(sched, *o)
        where = f" The nearest stop is {near[1]}, {near[2] * routing.METERS_TO_MILES:.1f} mi away." if near else ""
        leg["no_transit"] = {"text": f"No bus trip found for this time.{where}"}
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
        leg["no_transit"] = {"text": f"No buses near your start at this time. Next bus: {route} at "
                                     f"{fmt_clock(when)}{day}, from {stop}.", "next": when.isoformat()}
    else:
        leg["no_transit"] = {"text": "No bus service near your start in the next week."}
    return leg


def _street_leg(network, o, d, ui_mode, departure, cache=None):
    df = _itineraries(network, o, d, ui_mode, departure, cache)
    if df.empty:
        raise NoRoute(_street_fail_message(o, d, ui_mode))
    per_option = df.groupby("option").agg(travel_time=("travel_time", "sum"), distance=("distance", "sum"))
    best_opt = per_option["travel_time"].idxmin()
    geoms = df.loc[df["option"] == best_opt, "geometry"]
    secs = per_option.loc[best_opt, "travel_time"].total_seconds()
    miles = per_option.loc[best_opt, "distance"] * routing.METERS_TO_MILES
    kind = {"CAR": "drive", "SHARED_RIDE": "ride", "BICYCLE": "bike", "WALK": "walk"}[ui_mode]
    cost, facts = None, [["Distance", f"{miles:.1f} mi"]]
    if ui_mode == "CAR":
        cost = miles / CAR_MPG * GAS_PRICE
        facts.append(["Gas", f"about {fmt_money(cost)} (at ${GAS_PRICE:.2f}/gal and {CAR_MPG:.0f} mpg; parking not included)"])
        facts.append(NO_TRAFFIC_FACT)
    elif ui_mode == "SHARED_RIDE":
        wait, detour = routing.shared_ride_adjustment()
        drive = secs
        secs += (wait + detour) * 60
        cost = routing.fare(**SHARED_RIDE_PRICING, distance_miles=miles, duration_minutes=secs / 60)
        facts += [["Pickup wait", f"about {wait:.0f} min"], ["Detour for other riders", f"about {detour:.0f} min"],
                  ["Drive time", fmt_dur(drive)], NO_TRAFFIC_FACT,
                  ["Estimated fare", f"{fmt_money(cost)} (typical Uber/Lyft-style pricing)"]]
    else:
        cost = 0.0
        facts += _slope_facts(geoms)
    return {"mode": ui_mode, "seconds": secs, "miles": miles, "cost": cost, "status": "ok", "facts": facts,
            "lines": [x for x in [_line(geoms, MODE_LABEL[ui_mode], COLORS[kind])] if x],
            "gmaps": gmaps_url(o, d, ui_mode),
            "active": _active(walk_s=secs if ui_mode == "WALK" else 0, bike_s=secs if ui_mode == "BICYCLE" else 0)}


# ---------------------------------------------------------------- calories
# Energy cost per hour = MET x body weight (kg), with 1 MET ~ 1 kcal per kg per hour. MET values from the
# Compendium of Physical Activities: walking 2.8-3.2 mph on level ground = 3.5 (we walk at 3 mph);
# bicycling to/from work at a self-selected pace = 6.8 (we bike at ~10 mph). A rough, flat-ground estimate.
WALK_MET = 3.5
BIKE_MET = 6.8
DEFAULT_WEIGHT_LB = 154  # ~70 kg, the reference adult behind the MET tables
LB_TO_KG = 0.45359237


def _active(walk_s: float = 0.0, bike_s: float = 0.0) -> dict:
    return {"walk_s": float(walk_s), "bike_s": float(bike_s)}


def calories(active: dict | None, weight_lb: float | None = None) -> float:
    """Estimated kcal for the walking and biking in a leg or trip (active = {"walk_s", "bike_s"})."""
    if not active:
        return 0.0
    kg = (weight_lb or DEFAULT_WEIGHT_LB) * LB_TO_KG
    return kg * (active.get("walk_s", 0) * WALK_MET + active.get("bike_s", 0) * BIKE_MET) / 3600


# ---------------------------------------------------------------- whole trips
_PLANS: OrderedDict = OrderedDict()
_PLANS_LOCK = threading.Lock()
_IN_FLIGHT: dict = {}


def plan(network, sched, stops, leg_modes, departure, criteria, cache=None) -> dict:
    """Memoised whole-trip plan. Switching from Compare all to one of its modes (same trip, time and preference)
    reuses the row Compare all already worked out; if that row is still being worked out in another request,
    wait for it instead of starting the same R5 searches again."""
    key = (tuple(tuple(round(c, 6) for c in s) for s in stops), tuple(leg_modes), departure, criteria)
    with _PLANS_LOCK:
        if key in _PLANS:
            _PLANS.move_to_end(key)
            return _PLANS[key]
        event = _IN_FLIGHT.get(key)
        owner = event is None
        if owner:
            event = _IN_FLIGHT[key] = threading.Event()
    if not owner:
        event.wait(timeout=300)
        with _PLANS_LOCK:
            if key in _PLANS:
                return _PLANS[key]
        return _plan(network, sched, stops, leg_modes, departure, criteria)
    result = None
    try:
        result = _plan(network, sched, stops, leg_modes, departure, criteria)
        return result
    finally:
        with _PLANS_LOCK:
            if result is not None and result.get("status") != "error":  # don't pin a one-off failure
                _PLANS[key] = result
                while len(_PLANS) > 300:
                    _PLANS.popitem(last=False)
            _IN_FLIGHT.pop(key, None)
        event.set()


def _plan(network, sched, stops, leg_modes, departure, criteria) -> dict:
    """stops: [(lat, lon), ...] (2+). leg_modes: one ui mode per leg."""
    legs, t = [], departure
    for i, (o, d) in enumerate(zip(stops, stops[1:])):
        mode = leg_modes[i]
        try:
            if mode in ("TRANSIT_WALK", "TRANSIT_BIKE"):
                leg = _transit_leg(network, sched, o, d, mode, t, criteria)
            else:
                leg = _street_leg(network, o, d, mode, t)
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
        "active": _active(sum(lg.get("active", {}).get("walk_s", 0) for lg in legs),
                          sum(lg.get("active", {}).get("bike_s", 0) for lg in legs)),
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
