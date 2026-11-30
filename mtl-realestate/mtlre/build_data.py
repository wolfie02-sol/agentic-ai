"""Download Montreal's open data and build data/market.sqlite and data/boroughs.json.

    python -m mtlre.build_data          # ~3 GB download, 10-20 minutes

The city's server refuses requests without a browser User-Agent, so every
request sends one. Tax files are streamed: only each account's latest year is kept.
"""

from __future__ import annotations

import csv
import io
import json
import shutil
import sys
import urllib.request
from pathlib import Path

from . import market

DATA = Path(__file__).resolve().parent.parent / "data"
UA = {"User-Agent": "Mozilla/5.0 (compatible; mtl-plex-finder)"}


def _open(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=600)


def download_roll(dest: Path) -> None:
    with _open(market.ROLL_URL) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)


def download_taxes(dest: Path) -> None:
    """One row per tax account for the latest year (taxable value, total tax), plus every year's value in taxes_history.csv."""
    meta = json.load(_open(market.TAX_DATASET))
    hist_f = open(dest.with_name("taxes_history.csv"), "w", newline="", encoding="utf-8")
    hist = csv.writer(hist_f)
    hist.writerow(["borough", "account", "civic", "street", "orient", "suite", "values"])
    with open(dest, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["borough", "year", "account", "civic", "civic2", "street_type", "street", "orient", "suite", "value", "tax"])
        for res in meta["result"]["resources"]:
            if not res["url"].lower().endswith(".csv"):
                continue
            acc: dict[str, dict] = {}
            with _open(res["url"]) as resp:
                for row in csv.DictReader(io.TextIOWrapper(resp, encoding="utf-8-sig", errors="replace")):
                    try:
                        y = int(row["ANNEE_EXERCICE"])
                        v = float(row["VAL_IMPOSABLE"] or 0)
                        m = float(row["MONTANT_DETAIL"] or 0)
                    except (KeyError, ValueError):
                        continue
                    a = acc.get(row["NO_COMPTE"])
                    if a is None:
                        a = acc[row["NO_COMPTE"]] = {"year": y, "value": 0.0, "tax": 0.0, "row": row, "hist": {}}
                    a["hist"][y] = max(a["hist"].get(y, 0), v)
                    if y > a["year"]:
                        a.update(year=y, value=0.0, tax=0.0, row=row)
                    if y == a["year"]:
                        a["value"] = max(a["value"], v)
                        a["tax"] += m
            if not acc:
                continue
            for k, a in acc.items():
                x = a["row"]
                hist.writerow([x["NOM_ARRONDISSEMENT"], k, x["AD_EMPLAC_CIV1"].strip(), x["AD_EMPLAC_RUE"].strip(), x["AD_EMPLAC_ORIENT"].strip(),
                               x["AD_EMPLAC_SUITE1"].strip(), json.dumps({str(y): round(v) for y, v in sorted(a["hist"].items())})])
            latest = max(a["year"] for a in acc.values())
            for k, a in acc.items():
                if a["year"] == latest:
                    x = a["row"]
                    out.writerow([x["NOM_ARRONDISSEMENT"], latest, k, x["AD_EMPLAC_CIV1"].strip(), x["AD_EMPLAC_CIV2"].strip(),
                                  x["AD_EMPLAC_GENER"].strip(), x["AD_EMPLAC_RUE"].strip(), x["AD_EMPLAC_ORIENT"].strip(),
                                  x["AD_EMPLAC_SUITE1"].strip(), round(a["value"]), round(a["tax"], 2)])
            print(f"  {res['name']}: {latest}, {sum(a['year'] == latest for a in acc.values()):,} accounts", flush=True)


OPEN_DATA = {  # CKAN package -> file name; each is the dataset's CSV or JSON resource
    "permis-construction": ("permits.csv", "CSV"),
    "depistage-entrees-service-plomb": ("lead.csv", "CSV"),
    "etablissements-alimentaires": ("food.csv", "CSV"),
    "stationnement-sur-rue-signalisation-courant": ("parking_signs.csv", "CSV"),
    "grands-parcs-parcs-d-arrondissements-et-espaces-publics": ("parks.json", "JSON"),
    "limites-administratives-agglomeration": ("limits.geojson", "GeoJSON"),
    "geobase": ("geobase.geojson", "GeoJSON"),
}
OTHER = {"stm_gtfs.zip": "https://www.stm.info/sites/default/files/gtfs/gtfs_stm.zip",
         "bixi.json": "https://gbfs.velobixi.com/gbfs/en/station_information.json"}


def download_open_data(raw: Path) -> None:
    for package, (name, fmt) in OPEN_DATA.items():
        dest = raw / name
        if dest.exists():
            continue
        meta = json.load(_open(f"https://donnees.montreal.ca/api/3/action/package_show?id={package}"))
        res = [r for r in meta["result"]["resources"] if r.get("format") == fmt]
        if package == "limites-administratives-agglomeration":
            res = [r for r in res if "nad83" not in r["url"]] or res
        print(f"Downloading {package}…", flush=True)
        with _open(res[0]["url"]) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
    for name, url in OTHER.items():
        if not (raw / name).exists():
            with _open(url) as r, open(raw / name, "wb") as f:
                shutil.copyfileobj(r, f)


def build_site_data(raw: Path, site: Path) -> None:
    """Permits, lead tests, nearby places and parking for every address; then the files the site fetches."""
    from . import export, mapdata, places, records, signals
    db = DATA / "market.sqlite"
    print(records.build(db, raw / "permits.csv", raw / "lead.csv", raw / "stm_gtfs.zip"))
    print(places.build(db, raw / "food.csv", raw / "parks.json", raw / "bixi.json", raw / "parking_signs.csv", raw / "stm_gtfs.zip", raw / "geobase.geojson"))
    # valuation growth between the last (fully phased-in) years of the 2020 and 2023 rolls
    print(signals.build(db, raw / "taxes_history.csv", ("2022", "2025")))
    print(export.export(db, site))
    print(mapdata.export(site, raw / "limits.geojson", raw / "stm_gtfs.zip", raw / "food.csv", raw / "parks.json", raw / "bixi.json",
                         raw / "parking_signs.csv", raw / "geobase.geojson"))
    # borough scorecards go into boroughs.json so the page and the agents can use them
    cards = json.loads((site / "search" / "meta.json").read_text())["scorecards"]
    b = json.loads((DATA / "boroughs.json").read_text())
    for k, v in cards.items():
        if k in b:
            b[k]["signals"] = v
    (DATA / "boroughs.json").write_text(json.dumps(b, ensure_ascii=False, indent=1))


def main() -> None:
    raw = DATA / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    roll, taxes = raw / "roll.csv", raw / "taxes_latest.csv"
    if not roll.exists():
        print("Downloading the assessment roll…", flush=True)
        download_roll(roll)
    if not taxes.exists():
        print("Downloading tax bills by borough…", flush=True)
        download_taxes(taxes)
    stats = market.build(roll, taxes, DATA / "market.sqlite")
    print(f"Joined {stats['matched']:,} of {stats['roll']:,} roll units to a tax bill")
    (DATA / "boroughs.json").write_text(json.dumps(market.borough_stats(DATA / "market.sqlite"), ensure_ascii=False, indent=1))
    print("Wrote data/market.sqlite and data/boroughs.json")
    download_open_data(raw)
    build_site_data(raw, DATA.parent / "site")
    print("Wrote site/addr, site/search and site/map")


if __name__ == "__main__":
    sys.exit(main())
