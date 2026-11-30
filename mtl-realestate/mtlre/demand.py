"""Rental demand around each address.

- CMHC rent zone (see rents.py) for local rents and vacancy.
- Short-term rentals: Inside Airbnb's Montreal snapshot (CC BY 4.0). Entire homes rented for under 31 nights
  within 300 m, i.e. units taken off the long-term rental market; and all listings within 300 m.
"""

from __future__ import annotations

import csv
import json
import math
import sqlite3
from collections import defaultdict
from pathlib import Path

import numpy as np

from .rents import zone_for
from .market import street_key

KX = math.cos(math.radians(45.53)) * 111_320
KY = 111_320


def build(db_path: Path, airbnb_csv: Path) -> dict:
    db = sqlite3.connect(db_path)
    bor = {}
    for c, st, b in db.execute("SELECT civic, street, borough FROM properties WHERE civic IS NOT NULL AND borough IS NOT NULL"):
        bor[(c, street_key(st))] = b
    rows = list(db.execute("SELECT civic, skey, lat, lon FROM places"))
    ab = []
    with open(airbnb_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                la, lo = float(r["latitude"]), float(r["longitude"])
            except ValueError:
                continue
            short = r["room_type"] == "Entire home/apt" and int(r["minimum_nights"] or 0) < 31
            ab.append((lo * KX, la * KY, short))
    ax = np.array([a[0] for a in ab]); ay = np.array([a[1] for a in ab]); ash = np.array([a[2] for a in ab])
    cell = 300.0
    grid = defaultdict(list)
    for j, (a, b) in enumerate(zip((ax // cell).astype(int), (ay // cell).astype(int))):
        grid[(a, b)].append(j)
    grid = {k: np.array(v) for k, v in grid.items()}
    out = []
    for c, k, la, lo in rows:
        x, y = lo * KX, la * KY
        gx, gy = int(x // cell), int(y // cell)
        cand = [grid[(gx + a, gy + b)] for a in (-1, 0, 1) for b in (-1, 0, 1) if (gx + a, gy + b) in grid]
        n_all = n_short = 0
        if cand:
            cc = np.concatenate(cand)
            near = cc[np.hypot(ax[cc] - x, ay[cc] - y) <= 300]
            n_all, n_short = int(len(near)), int(ash[near].sum())
        d = {"zone": zone_for(bor.get((c, k)), la, lo)}
        if n_all:
            d["str"] = n_short
            d["str_all"] = n_all
        out.append((c, k, json.dumps(d, separators=(",", ":"))))
    db.executescript("DROP TABLE IF EXISTS demand; CREATE TABLE demand (civic INTEGER, skey TEXT, data TEXT);")
    db.executemany("INSERT INTO demand VALUES (?,?,?)", out)
    db.execute("CREATE INDEX idx_demand ON demand(civic, skey)")
    db.commit()
    db.close()
    shorts = [json.loads(o[2]).get("str", 0) for o in out]
    return {"addresses": len(out), "airbnb_listings": len(ab), "short_entire_homes": int(ash.sum()), "median_str_300m": float(np.median(shorts)),
            "with_zone": sum(1 for o in out if json.loads(o[2])["zone"])}
