#!/usr/bin/env python3
"""Strip empty tables from a GTFS zip (R5 rejects e.g. an empty frequencies.txt) and print the feed's validity window.

usage: python scripts/clean_gtfs.py raw_gtfs.zip data/gtfs.zip
"""
import csv
import io
import sys
import zipfile


def clean(src: str, dst: str):
    zin = zipfile.ZipFile(src)
    zout = zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED)
    dropped = []
    for name in zin.namelist():
        data = zin.read(name)
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
        if len([r for r in rows if any(c.strip() for c in r)]) <= 1:
            dropped.append(name)
            continue
        # keep each file's original timestamp: the same download then cleans to the same bytes, so the
        # refresh can tell "nothing changed" (and skip restarting the app)
        info = zipfile.ZipInfo(name, date_time=zin.getinfo(name).date_time)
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
    dropped = clean(src, dst)
    print(f"wrote {dst}; dropped empty tables: {dropped or 'none'}")
    start, end = validity(dst)
    print(f"feed valid {start} to {end}")
