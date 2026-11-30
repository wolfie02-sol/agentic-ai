"""Montreal rules and default assumptions.

Everything here is a number someone should be able to check, so each one says
where it comes from. Values marked ASSUMPTION are reasonable starting points
that you should adjust to your own situation (your bank's rate, your insurer).
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Property transfer duties ("welcome tax"), City of Montreal.
# Source: montreal.ca, "Comment sont calculés les droits sur les mutations immobilières"
# (page updated 24 Nov 2026). Brackets: (upper bound of the slice, rate).
WELCOME_TAX = {
    2026: [(62_900, 0.005), (315_000, 0.01), (552_300, 0.015), (1_104_700, 0.02),
           (2_136_500, 0.025), (3_113_000, 0.035), (float("inf"), 0.04)],
    2027: [(64_400, 0.005), (322_600, 0.01), (552_300, 0.015), (1_104_700, 0.02),
           (2_136_500, 0.025), (3_113_000, 0.035), (float("inf"), 0.04)],
}
# Market value for the duty = roll value x comparative factor (same source).
COMPARATIVE_FACTOR = {2024: 1.10, 2025: 1.08, 2026: 1.00, 2027: 1.04}


def welcome_tax(base: float, year: int = 2027) -> float:
    """Duty on a purchase in Montreal for a taxable base (usually the price)."""
    years = sorted(WELCOME_TAX)
    brackets = WELCOME_TAX[max([y for y in years if y <= year], default=years[0])]
    owed, lower = 0.0, 0.0
    for upper, rate in brackets:
        if base <= lower:
            break
        owed += (min(base, upper) - lower) * rate
        lower = upper
    return round(owed, 2)


# Rent increases: Tribunal administratif du logement guideline for 2026, about 3.1%
# (new calculation method since 1 Jan 2026, based on the 3-year average Quebec CPI).
# Not a legal cap, but what a tenant can expect the TAL to accept.
TAL_GUIDELINE = 0.031

# Montreal rental vacancy rate, CMHC Rental Market Survey 2025: 2.9%.
VACANCY_RATE = 0.029

# Market rent by bedroom count, Montreal CMA.
# Two bedrooms: $1,346/month average for a purpose-built apartment (CMHC 2025, via CTV News).
# Other sizes are ASSUMPTION ratios to the two-bedroom figure until CMHC's own tables are loaded.
MARKET_RENT = {0: 1_010, 1: 1_160, 2: 1_346, 3: 1_650, 4: 1_900}
# Asking rents for vacant units run well above CMHC averages (which include long-time tenants).
# ASSUMPTION: a vacant unit re-rents about 25% above the average.
NEW_LEASE_PREMIUM = 0.25


@dataclass
class Assumptions:
    """Financing and operating assumptions. All of these are ASSUMPTIONS: change them to yours."""
    mortgage_rate: float = 0.0459  # 5-year fixed, typical late-2026 investor rate
    amortization_years: int = 25
    down_payment: float = 0.20  # rental property not lived in by the owner
    down_payment_owner_occupied: float = 0.05  # 1-4 unit plex where you live in one unit (insured)
    school_tax_rate: float = 0.0010  # Quebec school tax, about 0.1% of value
    insurance_per_unit: float = 900.0  # per year
    maintenance_pct: float = 0.05  # of gross rent
    management_pct: float = 0.0  # 0 if you manage it yourself; ~5% with a manager
    vacancy: float = VACANCY_RATE
    closing_costs_pct: float = 0.015  # notary, inspection, etc. on top of the welcome tax
    purchase_year: int = 2027
    extra: dict = field(default_factory=dict)


def monthly_payment(principal: float, annual_rate: float, years: int) -> float:
    """Canadian fixed-rate mortgage: interest compounded semi-annually, paid monthly."""
    if principal <= 0:
        return 0.0
    r = (1 + annual_rate / 2) ** (1 / 6) - 1
    n = years * 12
    return principal * r / (1 - (1 + r) ** -n)


# Condo fees, Montreal. ASSUMPTION: a rough guide from typical listings, not a published statistic.
# Per square foot of the unit, per month.
CONDO_FEE_TYPICAL = (0.25, 0.45)
CONDO_FEE_HIGH = 0.55
CONDO_FEE_LOW = 0.18
SQFT_PER_M2 = 10.7639

# Mortgage default insurance for owner-occupied purchases with under 20% down (CMHC premium schedule).
# Minimum down payment: 5% of the first $500,000, 10% of the rest up to $1.5M; 20% at $1.5M and up.
CMHC_PREMIUM = [(0.10, 0.04), (0.15, 0.031), (0.20, 0.028)]  # (down payment below, premium on the loan)
OWNER_INSURANCE_CONDO = 35.0  # $/month, contents and improvements for a condo owner. ASSUMPTION.


def min_down_payment(price: float) -> float:
    if price >= 1_500_000:
        return price * 0.20
    return min(price, 500_000) * 0.05 + max(0, price - 500_000) * 0.10


def cmhc_premium(down_pct: float) -> float:
    for below, rate in CMHC_PREMIUM:
        if down_pct < below:
            return rate
    return 0.0


# ---- Local rents and vacancy: CMHC Rental Market Survey, Montreal zones, October 2025 (data/rents.json, see rents.py)
_RENTS = None


def _rents() -> dict:
    global _RENTS
    if _RENTS is None:
        import json
        from pathlib import Path
        p = Path(__file__).resolve().parent.parent / "data" / "rents.json"
        _RENTS = json.loads(p.read_text()) if p.exists() else {"zones": {}}
    return _RENTS


def local_rent(zone, bedrooms: int) -> tuple[float, float, str]:
    """(average rent, rent a new tenant pays, source label) for a bedroom count in a CMHC zone."""
    R = _rents()["zones"]
    b = str(max(0, min(int(bedrooms), 3)))
    isl = R.get("island")
    if not isl:
        avg = MARKET_RENT.get(min(int(bedrooms), 4), MARKET_RENT[2])
        return avg, avg * (1 + NEW_LEASE_PREMIUM), "city-wide assumption"
    z = R.get(str(zone)) if zone else None
    avg = (z or {}).get("rent", {}).get(b)
    label = f"CMHC zone {zone}" if z else "CMHC, Montreal island"
    if avg is None:
        ratios = [z["rent"][k] / isl["rent"][k] for k in z["rent"] if z["rent"][k] and isl["rent"].get(k)] if z else []
        avg = (isl["rent"].get(b) or 1361) * (sum(ratios) / len(ratios) if ratios else 1)
    new = (z or {}).get("vacant", {}).get(b)
    if new is None or new < avg:
        v, o = isl["vacant"].get(b), isl["occupied"].get(b)
        new = avg * (v / o if v and o else 1 + NEW_LEASE_PREMIUM)
    return round(avg), round(new), label


def local_vacancy(zone) -> float:
    R = _rents()["zones"]
    z = R.get(str(zone)) if zone else None
    v = (z or {}).get("vacancy") or (R.get("island") or {}).get("vacancy")
    return v / 100 if v is not None else VACANCY_RATE
