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

TYPES = ["House", "Duplex", "Triplex", "Fourplex", "Fiveplex", "6+ units", "Condo building", "Other"]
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


def _records(db: sqlite3.Connection, names: "Dict", signs: "Dict") -> dict[str, dict]:
    recs: dict[str, dict] = {}
    for c, st, suite, cat, units, floors, year, land, bld, value, tax, borough in db.execute(
            "SELECT civic, street, suite, category, units, floors, year_built, land_m2, building_m2, value, tax, borough "
            "FROM properties WHERE civic IS NOT NULL AND borough IS NOT NULL AND (use = 'Logement' OR category = 'Condominium')"):
        key = f"{c}|{street_key(st)}"
        r = recs.setdefault(key, {"a": f"{c} {st}", "o": borough})
        if cat == "Condominium":
            r.setdefault("s", {})[(suite or "").lstrip("0") or "?"] = [bld, value, round(tax) if tax else None]
            b = r.setdefault("b", [0, floors, year, None, land, 0, 0, "C"])
            b[0] += 1
            b[5] += value or 0
            b[6] += round(tax or 0)
        else:
            prev = r.get("b")
            if not prev or prev[7] == "C" or (units or 0) > (prev[0] or 0):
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
        t = "Condo building" if cat == "C" else plex_type(units, "")
        if t == "Other" and cat != "C":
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
        rows_by_b[r["o"]].append([r["a"], TYPES.index(t), units, year, floors, bld, land, value, tax,
                                  si, m("metro"), m("super"), m("grocery"), m("daycare"), m("park"), m("bixi"),
                                  LEAD[(r.get("l") or [None])[0]], r.get("pc", 0), last, flags, g[0], g[1]])
    files = {}
    for i, (borough, rows) in enumerate(sorted(rows_by_b.items())):
        name = re.sub(r"[^a-z0-9]+", "-", borough.lower().encode("ascii", "ignore").decode()).strip("-") or f"b{i}"
        (search / f"{name}.json").write_text(json.dumps(rows, ensure_ascii=False, separators=(",", ":")))
        files[borough] = {"file": f"search/{name}.json", "rows": len(rows)}
    meta = {"boroughs": files, "types": TYPES, "parking": PARK_FLAGS,
            "columns": ["address", "type", "units", "year", "floors", "building_m2", "land_m2", "value", "tax",
                        "metro", "metro_m", "super_m", "grocery_m", "daycare_m", "park_m", "bixi_m", "lead", "permits", "last_permit",
                        "parking", "lat", "lon"]}
    (search / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")))
    sizes_addr = [p.stat().st_size for p in addr.glob("*.json")]
    sizes_search = [p.stat().st_size for p in search.glob("*.json")]
    return {"addresses": len(recs), "addr_files": len(sizes_addr), "addr_mb": round(sum(sizes_addr) / 1e6, 1), "addr_max_kb": max(sizes_addr) // 1000,
            "search_rows": sum(len(v) for v in rows_by_b.values()), "search_files": len(sizes_search), "search_mb": round(sum(sizes_search) / 1e6, 1),
            "search_max_kb": max(sizes_search) // 1000}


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
    row = db.execute("SELECT lat, lon, metro, metro_m, super, super_m, grocery, grocery_m, daycare, daycare_m, park, park_m, bixi, bixi_m, "
                     "parking, signs FROM places WHERE civic=? AND skey=?", (civic_no, sk)).fetchone()
    if row:
        out["n"] = list(row[2:14])  # names as text here; the address files use dictionary numbers
        out["k"] = [row[14], json.loads(row[15])]
    db.close()
    return out or None
