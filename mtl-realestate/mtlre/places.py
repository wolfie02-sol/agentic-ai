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


def build(db_path: Path, food_csv: Path, parks_json: Path, bixi_json: Path, signs_csv: Path, gtfs_zip: Path, geobase: Path) -> dict:
    """Position every address on its street (Géobase), walk the street network to each kind of place, read parking signs."""
    from .walk import Network, walking
    db = sqlite3.connect(db_path)
    fallback = {(c, k): (la, lo) for c, k, la, lo in db.execute("SELECT civic, skey, lat, lon FROM metro")}
    addrs = {}
    for c, st, b in db.execute("SELECT civic, street, borough FROM properties WHERE civic IS NOT NULL"):
        k = (c, street_key(st))
        if b or k not in addrs:
            addrs[k] = b
    sup, groc, day = food(food_csv)
    sets = {"metro": metro_stations(gtfs_zip), "super": sup, "grocery": groc, "daycare": day, "park": parks(parks_json), "bixi": bixi(bixi_json)}
    net = Network(geobase)
    res = walking(net, sets, [(c, k, *(fallback.get((c, k)) or (None, None)), b) for (c, k), b in sorted(addrs.items())])
    S = Grid(signs(signs_csv), cell=0.0008)
    rows, on_street = [], 0
    for (c, k), (lat, lon, matched, near) in res.items():
        on_street += matched
        row = [c, k, lat, lon]
        for name in sets:
            v = near.get(name)
            row += [v[0], v[1]] if v else [None, None]
        hits = S.within(lat, lon, 60)
        cats = sorted({cat for p, _ in hits for cat in p[3]})
        texts = [t for t, _ in Counter(p[0] for p, _ in hits).most_common(4)]
        row += [",".join(cats), json.dumps(texts, ensure_ascii=False), int(matched)]
        rows.append(row)
    db.executescript("""
        DROP TABLE IF EXISTS places;
        CREATE TABLE places (civic INTEGER, skey TEXT, lat REAL, lon REAL,
            metro TEXT, metro_m INTEGER, super TEXT, super_m INTEGER, grocery TEXT, grocery_m INTEGER,
            daycare TEXT, daycare_m INTEGER, park TEXT, park_m INTEGER, bixi TEXT, bixi_m INTEGER,
            parking TEXT, signs TEXT, on_street INTEGER);
    """)
    db.executemany("INSERT INTO places VALUES (" + ",".join("?" * 19) + ")", rows)
    db.execute("CREATE INDEX idx_places ON places(civic, skey)")
    db.commit()
    db.close()
    return {"addresses": len(rows), "placed_on_street": on_street, "network_nodes": len(net.node_xy), "segments": len(net.segs),
            "supermarkets": len(sup), "groceries": len(groc), "daycares": len(day)}
