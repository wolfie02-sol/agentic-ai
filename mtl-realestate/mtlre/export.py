"""Writes the data files the website fetches beside the page.

site/addr/manifest.json + site/addr/<n>.json  address lookup: "civic|street key" -> full record
site/search/<borough>.json                    one row per residential address, for the search engine
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

from .market import plex_type, street_key
from .records import shard_of

TYPES = ["House", "Duplex", "Triplex", "Fourplex", "Fiveplex", "6+ units", "Condo building", "Other", "Land"]
LAND_USE = "Espace de terrain non aménagé%"
PARK_FLAGS = ["resident", "cleaning", "paid", "limit", "none", "ev"]
LEAD = {None: 0, "no": 1, "yes": 2, "unknown": 3}


class Dict:
    def __init__(self):
        self.items: list[str] = []
        self.idx: dict[str, int] = {}

    def __call__(self, s):
        if s is None:
            return None
        i = self.idx.get(s)
        if i is None:
            i = self.idx[s] = len(self.items)
            self.items.append(s)
        return i


def fnv(s: str) -> int:
    """32-bit FNV-1a over UTF-16 code units, identical to the site's JavaScript."""
    h = 2166136261
    for ch in s.encode("utf-16-le").decode("utf-16-le"):
        for unit in ([ord(ch)] if ord(ch) < 0x10000 else [0xD800 + ((ord(ch) - 0x10000) >> 10), 0xDC00 + ((ord(ch) - 0x10000) & 0x3FF)]):
            h ^= unit
            h = (h * 16777619) & 0xFFFFFFFF
    return h


EXTRA_TABLES = {"f": "redflags", "e": "env", "d": "demand"}


def _extra(db, recs):
    for key, table in EXTRA_TABLES.items():
        for c, sk, data in db.execute(f"SELECT civic, skey, data FROM {table}"):
            r = recs.get(f"{c}|{sk}")
            if r is not None:
                r[key] = json.loads(data)
    for c, sk, bus, rem, rem_m, blue, blue_m in db.execute("SELECT civic, skey, bus_per_hour, rem, rem_m, blue, blue_m FROM transit"):
        r = recs.get(f"{c}|{sk}")
        if r is not None:
            r["t"] = [bus, rem, rem_m, blue, blue_m]


def risk_bits(r) -> int:
    f, e = r.get("f") or {}, r.get("e") or {}
    bits = 0
    if any(y >= "2023" for y in f.get("bb", [])): bits |= 1
    if f.get("fire"): bits |= 2
    if f.get("sal") or f.get("conv"): bits |= 4
    if e.get("flood"): bits |= 8
    if e.get("contam"): bits |= 16
    if e.get("lpc") or e.get("her"): bits |= 32
    return bits


def _records(db: sqlite3.Connection, names: "Dict", signs: "Dict") -> dict[str, dict]:
    recs: dict[str, dict] = {}
    for c, st, suite, cat, use, units, floors, year, land, bld, value, tax, borough in db.execute(
            "SELECT civic, street, suite, category, use, units, floors, year_built, land_m2, building_m2, value, tax, borough "
            "FROM properties WHERE civic IS NOT NULL AND borough IS NOT NULL AND (use = 'Logement' OR category = 'Condominium' OR use LIKE ?)", (LAND_USE,)):
        key = f"{c}|{street_key(st)}"
        r = recs.setdefault(key, {"a": f"{c} {st}", "o": borough})
        if use and use.startswith("Espace de terrain"):
            if "b" not in r and value:
                r["b"] = [0, None, None, None, land, value, round(tax) if tax else None, "L"]
            continue
        if cat == "Condominium":
            r.setdefault("s", {})[(suite or "").lstrip("0") or "?"] = [bld, value, round(tax) if tax else None]
            cu = r.setdefault("cu", [None, None, None, None])
            if bld:
                cu[0] = bld if cu[0] is None else min(cu[0], bld); cu[1] = bld if cu[1] is None else max(cu[1], bld)
            if value:
                cu[2] = value if cu[2] is None else min(cu[2], value); cu[3] = value if cu[3] is None else max(cu[3], value)
            b = r.setdefault("b", [0, floors, year, None, land, 0, 0, "C"])
            b[0] += 1
            b[5] += value or 0
            b[6] += round(tax or 0)
        else:
            prev = r.get("b")
            if not prev or prev[7] in ("C", "L") or (units or 0) > (prev[0] or 0):
                r["b"] = [units, floors, year, bld, land, value, round(tax) if tax else None, "P"]
    for c, sk, month, kind, text, units in db.execute("SELECT civic, skey, month, kind, text, units FROM permits ORDER BY month DESC"):
        r = recs.get(f"{c}|{sk}")
        if r is not None:
            r["pc"] = r.get("pc", 0) + 1
            if len(r.setdefault("p", [])) < 8:
                r["p"].append([month, kind, text[:70], units])
    for c, sk, status, date in db.execute("SELECT civic, skey, status, date FROM lead"):
        r = recs.get(f"{c}|{sk}")
        if r is not None:
            r["l"] = [status, date]
    _extra(db, recs)
    for c, sk, data in db.execute("SELECT civic, skey, data FROM signals"):
        r = recs.get(f"{c}|{sk}")
        if r is not None:
            r["x"] = json.loads(data)
    for row in db.execute("SELECT civic, skey, lat, lon, metro, metro_m, super, super_m, grocery, grocery_m, daycare, daycare_m, "
                          "park, park_m, bixi, bixi_m, parking, signs FROM places"):
        r = recs.get(f"{row[0]}|{row[1]}")
        if r is not None:
            r["g"] = [round(row[2], 5), round(row[3], 5)]
            r["n"] = [x for j in range(4, 16, 2) for x in (names(row[j]), row[j + 1])]
            r["k"] = [row[16], [signs(t) for t in json.loads(row[17])]]
    return recs


def export(db_path: Path, site_dir: Path, bucket_bytes: int = 600_000) -> dict:
    db = sqlite3.connect(db_path)
    names, signs = Dict(), Dict()
    recs = _records(db, names, signs)
    db.close()
    addr = site_dir / "addr"
    addr.mkdir(parents=True, exist_ok=True)
    for old in addr.glob("*.json"):
        old.unlink()
    total = sum(len(json.dumps(r, ensure_ascii=False, separators=(",", ":"))) + 30 for r in recs.values())
    nb = max(1, round(total / bucket_bytes))
    buckets: list[dict] = [dict() for _ in range(nb)]
    for key, r in recs.items():
        buckets[fnv(key.split("|", 1)[1]) % nb][key] = r
    for i, bk in enumerate(buckets):
        (addr / f"{i}.json").write_text(json.dumps(bk, ensure_ascii=False, separators=(",", ":")))
    (addr / "manifest.json").write_text(json.dumps({"buckets": nb, "names": names.items, "signs": signs.items,
                                                     "kinds": {"CO": "New construction", "TR": "Renovation", "DE": "Demolition", "CA": "Authorization"}},
                                                    ensure_ascii=False, separators=(",", ":")))
    # ---- search index, one file per borough, rows of plain numbers
    search = site_dir / "search"
    search.mkdir(parents=True, exist_ok=True)
    for old in search.glob("*.json"):
        old.unlink()
    rows_by_b: dict[str, list] = defaultdict(list)
    for key, r in recs.items():
        b = r.get("b")
        if not b:
            continue
        units, floors, year, bld, land, value, tax, cat = b
        t = "Condo building" if cat == "C" else "Land" if cat == "L" else plex_type(units, "")
        if t == "Other":
            continue
        n_ = r.get("n") or [None] * 12
        order = ["metro", "super", "grocery", "daycare", "park", "bixi"]
        def m(k):
            return n_[order.index(k) * 2 + 1]
        si = n_[0]
        flags = 0
        for i, f in enumerate(PARK_FLAGS):
            if f in ((r.get("k") or [""])[0] or "").split(","):
                flags |= 1 << i
        p = r.get("p") or []
        last = int(p[0][0][:4]) if p and p[0][0][:4].isdigit() else None
        g = r.get("g") or [None, None]
        x = r.get("x") or {}
        rows_by_b[r["o"]].append([r["a"], TYPES.index(t), units, year, floors, bld, land, value, tax,
                                  si, m("metro"), m("super"), m("grocery"), m("daycare"), m("park"), m("bixi"),
                                  LEAD[(r.get("l") or [None])[0]], r.get("pc", 0), last, flags, g[0], g[1],
                                  x.get("walk"), x.get("growth"), x.get("vs_nbr"), x.get("reno"), x.get("pipeline"),
                                  (1 if x.get("value_add") else 0) | (2 if x.get("underbuilt") else 0),
                                  *((r.get("t") or [None] * 5)[i] for i in (0, 4, 2)), (r.get("e") or {}).get("hwy"), (r.get("e") or {}).get("rail"),
                                  (r.get("e") or {}).get("can"), (r.get("e") or {}).get("heat"), (r.get("d") or {}).get("str", 0), risk_bits(r),
                                  (r.get("d") or {}).get("zone"), *(r.get("cu") or [None] * 4)])
    files = {}
    for i, (borough, rows) in enumerate(sorted(rows_by_b.items())):
        name = re.sub(r"[^a-z0-9]+", "-", borough.lower().encode("ascii", "ignore").decode()).strip("-") or f"b{i}"
        (search / f"{name}.json").write_text(json.dumps(rows, ensure_ascii=False, separators=(",", ":")))
        files[borough] = {"file": f"search/{name}.json", "rows": len(rows)}
    meta = {"boroughs": files, "types": TYPES, "parking": PARK_FLAGS,
            "columns": ["address", "type", "units", "year", "floors", "building_m2", "land_m2", "value", "tax",
                        "metro", "metro_m", "super_m", "grocery_m", "daycare_m", "park_m", "bixi_m", "lead", "permits", "last_permit",
                        "parking", "lat", "lon", "walk", "growth", "vs_nbr", "reno", "pipeline", "flags2",
                        "bus", "blue_m", "rem_m", "hwy", "rail", "canopy", "heat", "str", "risk", "zone", "unit_m2_min", "unit_m2_max", "unit_value_min", "unit_value_max"],
            "scorecards": scorecards(rows_by_b)}
    (search / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")))
    sizes_addr = [p.stat().st_size for p in addr.glob("*.json")]
    sizes_search = [p.stat().st_size for p in search.glob("*.json")]
    return {"addresses": len(recs), "addr_files": len(sizes_addr), "addr_mb": round(sum(sizes_addr) / 1e6, 1), "addr_max_kb": max(sizes_addr) // 1000,
            "search_rows": sum(len(v) for v in rows_by_b.values()), "search_files": len(sizes_search), "search_mb": round(sum(sizes_search) / 1e6, 1),
            "search_max_kb": max(sizes_search) // 1000}


def scorecards(rows_by_b: dict) -> dict:
    """Borough-level market signals from the search rows."""
    import statistics as st
    out = {}
    for b, rows in rows_by_b.items():
        rows = [r for r in rows if r[1] != TYPES.index("Land")]
        plex = [r for r in rows if r[1] in (1, 2, 3, 4, 5) and r[7] and r[2]]
        ppu = [r[7] / r[2] for r in plex]
        g = [r[23] for r in rows if r[23] is not None]
        w = [r[22] for r in rows if r[22] is not None]
        reno = [r[25] for r in rows if r[25] is not None]
        near_metro = [r for r in rows if r[10] is not None]
        tested = [r for r in rows if r[16] in (1, 2)]
        out[b] = {
            "buildings": len(rows), "median_ppu": round(st.median(ppu)) if ppu else None,
            "growth": round(st.median(g), 1) if g else None, "walk": round(st.median(w)) if w else None,
            "reno": round(st.median(reno), 1) if reno else None,
            "metro_800": round(sum(1 for r in near_metro if r[10] <= 800) / len(near_metro) * 100) if near_metro else None,
            "lead_found": round(sum(1 for r in tested if r[16] == 2) / len(tested) * 100) if tested else None,
            "value_add": sum(1 for r in rows if (r[27] or 0) & 1), "underbuilt": sum(1 for r in rows if (r[27] or 0) & 2),
            "median_year": round(st.median([r[3] for r in rows if r[3]])) if rows else None,
            "bus": round(st.median([r[28] for r in rows if r[28] is not None])) if rows else None,
            "bedbugs": round(sum(1 for r in rows if (r[36] or 0) & 1) / len(rows) * 1000, 1) if rows else None,
            "str": round(sum(r[35] or 0 for r in rows) / len(rows), 1) if rows else None,
            "canopy": round(st.median([r[33] for r in rows if r[33] is not None])) if rows else None,
        }
    return out


def record_for(db_path: Path, civic_no: int, street: str) -> dict | None:
    """The same record the site fetches, for one address (used to embed the example listings)."""
    db = sqlite3.connect(db_path)
    key = f"{civic_no}|{street_key(street)}"
    sk = street_key(street)
    out: dict = {}
    p = [list(r) for r in db.execute("SELECT month, kind, text, units FROM permits WHERE civic=? AND skey=? ORDER BY month DESC", (civic_no, sk))]
    if p:
        out["p"], out["pc"] = [[a, b, c[:80], d] for a, b, c, d in p[:12]], len(p)
    l = db.execute("SELECT status, date FROM lead WHERE civic=? AND skey=?", (civic_no, sk)).fetchone()
    if l:
        out["l"] = list(l)
    for key, table in EXTRA_TABLES.items():
        v = db.execute(f"SELECT data FROM {table} WHERE civic=? AND skey=?", (civic_no, sk)).fetchone()
        if v:
            out[key] = json.loads(v[0])
    t = db.execute("SELECT bus_per_hour, rem, rem_m, blue, blue_m FROM transit WHERE civic=? AND skey=?", (civic_no, sk)).fetchone()
    if t:
        out["t"] = list(t)
    x = db.execute("SELECT data FROM signals WHERE civic=? AND skey=?", (civic_no, sk)).fetchone()
    if x:
        out["x"] = json.loads(x[0])
    row = db.execute("SELECT lat, lon, metro, metro_m, super, super_m, grocery, grocery_m, daycare, daycare_m, park, park_m, bixi, bixi_m, "
                     "parking, signs FROM places WHERE civic=? AND skey=?", (civic_no, sk)).fetchone()
    if row:
        out["n"] = list(row[2:14])  # names as text here; the address files use dictionary numbers
        out["k"] = [row[14], json.loads(row[15])]
    db.close()
    return out or None
