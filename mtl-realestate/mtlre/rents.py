"""Local rents and vacancy from CMHC's Rental Market Survey (Montréal CMA tables, October 2025).

- Table 1.1.2: average rent by zone and bedroom type (all private apartments, occupied and vacant).
- Table 1.1.9: average rent of vacant units vs occupied units: what a new tenant pays.
- Table 1.1.1: vacancy rate by zone.
Zones follow CMHC's 18 Montreal-island zones; each address is assigned a zone from its borough, splitting
Côte-des-Neiges–NDG, Mercier–Hochelaga-Maisonneuve and Verdun (Île-des-Soeurs) by position.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

BEDS = ["0", "1", "2", "3"]  # studio, 1, 2, 3+


def _n(v):
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def parse(xlsx: Path) -> dict:
    import openpyxl
    wb = openpyxl.load_workbook(xlsx, read_only=True)
    zones: dict[str, dict] = {}

    def rows(sheet):
        for r in wb[sheet].iter_rows(values_only=True):
            if r and isinstance(r[0], str) and (r[0].startswith("Zone ") or r[0].startswith("Montréal Island")):
                m = re.match(r"Zone (\d+)", r[0])
                yield ("island" if not m else int(m.group(1))), r

    for z, r in rows("Table 1.1.2"):  # Oct-25 at columns 3, 7, 11, 15
        zones.setdefault(z, {})["rent"] = {b: _n(r[c]) for b, c in zip(BEDS, (3, 7, 11, 15))}
    for z, r in rows("Table 1.1.9"):  # vacant / occupied pairs at (1,3), (6,8), (11,13), (16,18)
        zones.setdefault(z, {})["vacant"] = {b: _n(r[c]) for b, c in zip(BEDS, (1, 6, 11, 16))}
        zones[z]["occupied"] = {b: _n(r[c]) for b, c in zip(BEDS, (3, 8, 13, 18))}
    for z, r in rows("Table 1.1.1"):  # Oct-25 vacancy; the 'Total' column is the last Oct-25 value in the row
        vals = [_n(x) for x in r[1:]]
        zones.setdefault(z, {})["vacancy_by_bed"] = {b: vals[c - 1] for b, c in zip(BEDS, (3, 8, 13, 18))}
        nums = [v for v in vals if v is not None]
        zones[z]["vacancy"] = nums[-1] if nums else None
    names = {}
    for z, r in rows("Table 1.1.2"):
        names[z] = r[0]
    return {"zones": {str(k): v for k, v in zones.items() if k == "island" or k <= 18}, "names": {str(k): v for k, v in names.items() if k == "island" or k <= 18},
            "source": "CMHC Rental Market Survey, Montréal CMA, October 2025"}


BOROUGH_ZONE = {
    "Ville-Marie": 1, "Le Sud-Ouest": 2, "Verdun": 2, "LaSalle": 3, "Outremont": 5, "Le Plateau-Mont-Royal": 6,
    "Villeray–Saint-Michel–Parc-Extension": 7, "Rosemont–La Petite-Patrie": 9, "Anjou": 10, "Saint-Léonard": 10, "Montréal-Nord": 11,
    "Ahuntsic-Cartierville": 12, "Saint-Laurent": 13, "Lachine": 14, "Pierrefonds-Roxboro": 16, "L'Île-Bizard–Sainte-Geneviève": 16,
    "Rivière-des-Prairies–Pointe-aux-Trembles": 18,
}


def zone_for(borough: str | None, lat: float | None, lon: float | None) -> int | None:
    if borough == "Côte-des-Neiges–Notre-Dame-de-Grâce":
        return 4 if (lon is not None and lon < -73.628) else 5
    if borough == "Mercier–Hochelaga-Maisonneuve":
        return 17 if (lon is not None and lon > -73.545) else 8
    if borough == "Verdun" and lat is not None and lat < 45.468 and lon is not None and lon > -73.56:
        return 1  # Île-des-Soeurs is grouped with downtown
    return BOROUGH_ZONE.get(borough or "")


def save(xlsx: Path, out: Path) -> dict:
    d = parse(xlsx)
    out.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    return {"zones": len(d["zones"]), "island_2br": d["zones"]["island"]["rent"]["2"], "island_2br_vacant": d["zones"]["island"]["vacant"]["2"],
            "island_vacancy": d["zones"]["island"]["vacancy"]}
