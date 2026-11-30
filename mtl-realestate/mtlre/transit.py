"""Transit beyond the metro: bus frequency, REM stations, and the future Blue line stations.

- Bus frequency: STM GTFS, departures at each stop on a regular weekday between 7:00 and 9:00, summed over the
  stops within 300 m of an address, per hour.
- REM: station positions from OpenStreetMap (ODbL), railway=station on the REM network.
- Blue line extension (5 stations, under construction): placed where Jean-Talon Est meets Pie-IX, Viau,
  Lacordaire, Langelier and des Galeries-d'Anjou, found in the Géobase street network.
Walking distances to REM and future Blue line stations use the same street network as everything else.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import math
import sqlite3
import zipfile
from collections import defaultdict
from pathlib import Path

import numpy as np

from .market import street_key
from .walk import Network, walking

BLUE_LINE = [("Pie-IX", "pie ix"), ("Viau", "viau"), ("Lacordaire", "lacordaire"), ("Langelier", "langelier"), ("Anjou", "galeries anjou")]
KX = math.cos(math.radians(45.53)) * 111_320
KY = 111_320


def blue_line_stations(geobase: Path) -> list[tuple[str, float, float]]:
    feats = json.load(open(geobase, encoding="utf-8"))["features"]
    ends = defaultdict(set)
    for f in feats:
        p, g = f["properties"], f["geometry"]
        key = street_key(p.get("NOM_VOIE") or "", p.get("DIR_VOIE") or "")
        lines = g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]
        for pts in lines:
            for x, y, *_ in (pts[0], pts[-1]):
                ends[(round(x, 5), round(y, 5))].add(key)
    out = []
    for name, cross in BLUE_LINE:
        hits = [pt for pt, keys in ends.items() if any(k.startswith("jean talon") for k in keys) and any(k.startswith(cross) for k in keys)]
        if hits:
            x = sum(h[0] for h in hits) / len(hits); y = sum(h[1] for h in hits) / len(hits)
            out.append((name, y, x))
    return out


def rem_stations(osm_json: Path) -> list[tuple[str, float, float]]:
    seen = {}
    for e in json.load(open(osm_json))["elements"]:
        n = e.get("tags", {}).get("name")
        if n and n not in seen:
            seen[n] = (n, e["lat"], e["lon"])
    return list(seen.values())


def bus_frequency(gtfs_zip: Path, start="07:00:00", end="09:00:00"):
    """Departures per hour at each bus stop on a regular weekday morning: {stop_id: (lat, lon, per_hour)}."""
    z = zipfile.ZipFile(gtfs_zip)
    rd = lambda n: csv.DictReader(io.TextIOWrapper(z.open(n), encoding="utf-8-sig"))
    routes = {r["route_id"]: r for r in rd("routes.txt")}
    cal = list(rd("calendar.txt"))
    # a Wednesday inside the feed's validity, the most common service day
    starts = sorted(c["start_date"] for c in cal)
    day = dt.datetime.strptime(starts[len(starts) // 2], "%Y%m%d").date()
    while day.weekday() != 2:
        day += dt.timedelta(days=1)
    ds = day.strftime("%Y%m%d")
    active = {c["service_id"] for c in cal if c["wednesday"] == "1" and c["start_date"] <= ds <= c["end_date"]}
    for c in rd("calendar_dates.txt"):
        if c["date"] == ds:
            (active.add if c["exception_type"] == "1" else active.discard)(c["service_id"])
    trips = {t["trip_id"] for t in rd("trips.txt") if t["service_id"] in active and routes.get(t["route_id"], {}).get("route_type") == "3"}
    count = defaultdict(int)
    for st in rd("stop_times.txt"):
        if st["trip_id"] in trips and start <= st["departure_time"] < end:
            count[st["stop_id"]] += 1
    hours = (int(end[:2]) - int(start[:2]))
    stops = {}
    for s in rd("stops.txt"):
        if s["stop_id"] in count:
            stops[s["stop_id"]] = (float(s["stop_lat"]), float(s["stop_lon"]), count[s["stop_id"]] / hours)
    return stops, ds


def build(db_path: Path, gtfs_zip: Path, rem_osm: Path, geobase: Path) -> dict:
    db = sqlite3.connect(db_path)
    addrs = {}
    from .market import street_key as sk_
    for c, st, b in db.execute("SELECT civic, street, borough FROM properties WHERE civic IS NOT NULL"):
        k = (c, sk_(st))
        if b or k not in addrs:
            addrs[k] = b
    pos = {(c, k): (la, lo) for c, k, la, lo in db.execute("SELECT civic, skey, lat, lon FROM places")}
    blue, rem = blue_line_stations(geobase), rem_stations(rem_osm)
    net = Network(geobase)
    res = walking(net, {"rem": rem, "blue": blue}, [(c, k, *(pos.get((c, k)) or (None, None)), b) for (c, k), b in sorted(addrs.items())])
    stops, day = bus_frequency(gtfs_zip)
    sx = np.array([v[1] for v in stops.values()]) * KX; sy = np.array([v[0] for v in stops.values()]) * KY; sf = np.array([v[2] for v in stops.values()])
    cell = 300.0
    grid = defaultdict(list)
    for j, (a, b) in enumerate(zip((sx // cell).astype(int), (sy // cell).astype(int))):
        grid[(a, b)].append(j)
    grid = {k: np.array(v) for k, v in grid.items()}
    out = []
    for (c, k), (lat, lon) in pos.items():
        x, y = lon * KX, lat * KY
        cand = [grid[(int(x // cell) + a, int(y // cell) + b)] for a in (-1, 0, 1) for b in (-1, 0, 1) if (int(x // cell) + a, int(y // cell) + b) in grid]
        bus = 0.0
        if cand:
            cc = np.concatenate(cand)
            d = np.hypot(sx[cc] - x, sy[cc] - y)
            bus = float(sf[cc][d <= 300].sum())
        near = (res.get((c, k)) or (None, None, None, {}))[3]
        rem_v, blue_v = near.get("rem"), near.get("blue")
        out.append((c, k, round(bus), rem_v[0] if rem_v else None, rem_v[1] if rem_v else None, blue_v[0] if blue_v else None, blue_v[1] if blue_v else None))
    db.executescript("DROP TABLE IF EXISTS transit; CREATE TABLE transit (civic INTEGER, skey TEXT, bus_per_hour INTEGER, rem TEXT, rem_m INTEGER, blue TEXT, blue_m INTEGER);")
    db.executemany("INSERT INTO transit VALUES (?,?,?,?,?,?,?)", out)
    db.execute("CREATE INDEX idx_transit ON transit(civic, skey)")
    db.commit()
    db.close()
    buses = [r[2] for r in out]
    return {"addresses": len(out), "bus_day": day, "stops": len(stops), "bus_median_per_hour": float(np.median(buses)),
            "rem_stations": len(rem), "blue_stations": [b[0] for b in blue], "within_1km_future_blue": sum(1 for r in out if r[6] is not None and r[6] <= 1000)}
