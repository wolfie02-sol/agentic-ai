"""Market signals for every residential address.

- growth:      change in the city's taxable value between two full years of different rolls (see TAX_YEARS)
- vs_nbr:      value per unit against the median of the same building type within 400 m
- reno:        renovation and construction permits within 400 m in the last 3 years, per 100 buildings
- pipeline:    new units in construction permits issued within 1 km since PIPELINE_SINCE
- walk:        a 0-100 walk access score from the walking distances (metro, groceries, supermarket, park, daycare, Bixi)
- value_add:   built before 1980, no permit in 20 years, at least 15% below neighbours
- underbuilt:  a plex on a lot of 300 m² or more with building area under 70% of the lot (more units may fit; zoning decides)
"""

from __future__ import annotations

import csv
import json
import math
import sqlite3
import statistics
from collections import defaultdict
from pathlib import Path

import numpy as np

from .market import civic as civic_of, plex_type, street_key

RECENT_FROM = "2023-01"
PIPELINE_SINCE = "2023-01"
KX = math.cos(math.radians(45.53)) * 111_320
KY = 111_320

# points by walking distance (metres), summing to 100 at best
WALK_POINTS = {
    "metro": [(400, 25), (800, 18), (1200, 10), (2000, 4)],
    "grocery": [(300, 20), (600, 14), (1000, 7)],
    "super": [(500, 15), (1000, 9), (1500, 4)],
    "park": [(300, 15), (600, 10), (1000, 5)],
    "daycare": [(500, 10), (1000, 5)],
    "bixi": [(300, 15), (600, 9), (1000, 4)],
}


def walk_score(d: dict) -> int:
    s = 0
    for k, steps in WALK_POINTS.items():
        m = d.get(k)
        if m is None:
            continue
        for lim, pts in steps:
            if m <= lim:
                s += pts
                break
    return s


def tax_growth(history_csv: Path, years: tuple[str, str]) -> dict[tuple[int, str], float]:
    """Per address: total taxable value in years[1] / years[0] - 1 (accounts summed, so condo buildings work)."""
    a, b = years
    tot = defaultdict(lambda: [0.0, 0.0])
    with open(history_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            c = civic_of(r["civic"])
            if c is None:
                continue
            v = json.loads(r["values"])
            if a in v and b in v and v[a] > 0 and v[b] > 0:
                t = tot[(c, street_key(r["street"], r["orient"]))]
                t[0] += v[a]
                t[1] += v[b]
    return {k: v[1] / v[0] - 1 for k, v in tot.items() if v[0] > 20_000}


def _pairs(x, y, radius):
    """Yield (i, neighbour indexes) using a grid; x, y in metres."""
    cell = radius
    gx, gy = np.floor(x / cell).astype(np.int64), np.floor(y / cell).astype(np.int64)
    buckets = defaultdict(list)
    for i, k in enumerate(zip(gx, gy)):
        buckets[k].append(i)
    buckets = {k: np.array(v) for k, v in buckets.items()}
    for k, members in buckets.items():
        cand = np.concatenate([buckets[(k[0] + dx, k[1] + dy)] for dx in (-1, 0, 1) for dy in (-1, 0, 1) if (k[0] + dx, k[1] + dy) in buckets])
        dx = x[members][:, None] - x[cand][None, :]
        dy = y[members][:, None] - y[cand][None, :]
        close = (dx * dx + dy * dy) <= radius * radius
        for row, i in enumerate(members):
            yield i, cand[close[row]]


def build(db_path: Path, history_csv: Path | None, years: tuple[str, str]) -> dict:
    db = sqlite3.connect(db_path)
    pos = {(c, k): (la, lo, json.loads("{}")) for c, k, la, lo in db.execute("SELECT civic, skey, lat, lon FROM places")}
    walk = {}
    for row in db.execute("SELECT civic, skey, metro_m, super_m, grocery_m, daycare_m, park_m, bixi_m FROM places"):
        walk[(row[0], row[1])] = dict(zip(["metro", "super", "grocery", "daycare", "park", "bixi"], row[2:]))
    # buildings (plex types only for neighbour comparison)
    bld = {}
    for c, st, units, year, land, area, value, cat in db.execute(
            "SELECT civic, street, units, year_built, land_m2, building_m2, value, category FROM properties "
            "WHERE civic IS NOT NULL AND borough IS NOT NULL AND use = 'Logement' AND category != 'Condominium' AND value > 50000 AND units >= 1"):
        k = (c, street_key(st))
        if k in pos and (k not in bld or units > bld[k]["units"]):
            bld[k] = {"units": units, "year": year, "land": land, "area": area, "ppu": value / units, "type": plex_type(units, "")}
    last_permit = {}
    for c, k, month in db.execute("SELECT civic, skey, MAX(month) FROM permits GROUP BY civic, skey"):
        last_permit[(c, k)] = month
    # permits positioned at their address
    recent, pipe = [], []
    for c, k, month, kind, units in db.execute("SELECT civic, skey, month, kind, units FROM permits WHERE month >= ?", (min(RECENT_FROM, PIPELINE_SINCE),)):
        p = pos.get((c, k))
        if not p:
            continue
        if kind in ("TR", "CO") and month >= RECENT_FROM:
            recent.append((p[0], p[1]))
        if kind == "CO" and month >= PIPELINE_SINCE and units:
            pipe.append((p[0], p[1], units))
    keys = list(pos)
    lat = np.array([pos[k][0] for k in keys]); lon = np.array([pos[k][1] for k in keys])
    X, Y = lon * KX, lat * KY
    index = {k: i for i, k in enumerate(keys)}
    out = {k: {} for k in keys}
    # value vs neighbours of the same type, within 400 m
    bk = [k for k in keys if k in bld]
    bx = np.array([X[index[k]] for k in bk]); by = np.array([Y[index[k]] for k in bk])
    btype = [bld[k]["type"] for k in bk]
    bppu = np.array([bld[k]["ppu"] for k in bk])
    nbr_count = np.zeros(len(bk), dtype=np.int64)
    for i, nb in _pairs(bx, by, 400.0):
        same = [j for j in nb if j != i and btype[j] == btype[i]]
        nbr_count[i] = len(nb)
        if len(same) >= 5:
            med = float(np.median(bppu[same]))
            out[bk[i]]["vs_nbr"] = round((bppu[i] / med - 1) * 100, 1)
            out[bk[i]]["nbr_ppu"] = round(med)
    # renovation activity within 400 m per 100 buildings
    if recent:
        rx = np.array([p[1] for p in recent]) * KX; ry = np.array([p[0] for p in recent]) * KY
        allx = np.concatenate([bx, rx]); ally = np.concatenate([by, ry]); n_b = len(bx)
        for i, nb in _pairs(allx, ally, 400.0):
            if i >= n_b:
                continue
            permits = int((nb >= n_b).sum()); buildings = int((nb < n_b).sum())
            if buildings >= 20:
                out[bk[i]]["reno"] = round(permits / buildings * 100, 1)
    # new units within 1 km
    if pipe:
        px = np.array([p[1] for p in pipe]) * KX; py = np.array([p[0] for p in pipe]) * KY; pu = np.array([p[2] for p in pipe])
        cell = 1000.0
        grid = defaultdict(list)
        for j, (a, b) in enumerate(zip(np.floor(px / cell).astype(int), np.floor(py / cell).astype(int))):
            grid[(a, b)].append(j)
        grid = {k: np.array(v) for k, v in grid.items()}
        for i, k in enumerate(keys):
            cx, cy = int(X[i] // cell), int(Y[i] // cell)
            cand = [grid[(cx + dx, cy + dy)] for dx in (-1, 0, 1) for dy in (-1, 0, 1) if (cx + dx, cy + dy) in grid]
            if cand:
                c = np.concatenate(cand)
                d2 = (px[c] - X[i]) ** 2 + (py[c] - Y[i]) ** 2
                out[k]["pipeline"] = int(pu[c[d2 <= cell * cell]].sum())
    # growth from tax history
    growth = tax_growth(history_csv, years) if history_csv and Path(history_csv).exists() else {}
    for k in keys:
        o = out[k]
        o["walk"] = walk_score(walk.get(k, {}))
        if k in growth:
            o["growth"] = round(growth[k] * 100, 1)
        b = bld.get(k)
        if b:
            lp = last_permit.get(k)
            if (b["year"] or 2000) < 1980 and (not lp or lp < "2006") and o.get("vs_nbr", 0) <= -15:
                o["value_add"] = 1
            if b["units"] >= 2 and (b["land"] or 0) >= 300 and b["area"] and b["area"] / b["land"] < 0.7:
                o["underbuilt"] = 1
    db.executescript("DROP TABLE IF EXISTS signals; CREATE TABLE signals (civic INTEGER, skey TEXT, data TEXT);")
    db.executemany("INSERT INTO signals VALUES (?,?,?)", [(k[0], k[1], json.dumps(v, separators=(",", ":"))) for k, v in out.items()])
    db.execute("CREATE INDEX idx_signals ON signals(civic, skey)")
    db.commit()
    db.close()
    vals = lambda f: [v[f] for v in out.values() if f in v]
    return {"addresses": len(out), "vs_nbr": len(vals("vs_nbr")), "reno": len(vals("reno")), "pipeline": len(vals("pipeline")),
            "growth": len(vals("growth")), "growth_median": round(statistics.median(vals("growth")), 1) if growth else None,
            "value_add": len(vals("value_add")), "underbuilt": len(vals("underbuilt")), "walk_median": statistics.median(vals("walk"))}
