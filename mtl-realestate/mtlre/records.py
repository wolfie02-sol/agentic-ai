"""Address-level records joined to the assessment roll.

- Building permits (construction, renovation, demolition, certificates of authorization), 1990 to today.
- Lead service line screening results (the city's water tests).
- Coordinates from those two datasets, then the nearest metro station (STM GTFS).

All three are open data. Everything is keyed the same way as the roll: civic number + normalized street.
The address index written by `export_shards` lets the website look up any address in the browser.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import sqlite3
import zipfile
from collections import defaultdict
from pathlib import Path

from .market import civic, fold, street_key

PERMITS_DATASET = "permis-construction"
LEAD_DATASET = "depistage-entrees-service-plomb"
STM_GTFS = "https://www.stm.info/sites/default/files/gtfs/gtfs_stm.zip"

# Meaning of the lead codes, from the city's own lead map (services.montreal.ca/presence-plomb).
LEAD_STATUS = {"8": "no", "15": "no", "50": "yes", "60": "yes", "24": "unknown", "25": "unknown", "999": "unknown"}
PERMIT_KIND = {"CO": "New construction", "TR": "Renovation", "DE": "Demolition", "CA": "Certificate of authorization"}

ADDR_RE = re.compile(r"^\s*(\d+)\s*[A-Za-z]?\s*(?:-\s*(\d+)\s*[A-Za-z]?)?\s+(.+?)\s*$")


def split_address(text: str) -> list[tuple[int, str]]:
    """'5280 - 5284 rue Sainte-Marie' -> keys for 5280 and 5284 (roll entries use the first civic)."""
    out = []
    for part in re.split(r"[,;/]", text or ""):
        m = ADDR_RE.match(part)
        if not m:
            continue
        key = street_key(m.group(3))
        out.append((int(m.group(1)), key))
        if m.group(2):
            out.append((int(m.group(2)), key))
    return out


def tidy(text: str, n: int = 90) -> str:
    t = re.sub(r"\s+", " ", (text or "").replace(",", ", ")).strip(" ,.")
    t = re.sub(r"\s+,", ",", t)
    if t.isupper():
        t = t.capitalize()
    return t[:n] + ("…" if len(t) > n else "")


def metro_stations(gtfs_zip: Path) -> list[tuple[str, float, float]]:
    z = zipfile.ZipFile(gtfs_zip)
    rows = csv.DictReader(io.TextIOWrapper(z.open("stops.txt"), encoding="utf-8-sig"))
    out = []
    for s in rows:
        if s.get("location_type") == "1" and s["stop_id"].startswith("STATION"):
            name = s["stop_name"].replace("STATION ", "").title().replace("'E", "'É")
            out.append((name, float(s["stop_lat"]), float(s["stop_lon"])))
    return out


def metres(lat1, lon1, lat2, lon2) -> float:
    k = math.pi / 180
    x = (lon2 - lon1) * k * math.cos((lat1 + lat2) / 2 * k)
    y = (lat2 - lat1) * k
    return 6_371_000 * math.hypot(x, y)


def build(db_path: Path, permits_csv: Path, lead_csv: Path, gtfs_zip: Path) -> dict:
    db = sqlite3.connect(db_path)
    known = {(c, street_key(s)) for c, s in db.execute("SELECT DISTINCT civic, street FROM properties WHERE civic IS NOT NULL")}
    permits: dict[tuple, list] = defaultdict(list)
    coords: dict[tuple, tuple] = {}
    with open(permits_csv, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            keys = [k for k in split_address(r["emplacement"]) if k in known]
            if not keys:
                continue
            p = (r["date_emission"][:7], r["code_type_base_demande"], tidy(r["nature_travaux"]) or tidy(r["description_type_demande"]),
                 int(float(r["nb_logements"] or 0)))
            for k in keys[:1]:
                permits[k].append(p)
            try:
                lat, lon = float(r["latitude"]), float(r["longitude"])
                if 45.3 < lat < 45.8:
                    for k in keys:
                        coords.setdefault(k, (lat, lon))
            except ValueError:
                pass
    lead: dict[tuple, tuple] = {}
    with open(lead_csv, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            st = LEAD_STATUS.get(r["statut_resultat"].strip())
            if not st:
                continue
            for k in split_address(r["adresses"]):
                if k in known and (k not in lead or r["date"] > lead[k][1]):
                    lead[k] = (st, r["date"][:10])
                    try:
                        coords.setdefault(k, (float(r["latitude"]), float(r["longitude"])))
                    except ValueError:
                        pass
    stations = metro_stations(gtfs_zip)
    near = {}
    for k, (lat, lon) in coords.items():
        name, d = min(((n, metres(lat, lon, a, b)) for n, a, b in stations), key=lambda t: t[1])
        near[k] = (name, round(d / 10) * 10)
    db.executescript("""
        DROP TABLE IF EXISTS permits; DROP TABLE IF EXISTS lead; DROP TABLE IF EXISTS metro;
        CREATE TABLE permits (civic INTEGER, skey TEXT, month TEXT, kind TEXT, text TEXT, units INTEGER);
        CREATE TABLE lead (civic INTEGER, skey TEXT, status TEXT, date TEXT);
        CREATE TABLE metro (civic INTEGER, skey TEXT, station TEXT, metres INTEGER, lat REAL, lon REAL);
    """)
    db.executemany("INSERT INTO permits VALUES (?,?,?,?,?,?)", [(c, s, *p) for (c, s), ps in permits.items() for p in ps])
    db.executemany("INSERT INTO lead VALUES (?,?,?,?)", [(c, s, *v) for (c, s), v in lead.items()])
    db.executemany("INSERT INTO metro VALUES (?,?,?,?,?,?)", [(c, s, *near[(c, s)], *coords[(c, s)]) for (c, s) in near])
    for t in ("permits", "lead", "metro"):
        db.execute(f"CREATE INDEX IF NOT EXISTS idx_{t} ON {t}(civic, skey)")
    db.commit()
    db.close()
    return {"addresses_with_permits": len(permits), "permits": sum(len(v) for v in permits.values()),
            "lead_results": len(lead), "with_metro": len(near), "stations": len(stations)}


def for_address(db_path: Path, civic_no: int, street: str) -> dict:
    """Permits, lead result and nearest metro for one address."""
    db = sqlite3.connect(db_path)
    k = (civic_no, street_key(street))
    permits = [list(r) for r in db.execute("SELECT month, kind, text, units FROM permits WHERE civic=? AND skey=? ORDER BY month DESC", k)]
    lead = db.execute("SELECT status, date FROM lead WHERE civic=? AND skey=?", k).fetchone()
    metro = db.execute("SELECT station, metres FROM metro WHERE civic=? AND skey=?", k).fetchone()
    db.close()
    return {"permits": permits, "lead": list(lead) if lead else None, "metro": list(metro) if metro else None}


SHARD_RE = re.compile(r"[^a-z0-9]")


def shard_of(skey: str) -> str:
    s = SHARD_RE.sub("", skey)[:2]
    return s if len(s) == 2 else (s + "_")[:2] if s else "__"


def export_shards(db_path: Path, out_dir: Path, max_permits: int = 25) -> dict:
    """One small JSON file per street prefix: {"civic|street key": record}. The site fetches only the one it needs.

    Record: {"b": [units, floors, year, building_m2, land_m2, value, tax, category], "s": {suite: [m2, value, tax]},
             "p": [[month, kind, text, units]...], "l": [status, date], "m": [station, metres]}
    """
    db = sqlite3.connect(db_path)
    recs: dict[str, dict] = {}
    for c, st, suite, cat, use, units, floors, year, land, bld, value, tax in db.execute(
            "SELECT civic, street, suite, category, use, units, floors, year_built, land_m2, building_m2, value, tax "
            "FROM properties WHERE civic IS NOT NULL AND (use = 'Logement' OR category = 'Condominium')"):
        key = f"{c}|{street_key(st)}"
        r = recs.setdefault(key, {})
        if cat == "Condominium":
            r.setdefault("s", {})[(suite or "").lstrip("0") or "?"] = [bld, value, round(tax) if tax else None]
            b = r.setdefault("b", [0, floors, year, None, land, None, None, "C"])
            b[0] += 1
        else:
            prev = r.get("b")
            if not prev or (units or 0) > (prev[0] or 0):
                r["b"] = [units, floors, year, bld, land, value, round(tax) if tax else None, "P"]
    for c, sk, month, kind, text, units in db.execute("SELECT civic, skey, month, kind, text, units FROM permits ORDER BY month DESC"):
        r = recs.get(f"{c}|{sk}")
        if r is not None and len(r.setdefault("p", [])) < max_permits:
            r["p"].append([month, kind, text, units])
    for c, sk, status, date in db.execute("SELECT civic, skey, status, date FROM lead"):
        r = recs.get(f"{c}|{sk}")
        if r is not None:
            r["l"] = [status, date]
    for c, sk, station, m in db.execute("SELECT civic, skey, station, metres FROM metro"):
        r = recs.get(f"{c}|{sk}")
        if r is not None:
            r["m"] = [station, m]
    db.close()
    shards: dict[str, dict] = defaultdict(dict)
    for key, r in recs.items():
        shards[shard_of(key.split("|", 1)[1])][key] = r
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json"):
        old.unlink()
    sizes = {}
    for s, d in shards.items():
        p = out_dir / f"{s}.json"
        p.write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")))
        sizes[s] = p.stat().st_size
    return {"addresses": len(recs), "files": len(sizes), "total_mb": round(sum(sizes.values()) / 1e6, 1),
            "largest_kb": round(max(sizes.values()) / 1e3)}
