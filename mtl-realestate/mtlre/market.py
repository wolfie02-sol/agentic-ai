"""The whole Montreal market from public data.

- The assessment roll (unités d'évaluation foncière): every property's address,
  number of units, floors, year built, use and size.
- The municipal tax data (taxes municipales): each property's taxable value
  (the city's valuation) and its actual tax bill.

Both are open data from donnees.montreal.ca. They are joined by address
(civic number + street) into one SQLite table, `properties`, plus borough
statistics used to judge whether a property is priced high or low.
"""

from __future__ import annotations

import csv
import re
import sqlite3
import statistics
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROLL_URL = ("https://donnees.montreal.ca/dataset/4ad6baea-4d2c-460f-a8bf-5d000db498f7/resource/"
            "2b9dfc3d-91d3-48de-b32c-a2a6d9417079/download/uniteevaluationfonciere.csv")
TAX_DATASET = "https://donnees.montreal.ca/api/3/action/package_show?id=taxes-municipales"

STREET_TYPES = {
    "rue", "avenue", "av", "boulevard", "boul", "bd", "chemin", "ch", "place", "pl", "terrasse", "ter",
    "croissant", "cr", "montee", "mtee", "cote", "allee", "impasse", "square", "carre", "promenade",
    "rang", "ruelle", "passage", "circle", "cercle", "parc", "voie", "route", "autoroute", "street", "road",
}
PARTICLES = {"de", "du", "des", "la", "le", "les", "d", "l", "of", "the"}
ORIENT = {"e": "est", "o": "ouest", "n": "nord", "s": "sud", "w": "ouest"}


BOROUGH_NAMES = {
    "LACHINE": "Lachine", "SUD-OUEST": "Le Sud-Ouest", "VILLE-MARIE": "Ville-Marie",
    "MERCIER, HOCHELAGA-MAISONNEUVE": "Mercier–Hochelaga-Maisonneuve", "LASALLE": "LaSalle",
    "OUTREMONT": "Outremont", "ROSEMONT, LA PETITE-PATRIE": "Rosemont–La Petite-Patrie",
    "COTE-DES-NEIGES, NOTRE-DAME-DE-GRACE": "Côte-des-Neiges–Notre-Dame-de-Grâce",
    "AHUNTSIC, CARTIERVILLE": "Ahuntsic-Cartierville", "PLATEAU-MONT-ROYAL": "Le Plateau-Mont-Royal",
    "SAINT-LAURENT": "Saint-Laurent", "VERDUN": "Verdun",
    "RIVIERE-DES-PRAIRIES, POINTE-AUX-TREMBLES": "Rivière-des-Prairies–Pointe-aux-Trembles",
    "L'ILE-BIZARD, STE-GENEVIEVE": "L'Île-Bizard–Sainte-Geneviève", "PIERREFONDS, ROXBORO": "Pierrefonds-Roxboro",
    "MONTREAL-NORD": "Montréal-Nord", "VILLERAY, SAINT-MICHEL, PARC-EXTENSION": "Villeray–Saint-Michel–Parc-Extension",
    "SAINT-LEONARD": "Saint-Léonard", "ANJOU": "Anjou",
}


def borough_name(raw: str) -> str:
    return BOROUGH_NAMES.get(raw.strip().upper(), raw.strip().title())


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def street_key(street: str, orient: str = "") -> str:
    """'avenue du Mont-Royal Est  (MTL)' and 'MONT-ROYAL' + 'E' both become 'mont royal est'."""
    street = re.sub(r"\(.*?\)", " ", street)
    words = fold(street).split()
    while words and words[0] in STREET_TYPES:
        words = words[1:]
    words = [w for w in words if w not in PARTICLES]
    o = fold(orient)
    if o:
        words.append(ORIENT.get(o, o))
    return " ".join(words)


def civic(value: str) -> int | None:
    m = re.match(r"\s*(\d+)", value or "")
    return int(m.group(1)) if m else None


def _int(v) -> int | None:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def build(roll_csv: Path, taxes_csv: Path, db_path: Path) -> dict:
    """Join the roll and the latest tax bills into `properties`. Returns match stats."""
    taxes: dict[tuple[int, str], list[dict]] = defaultdict(list)
    with open(taxes_csv, encoding="utf-8") as f:
        for t in csv.DictReader(f):
            c = civic(t["civic"])
            if c is not None:
                taxes[(c, street_key(t["street"], t["orient"]))].append(t)

    # The roll's own borough code (NO_ARROND_ILE_CUM, e.g. REM12) maps to the tax data's borough name; learn the
    # mapping from addresses that exist in a single borough, then only match tax bills within the right borough.
    votes: dict[str, Counter] = defaultdict(Counter)
    with open(roll_csv, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            cands = taxes.get((civic(r["CIVIQUE_DEBUT"]), street_key(r["NOM_RUE"])), [])
            bs = {t["borough"] for t in cands}
            if len(bs) == 1:
                votes[r["NO_ARROND_ILE_CUM"]][bs.pop()] += 1
    code_borough = {code: c.most_common(1)[0][0] for code, c in votes.items() if c and c.most_common(1)[0][1] >= 200}

    db = sqlite3.connect(db_path)
    db.executescript("""
        DROP TABLE IF EXISTS properties;
        CREATE TABLE properties (
            id TEXT PRIMARY KEY, civic INTEGER, street TEXT, suite TEXT, borough TEXT, area_code TEXT,
            category TEXT, use TEXT, units INTEGER, floors INTEGER, year_built INTEGER,
            land_m2 REAL, building_m2 REAL, value INTEGER, tax REAL, tax_year INTEGER);
    """)
    stats = {"roll": 0, "matched": 0}
    rows = []
    with open(roll_csv, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            stats["roll"] += 1
            c = civic(r["CIVIQUE_DEBUT"])
            key = (c, street_key(r["NOM_RUE"]))
            area = re.search(r"\((.*?)\)", r["NOM_RUE"] or "")
            hit = None
            want = code_borough.get(r["NO_ARROND_ILE_CUM"])
            cands = [t for t in taxes.get(key, []) if t["borough"] == want] if want else []
            if r["CATEGORIE_UEF"] == "Condominium":
                suite = (r["SUITE_DEBUT"] or "").strip().lstrip("0")
                hit = next((t for t in cands if t["suite"].strip().lstrip("0") == suite and suite), None)
            elif len(cands) == 1 or (cands and all(not t["suite"].strip() for t in cands[:1])):
                whole = [t for t in cands if not t["suite"].strip()] or cands
                hit = max(whole, key=lambda t: float(t["value"] or 0))
            if hit:
                stats["matched"] += 1
            rows.append((
                r["ID_UEV"], c, " ".join(re.sub(r"\(.*?\)", "", r["NOM_RUE"]).split()), (r["SUITE_DEBUT"] or "").strip(),
                borough_name(hit["borough"]) if hit else None, area.group(1) if area else None,
                r["CATEGORIE_UEF"], r["LIBELLE_UTILISATION"], _int(r["NOMBRE_LOGEMENT"]), _int(r["ETAGE_HORS_SOL"]),
                _int(r["ANNEE_CONSTRUCTION"]), _int(r["SUPERFICIE_TERRAIN"]), _int(r["SUPERFICIE_BATIMENT"]),
                _int(hit["value"]) if hit else None, float(hit["tax"]) if hit else None, _int(hit["year"]) if hit else None,
            ))
    db.executemany("INSERT OR REPLACE INTO properties VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    db.execute("CREATE INDEX IF NOT EXISTS idx_addr ON properties(civic, street)")
    db.commit()
    db.close()
    return stats


def plex_type(units: int | None, category: str) -> str:
    if category == "Condominium":
        return "Condo"
    if not units:
        return "Other"
    return {1: "House", 2: "Duplex", 3: "Triplex", 4: "Fourplex", 5: "Fiveplex"}.get(units, "6+ units" if units >= 6 else "Other")


def borough_stats(db_path: Path) -> dict:
    """Median value per unit and effective tax rate by borough and building type."""
    db = sqlite3.connect(db_path)
    groups: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
    per_m2: dict[str, list[float]] = defaultdict(list)
    for borough, units, cat, value, tax, m2 in db.execute(
            "SELECT borough, units, category, value, tax, building_m2 FROM properties "
            "WHERE use = 'Logement' AND value > 50000 AND borough IS NOT NULL AND units >= 1"):
        t = plex_type(units, cat)
        if t != "Other":
            groups[(borough, t)].append((value / units, (tax or 0) / value))
        if t == "Condo" and m2 and 20 <= m2 <= 400:
            per_m2[borough].append(value / m2)
    db.close()
    out = {}
    for (b, t), vals in groups.items():
        if len(vals) < 15:
            continue
        per_unit = sorted(v for v, _ in vals)
        out.setdefault(b, {})[t] = {
            "count": len(vals),
            "median_value_per_unit": round(statistics.median(per_unit)),
            "p25_value_per_unit": round(per_unit[len(per_unit) // 4]),
            "p75_value_per_unit": round(per_unit[3 * len(per_unit) // 4]),
            "tax_rate": round(statistics.median(r for _, r in vals), 5),
        }
        if t == "Condo" and len(per_m2[b]) >= 15:
            out[b][t]["median_value_per_m2"] = round(statistics.median(per_m2[b]))
    return out


def find(db_path: Path, civic_no: int, street: str, suite: str = "") -> dict | None:
    """Look up one property by address (as typed in a listing)."""
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    key = street_key(street)
    rows = [dict(r) for r in db.execute("SELECT * FROM properties WHERE civic = ?", (civic_no,))]
    db.close()
    rows = [r for r in rows if street_key(r["street"]) == key]
    if suite:
        rows = [r for r in rows if r["suite"].lstrip("0") == suite.lstrip("0")] or rows
    rows.sort(key=lambda r: (r["value"] is None, -(r["units"] or 0)))
    return rows[0] if rows else None


def get(db_path: Path, prop_id: str) -> dict | None:
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    row = db.execute("SELECT * FROM properties WHERE id = ?", (prop_id,)).fetchone()
    db.close()
    return dict(row) if row else None
