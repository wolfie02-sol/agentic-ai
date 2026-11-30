"""Map layers for the website, drawn by the page itself (artifact pages can't load outside map tiles).

site/map/base.json     borough outlines (simplified), metro lines (STM shapes) and stations
site/map/places.json   supermarkets, grocery stores, daycares, parks, Bixi stations
site/map/parking.json  street parking signs: position, rule categories, rule text (dictionary-encoded)
"""

from __future__ import annotations

import csv
import io
import json
import zipfile
from collections import defaultdict
from pathlib import Path

from . import places as P
from .records import metro_stations


def _simplify(pts, tol):
    """Douglas-Peucker on [lon, lat] points."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = pts[a][:2], pts[b][:2]
        dx, dy = x2 - x1, y2 - y1
        L = (dx * dx + dy * dy) ** 0.5 or 1e-12
        best, bi = 0.0, -1
        for i in range(a + 1, b):
            d = abs(dy * pts[i][0] - dx * pts[i][1] + x2 * y1 - y2 * x1) / L
            if d > best:
                best, bi = d, i
        if best > tol and bi > 0:
            keep[bi] = True
            stack += [(a, bi), (bi, b)]
    return [p for p, k in zip(pts, keep) if k]


def r5(v):
    return round(v, 5)


def streets(geobase: Path, out: Path) -> int:
    """Every street of the Géobase network, simplified, with its name and class (for drawing and labels)."""
    names, idx = [], {}
    segs = []
    for f in json.load(open(geobase, encoding="utf-8"))["features"]:
        p, g = f["properties"], f["geometry"]
        nm = " ".join(x for x in ((p.get("TYP_VOIE") or "").capitalize() if p.get("TYP_VOIE") not in ("voie",) else "", p.get("LIE_VOIE") or "", p.get("NOM_VOIE") or "", p.get("DIR_VOIE") or "") if x).strip()
        if "Non-nommée" in nm or not p.get("NOM_VOIE"):
            nm = ""
        i = idx.get(nm)
        if i is None:
            i = idx[nm] = len(names)
            names.append(nm)
        lines = g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]
        for pts in lines:
            pts = [(x, y) for x, y, *_ in pts]
            simp = _simplify(pts, 0.00002) if len(pts) > 2 else pts
            flat = []
            for x, y in simp:
                flat += [round(x * 1e5) + 7_400_000, round(y * 1e5) - 4_500_000]
            segs.append([i, int(p.get("CLASSE") or 0), flat])
    (out / "streets.json").write_text(json.dumps({"names": names, "segs": segs}, ensure_ascii=False, separators=(",", ":")))
    seen: set = set()  # the address box's autocomplete only needs the names
    uniq = [n for n in names if n and not (n in seen or seen.add(n))]
    (out / "names.json").write_text(json.dumps(uniq, ensure_ascii=False, separators=(",", ":")))
    return len(segs)


def export(site_dir: Path, limits_geojson: Path, gtfs_zip: Path, food_csv: Path, parks_json: Path, bixi_json: Path, signs_csv: Path, geobase: Path | None = None) -> dict:
    out = site_dir / "map"
    out.mkdir(parents=True, exist_ok=True)
    # boroughs and cities of the island
    areas = []
    for f in json.load(open(limits_geojson, encoding="utf-8"))["features"]:
        g = f["geometry"]
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        rings = []
        for poly in polys:
            pts, h = poly[0], len(poly[0]) // 2
            ring = _simplify(pts[:h + 1], 0.0003)[:-1] + _simplify(pts[h:], 0.0003)
            if len(ring) >= 4:
                rings.append([[r5(x), r5(y)] for x, y in ring])
        areas.append({"name": f["properties"]["NOM"], "city": f["properties"]["TYPE"] != "Arrondissement", "rings": rings})
    # metro lines: the longest shape of each metro route
    z = zipfile.ZipFile(gtfs_zip)
    routes = {r["route_id"]: r for r in csv.DictReader(io.TextIOWrapper(z.open("routes.txt"), encoding="utf-8-sig")) if r["route_type"] == "1"}
    shape_of = {}
    for t in csv.DictReader(io.TextIOWrapper(z.open("trips.txt"), encoding="utf-8-sig")):
        if t["route_id"] in routes:
            shape_of.setdefault(t["route_id"], set()).add(t["shape_id"])
    wanted = {s for v in shape_of.values() for s in v}
    shapes = defaultdict(list)
    for s in csv.DictReader(io.TextIOWrapper(z.open("shapes.txt"), encoding="utf-8-sig")):
        if s["shape_id"] in wanted:
            shapes[s["shape_id"]].append((int(s["shape_pt_sequence"]), float(s["shape_pt_lon"]), float(s["shape_pt_lat"])))
    lines = []
    for rid, r in routes.items():
        best = max(shape_of.get(rid, []), key=lambda sid: len(shapes[sid]), default=None)
        if best:
            pts = [[lon, lat] for _, lon, lat in sorted(shapes[best])]
            lines.append({"name": r["route_long_name"], "color": "#" + r["route_color"], "pts": [[r5(x), r5(y)] for x, y in _simplify(pts, 0.00005)]})
    stations = [[n, r5(la), r5(lo)] for n, la, lo in metro_stations(gtfs_zip)]
    (out / "base.json").write_text(json.dumps({"areas": areas, "lines": lines, "stations": stations}, ensure_ascii=False, separators=(",", ":")))
    # places
    sup, groc, day = P.food(food_csv)
    sup_names = {p[0] for p in sup}
    places = {
        "super": [[n, r5(la), r5(lo)] for n, la, lo in sup],
        "grocery": [[n, r5(la), r5(lo)] for n, la, lo in groc if n not in sup_names],
        "daycare": [[n, r5(la), r5(lo)] for n, la, lo in day],
        "park": [[n, r5(la), r5(lo)] for n, la, lo in P.parks(parks_json)],
        "bixi": [[n, r5(la), r5(lo)] for n, la, lo in P.bixi(bixi_json)],
    }
    (out / "places.json").write_text(json.dumps(places, ensure_ascii=False, separators=(",", ":")))
    # parking signs
    texts, idx, rows = [], {}, []
    for text, la, lo, cats in P.signs(signs_csv):
        i = idx.get(text)
        if i is None:
            i = idx[text] = len(texts)
            texts.append(text)
        mask = sum(1 << k for k, c in enumerate(["resident", "cleaning", "paid", "limit", "none", "ev"]) if c in cats)
        rows += [round(la * 1e5) - 4_500_000, round(lo * 1e5) + 7_400_000, mask, i]
    (out / "parking.json").write_text(json.dumps({"texts": texts, "flat": rows, "lat0": 45, "lon0": -74}, ensure_ascii=False, separators=(",", ":")))
    if geobase:
        streets(geobase, out)
    return {f.name: f.stat().st_size // 1000 for f in out.glob("*.json")}
