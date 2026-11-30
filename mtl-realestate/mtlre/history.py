"""Valuation history (every tax-bill year) and the roll number (matricule) for each address.

site/hist/<n>.json, 64 buckets by fnv(street key) % 64: "civic|street key" -> {"m": matricule, "h": {borough: {year: value}}}
Condo buildings sum their units' values. The borough is kept so same-named streets in
different boroughs aren't mixed up; the page picks the entry for the report's borough.
"""
from __future__ import annotations

import csv
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from .export import fnv
from .market import street_key


def bkey(name: str) -> str:
    t = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", t)


def build(history_csv: Path, roll_csv: Path, site: Path) -> dict:
    nb = 64  # few files: a published version may hold at most 511
    hist: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    with open(history_csv, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                civic = int(str(r["civic"]).strip().split("-")[0])
            except ValueError:
                continue
            k = f"{civic}|{street_key(r['street'], r.get('orient') or '')}"
            for y, v in json.loads(r["values"]).items():
                hist[k][bkey(r["borough"])][y] += int(v)
    mat: dict[str, str] = {}
    with open(roll_csv, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                civic = int(r["CIVIQUE_DEBUT"])
            except ValueError:
                continue
            k = f"{civic}|{street_key(r['NOM_RUE'])}"
            m = (r.get("MATRICULE83") or "").strip()
            if m and k not in mat:
                mat[k] = "-".join(m.split("-")[:4])  # the lot part; condo units add -unit numbers
    out = site / "hist"
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.json"):
        old.unlink()
    buckets: list[dict] = [dict() for _ in range(nb)]
    for k in set(hist) | set(mat):
        e = {}
        if k in mat:
            e["m"] = mat[k]
        if k in hist:
            e["h"] = {b: dict(sorted(ys.items())) for b, ys in hist[k].items()}
        buckets[fnv(k.split("|", 1)[1]) % nb][k] = e
    for i, bk in enumerate(buckets):
        (out / f"{i}.json").write_text(json.dumps(bk, ensure_ascii=False, separators=(",", ":")))
    return {"addresses": sum(len(b) for b in buckets), "with_history": len(hist), "with_matricule": len(mat)}
