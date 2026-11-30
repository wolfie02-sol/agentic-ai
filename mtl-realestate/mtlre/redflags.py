"""Red flags at or near an address, from the city's open data. No personal names are kept.

- Bed bugs: exterminations declared by pest control companies (coordinates only).
- Fires: fire department calls for building and kitchen fires, 2020 to today (coordinates only).
- Unsanitary housing: the city's salubrity inspections (coordinates) and convictions under the housing
  by-law (address; the offender's name is dropped).

Coordinate-only records are matched to the nearest building within MATCH_M; "nearby" counts use NEAR_M.
"""

from __future__ import annotations

import csv
import json
import math
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

import numpy as np

from .market import civic as civic_of, street_key

KX = math.cos(math.radians(45.53)) * 111_320
KY = 111_320
MATCH_M = 20
NEAR_M = 150
FIRE_TYPES = {"Feu de bâtiment", "Feu de cuisinière", "10-22 avec feu", "10-06 avec feu"}


class Points:
    """Grid of building positions for 'nearest within' and 'count within'."""

    def __init__(self, keys, lat, lon, cell=NEAR_M):
        self.keys, self.x, self.y, self.cell = keys, np.asarray(lon) * KX, np.asarray(lat) * KY, cell
        self.grid = defaultdict(list)
        for i, (gx, gy) in enumerate(zip((self.x // cell).astype(int), (self.y // cell).astype(int))):
            self.grid[(gx, gy)].append(i)
        self.grid = {k: np.array(v) for k, v in self.grid.items()}

    def candidates(self, x, y):
        gx, gy = int(x // self.cell), int(y // self.cell)
        c = [self.grid[(gx + a, gy + b)] for a in (-1, 0, 1) for b in (-1, 0, 1) if (gx + a, gy + b) in self.grid]
        return np.concatenate(c) if c else np.array([], dtype=int)

    def nearest(self, lat, lon, within):
        x, y = lon * KX, lat * KY
        c = self.candidates(x, y)
        if not len(c):
            return None
        d = np.hypot(self.x[c] - x, self.y[c] - y)
        k = int(np.argmin(d))
        return int(c[k]) if d[k] <= within else None

    def around(self, lat, lon, radius):
        x, y = lon * KX, lat * KY
        c = self.candidates(x, y)
        return c[np.hypot(self.x[c] - x, self.y[c] - y) <= radius] if len(c) else c


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def build(db_path: Path, bedbugs_csv: Path, fire_csvs: list[Path], salubrity_csv: Path, convictions_csv: Path, since_near: str = "2023") -> dict:
    db = sqlite3.connect(db_path)
    rows = list(db.execute("SELECT civic, skey, lat, lon FROM places"))
    keys = [(c, k) for c, k, _, _ in rows]
    P = Points(keys, [r[2] for r in rows], [r[3] for r in rows])
    out = defaultdict(dict)
    near_counts = {"bb": np.zeros(len(keys), dtype=np.int32), "fire": np.zeros(len(keys), dtype=np.int32)}
    stats = defaultdict(int)

    def add_point(kind, lat, lon, item, recent):
        i = P.nearest(lat, lon, MATCH_M)
        if i is not None:
            out[keys[i]].setdefault(kind, []).append(item)
            stats[kind + "_matched"] += 1
        if recent:
            near_counts[kind][P.around(lat, lon, NEAR_M)] += 1

    with open(bedbugs_csv, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            la, lo = _num(r["LATITUDE"]), _num(r["LONGITUDE"])
            if la and lo:
                y = (r["DATE_DEBUTTRAIT"] or r["DATE_DECLARATION"])[:4]
                add_point("bb", la, lo, y, y >= since_near)
    seen = set()
    for path in fire_csvs:
        with open(path, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if r["INCIDENT_TYPE_DESC"] not in FIRE_TYPES or r["INCIDENT_NBR"] in seen:
                    continue
                seen.add(r["INCIDENT_NBR"])
                la, lo = _num(r["LATITUDE"]), _num(r["LONGITUDE"])
                if la and lo:
                    d = r["CREATION_DATE_TIME"][:10]
                    add_point("fire", la, lo, [d, "Kitchen fire" if "cuisin" in r["INCIDENT_TYPE_DESC"] else "Building fire"], d[:4] >= since_near)
    with open(salubrity_csv, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            la, lo = _num(r["latitude"]), _num(r["longitude"])
            if la and lo:
                item = [r["date_premiere_inspection"], int(_num(r["nb_logements_non_conformes"]) or 0), int(_num(r["nb_non_conformite"]) or 0), r["statut_demande"]]
                i = P.nearest(la, lo, MATCH_M + 10)
                if i is not None:
                    out[keys[i]].setdefault("sal", []).append(item)
                    stats["sal_matched"] += 1
    index = {k: True for k in keys}
    with open(convictions_csv, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            c = civic_of(r["lieu_infraction_no_civique"])
            k = (c, street_key(r["lieu_infraction_rue"]))
            if c is not None and k in index:
                nature = re.sub(r"\s+", " ", r["nature_infraction"]).strip()
                dj = r["date_jugement"][:10]
                m = re.match(r"(\d\d)-(\d\d)-(\d{4})", dj)
                dj = f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else dj
                out[k].setdefault("conv", []).append([dj, nature[:110] + ("…" if len(nature) > 110 else ""), r["amende_imposee"]])
                stats["conv_matched"] += 1
    for i, k in enumerate(keys):
        if near_counts["bb"][i]:
            out[k]["bbn"] = int(near_counts["bb"][i])
        if near_counts["fire"][i]:
            out[k]["firen"] = int(near_counts["fire"][i])
    for v in out.values():
        if "bb" in v:
            v["bb"] = sorted(set(v["bb"]), reverse=True)
        if "fire" in v:
            v["fire"] = sorted(v["fire"], reverse=True)[:6]
        if "sal" in v:
            v["sal"] = sorted(v["sal"], reverse=True)[:5]
        if "conv" in v:
            v["conv"] = sorted({tuple(x) for x in v["conv"]}, reverse=True)[:5]
    db.executescript("DROP TABLE IF EXISTS redflags; CREATE TABLE redflags (civic INTEGER, skey TEXT, data TEXT);")
    db.executemany("INSERT INTO redflags VALUES (?,?,?)", [(k[0], k[1], json.dumps(v, ensure_ascii=False, separators=(",", ":"))) for k, v in out.items()])
    db.execute("CREATE INDEX idx_redflags ON redflags(civic, skey)")
    db.commit()
    db.close()
    stats["addresses_with_data"] = len(out)
    return dict(stats)
