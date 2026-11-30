"""Environment and planning at each address, from open data.

- Highways: Géobase class 8 (autoroutes and ramps), straight distance.
- Rail: City of Montreal rail lines (CARTO_FER_VOIE), straight distance.
- Heritage: the city's inventory of pre-1940 heritage buildings (matched by address) and sites protected under
  Quebec's Cultural Heritage Act (polygons).
- Planning: the urban plan's maximum building height (m), and the PUM 2050 intensification level, minimum
  average density (dwellings/ha) and land use for the area.
- Canopy: share of tree cover within 100 m (2019 canopy map), rasterized at 5 m.
- Heat: average surface temperature class at the address (2025 heat island map).
- Flood: Quebec's flood zone database (BDZI), 0-20 year (high current) and 20-100 year (low current) zones.
  Coverage on the island comes from the Ottawa River / Lac des Deux Montagnes study; other shores may be missing.
- Contaminated land: Quebec's contaminated land registry (GTC), records within 30 m and within 200 m.
"""

from __future__ import annotations

import json
import math
import sqlite3
import struct
from collections import defaultdict
from pathlib import Path

import numpy as np

from .market import civic as civic_of, street_key

KX = math.cos(math.radians(45.53)) * 111_320
KY = 111_320


# ---- MTM zone 8 (NAD83 CSRS, GRS80): lat/lon -> x, y (transverse Mercator, Snyder 1987)
A, F = 6378137.0, 1 / 298.257222101
E2 = F * (2 - F)
EP2 = E2 / (1 - E2)
K0, LON0, FE = 0.9999, math.radians(-73.5), 304800.0


def _m(phi):
    e4, e6 = E2 * E2, E2 * E2 * E2
    return A * ((1 - E2 / 4 - 3 * e4 / 64 - 5 * e6 / 256) * phi - (3 * E2 / 8 + 3 * e4 / 32 + 45 * e6 / 1024) * np.sin(2 * phi)
                + (15 * e4 / 256 + 45 * e6 / 1024) * np.sin(4 * phi) - (35 * e6 / 3072) * np.sin(6 * phi))


def to_mtm8(lat, lon):
    phi, lam = np.radians(np.asarray(lat, float)), np.radians(np.asarray(lon, float))
    N = A / np.sqrt(1 - E2 * np.sin(phi) ** 2)
    T, Cc = np.tan(phi) ** 2, EP2 * np.cos(phi) ** 2
    Aa = (lam - LON0) * np.cos(phi)
    x = FE + K0 * N * (Aa + (1 - T + Cc) * Aa ** 3 / 6 + (5 - 18 * T + T * T + 72 * Cc - 58 * EP2) * Aa ** 5 / 120)
    y = K0 * (_m(phi) + N * np.tan(phi) * (Aa * Aa / 2 + (5 - T + 9 * Cc + 4 * Cc * Cc) * Aa ** 4 / 24 + (61 - 58 * T + T * T + 600 * Cc - 330 * EP2) * Aa ** 6 / 720))
    return x, y


def merc_to_ll(x, y):
    lon = x / 6378137.0 * 180 / math.pi
    lat = (2 * math.atan(math.exp(y / 6378137.0)) - math.pi / 2) * 180 / math.pi
    return lat, lon


# ---- geometry helpers (metres in MTM8)
def densify(pts, step=15.0):
    out = []
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        n = max(1, int(math.hypot(x2 - x1, y2 - y1) // step))
        for k in range(n):
            out.append((x1 + (x2 - x1) * k / n, y1 + (y2 - y1) * k / n))
    out.append(pts[-1])
    return out


def nearest_distance(px, py, qx, qy, cell=250.0, cap=2000.0):
    """For each point p, distance to the nearest q (both in metres), capped."""
    grid = defaultdict(list)
    for j, (a, b) in enumerate(zip((qx // cell).astype(int), (qy // cell).astype(int))):
        grid[(a, b)].append(j)
    grid = {k: np.array(v) for k, v in grid.items()}
    out = np.full(len(px), cap)
    rings = int(cap // cell) + 1
    for i, (x, y) in enumerate(zip(px, py)):
        gx, gy = int(x // cell), int(y // cell)
        for r in range(rings + 1):
            cand = [grid[(gx + a, gy + b)] for a in range(-r, r + 1) for b in range(-r, r + 1) if max(abs(a), abs(b)) == r and (gx + a, gy + b) in grid]
            if cand:
                c = np.concatenate(cand)
                d = float(np.min(np.hypot(qx[c] - x, qy[c] - y)))
                out[i] = min(out[i], d)
            if out[i] <= r * cell:
                break
    return out


def points_in_polygons(px, py, polys, cell=500.0):
    """polys: list of (rings [array Nx2], value). Returns per point the value of the first polygon containing it, else None."""
    grid = defaultdict(list)
    for i, (a, b) in enumerate(zip((px // cell).astype(int), (py // cell).astype(int))):
        grid[(a, b)].append(i)
    grid = {k: np.array(v) for k, v in grid.items()}
    res = [None] * len(px)
    for rings, val in polys:
        allp = np.concatenate(rings)
        x0, y0 = allp.min(axis=0); x1, y1 = allp.max(axis=0)
        cand = [grid[(a, b)] for a in range(int(x0 // cell), int(x1 // cell) + 1) for b in range(int(y0 // cell), int(y1 // cell) + 1) if (a, b) in grid]
        if not cand:
            continue
        c = np.concatenate(cand)
        c = c[(px[c] >= x0) & (px[c] <= x1) & (py[c] >= y0) & (py[c] <= y1)]
        if not len(c):
            continue
        inside = np.zeros(len(c), dtype=bool)
        X, Y = px[c], py[c]
        for ring in rings:  # even-odd rule over all rings handles holes
            xs, ys = ring[:, 0], ring[:, 1]
            xj, yj = np.roll(xs, 1), np.roll(ys, 1)
            for k in range(len(xs)):
                cond = ((ys[k] > Y) != (yj[k] > Y)) & (X < (xj[k] - xs[k]) * (Y - ys[k]) / ((yj[k] - ys[k]) or 1e-12) + xs[k])
                inside ^= cond
        for i in c[inside]:
            if res[i] is None:
                res[i] = val
    return res


def geojson_polys(path, value, to_xy):
    out = []
    for f in json.load(open(path, encoding="utf-8"))["features"]:
        g = f.get("geometry")
        if not g:
            continue
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        v = value(f["properties"])
        if v is None:
            continue
        for poly in polys:
            rings = []
            for ring in poly:
                arr = np.array([c[:2] for c in ring], float)
                rings.append(to_xy(arr))
            out.append((rings, v))
    return out


def any_xy(path):
    """Coordinate transform for a GeoJSON file: MTM8 files (EPSG 2950, 32188) are used as is, lon/lat files are projected."""
    crs = (json.load(open(path, encoding="utf-8")).get("crs") or {}).get("properties", {}).get("name", "")
    return (lambda arr: arr) if ("2950" in crs or "32188" in crs) else ll_xy


def ll_xy(arr):
    x, y = to_mtm8(arr[:, 1], arr[:, 0])
    return np.column_stack([x, y])


def spatialite_multipolygons(blob):
    """SpatiaLite BLOB -> list of polygons (list of rings of (x, y)). Handles XY, XYZ, XYM, XYZM."""
    e = "<" if blob[1] == 1 else ">"
    cls = struct.unpack(e + "i", blob[39:43])[0]
    dims = {0: 2, 1: 3, 2: 3, 3: 4}[cls // 1000]
    pos = 43

    def poly(pos):
        nr = struct.unpack(e + "i", blob[pos:pos + 4])[0]; pos += 4
        rings = []
        for _ in range(nr):
            npt = struct.unpack(e + "i", blob[pos:pos + 4])[0]; pos += 4
            vals = struct.unpack(e + "d" * (npt * dims), blob[pos:pos + 8 * npt * dims]); pos += 8 * npt * dims
            rings.append([(vals[k], vals[k + 1]) for k in range(0, len(vals), dims)])
        return rings, pos
    if cls % 1000 == 3:
        r, _ = poly(pos)
        return [r]
    n = struct.unpack(e + "i", blob[pos:pos + 4])[0]; pos += 4
    out = []
    for _ in range(n):
        pos += 5  # 0x69 marker + class
        r, pos = poly(pos)
        out.append(r)
    return out


GRID = dict(x0=267500.0, y0=5029200.0, x1=306700.0, y1=5062700.0, res=5.0)


def sample_polys(px, py, polys):
    """Value of the last-drawn polygon at each point, via a 5 m raster of polygon indexes (fast for big polygons)."""
    from PIL import Image, ImageDraw
    g = GRID
    w, h = int((g["x1"] - g["x0"]) / g["res"]), int((g["y1"] - g["y0"]) / g["res"])
    img = Image.new("I", (w, h), 0)
    dr = ImageDraw.Draw(img)
    for n, (rings, _v) in enumerate(polys, start=1):
        for k, ring in enumerate(rings):
            pts = [((x - g["x0"]) / g["res"], (g["y1"] - y) / g["res"]) for x, y in ring]
            if len(pts) >= 3:
                dr.polygon(pts, fill=n if k == 0 else 0)
    a = np.array(img)
    col = np.clip(((px - g["x0"]) / g["res"]).astype(int), 0, w - 1); row = np.clip(((g["y1"] - py) / g["res"]).astype(int), 0, h - 1)
    idx = a[row, col]
    return [polys[i - 1][1] if i else None for i in idx]


def raster(shp_path, value_fn, x0, y0, w, h, res, dtype="L"):
    """Rasterize a polygon shapefile (MTM8) into a PIL image; value_fn(record) -> int 1..255 or None."""
    import shapefile
    from PIL import Image, ImageDraw
    img = Image.new(dtype, (w, h), 0)
    dr = ImageDraw.Draw(img)
    r = shapefile.Reader(shp_path)
    for sr in r.iterShapeRecords():
        v = value_fn(sr.record)
        if not v:
            continue
        pts, parts = sr.shape.points, list(sr.shape.parts) + [len(sr.shape.points)]
        for a, b in zip(parts, parts[1:]):
            seg = pts[a:b]
            ring = [((x - x0) / res, (y0 + h * res - y) / res) for x, y in seg]
            if len(ring) >= 3:
                # shapefile outer rings run clockwise (negative signed area), holes counter-clockwise
                area = sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(seg, seg[1:] + seg[:1]))
                dr.polygon(ring, fill=v if area < 0 else 0)
    return np.array(img)


def build(db_path: Path, geobase: Path, rail_shp: Path, heritage_pre1940: Path, heritage_lpc: Path, heights: Path, density: Path,
          canopy_shp: Path, heat_shp: Path, bdzi_sqlite: Path, contam_gpkg: Path) -> dict:
    db = sqlite3.connect(db_path)
    rows = list(db.execute("SELECT civic, skey, lat, lon FROM places"))
    keys = [(c, k) for c, k, _, _ in rows]
    lat = np.array([r[2] for r in rows]); lon = np.array([r[3] for r in rows])
    X, Y = to_mtm8(lat, lon)
    out = [dict() for _ in keys]
    stats = {}
    # highways and rail
    hw = []
    for f in json.load(open(geobase, encoding="utf-8"))["features"]:
        p, g = f["properties"], f["geometry"]
        if p.get("CLASSE") == 8 or (p.get("TYP_VOIE") or "") == "autoroute":
            lines = g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]
            for pts in lines:
                arr = np.array([c[:2] for c in pts])
                hx, hy = to_mtm8(arr[:, 1], arr[:, 0])
                hw += densify(list(zip(hx, hy)))
    hw = np.array(hw)
    d_hw = nearest_distance(X, Y, hw[:, 0], hw[:, 1])
    import shapefile
    rl = []
    for shp in shapefile.Reader(str(rail_shp)).shapes():
        rl += densify(shp.points)
    rl = np.array(rl)
    d_rl = nearest_distance(X, Y, rl[:, 0], rl[:, 1])
    for i in range(len(keys)):
        if d_hw[i] < 2000:
            out[i]["hwy"] = int(round(d_hw[i] / 10) * 10)
        if d_rl[i] < 2000:
            out[i]["rail"] = int(round(d_rl[i] / 10) * 10)
    stats["near_highway_150m"] = int((d_hw <= 150).sum()); stats["near_rail_150m"] = int((d_rl <= 150).sum())
    print("distances done", flush=True)
    # heritage: pre-1940 inventory by address, protected sites by polygon
    index = {k: i for i, k in enumerate(keys)}
    n_inv = 0
    for f in json.load(open(heritage_pre1940, encoding="utf-8"))["features"]:
        p = f["properties"]
        street = " ".join(x for x in (p.get("NOMVOIE") or "", "" if p.get("ORIENTAT") in (None, "X") else p.get("ORIENTAT")) if x)
        for c in {civic_of(p.get("CIV_DE")), civic_of(p.get("CIV_A"))} - {None}:
            i = index.get((c, street_key(street)))
            if i is not None:
                out[i]["her"] = ["Pre-1940 heritage inventory", (p.get("PRE_INV") or "") + (f", built {p['DATE_DEBUT']}" if p.get("DATE_DEBUT") else "")]
                n_inv += 1
    stats["heritage_inventory"] = n_inv
    lpc = geojson_polys(heritage_lpc, lambda p: f"{p.get('zone_expl') or 'Protected heritage site'}: {p.get('Nom') or ''}".strip(": "), any_xy(heritage_lpc))
    print("heritage", flush=True)
    for i, v in enumerate(sample_polys(X, Y, lpc)):
        if v:
            out[i]["lpc"] = v
    stats["heritage_protected"] = sum(1 for o in out if "lpc" in o)
    print("planning", flush=True)
    # planning
    hp = geojson_polys(heights, lambda p: p.get("maximale"), any_xy(heights))
    for i, v in enumerate(sample_polys(X, Y, hp)):
        if v:
            out[i]["hmax"] = v
    dp = geojson_polys(density, lambda p: [p.get("Niv_txt"), p.get("Densite"), p.get("Affectatio")], any_xy(density))
    for i, v in enumerate(sample_polys(X, Y, dp)):
        if v:
            out[i]["dens"] = v
    stats["height_limit"] = sum(1 for o in out if "hmax" in o); stats["density"] = sum(1 for o in out if "dens" in o)
    print("canopy", flush=True)
    # canopy share within 100 m, and heat class, from 5 m rasters
    res = 5.0
    x0, y0, x1, y1 = 267500.0, 5029200.0, 306700.0, 5062700.0
    w, h = int((x1 - x0) / res), int((y1 - y0) / res)
    col = np.clip(((X - x0) / res).astype(int), 0, w - 1); row = np.clip(((y1 - Y) / res).astype(int), 0, h - 1)
    can = raster(str(canopy_shp), lambda r: 1, x0, y0, w, h, res).astype(np.uint8)
    ii = np.pad(can.astype(np.int64).cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    rad = int(100 / res)
    r0, r1 = np.clip(row - rad, 0, h), np.clip(row + rad + 1, 0, h); c0, c1 = np.clip(col - rad, 0, w), np.clip(col + rad + 1, 0, w)
    tot = ii[r1, c1] - ii[r0, c1] - ii[r1, c0] + ii[r0, c0]
    pct = tot / ((r1 - r0) * (c1 - c0)) * 100
    del can, ii
    for i in range(len(keys)):
        out[i]["can"] = int(round(pct[i]))
    heat = raster(str(heat_shp), lambda r: int(max(1, min(255, round((r[2] or 0) * 5)))) if r[2] else None, x0, y0, w, h, res)
    hv = []
    rad = int(30 / res)
    for i in range(len(keys)):
        win = heat[max(0, row[i] - rad):row[i] + rad + 1, max(0, col[i] - rad):col[i] + rad + 1]
        v = win[win > 0]
        if v.size:
            t = float(v.mean()) / 5
            out[i]["heat"] = round(t, 1)
            hv.append(t)
    del heat
    stats["heat_median_c"] = round(float(np.median(hv)), 1) if hv else None
    # flood zones (BDZI, Web Mercator)
    bd = sqlite3.connect(bdzi_sqlite)
    fpolys = []
    for desc, blob in bd.execute("SELECT Description, Shape FROM ZOI_s"):
        e = "<" if blob[1] == 1 else ">"
        mx0, my0, mx1, my1 = struct.unpack(e + "dddd", blob[6:38])
        if not (mx1 > -8250000 and mx0 < -8160000 and my1 > 5670000 and my0 < 5740000):
            continue
        label = "0-20 year flood zone (high current)" if "grand" in desc.lower() else "20-100 year flood zone (low current)" if "faible" in desc.lower() else desc
        for poly in spatialite_multipolygons(blob):
            rings = []
            for ring in poly:
                ll = np.array([merc_to_ll(x, y) for x, y in ring])
                rings.append(np.column_stack(to_mtm8(ll[:, 0], ll[:, 1])))
            fpolys.append((rings, label))
    fpolys.sort(key=lambda t: 0 if t[1].startswith("0-20") else 1, reverse=True)  # high-current zones drawn last, on top
    print("flood", len(fpolys), flush=True)
    for i, v in enumerate(sample_polys(X, Y, fpolys)):
        if v:
            out[i]["flood"] = v
    stats["flood"] = sum(1 for o in out if "flood" in o)
    # contaminated land
    g = sqlite3.connect(contam_gpkg)
    det = defaultdict(list)
    for no, sol, eau, etat in g.execute("SELECT NO_MEF_LIEU, CONTAM_SOL_EXTRA, CONTAM_EAU_EXTRA, ETAT_REHAB FROM detailsFiches"):
        det[no].append((sol, eau, etat))
    cpts = [(la, lo, no) for la, lo, no in g.execute("SELECT LATITUDE, LONGITUDE, NO_MEF_LIEU FROM point WHERE LST_MRC_REG_ADM LIKE '%Montréal%'") if la and lo]
    cx, cy = to_mtm8(np.array([p[0] for p in cpts]), np.array([p[1] for p in cpts]))
    d_c = nearest_distance(X, Y, cx, cy, cap=400.0)
    grid = defaultdict(list)
    for j, (a, b) in enumerate(zip((cx // 200).astype(int), (cy // 200).astype(int))):
        grid[(a, b)].append(j)
    for i in range(len(keys)):
        if d_c[i] <= 200:
            gx, gy = int(X[i] // 200), int(Y[i] // 200)
            cand = [j for a in (-1, 0, 1) for b in (-1, 0, 1) for j in grid.get((gx + a, gy + b), [])]
            close = [j for j in cand if math.hypot(cx[j] - X[i], cy[j] - Y[i]) <= 200]
            out[i]["contamn"] = len(close)
            here = [j for j in close if math.hypot(cx[j] - X[i], cy[j] - Y[i]) <= 30]
            if here:
                recs = []
                for j in here:
                    for sol, eau, etat in det.get(cpts[j][2], [])[:2]:
                        what = ", ".join(x for x in (sol, eau) if x)
                        recs.append([(what[:90] + ("…" if len(what) > 90 else "")) or "Contaminants not listed", etat or "Rehabilitation status unknown"])
                out[i]["contam"] = recs[:3] or [["Record in the registry", ""]]
    stats["contaminated_here"] = sum(1 for o in out if "contam" in o)
    db.executescript("DROP TABLE IF EXISTS env; CREATE TABLE env (civic INTEGER, skey TEXT, data TEXT);")
    db.executemany("INSERT INTO env VALUES (?,?,?)", [(k[0], k[1], json.dumps(o, ensure_ascii=False, separators=(",", ":"))) for k, o in zip(keys, out) if o])
    db.execute("CREATE INDEX idx_env ON env(civic, skey)")
    db.commit()
    db.close()
    stats["canopy_median_pct"] = float(np.median(pct))
    return stats
