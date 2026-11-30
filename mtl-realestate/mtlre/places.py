"""What's around each address: metro, groceries, daycares, parks, Bixi, and the parking rules on the street.

Sources (all open data):
- STM GTFS: metro stations.
- City of Montreal, food establishments register: supermarkets, grocery stores, daycares (open ones only).
- City of Montreal, green spaces: borough and large parks (0.3 ha and up), distance to the park's centre.
- Bixi GBFS: bike-share stations (the network listed when the data was built).
- City of Montreal, street parking signs: the rules posted within 60 m.

Coordinates come from the permit and lead-test datasets; an address with neither borrows the nearest civic
number on the same street. Distances are straight lines, not walking routes.
"""

from __future__ import annotations

import csv
import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from .records import metres, metro_stations
from .market import street_key

CELL = 0.004  # about 300-450 m


class Grid:
    def __init__(self, pts, cell=CELL):
        self.cell = cell
        self.cells = defaultdict(list)
        for p in pts:
            self.cells[(int(p[1] / cell), int(p[2] / cell))].append(p)

    def within(self, lat, lon, radius):
        ci, cj = int(lat / self.cell), int(lon / self.cell)
        out = []
        for i in (ci - 1, ci, ci + 1):
            for j in (cj - 1, cj, cj + 1):
                for p in self.cells.get((i, j), ()):
                    d = metres(lat, lon, p[1], p[2])
                    if d <= radius:
                        out.append((p, d))
        return sorted(out, key=lambda t: t[1])


def title(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s.title() if s.isupper() else s


def food(csv_path: Path):
    sup, groc, day = [], [], []
    with open(csv_path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["statut"] != "Ouvert":
                continue
            try:
                p = (title(r["name"]), float(r["latitude"]), float(r["longitude"]))
            except ValueError:
                continue
            t = r["type"]
            if t == "Supermarché":
                sup.append(p); groc.append(p)
            elif t in ("Épicerie", "Épicerie avec préparation", "Boucherie-épicerie", "Fruits et légumes prêts à être consommés"):
                groc.append(p)
            elif t == "Garderie":
                day.append(p)
    return sup, groc, day


def parks(json_path: Path):
    out = []
    for f in json.load(open(json_path, encoding="utf-8"))["features"]:
        pr = f["properties"]
        if pr.get("TYPO1") not in ("Parc d'arrondissement", "Grand parc"):
            continue
        try:
            area = float(pr.get("SUPERFICIE") or 0)
        except ValueError:
            area = 0
        if area < 0.3:
            continue
        g = f["geometry"]
        ring = g["coordinates"][0] if g["type"] == "Polygon" else max((p[0] for p in g["coordinates"]), key=len)
        lon = sum(c[0] for c in ring) / len(ring)
        lat = sum(c[1] for c in ring) / len(ring)
        name = " ".join(x for x in (pr.get("Type"), pr.get("Lien"), pr.get("Nom")) if x)
        out.append((name, lat, lon))
    return out


def bixi(json_path: Path):
    return [(s["name"], s["lat"], s["lon"]) for s in json.load(open(json_path))["data"]["stations"]]


# Parking sign categories. \P = no parking, \A = no stopping, S3R = resident permit zone (SRRR).
PARK_CATS = [
    ("resident", re.compile(r"S3R|SRRR|PERMIS SECTEUR|VIGNETTE", re.I)),
    ("cleaning", re.compile(r"\d{1,2}h\d{0,2}\s*-\s*\d{1,2}h\d{0,2}.*(LUN|MAR|MER|JEU|VEN|SAM|DIM)[A-Z]*\b.*(AVRIL|MARS|NOV|DEC)", re.I)),
    ("paid", re.compile(r"PARCOM|PAYANT|TARIF|PAYEZ", re.I)),
    ("ev", re.compile(r"ELECTRIQUE|ÉLECTRIQUE", re.I)),
    ("limit", re.compile(r"^\\?P\s*\d+\s*(h|min)", re.I)),
    ("none", re.compile(r"^\\+[PA]\s*(\(?EN TOUT TEMPS\)?|DEUX COTES)\s*$", re.I)),
]
DAYS = {"LUN": "Mon", "LUNDI": "Mon", "MAR": "Tue", "MARDI": "Tue", "MER": "Wed", "MERCREDI": "Wed", "JEU": "Thu", "JEUDI": "Thu",
        "VEN": "Fri", "VENDREDI": "Fri", "SAM": "Sat", "SAMEDI": "Sat", "DIM": "Sun", "DIMANCHE": "Sun"}


def sign_text(d: str) -> str:
    """'\\P 9h-23h EXCEPTE S3R' -> 'No parking 9h-23h except resident permits'."""
    t = d.replace("\\\\", "\\").strip()
    t = re.sub(r"^\\P\b", "No parking", t)
    t = re.sub(r"^\\A\b", "No stopping", t)
    t = re.sub(r"^P\b", "Parking", t)
    t = re.sub(r"\(?EN TOUT TEMPS\)?", "at any time", t, flags=re.I)
    t = re.sub(r"EXCEPT[EÉ] S3R|EXCEPT[EÉ] D[EÉ]TENTEURS DE PERMIS.*", "except resident permits", t, flags=re.I)
    t = re.sub(r"\b(\d{1,2})\s*(AVRIL|AVR)\b", r"\1 Apr", t, flags=re.I)
    t = re.sub(r"\b(\d{1,2})\s*(D[EÉ]C)\b", r"\1 Dec", t, flags=re.I)
    t = re.sub(r"(\d)(AVRIL|DEC)", r"\1 \2", t)
    t = re.sub(r"\bAU\b", "to", t)
    t = re.sub(r"\b(" + "|".join(DAYS) + r")\b", lambda m: DAYS[m.group(1).upper()], t, flags=re.I)
    t = re.sub(r"\bA\b(?= (Mon|Tue|Wed|Thu|Fri|Sat|Sun))", "to", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:80]


def signs(csv_path: Path):
    out = []
    with open(csv_path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["DESCRIPTION_CAT"] != "STATIONNEMENT":
                continue
            d = r["DESCRIPTION_RPA"].replace("\\\\", "\\")
            if "PANONCEAU" in d and "PERMIS" not in d:
                continue
            if "TEMPORAIRE" in d.upper():
                continue
            try:
                lat, lon = float(r["Latitude"]), float(r["Longitude"])
            except ValueError:
                continue
            cats = [c for c, rx in PARK_CATS if rx.search(d)]
            out.append((sign_text(d), lat, lon, cats))
    return out


def build(db_path: Path, food_csv: Path, parks_json: Path, bixi_json: Path, signs_csv: Path, gtfs_zip: Path) -> dict:
    db = sqlite3.connect(db_path)
    coords = {(c, k): (la, lo) for c, k, la, lo in db.execute("SELECT civic, skey, lat, lon FROM metro")}
    # fill missing coordinates from the nearest civic number on the same street (same side when possible)
    by_street = defaultdict(list)
    for (c, k), ll in coords.items():
        by_street[k].append((c, ll))
    for v in by_street.values():
        v.sort()
    filled = 0
    for c, st in db.execute("SELECT DISTINCT civic, street FROM properties WHERE civic IS NOT NULL"):
        k = (c, street_key(st))
        if k in coords:
            continue
        cand = by_street.get(k[1])
        if not cand:
            continue
        same = [x for x in cand if x[0] % 2 == c % 2] or cand
        best = min(same, key=lambda x: abs(x[0] - c))
        if abs(best[0] - c) <= 80:
            coords[k] = best[1]
            filled += 1
    sup, groc, day = food(food_csv)
    sets = {"metro": metro_stations(gtfs_zip), "super": sup, "grocery": groc, "daycare": day,
            "park": parks(parks_json), "bixi": bixi(bixi_json)}
    keys = list(coords)
    lat = np.array([coords[k][0] for k in keys]); lon = np.array([coords[k][1] for k in keys])
    kx = math.cos(math.radians(45.53)) * 111_320
    ax, ay = lon * kx, lat * 111_320
    nearest = {}
    for name, pts in sets.items():
        px = np.array([p[2] for p in pts]) * kx; py = np.array([p[1] for p in pts]) * 111_320
        idx = np.empty(len(keys), dtype=np.int64); dist = np.empty(len(keys))
        for a in range(0, len(keys), 4000):
            dx = ax[a:a + 4000, None] - px[None, :]; dy = ay[a:a + 4000, None] - py[None, :]
            d2 = dx * dx + dy * dy
            i = d2.argmin(axis=1)
            idx[a:a + 4000] = i; dist[a:a + 4000] = np.sqrt(d2[np.arange(len(i)), i])
        nearest[name] = (pts, idx, dist)
    S = Grid(signs(signs_csv), cell=0.0008)
    rows = []
    for n, k in enumerate(keys):
        row = [k[0], k[1], round(float(lat[n]), 6), round(float(lon[n]), 6)]
        for name in sets:
            pts, idx, dist = nearest[name]
            row += [pts[idx[n]][0], int(round(dist[n] / 10) * 10)]
        near = S.within(lat[n], lon[n], 60)
        cats = sorted({cat for p, _ in near for cat in p[3]})
        texts = [t for t, _ in Counter(p[0] for p, _ in near).most_common(4)]
        row += [",".join(cats), json.dumps(texts, ensure_ascii=False)]
        rows.append(row)
    db.executescript("""
        DROP TABLE IF EXISTS places;
        CREATE TABLE places (civic INTEGER, skey TEXT, lat REAL, lon REAL,
            metro TEXT, metro_m INTEGER, super TEXT, super_m INTEGER, grocery TEXT, grocery_m INTEGER,
            daycare TEXT, daycare_m INTEGER, park TEXT, park_m INTEGER, bixi TEXT, bixi_m INTEGER,
            parking TEXT, signs TEXT);
    """)
    db.executemany("INSERT INTO places VALUES (" + ",".join("?" * 18) + ")", rows)
    db.execute("CREATE INDEX idx_places ON places(civic, skey)")
    db.commit()
    db.close()
    return {"addresses": len(rows), "coords_filled_from_street": filled, "supermarkets": len(sup), "groceries": len(groc),
            "daycares": len(day), "signs": sum(len(v) for v in S.cells.values())}
