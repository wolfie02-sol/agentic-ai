"""The analysis team. Each agent looks at one side of a listing and writes its findings;
the Orchestrator runs them in order and turns the results into a score.

They are rule-based today. Each has one `run(ctx)` method, so any of them can later be
swapped for a Claude-powered version (e.g. reading descriptions and photos) without
touching the others.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import market
from .rules import (MARKET_RENT, NEW_LEASE_PREMIUM, TAL_GUIDELINE, COMPARATIVE_FACTOR, Assumptions,
                    monthly_payment, welcome_tax)


@dataclass
class Context:
    """Everything known about one listing, filled in agent by agent."""
    listing: dict
    assumptions: Assumptions
    db_path: Path | None = None
    boroughs: dict = field(default_factory=dict)
    roll: dict | None = None  # the matching property in the city's roll, if found
    numbers: dict = field(default_factory=dict)
    pros: list = field(default_factory=list)
    cons: list = field(default_factory=list)  # (severity 1-3, text)
    notes: list = field(default_factory=list)


def money(v: float) -> str:
    return f"${v:,.0f}"


# ----- 1. Listing reader -------------------------------------------------------------------------

ROOMS_RE = re.compile(r"(\d+)\s*(?:x\s*)?(\d)\s*(?:½|1/2|\.5)", re.I)


def rooms_to_bedrooms(rooms: float) -> int:
    """Quebec counts rooms: a 3½ has 1 bedroom, a 4½ has 2, a 5½ has 3."""
    return max(0, int(round(rooms - 2.5)))


def parse_amount(text: str) -> float | None:
    m = re.search(r"(\d[\d\s  ,]*\d|\d)(?:[.,]\d{2})?\s*\$|\$\s*(\d[\d,]*)", text)
    if not m:
        return None
    raw = (m.group(1) or m.group(2) or "")
    return float(re.sub(r"[^\d]", "", raw)) if raw else None


class ListingReader:
    """Turns a listing (fields, or text pasted from Centris) into clean numbers."""
    name = "Listing reader"

    FIELDS = {
        "price": [r"prix demand[ée]", r"asking price", r"^prix", r"price"],
        "gross_income": [r"revenus? bruts? potentiels?", r"potential gross revenue", r"gross revenue"],
        "tax_municipal": [r"taxes? municipales?", r"municipal tax", r"^municipales?\s*\(\d{4}\)", r"^municipal\s*\(\d{4}\)"],
        "tax_school": [r"taxes? scolaires?", r"school tax", r"^scolaires?\s*\(\d{4}\)", r"^school\s*\(\d{4}\)"],
        "year_built": [r"ann[ée]e de construction", r"year built"],
    }

    def parse_text(self, text: str) -> dict:
        out: dict = {}
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        for i, line in enumerate(lines):
            low = line.lower()
            for key, pats in self.FIELDS.items():
                if key in out or not any(re.search(p, low) for p in pats):
                    continue
                window = " ".join(lines[i:i + 2])
                if key == "year_built":
                    y = re.search(r"(1[89]\d\d|20\d\d)", window)
                    if y:
                        out[key] = int(y.group(1))
                else:
                    v = parse_amount(window)
                    if v:
                        out[key] = v
        units = []
        for m in ROOMS_RE.finditer(text):
            count, rooms = int(m.group(1)), int(m.group(2)) + 0.5
            if 1 <= count <= 30 and 1 <= rooms <= 9:
                units += [{"bedrooms": rooms_to_bedrooms(rooms), "rent": None} for _ in range(count)]
        if units:
            out["units"] = units
        return out

    def run(self, ctx: Context) -> None:
        L = ctx.listing
        if L.get("text"):
            for k, v in self.parse_text(L["text"]).items():
                L.setdefault(k, v)
        units = L.get("units") or []
        if not units and L.get("unit_count"):
            units = [{"bedrooms": 2, "rent": None} for _ in range(int(L["unit_count"]))]
            ctx.notes.append("Unit sizes not given; assumed 2 bedrooms each.")
        L["units"] = units
        if ctx.db_path and L.get("roll_id"):
            ctx.roll = market.get(ctx.db_path, L["roll_id"])
        elif ctx.db_path and L.get("civic") and L.get("street"):
            ctx.roll = market.find(ctx.db_path, int(L["civic"]), L["street"], L.get("suite", ""))
        if ctx.roll:
            L.setdefault("year_built", ctx.roll.get("year_built"))
            L.setdefault("borough", ctx.roll.get("borough"))
            if not L.get("tax_municipal") and ctx.roll.get("tax"):
                L["tax_municipal"] = ctx.roll["tax"]
        ctx.numbers["units"] = len(units)
        ctx.numbers["price"] = float(L.get("price") or 0)


# ----- 2. Revenue analyst ------------------------------------------------------------------------

class RevenueAnalyst:
    """Current rents, what they can legally become next year, and what the market pays."""
    name = "Revenue analyst"

    def run(self, ctx: Context) -> None:
        units = ctx.listing["units"]
        stated = ctx.listing.get("gross_income")
        rents_known = any(u.get("rent") for u in units)
        current = 0.0
        market_total = 0.0
        vacant = 0
        below = 0
        vacant_rent = 0.0
        for u in units:
            mkt = MARKET_RENT.get(min(int(u.get("bedrooms", 2)), 4), MARKET_RENT[2])
            market_total += mkt * (1 + NEW_LEASE_PREMIUM)
            rent = u.get("rent")
            if rent:
                current += float(rent)
                if rent < mkt * 0.8:
                    below += 1
            elif not (stated and not rents_known):
                vacant += 1
                vacant_rent += mkt * (1 + NEW_LEASE_PREMIUM)
                current += mkt * (1 + NEW_LEASE_PREMIUM)  # a vacant unit re-rents at today's asking rents
        if stated and not rents_known:
            current = stated / 12
            ctx.notes.append("Rents taken from the listing's stated gross income.")
        n = ctx.numbers
        n["rent_month"] = round(current)
        n["gross_year"] = round(current * 12)
        n["gross_next_year"] = round(current * 12 * (1 + TAL_GUIDELINE))
        n["market_gross_year"] = round(market_total * 12)
        n["rent_upside_pct"] = round((market_total / current - 1) * 100, 1) if current else None
        if vacant:
            ctx.pros.append(f"{vacant} vacant unit{'s' if vacant > 1 else ''}: you set the rent (about {money(vacant_rent / vacant)}/month at today's asking rents)")
        if below and n["rent_upside_pct"] and n["rent_upside_pct"] > 15:
            ctx.pros.append(f"Rents are about {n['rent_upside_pct']:.0f}% below market: upside as tenants leave")
            ctx.notes.append(f"Rents can't jump to market with current tenants: the TAL guideline for 2026 is about {TAL_GUIDELINE:.1%} a year.")


# ----- 3. Cost and cash-flow analyst -------------------------------------------------------------

class CostAnalyst:
    """Purchase costs, financing and the yearly numbers investors compare."""
    name = "Cash-flow analyst"

    @staticmethod
    def condo_fees(listing: dict) -> float:
        if listing.get("condo_fees"):
            return float(listing["condo_fees"])
        text = " ".join(str(listing.get(k) or "") for k in ("description", "text"))
        m = re.search(r"(?:frais de (?:condo|copropri[ée]t[ée])|condo(?:minium)? fees)[^\d]{0,20}(\d[\d\s,]*)", text, re.I)
        return float(re.sub(r"[^\d]", "", m.group(1))) if m else 0.0

    def run(self, ctx: Context) -> None:
        a = ctx.assumptions
        n = ctx.numbers
        price = n["price"]
        units = max(n["units"], 1)
        gross = n["gross_year"]
        roll_value = (ctx.roll or {}).get("value")
        base = max(price, (roll_value or 0) * COMPARATIVE_FACTOR.get(a.purchase_year, 1.0))
        n["welcome_tax"] = welcome_tax(base, a.purchase_year)
        n["closing_costs"] = round(price * a.closing_costs_pct)
        n["down_payment"] = round(price * a.down_payment)
        n["cash_needed"] = n["down_payment"] + n["welcome_tax"] + n["closing_costs"]
        loan = price - n["down_payment"]
        n["mortgage_month"] = round(monthly_payment(loan, a.mortgage_rate, a.amortization_years))
        tax_muni = float(ctx.listing.get("tax_municipal") or 0)
        if not tax_muni:
            rate = ctx.boroughs.get(ctx.listing.get("borough") or "", {}).get(market.plex_type(units, ""), {}).get("tax_rate", 0.0085)
            tax_muni = (roll_value or price) * rate
            ctx.notes.append("Municipal tax estimated from the borough's average rate.")
        tax_school = float(ctx.listing.get("tax_school") or (roll_value or price) * a.school_tax_rate)
        fees = self.condo_fees(ctx.listing)
        expenses = {
            "Condo fees": fees * 12,
            "Vacancy": gross * a.vacancy,
            "Municipal tax": tax_muni,
            "School tax": tax_school,
            "Insurance": a.insurance_per_unit * units,
            "Maintenance": gross * a.maintenance_pct,
            "Management": gross * a.management_pct,
        }
        n["expenses"] = {k: round(v) for k, v in expenses.items() if v}
        noi = gross - sum(expenses.values())
        debt = n["mortgage_month"] * 12
        n["noi"] = round(noi)
        n["cash_flow_month"] = round((noi - debt) / 12)
        n["cap_rate"] = round(noi / price * 100, 2) if price else None
        n["cash_on_cash"] = round((noi - debt) / n["cash_needed"] * 100, 2) if n["cash_needed"] else None
        n["dscr"] = round(noi / debt, 2) if debt else None
        n["grm"] = round(price / gross, 1) if gross else None
        n["price_per_unit"] = round(price / units)
        if n["cap_rate"] and n["cap_rate"] >= 5.5:
            ctx.pros.append(f"Strong cap rate: {n['cap_rate']}% (Montreal plexes often trade around 4-5%)")
        elif n["cap_rate"] is not None and n["cap_rate"] < 3.5:
            ctx.cons.append((2, f"Low cap rate: {n['cap_rate']}%, the rents don't support the price"))
        if n["cash_flow_month"] > 0:
            ctx.pros.append(f"Pays for itself: about {money(n['cash_flow_month'])}/month after the mortgage")
        else:
            sev = 1 if n["cash_flow_month"] > -300 else 2 if n["cash_flow_month"] > -1200 else 3
            ctx.cons.append((sev,
                             f"Costs you about {money(-n['cash_flow_month'])}/month after the mortgage with {a.down_payment:.0%} down"))
        if n["dscr"] is not None and n["dscr"] < 1.1:
            ctx.notes.append(f"Debt coverage {n['dscr']}: lenders usually want 1.1 to 1.2 or more for rental income.")


# ----- 4. Risk inspector -------------------------------------------------------------------------

RED_FLAGS = [
    (3, r"sans garantie l[ée]gale|without (?:a )?legal warranty|aux risques et p[ée]rils", "Sold without legal warranty: you take on any hidden defects"),
    (3, r"pyrite|pyrrhotite", "Pyrite mentioned: can lift and crack foundations and slabs; very costly"),
    (3, r"vermiculite|amiante|asbestos", "Possible asbestos or vermiculite: needs testing, costly to remove"),
    (2, r"fissur|crack|(?:probl[eè]mes?|travaux) (?:de |à la |a la )?fondation|fondation [àa] refaire|foundation (?:issue|problem|repair|work)", "Foundation or cracks mentioned: get a structural inspection"),
    (2, r"infiltration|d[ée]g[âa]ts? d'eau|water damage|moisissure|mou?ld", "Water infiltration or mould mentioned"),
    (2, r"fil(?:age)? (?:d')?alumini?um|aluminum wiring|knob|fusibles|fuses", "Old wiring (aluminum, knob-and-tube or fuses): insurers may refuse or charge more"),
    (2, r"r[ée]servoir (?:d'|à )?(?:huile|mazout)|oil tank", "Oil tank mentioned: insurers and lenders often require removal"),
    (2, r"toiture [àa] refaire|roof (?:needs|to be) replac", "Roof needs replacing"),
    (2, r"zone inondable|flood zone|inondation", "Flood zone or flooding mentioned"),
    (1, r"succession|estate sale|reprise de finance|power of sale|contr[ôo]le de justice", "Estate or bank sale: often sold as-is, but can be priced to move"),
    (1, r"[àa] r[ée]nover|to renovate|handyman|bricoleur", "Needs renovation: budget for it, but it can also be the opportunity"),
    (1, r"locataires? (?:depuis|since) \d+ ans|long[- ]term tenants?", "Long-term tenants: stable, but rents are usually far below market"),
]


class RiskInspector:
    """Reads the description and checks the building's record for warning signs."""
    name = "Risk inspector"

    def run(self, ctx: Context) -> None:
        text = " ".join(str(ctx.listing.get(k) or "") for k in ("description", "text", "inclusions", "exclusions"))
        for severity, pattern, message in RED_FLAGS:
            if re.search(pattern, text, re.I):
                ctx.cons.append((severity, message))
        year = ctx.listing.get("year_built")
        if year and year < 1940:
            ctx.cons.append((1, f"Built in {year}: check the plumbing for lead service lines (common in Montreal before 1970), the wiring and the insulation"))
        elif year and year < 1970:
            ctx.cons.append((1, f"Built in {year}: check for a lead water service line (Montreal is replacing them) and older wiring"))
        roll = ctx.roll
        units = ctx.numbers["units"]
        if roll and roll.get("units") and units > roll["units"]:
            ctx.cons.append((3, f"The listing has {units} units but the city's roll records {roll['units']}: an extra unit may not be legal"))
        if roll and roll.get("value") and ctx.numbers["price"]:
            ratio = ctx.numbers["price"] / roll["value"]
            ctx.numbers["price_to_city_value"] = round(ratio, 2)
            if ratio <= 1.0:
                ctx.pros.append(f"Asking price is at or below the city's valuation ({money(roll['value'])}): rare in Montreal")
            elif ratio >= 1.6:
                ctx.cons.append((1, f"Asking price is {ratio:.1f}x the city's valuation ({money(roll['value'])})"))
        elif not roll:
            ctx.notes.append("Couldn't find this address in the city's roll, so valuation and legal-unit checks were skipped.")


# ----- 5. Neighbourhood analyst ------------------------------------------------------------------

class NeighbourhoodAnalyst:
    """Compares the price per unit with similar buildings in the same borough."""
    name = "Neighbourhood analyst"

    def run(self, ctx: Context) -> None:
        borough = ctx.listing.get("borough")
        units = ctx.numbers["units"]
        kind = "Condo" if ctx.listing.get("type") == "Condo" else market.plex_type(units, "")
        stats = ctx.boroughs.get(borough or "", {}).get(kind)
        if not stats or not ctx.numbers["price"]:
            return
        ppu = ctx.numbers["price"] / max(units, 1)
        # The roll lags the market, so compare against roll value x the purchase-year factor.
        factor = COMPARATIVE_FACTOR.get(ctx.assumptions.purchase_year, 1.0)
        median = stats["median_value_per_unit"] * factor
        ctx.numbers["borough_median_per_unit"] = round(median)
        ctx.numbers["vs_borough_pct"] = round((ppu / median - 1) * 100, 1)
        if ppu <= stats["p25_value_per_unit"] * factor * 1.15:
            ctx.pros.append(f"Cheap for {borough}: {money(ppu)} per unit vs a typical {money(median)} for a {kind.lower()} there")
        elif ppu >= stats["p75_value_per_unit"] * factor * 1.4:
            ctx.cons.append((1, f"Expensive for {borough}: {money(ppu)} per unit vs a typical {money(median)}"))


# ----- Orchestrator ------------------------------------------------------------------------------

TEAM = [ListingReader(), RevenueAnalyst(), CostAnalyst(), RiskInspector(), NeighbourhoodAnalyst()]


def score(ctx: Context) -> int:
    """0-100: returns and price first, then risk. A starting point for sorting, not a verdict."""
    n = ctx.numbers
    s = 50.0
    if n.get("cap_rate") is not None:
        s += max(-20, min(20, (n["cap_rate"] - 4.5) * 8))
    if n.get("cash_flow_month") is not None:
        s += max(-15, min(15, n["cash_flow_month"] / 60))
    if n.get("vs_borough_pct") is not None:
        s += max(-10, min(10, -n["vs_borough_pct"] / 3))
    if n.get("rent_upside_pct"):
        s += max(0, min(8, n["rent_upside_pct"] / 5))
    s -= sum({1: 2, 2: 6, 3: 14}[sev] for sev, _ in ctx.cons)
    return int(max(0, min(100, round(s))))


def analyse(listing: dict, assumptions: Assumptions | None = None, db_path: Path | None = None,
            boroughs: dict | None = None) -> dict:
    ctx = Context(listing=dict(listing), assumptions=assumptions or Assumptions(), db_path=db_path,
                  boroughs=boroughs or {})
    for agent in TEAM:
        agent.run(ctx)
    ctx.cons.sort(key=lambda c: -c[0])
    return {
        "listing": {k: v for k, v in ctx.listing.items() if k != "text"},
        "roll": ctx.roll,
        "numbers": ctx.numbers,
        "pros": ctx.pros,
        "cons": [{"severity": s, "text": t} for s, t in ctx.cons],
        "notes": ctx.notes,
        "score": score(ctx),
    }
