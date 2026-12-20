"""Light GTFS reader for things R5 doesn't tell us: route names/colours, the feed's date range,
and "when is the next bus near here?" for the no-transit message."""
from __future__ import annotations

import io
import logging
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

NEARBY_STOP_M = 800  # ~10 min walk


def _read(z: zipfile.ZipFile, name: str, **kw) -> pd.DataFrame:
    if name not in z.namelist():
        return pd.DataFrame()
    return pd.read_csv(io.BytesIO(z.read(name)), dtype=str, encoding="utf-8-sig", **kw)


def _secs(hms: pd.Series) -> np.ndarray:
    """GTFS times can pass 24:00:00, so parse by hand instead of to_timedelta on 'HH:MM:SS'."""
    parts = hms.str.strip().str.split(":", expand=True).astype(int)
    return (parts[0] * 3600 + parts[1] * 60 + parts[2]).to_numpy()


class Schedule:
    """One or more GTFS feeds (REGION=nc loads every NC agency). Stop, trip and service ids get a per-feed
    prefix so agencies can't collide; route ids stay as R5 reports them (for names and colours)."""

    def __init__(self, gtfs_paths: Path | list[Path]):
        paths = [gtfs_paths] if isinstance(gtfs_paths, (str, Path)) else list(gtfs_paths)
        stops_l, st_l, cal_l, cd_l = [], [], [], []
        self.route_name, self.route_color, self.feeds = {}, {}, []
        for i, path in enumerate(paths):
            pre = f"{i}:" if len(paths) > 1 else ""
            try:
                with zipfile.ZipFile(path) as z:
                    agency = _read(z, "agency.txt")
                    routes = _read(z, "routes.txt").fillna("")
                    stops = _read(z, "stops.txt", usecols=["stop_id", "stop_name", "stop_lat", "stop_lon"])
                    trips = _read(z, "trips.txt", usecols=["trip_id", "route_id", "service_id"])
                    st = _read(z, "stop_times.txt", usecols=["trip_id", "stop_id", "departure_time"])
                    cal, cd = _read(z, "calendar.txt"), _read(z, "calendar_dates.txt")
            except Exception:  # one bad feed shouldn't take the rest down
                log.exception("Skipping unreadable GTFS %s", path)
                continue
            for rid, name, color in zip(routes["route_id"], routes.get("route_short_name", routes["route_id"]),
                                        routes.get("route_color", pd.Series([""] * len(routes)))):
                self.route_name.setdefault(rid, name or rid)
                self.route_color.setdefault(rid, f"#{color}" if color else "#1f6fd1")
            stops["stop_id"] = pre + stops["stop_id"]
            stops_l.append(stops)
            st = st.dropna(subset=["departure_time"])
            st["dep_s"] = _secs(st["departure_time"])
            st = st.merge(trips, on="trip_id")
            st["stop_id"], st["service_id"] = pre + st["stop_id"], pre + st["service_id"]
            st_l.append(st[["stop_id", "service_id", "route_id", "dep_s"]])
            dates = []
            for df, col in ((cal, "service_id"), (cd, "service_id")):
                if not df.empty:
                    df[col] = pre + df[col]
            if not cal.empty:
                cal_l.append(cal); dates += list(cal["start_date"]) + list(cal["end_date"])
            if not cd.empty:
                cd_l.append(cd); dates += list(cd["date"])
            name = agency["agency_name"].iloc[0] if "agency_name" in agency and len(agency) else Path(path).stem
            self.feeds.append({"agency": name, "file": Path(path).name,
                               "start": datetime.strptime(min(dates), "%Y%m%d").date() if dates else None,
                               "end": datetime.strptime(max(dates), "%Y%m%d").date() if dates else None})

        stops = pd.concat(stops_l, ignore_index=True) if stops_l else pd.DataFrame(columns=["stop_id", "stop_name", "stop_lat", "stop_lon"])
        stops["stop_lat"] = stops["stop_lat"].astype(float)
        stops["stop_lon"] = stops["stop_lon"].astype(float)
        self.stops = stops.drop_duplicates("stop_id").set_index("stop_id")
        st = pd.concat(st_l, ignore_index=True) if st_l else pd.DataFrame(columns=["stop_id", "service_id", "route_id", "dep_s"])
        for c in ("stop_id", "service_id", "route_id"):  # categories: ~10x less memory for 1M+ statewide rows
            st[c] = st[c].astype("category")
        self.stop_times = st
        self.calendar = pd.concat(cal_l, ignore_index=True) if cal_l else pd.DataFrame()
        self.calendar_dates = pd.concat(cd_l, ignore_index=True) if cd_l else pd.DataFrame()
        starts = [f["start"] for f in self.feeds if f["start"]]
        ends = [f["end"] for f in self.feeds if f["end"]]
        self.start = min(starts) if starts else None
        self.end = max(ends) if ends else None
        # the date when the first agency's schedule runs out (statewide: some end sooner than others)
        self.first_end = min(ends) if ends else None
        log.info("GTFS loaded: %d feed(s), %d stops, %d stop_times, valid %s to %s",
                 len(self.feeds), len(self.stops), len(self.stop_times), self.start, self.end)

    # ------------------------------------------------------------ service calendar
    def services_on(self, d: date) -> set[str]:
        ymd = d.strftime("%Y%m%d")
        active: set[str] = set()
        if not self.calendar.empty:
            dow = d.strftime("%A").lower()
            c = self.calendar
            mask = (c["start_date"] <= ymd) & (c["end_date"] >= ymd) & (c[dow] == "1")
            active |= set(c.loc[mask, "service_id"])
        if not self.calendar_dates.empty:
            cd = self.calendar_dates[self.calendar_dates["date"] == ymd]
            active |= set(cd.loc[cd["exception_type"] == "1", "service_id"])
            active -= set(cd.loc[cd["exception_type"] == "2", "service_id"])
        return active

    def in_range(self, d: date) -> bool:
        return self.start is not None and self.start <= d <= self.end

    # ------------------------------------------------------------ nearby stops / next departure
    def stops_near(self, lat: float, lon: float, radius_m: float = NEARBY_STOP_M) -> pd.DataFrame:
        s = self.stops
        dy = (s["stop_lat"] - lat) * 111_320
        dx = (s["stop_lon"] - lon) * 111_320 * np.cos(np.radians(lat))
        dist = np.hypot(dx, dy)
        return s.assign(dist_m=dist)[dist <= radius_m]

    def next_departure(self, lat: float, lon: float, after: datetime, days_ahead: int = 7, radius_m: float = NEARBY_STOP_M):
        """First bus departure from any stop within walking distance of (lat, lon) at or after `after`.
        Returns (datetime, stop_name, route_name) or None."""
        near = self.stops_near(lat, lon, radius_m)
        if near.empty:
            return None
        st = self.stop_times[self.stop_times["stop_id"].isin(near.index)]
        st = st.assign(service_id=st["service_id"].astype(str), stop_id=st["stop_id"].astype(str),
                       route_id=st["route_id"].astype(str))
        midnight = datetime.combine(after.date(), datetime.min.time())
        # include yesterday's service: trips past midnight are listed as 24:xx:xx on the previous day
        found = []
        for offset in range(-1, days_ahead + 1):
            d = after.date() + timedelta(days=offset)
            day_st = st[st["service_id"].isin(self.services_on(d))]
            day_start = midnight + timedelta(days=offset)
            cand = day_st[day_st["dep_s"] >= (after - day_start).total_seconds()]
            if not cand.empty:
                row = cand.loc[cand["dep_s"].idxmin()]
                found.append((day_start + timedelta(seconds=int(row["dep_s"])), row))
            if offset >= 0 and found:
                break
        if not found:
            return None
        when, row = min(found, key=lambda t: t[0])
        return when, self.stops.loc[row["stop_id"], "stop_name"], self.route_name.get(row["route_id"], row["route_id"])
