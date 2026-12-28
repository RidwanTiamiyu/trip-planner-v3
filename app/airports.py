"""NC airports with passenger flights: where a search for one should land.

Address search (Photon) returns an airport as one point in the middle of the airfield, which routes to a
runway service road (Charlotte: a 79-min bus trip instead of 35 to the terminal). We swap that point for the
passenger terminal, where departures, arrivals and the airport bus stop are. Searches for a code such as
"RDU" or "CLT airport" also offer the terminals.

Terminal points and airport ids are from OpenStreetMap (Dec 2026): each airport's aeroway=aerodrome area and
the passenger aeroway=terminal buildings inside it (concourses past security, cargo and private-jet terminals
left out). Ids are the same ones Photon returns, e.g. Charlotte is relation 21083417 ("R21083417").
Charlotte's point is the bus stop at its terminal curb: the middle of its terminal building snaps to a road
segment cars can't reach. Every point was checked by routing to it by car and by bus (Dec 2026).
"""
from __future__ import annotations

import re

# IATA code: (name, OpenStreetMap id of the airport area, [(terminal label, lat, lon), ...])
AIRPORTS = {
    "CLT": ("Charlotte Douglas International Airport", "R21083417", [("terminal", 35.221413, -80.943115)]),
    # RDU: GoTriangle's curb stops "RDU Airport at Terminal 2/1" (Dec 2026 schedule). Better than the road points
    # used before for both modes: drives end 22 / 133 m away (was 175 / 181 m) and bus trips end at the stop.
    "RDU": ("Raleigh-Durham International Airport", "W209063360", [("Terminal 2", 35.876036, -78.793056), ("Terminal 1", 35.874489, -78.790445)]),
    "GSO": ("Piedmont Triad International Airport", "R17771422", [("terminal", 36.104707, -79.937216)]),
    "AVL": ("Asheville Regional Airport", "R8994673", [("terminal", 35.434905, -82.537671)]),
    "ILM": ("Wilmington International Airport", "W939180640", [("terminal", 34.266613, -77.910431)]),
    "FAY": ("Fayetteville Regional Airport", "W38108891", [("terminal", 34.990722, -78.887176)]),
    "OAJ": ("Albert J. Ellis Airport (Jacksonville)", "W103266897", [("terminal", 34.829022, -77.60699)]),
    "EWN": ("Coastal Carolina Regional Airport (New Bern)", "W616205376", [("terminal", 35.078551, -77.034692)]),
    "PGV": ("Pitt-Greenville Airport", "W265259558", [("terminal", 35.633713, -77.38134)]),
    "USA": ("Concord-Padgett Regional Airport", "W392274858", [("terminal", 35.380418, -80.713817)]),
}
BY_OSM = {osm: code for code, (_, osm, _) in AIRPORTS.items()}


def terminals(code: str) -> list[dict]:
    """The airport's terminal(s) as search results."""
    name, _, ts = AIRPORTS[code]
    return [{"label": f"{name} ({code}), {label}", "lat": lat, "lon": lon} for label, lat, lon in ts]


def for_feature(props: dict) -> list[dict] | None:
    """Terminals to show instead of a Photon result that is one of these airports, else None."""
    if props.get("osm_key") != "aeroway" or props.get("osm_value") != "aerodrome":
        return None
    code = BY_OSM.get(f"{props.get('osm_type', '')}{props.get('osm_id', '')}")
    return terminals(code) if code else None


def for_query(query: str) -> list[dict]:
    """Terminals for a query naming an airport by its code: "RDU", "clt airport", "airport gso"."""
    words = re.findall(r"[a-z]+", query.lower())
    codes = [w.upper() for w in words if w.upper() in AIRPORTS]
    # a bare code, or a code next to the word airport ("usa" alone is the country, not Concord's airport)
    if codes and ((len(words) == 1 and codes[0] != "USA") or "airport" in words):
        return terminals(codes[0])
    return []
