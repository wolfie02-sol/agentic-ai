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
    """One row per tax account for the latest year: taxable value and total tax."""
    meta = json.load(_open(market.TAX_DATASET))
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
                    if a is None or y > a["year"]:
                        a = acc[row["NO_COMPTE"]] = {"year": y, "value": 0.0, "tax": 0.0, "row": row}
                    if y == a["year"]:
                        a["value"] = max(a["value"], v)
                        a["tax"] += m
            if not acc:
                continue
            latest = max(a["year"] for a in acc.values())
            for k, a in acc.items():
                if a["year"] == latest:
                    x = a["row"]
                    out.writerow([x["NOM_ARRONDISSEMENT"], latest, k, x["AD_EMPLAC_CIV1"].strip(), x["AD_EMPLAC_CIV2"].strip(),
                                  x["AD_EMPLAC_GENER"].strip(), x["AD_EMPLAC_RUE"].strip(), x["AD_EMPLAC_ORIENT"].strip(),
                                  x["AD_EMPLAC_SUITE1"].strip(), round(a["value"]), round(a["tax"], 2)])
            print(f"  {res['name']}: {latest}, {sum(a['year'] == latest for a in acc.values()):,} accounts", flush=True)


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


if __name__ == "__main__":
    sys.exit(main())
