"""What is around each address, for the map and the property reports.

- poi.json: named places from OpenStreetMap (ODbL): supermarkets by chain, pharmacies,
  hospitals, CLSCs and clinics, schools, cégeps and universities, libraries, banks,
  SAQs, gyms and pools, cafés and restaurants, bars, parks and playgrounds.
- crime.json: SPVM criminal acts (City of Montreal open data, CC BY 4.0) counted on a
  100 m grid for the last 24 months, with the island's distribution so a report can
  say how an address compares.
- lines.json: truck routes (permitted in transit, or by day) and bike lanes, simplified
  and bucketed by 1 km cell, so the browser can measure the distance to the nearest one.
"""
from __future__ import annotations

import csv
import json
import math
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

CATS = [
    ("grocery", "Supermarkets"), ("specialty", "Bakeries, butchers and markets"), ("convenience", "Dépanneurs"),
    ("saq", "SAQ"), ("pharmacy", "Pharmacies"), ("hospital", "Hospitals"), ("clinic", "CLSCs and clinics"),
    ("school", "Schools"), ("college", "Cégeps and universities"), ("library", "Libraries"),
    ("bank", "Banks"), ("post", "Post offices"), ("gym", "Gyms, pools and rinks"), ("play", "Playgrounds and dog parks"),
    ("cafe", "Cafés"), ("restaurant", "Restaurants"), ("bar", "Bars and nightlife"), ("culture", "Cinemas and theatres"),
    ("community", "Community centres"),
]
CI = {k: i for i, (k, _) in enumerate(CATS)}
HOSPITAL = re.compile(r"h[ôo]pital|hospital|chum|cusm|centre hospitalier|institut|jewish general|douglas", re.I)


def category(t: dict) -> tuple[str, str] | None:
    shop, am, le, hc = t.get("shop"), t.get("amenity"), t.get("leisure"), t.get("healthcare")
    name = t.get("name") or t.get("brand") or ""
    if shop == "supermarket" or shop == "grocery":
        return "grocery", t.get("brand") or ""
    if shop in ("greengrocer", "bakery", "butcher", "deli", "health_food", "cheese", "seafood") or am == "marketplace":
        return "specialty", {"greengrocer": "Fruits and vegetables", "bakery": "Bakery", "butcher": "Butcher", "deli": "Deli",
                             "health_food": "Health food", "cheese": "Cheese", "seafood": "Fish market"}.get(shop, "Market")
    if shop == "convenience":
        return "convenience", ""
    if shop == "alcohol":
        return ("saq", "SAQ") if "saq" in name.lower() or (t.get("brand") or "").upper().startswith("SAQ") else None
    if am == "pharmacy":
        return "pharmacy", t.get("brand") or ""
    if am == "hospital" or hc == "hospital":
        if "clsc" in name.lower():
            return "clinic", "CLSC"
        return ("hospital", "") if HOSPITAL.search(name) else ("clinic", "")
    if am in ("clinic", "doctors") or hc in ("clinic", "centre"):
        return "clinic", "CLSC" if "clsc" in name.lower() else ""
    if am == "school":
        n = name.lower()
        lvl = "Secondary" if re.search(r"secondaire|high school|collège|college|académie", n) else "Elementary" if re.search(r"primaire|elementary|école|ecole|school", n) else ""
        lang = "English" if re.search(r"\bschool\b|academy|elementary|high\b", n) and not re.search(r"école|ecole", n) else "French" if re.search(r"école|ecole|collège|académie", n) else ""
        return "school", " · ".join(x for x in (lvl, lang) if x)
    if am in ("college", "university"):
        return "college", "Cégep" if am == "college" else "University"
    if am == "library":
        return "library", ""
    if am == "bank":
        return "bank", t.get("brand") or ""
    if am == "post_office":
        return "post", ""
    if le in ("fitness_centre", "sports_centre", "swimming_pool", "ice_rink"):
        return "gym", {"fitness_centre": "Gym", "sports_centre": "Sports centre", "swimming_pool": "Pool", "ice_rink": "Rink"}[le]
    if le in ("playground", "dog_park"):
        return "play", "Dog park" if le == "dog_park" else "Playground"
    if am == "cafe":
        return "cafe", ""
    if am in ("restaurant", "fast_food"):
        return "restaurant", "Fast food" if am == "fast_food" else (t.get("cuisine") or "").split(";")[0].replace("_", " ")
    if am in ("bar", "pub", "nightclub"):
        return "bar", {"bar": "Bar", "pub": "Pub", "nightclub": "Nightclub"}[am]
    if am in ("cinema", "theatre"):
        return "culture", am.capitalize()
    if am == "community_centre":
        return "community", ""
    return None


def build_poi(osm_json: Path) -> dict:
    out, seen = [], set()
    for e in json.loads(osm_json.read_text())["elements"]:
        t = e.get("tags") or {}
        c = category(t)
        if not c:
            continue
        lat = e.get("lat") or (e.get("center") or {}).get("lat")
        lon = e.get("lon") or (e.get("center") or {}).get("lon")
        if lat is None:
            continue
        k, sub = c
        name = (t.get("name") or t.get("brand") or "").strip()
        if not name and k not in ("play", "convenience", "cafe", "restaurant", "bar"):
            continue
        key = (k, name.lower(), round(lat, 3), round(lon, 3))
        if key in seen:
            continue
        seen.add(key)
        out.append([CI[k], name, round(lat * 1e5), round(lon * 1e5), sub])
    return {"cats": CATS, "p": out, "source": "© OpenStreetMap contributors (ODbL)"}


CRIME = {"Vol dans / sur véhicule à moteur": 0, "Vol de véhicule à moteur": 1, "Introduction": 2, "Méfait": 3, "Vols qualifiés": 4, "Infractions entrainant la mort": 5}
CRIME_LABELS = ["Theft from vehicles", "Vehicle theft", "Break-ins", "Mischief", "Robberies", "Homicides"]
CELL = 0.0009  # about 100 m in latitude


def build_crime(csv_path: Path, buildings: list[tuple[float, float]], months: int = 24) -> dict:
    newest = date.min
    rows = []
    with open(csv_path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                lat, lon = float(r["LATITUDE"]), float(r["LONGITUDE"])
            except (TypeError, ValueError):
                continue
            if lat < 45 or lon > -73:
                continue
            d = date.fromisoformat(r["DATE"])
            newest = max(newest, d)
            rows.append((d, lat, lon, CRIME.get(r["CATEGORIE"])))
    y, m = newest.year, newest.month - months
    while m <= 0:
        y, m = y - 1, m + 12
    since = date(y, m, 1)
    grid: dict[tuple[int, int], list[int]] = defaultdict(lambda: [0] * 6)
    for d, lat, lon, c in rows:
        if d >= since and c is not None:
            grid[(round(lat / CELL), round(lon / CELL / 0.7))][c] += 1

    def around(lat: float, lon: float) -> int:
        cy, cx = round(lat / CELL), round(lon / CELL / 0.7)
        return sum(sum(grid.get((cy + dy, cx + dx), (0,))) for dy in range(-3, 4) for dx in range(-3, 4) if dy * dy + dx * dx <= 10)

    counts = sorted(around(a, o) for a, o in buildings)
    pct = [counts[min(len(counts) - 1, int(len(counts) * q / 20))] for q in range(21)] if counts else []
    return {"cell": CELL, "since": since.isoformat(), "until": newest.isoformat(), "labels": CRIME_LABELS,
            "g": {f"{k[0]},{k[1]}": v for k, v in grid.items()}, "pct": pct,
            "source": "SPVM criminal acts, City of Montreal open data (CC BY 4.0). Locations are moved to the nearest intersection; not official statistics."}


def _simplify(pts, tol):
    if len(pts) < 3:
        return pts
    keep = [pts[0]]
    for p in pts[1:-1]:
        if math.hypot(p[0] - keep[-1][0], p[1] - keep[-1][1]) > tol:
            keep.append(p)
    keep.append(pts[-1])
    return keep


def build_lines(trucks: Path, bikes: Path) -> dict:
    out: dict[str, dict[str, list]] = {"truck": defaultdict(list), "bike": defaultdict(list)}
    def add(kind, coords):
        pts = _simplify([(round(x * 1e5), round(y * 1e5)) for x, y, *_ in coords], 8)
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            cell = f"{round(y1 / 900)},{round(x1 / 1300)}"  # about 1 km
            out[kind][cell].append([y1, x1, y2, x2])
    for f in json.loads(trucks.read_text())["features"]:
        p = f["properties"]
        if p.get("cam_class") not in (1, 2) or "autoroutier" in (p.get("cam_desc_inter") or "").lower().replace("_", "o"):
            continue
        g = f["geometry"]
        for line in (g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]):
            add("truck", line)
    for f in json.loads(bikes.read_text())["features"]:
        g = f["geometry"]
        if not g:
            continue
        for line in (g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]):
            add("bike", line)
    return {k: dict(v) for k, v in out.items()}


def write_all(raw: Path, site_map: Path, buildings: list[tuple[float, float]]) -> dict:
    poi = build_poi(raw / "osm_poi.json")
    (site_map / "poi.json").write_text(json.dumps(poi, ensure_ascii=False, separators=(",", ":")))
    crime = build_crime(raw / "crime.csv", buildings)
    (site_map / "crime.json").write_text(json.dumps(crime, separators=(",", ":")))
    lines = build_lines(raw / "trucks.geojson", raw / "bikes.geojson")
    (site_map / "lines.json").write_text(json.dumps(lines, separators=(",", ":")))
    return {"poi": len(poi["p"]), "poi_by_cat": Counter(CATS[p[0]][0] for p in poi["p"]), "crime_cells": len(crime["g"]),
            "crime_since": crime["since"], "pct": crime["pct"], "truck_cells": len(lines["truck"]), "bike_cells": len(lines["bike"])}
