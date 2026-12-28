#!/usr/bin/env python3
"""Strip empty tables from a GTFS zip (R5 rejects e.g. an empty frequencies.txt), optionally join "stay on the bus"
trips, and print the feed's validity window.

Joining: R5 doesn't route riders through two trips run by the same bus (GTFS block_id; "interlining"), so when an
agency splits one loop into two trips, R5 makes riders change buses where they'd really stay on. GoTriangle's
RDU Shuttle is the case that matters: it runs RTC -> Terminal 1 as one trip and Terminal 1 -> Terminal 2 -> RTC
as the next, so R5 had riders for Terminal 2 get off at Terminal 1 and walk ~870 m. For the routes named in
`join_routes` (route_short_name), back-to-back trips of the same route and block that meet at the same stop
within 5 minutes become one trip (times unchanged; shapes joined so the map line still follows the road).

usage: python scripts/clean_gtfs.py raw_gtfs.zip data/gtfs.zip [ROUTE_SHORT_NAME ...]
"""
import csv
import io
import sys
import zipfile

MAX_LAYOVER_S = 300


def _secs(t):
    h, m, s = (int(x) for x in str(t).strip().split(":"))
    return h * 3600 + m * 60 + s


def _csv_bytes(df) -> bytes:
    return df.to_csv(index=False, lineterminator="\n").encode("utf-8")


def join_through_trips(files: dict, join_routes) -> int:
    """files: name -> bytes, changed in place. Returns how many trips were folded into the trip before them."""
    import pandas as pd

    need = {"routes.txt", "trips.txt", "stop_times.txt"}
    if not join_routes or not need <= files.keys():
        return 0
    rd = lambda n: pd.read_csv(io.BytesIO(files[n]), dtype=str, keep_default_na=False, encoding="utf-8-sig")  # noqa: E731
    routes, trips, st = rd("routes.txt"), rd("trips.txt"), rd("stop_times.txt")
    if "block_id" not in trips or "route_short_name" not in routes:
        return 0
    route_ids = set(routes.loc[routes["route_short_name"].isin(join_routes), "route_id"])
    cand = trips[trips["route_id"].isin(route_ids) & (trips["block_id"] != "")]
    if cand.empty:
        return 0
    st["_seq"] = st["stop_sequence"].astype(int)
    st = st.sort_values(["trip_id", "_seq"], kind="stable")
    sub = st[st["trip_id"].isin(cand["trip_id"])]
    ends = sub.groupby("trip_id").agg(first_stop=("stop_id", "first"), last_stop=("stop_id", "last"),
                                      dep=("departure_time", "first"), arr=("arrival_time", "last"))
    cand = cand.join(ends, on="trip_id").dropna(subset=["dep"])
    cand["dep_s"] = cand["dep"].map(_secs)
    cand["arr_s"] = cand["arr"].map(_secs)
    chains = []  # lists of trip_ids that one bus runs back to back
    for _, g in cand.sort_values("dep_s", kind="stable").groupby(["service_id", "block_id", "route_id"], sort=True):
        rows = list(g.itertuples())
        chain = [rows[0]]
        for prev, cur in zip(rows, rows[1:]):
            if cur.first_stop == prev.last_stop and 0 <= cur.dep_s - prev.arr_s <= MAX_LAYOVER_S:
                chain.append(cur)
            else:
                chains.append(chain)
                chain = [cur]
        chains.append(chain)
    chains = [c for c in chains if len(c) > 1]
    if not chains:
        return 0

    shapes = rd("shapes.txt") if "shapes.txt" in files else None
    has_dist = "shape_dist_traveled" in st.columns
    shape_len, shape_pts = {}, {}
    if shapes is not None:
        shapes["_seq"] = shapes["shape_pt_sequence"].astype(int)
        shapes = shapes.sort_values(["shape_id", "_seq"], kind="stable")
        for sid, g in shapes.groupby("shape_id", sort=False):
            shape_pts[sid] = g
            d = pd.to_numeric(g.get("shape_dist_traveled", pd.Series(dtype=str)), errors="coerce")
            shape_len[sid] = float(d.max()) if d.notna().any() else None
    trip_shape = dict(zip(trips["trip_id"], trips.get("shape_id", pd.Series([""] * len(trips)))))

    by_trip = {tid: g for tid, g in sub.groupby("trip_id", sort=False)}
    new_st, new_shapes, drop_trips, joined_shape_for, shape_of_trip = [], [], set(), {}, {}
    for chain in chains:
        ids = [r.trip_id for r in chain]
        head = ids[0]
        lens = [shape_len.get(trip_shape.get(t, "")) for t in ids]
        dists_ok = has_dist and all(x is not None for x in lens)  # else drop distances for the joined trip
        parts, offset = [], 0.0
        for k, tid in enumerate(ids):
            g = by_trip[tid].copy()
            if has_dist:
                d = pd.to_numeric(g["shape_dist_traveled"], errors="coerce") + offset
                g["shape_dist_traveled"] = d.map(lambda v: "" if pd.isna(v) else f"{v:.2f}") if dists_ok else ""
            if k:  # the stop where the two trips meet: arrive with the first trip, leave with the second
                junction = g.iloc[0]
                last = parts[-1].index[-1]
                for col in ("departure_time", "pickup_type", "stop_headsign"):
                    if col in g.columns:
                        parts[-1].loc[last, col] = junction[col]
                g = g.iloc[1:]
            parts.append(g)
            offset += lens[k] or 0.0
        merged = pd.concat(parts)
        merged["trip_id"] = head
        merged["stop_sequence"] = [str(i + 1) for i in range(len(merged))]
        new_st.append(merged)
        drop_trips.update(ids[1:])
        # one joined shape per distinct sequence of shapes
        seq = tuple(trip_shape.get(t, "") for t in ids)
        if shapes is not None and all(s in shape_pts for s in seq):
            if seq not in joined_shape_for:
                sid = "joined:" + "+".join(seq) if len(seq) <= 3 else f"joined:{seq[0]}x{len(seq)}:{len(joined_shape_for)}"
                pts, off = [], 0.0
                for s in seq:
                    g = shape_pts[s].copy()
                    if "shape_dist_traveled" in g:
                        d = pd.to_numeric(g["shape_dist_traveled"], errors="coerce") + off
                        g["shape_dist_traveled"] = d.map(lambda v: "" if pd.isna(v) else f"{v:.2f}")
                    off += shape_len.get(s) or 0.0
                    pts.append(g)
                g = pd.concat(pts)
                g["shape_id"] = sid
                g["shape_pt_sequence"] = [str(i + 1) for i in range(len(g))]
                new_shapes.append(g)
                joined_shape_for[seq] = sid
            shape_of_trip[head] = joined_shape_for[seq]

    joined_ids = set(drop_trips) | {c[0].trip_id for c in chains}
    st = pd.concat([st[~st["trip_id"].isin(joined_ids)], *new_st]).sort_values(["trip_id", "_seq"], kind="stable")
    st["_seq"] = st["stop_sequence"].astype(int)
    st = st.sort_values(["trip_id", "_seq"], kind="stable").drop(columns="_seq")
    trips = trips[~trips["trip_id"].isin(drop_trips)].copy()
    if shape_of_trip and "shape_id" in trips:
        trips["shape_id"] = trips["trip_id"].map(shape_of_trip).fillna(trips["shape_id"])
    files["stop_times.txt"] = _csv_bytes(st)
    files["trips.txt"] = _csv_bytes(trips)
    if new_shapes:
        files["shapes.txt"] = _csv_bytes(pd.concat([shapes, *new_shapes]).drop(columns="_seq"))
    return len(drop_trips)


def clean(src: str, dst: str, join_routes=None):
    zin = zipfile.ZipFile(src)
    files, stamps, dropped = {}, {}, []
    for name in zin.namelist():
        data = zin.read(name)
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
        if len([r for r in rows if any(c.strip() for c in r)]) <= 1:
            dropped.append(name)
            continue
        files[name] = data
        stamps[name] = zin.getinfo(name).date_time
    joined = join_through_trips(files, join_routes)
    if joined:
        print(f"joined {joined} back-to-back trips of {', '.join(join_routes)} into the trip before them")
    zout = zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED)
    for name, data in files.items():
        # keep each file's original timestamp: the same download then cleans to the same bytes, so the
        # refresh can tell "nothing changed" (and skip restarting the app)
        info = zipfile.ZipInfo(name, date_time=stamps[name])
        info.compress_type = zipfile.ZIP_DEFLATED
        zout.writestr(info, data)
    zout.close()
    return dropped


def validity(path: str):
    z = zipfile.ZipFile(path)
    dates = []
    if "calendar.txt" in z.namelist():
        for r in csv.DictReader(io.TextIOWrapper(z.open("calendar.txt"), "utf-8-sig")):
            dates += [r["start_date"], r["end_date"]]
    if "calendar_dates.txt" in z.namelist():
        dates += [r["date"] for r in csv.DictReader(io.TextIOWrapper(z.open("calendar_dates.txt"), "utf-8-sig"))]
    return (min(dates), max(dates)) if dates else (None, None)


if __name__ == "__main__":
    src, dst = sys.argv[1], sys.argv[2]
    dropped = clean(src, dst, sys.argv[3:] or None)
    print(f"wrote {dst}; dropped empty tables: {dropped or 'none'}")
    start, end = validity(dst)
    print(f"feed valid {start} to {end}")
