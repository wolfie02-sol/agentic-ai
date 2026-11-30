"""Builds the website: one self-contained HTML page with the analysed listings,
the borough market view and the assumptions behind every number."""

from __future__ import annotations

import json
import time
from pathlib import Path

from .agents import CONDO_FLAGS, RED_FLAGS, WORK_WORDS, analyse
from .market import ORIENT, PARTICLES, STREET_TYPES
from .rules import (CMHC_PREMIUM, CONDO_FEE_HIGH, CONDO_FEE_LOW, CONDO_FEE_TYPICAL, OWNER_INSURANCE_CONDO, SQFT_PER_M2)
from .rules import COMPARATIVE_FACTOR, MARKET_RENT, NEW_LEASE_PREMIUM, TAL_GUIDELINE, VACANCY_RATE, WELCOME_TAX, Assumptions

ROOT = Path(__file__).resolve().parent.parent


def build(listing_files: list[Path], out: Path, db_path: Path, boroughs_path: Path) -> dict:
    boroughs = json.loads(boroughs_path.read_text())
    db_path = db_path if db_path and db_path.exists() else None
    a = Assumptions()
    results = []
    for f in listing_files:
        for listing in json.loads(f.read_text()):
            r = analyse(listing, a, db_path, boroughs)
            if r["roll"]:  # keep what the page needs, never the street address of an example
                r["roll"] = {k: r["roll"].get(k) for k in ("units", "floors", "year_built", "value", "tax", "tax_year", "borough", "building_m2", "land_m2")}
            r["listing"] = {k: v for k, v in r["listing"].items() if k not in ("roll_id", "address", "civic", "street", "text")}
            rec = r.pop("records", None) or {}
            if listing.get("example") and rec.get("n"):  # real buildings: keep distances, drop the names of nearby places
                rec["n"] = [None if i % 2 == 0 else v for i, v in enumerate(rec["n"])]
            r["rec"] = rec
            results.append(r)
    results.sort(key=lambda r: -r["score"])
    data = {
        "built": time.strftime("%Y-%m-%d"),
        "listings": results,
        "boroughs": boroughs,
        "rules": {  # the browser runs the same agents on pasted listings
            "market_rent": MARKET_RENT, "premium": NEW_LEASE_PREMIUM, "tal": TAL_GUIDELINE, "vacancy": a.vacancy,
            "welcome": [[u if u != float("inf") else 1e15, r] for u, r in WELCOME_TAX[max(y for y in WELCOME_TAX if y <= a.purchase_year)]],
            "factor": COMPARATIVE_FACTOR.get(a.purchase_year, 1.0), "school": a.school_tax_rate, "insurance": a.insurance_per_unit,
            "maintenance": a.maintenance_pct, "management": a.management_pct, "closing": a.closing_costs_pct,
            "flags": [[sev, pat, msg] for sev, pat, msg in RED_FLAGS],
            "condo_flags": [[sev, pat, msg] for sev, pat, msg in CONDO_FLAGS],
            "work_words": [[k, rx] for k, rx in WORK_WORDS],
            "fee_typical": CONDO_FEE_TYPICAL, "fee_high": CONDO_FEE_HIGH, "fee_low": CONDO_FEE_LOW, "sqft": SQFT_PER_M2,
            "cmhc": CMHC_PREMIUM, "owner_ins": OWNER_INSURANCE_CONDO,
            "rents": json.loads((ROOT / "data" / "rents.json").read_text()) if (ROOT / "data" / "rents.json").exists() else None,
            "stations": json.loads((ROOT / "data" / "stations.json").read_text()) if (ROOT / "data" / "stations.json").exists() else None,
            "street_types": sorted(STREET_TYPES), "particles": sorted(PARTICLES), "orient": ORIENT,
        },
        "finance": {"rate": a.mortgage_rate, "down": a.down_payment, "amort": a.amortization_years},
        "assumptions": {
            "Mortgage rate": f"{a.mortgage_rate:.2%} fixed, {a.amortization_years}-year amortization",
            "Down payment": f"{a.down_payment:.0%} (rental you don't live in)",
            "Vacancy": f"{VACANCY_RATE:.1%}, Montreal rental vacancy (CMHC, 2025)",
            "Rent increases": f"{TAL_GUIDELINE:.1%} a year for current tenants (TAL 2026 guideline)",
            "New-lease rents": f"CMHC average + {NEW_LEASE_PREMIUM:.0%} (2-bedroom: ${MARKET_RENT[2] * (1 + NEW_LEASE_PREMIUM):,.0f})",
            "Welcome tax": f"City of Montreal brackets for {max(WELCOME_TAX)} (0.5% to 4%)",
            "School tax": f"{a.school_tax_rate:.2%} of value unless the listing says",
            "Insurance": f"${a.insurance_per_unit:,.0f} per unit per year",
            "Maintenance": f"{a.maintenance_pct:.0%} of rent",
            "Closing costs": f"{a.closing_costs_pct:.1%} of price (notary, inspection)",
        },
    }
    i18n = Path(__file__).with_name("i18n_fr.json")
    if i18n.exists():
        data["i18n"] = json.loads(i18n.read_text())
    html = TEMPLATE.replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html)
    return {"listings": len(results), "bytes": len(html)}


TEMPLATE = (Path(__file__).with_name("template.html")).read_text()
