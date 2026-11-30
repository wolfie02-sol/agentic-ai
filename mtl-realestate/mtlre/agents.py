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

from . import export, market
from .rents import zone_for
from .rules import local_rent, local_vacancy
from .rules import (CONDO_FEE_HIGH, CONDO_FEE_LOW, CONDO_FEE_TYPICAL, MARKET_RENT, NEW_LEASE_PREMIUM, SQFT_PER_M2, TAL_GUIDELINE,
                    COMPARATIVE_FACTOR, Assumptions, monthly_payment, welcome_tax)


@dataclass
class Context:
    """Everything known about one listing, filled in agent by agent."""
    listing: dict
    assumptions: Assumptions
    db_path: Path | None = None
    boroughs: dict = field(default_factory=dict)
    roll: dict | None = None  # the matching property in the city's roll, if found
    records: dict | None = None  # permits, lead test, nearby places, parking (see export.record_for)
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
        if ctx.roll and ctx.db_path:
            ctx.records = export.record_for(ctx.db_path, ctx.roll["civic"], ctx.roll["street"])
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
        zone = ((ctx.records or {}).get("d") or {}).get("zone") or zone_for(ctx.listing.get("borough"), None, None)
        ctx.numbers["rent_zone"] = zone
        ctx.numbers["rent_source"] = local_rent(zone, 2)[2]
        rents_known = any(u.get("rent") for u in units)
        current = 0.0
        market_total = 0.0
        vacant = 0
        below = 0
        vacant_rent = 0.0
        for u in units:
            mkt, ask, _src = local_rent(zone, u.get("bedrooms", 2))
            market_total += ask
            rent = u.get("rent")
            if rent:
                current += float(rent)
                if rent < mkt * 0.8:
                    below += 1
            elif not (stated and not rents_known):
                vacant += 1
                vacant_rent += ask
                current += ask  # a vacant unit re-rents at what new tenants pay today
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
            "Vacancy": gross * n.setdefault("vacancy_rate", local_vacancy(n.get("rent_zone"))),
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
        lead_known = bool(ctx.records and ctx.records.get("l") and ctx.records["l"][0] in ("yes", "no"))
        if year and year < 1970 and lead_known:
            ctx.cons.append((1, f"Built in {year}: check the wiring, the insulation and the drains"))
        elif year and year < 1940:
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
        if ctx.listing.get("type") == "Condo" and (ctx.listing.get("area_m2") or (ctx.roll or {}).get("building_m2")):
            return  # condos are compared per square foot by the condo analyst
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


# ----- 6. Records analyst ------------------------------------------------------------------------

# Words in permit descriptions that mean real work on the building's main systems.
WORK_WORDS = [
    ("roof", r"toit|toiture|couverture|roof|membrane"), ("foundation", r"fondation|foundation|sous-oeuvre|pieux|pieu"),
    ("drains", r"drain"), ("electrical", r"[ée]lectri|electrical|entr[ée]e [ée]lectrique"), ("plumbing", r"plomberie|plumbing"),
    ("windows", r"fen[êe]tre|window"), ("masonry", r"ma[çc]onnerie|brique|brick|parement"), ("balconies", r"balcon|escalier ext|galerie"),
    ("insulation", r"isolation|insulat"), ("kitchen or bathroom", r"cuisine|salle de bain|kitchen|bathroom"),
    ("new unit", r"ajout (?:d'un |de )?logement|nouveau logement|additional unit|convertir.*logement"),
]


class RecordsAnalyst:
    """Reads the city's records for the address: permits, lead test, what's nearby, parking rules."""
    name = "Records analyst"

    def run(self, ctx: Context) -> None:
        r = ctx.records
        if not r:
            return
        p = r.get("p") or []
        if p:
            done = {}
            for month, kind, text, _ in p:
                for label, rx in WORK_WORDS:
                    if label not in done and re.search(rx, text, re.I):
                        done[label] = month[:4]
            recent = [f"{k} ({y})" for k, y in done.items() if y.isdigit() and int(y) >= 2010 and k != "new unit"]
            if recent:
                ctx.pros.append("Permits on file for work on: " + ", ".join(recent[:5]))
            if "new unit" in done:
                ctx.notes.append(f"A permit mentions adding or converting a unit ({done['new unit']}): check that every unit is legal.")
            if any(k == "DE" for _, k, _, _ in p):
                ctx.cons.append((1, "A demolition permit is on file for this address: ask what was demolished"))
            ctx.numbers["permits"] = r.get("pc", len(p))
        elif (ctx.listing.get("year_built") or 2000) < 1990:
            ctx.notes.append("No building permits on file since 1990: older work may have been done without permits.")
        lead = r.get("l")
        if lead and lead[0] == "yes":
            ctx.cons.append((2, f"City water test ({lead[1][:4]}) found a lead service line: the private part must be replaced at the owner's cost"))
        elif lead and lead[0] == "no":
            ctx.pros.append(f"City water test ({lead[1][:4]}) found no lead service line")
        elif lead:
            ctx.notes.append(f"The city's lead test ({lead[1][:4]}) was inconclusive.")
        n = r.get("n")
        if n:
            hide = bool(ctx.listing.get("example"))  # example listings are real buildings: don't name what's nearby

            def name(i):
                return None if hide else n[i] if isinstance(n[i], str) else None
            metro, metro_m = name(0), n[1]
            if metro_m is not None and metro_m <= 600:
                ctx.pros.append(f"{metro_m} m walk to {metro + ' metro' if metro else 'a metro station'}")
            elif metro_m is not None and metro_m > 2000:
                ctx.notes.append(f"Nearest metro{' (' + metro + ')' if metro else ''} is a {metro_m / 1000:.1f} km walk: renters often pay less without a metro nearby.")
            if n[3] is not None and n[3] <= 500:
                ctx.pros.append(f"Supermarket {n[3]} m walk" + (f" ({name(2)})" if name(2) else ""))
            ctx.numbers["nearby"] = {"metro": [metro, metro_m], "supermarket": [name(2), n[3]], "grocery": [name(4), n[5]],
                                     "daycare": [name(6), n[7]], "park": [name(8), n[9]], "bixi": [name(10), n[11]]}
        k = r.get("k")
        if k and k[0]:
            cats = k[0].split(",")
            if "resident" in cats:
                ctx.notes.append("Street parking out front is a resident-permit zone: tenants need a borough permit to park there.")
            ctx.numbers["parking"] = {"rules": cats, "signs": k[1]}


# ----- 7. Market analyst ------------------------------------------------------------------------

class MarketAnalyst:
    """Where the building sits in its market: valuation growth, neighbours, renovation activity, new supply, walkability."""
    name = "Market analyst"

    def run(self, ctx: Context) -> None:
        x = (ctx.records or {}).get("x") or {}
        if not x:
            return
        n = ctx.numbers
        n["signals"] = x
        sig = (ctx.boroughs.get(ctx.listing.get("borough") or "", {}) or {}).get("signals", {})
        bg = sig.get("growth")
        g = x.get("growth")
        if g is not None:
            ref = f"the borough's median was +{bg:.0f}%" if bg is not None else "the city's median was +37%"
            if bg is not None and g >= bg + 8:
                ctx.pros.append(f"City valuation rose {g:+.0f}% from 2022 to 2025; {ref}")
            elif bg is not None and g <= bg - 12:
                ctx.notes.append(f"City valuation rose only {g:+.0f}% from 2022 to 2025; {ref}.")
        v = x.get("vs_nbr")
        if v is not None and v <= -15:
            ctx.pros.append(f"Valued {abs(v):.0f}% below similar buildings within 400 m")
        elif v is not None and v >= 30:
            ctx.notes.append(f"Valued {v:.0f}% above similar buildings within 400 m: check what justifies it.")
        r = x.get("reno")
        if r is not None and sig.get("reno") is not None and r >= sig["reno"] * 1.4 and r >= 30:
            ctx.pros.append(f"Busy renovation area: {r:.0f} permits per 100 buildings within 400 m since 2023 (borough: {sig['reno']:.0f})")
        p = x.get("pipeline")
        if p and p >= 300:
            ctx.notes.append(f"{p:,} new units in construction permits within 1 km since 2023: more choice for tenants nearby.")
        w = x.get("walk")
        if w is not None and w >= 80:
            ctx.pros.append(f"Walk access score {w}/100: metro, groceries and parks within an easy walk")
        elif w is not None and w <= 30:
            ctx.notes.append(f"Walk access score {w}/100: most errands need a car.")
        if x.get("value_add"):
            ctx.pros.append("Value-add candidate: older building, no permit in 20 years, valued below its neighbours")
        if x.get("underbuilt"):
            ctx.pros.append("Large lot for the building: there may be room to add units (zoning decides)")


# ----- 8. Site inspector -------------------------------------------------------------------------

class SiteInspector:
    """What the city's records say about the site: bed bugs, fires, salubrity, flood, contamination, noise, heritage,
    planning limits, heat, transit and short-term rentals around it."""
    name = "Site inspector"

    def run(self, ctx: Context) -> None:
        r = ctx.records or {}
        f, e, t, d = r.get("f") or {}, r.get("e") or {}, r.get("t"), r.get("d") or {}
        bb = f.get("bb") or []
        if bb and bb[0] >= "2023":
            ctx.cons.append((2, f"Bed bug extermination declared at this building in {bb[0]}" + (f" ({len(bb)} years on record)" if len(bb) > 1 else "")))
        elif bb:
            ctx.notes.append(f"Bed bug exterminations declared at this building before ({', '.join(bb[:3])}).")
        if f.get("bbn", 0) >= 10:
            ctx.notes.append(f"{f['bbn']} bed bug exterminations declared within 150 m since 2023.")
        if f.get("fire"):
            ctx.cons.append((2 if f["fire"][0][1] == "Building fire" else 1, f"{f['fire'][0][1]} call at this address on {f['fire'][0][0]}: ask what was damaged and repaired"))
        if f.get("conv"):
            ctx.cons.append((3, f"The owner was convicted under the city's housing maintenance by-law ({f['conv'][0][0][:4]}): {f['conv'][0][1]}"))
        if f.get("sal"):
            s0 = f["sal"][0]
            ctx.cons.append((2, f"City salubrity inspection ({s0[0][:4]}): {s0[2]} issues in {s0[1]} unit{'s' if s0[1] != 1 else ''}, file {s0[3].lower()}"))
        fl = e.get("flood")
        if fl:
            ctx.cons.append((3 if fl.startswith("0-20") else 2, f"In a {fl}: insurance and renovations are restricted"))
        if e.get("contam"):
            what = e["contam"][0]
            ctx.cons.append((2, f"Contaminated land registry record on this lot ({what[0] or 'contaminants not listed'}; {what[1] or 'status unknown'})"))
        if e.get("hwy") is not None and e["hwy"] <= 100:
            ctx.cons.append((1, f"{e['hwy']} m from a highway: noise and air quality"))
        if e.get("rail") is not None and e["rail"] <= 75:
            ctx.cons.append((1, f"{e['rail']} m from a rail line: noise and vibration"))
        if e.get("lpc"):
            ctx.notes.append(f"Protected heritage area ({e['lpc']}): exterior work needs heritage approval.")
        elif e.get("her"):
            ctx.notes.append("On the city's pre-1940 heritage inventory: demolition and some exterior changes need approval.")
        if e.get("hmax"):
            ctx.notes.append(f"The urban plan limits buildings here to {e['hmax']} m in height.")
        if e.get("heat") is not None and e["heat"] >= 36:
            ctx.notes.append(f"Heat island: surface temperature around {e['heat']:.0f}°C in summer; air conditioning matters to tenants.")
        if e.get("can") is not None and e["can"] >= 60:
            ctx.pros.append(f"Leafy street: {e['can']}% tree cover within 100 m")
        if t:
            bus, rem, rem_m, blue, blue_m = t
            if bus and bus >= 60:
                ctx.pros.append(f"Frequent buses: about {bus} departures an hour within 300 m at rush hour")
            if blue_m is not None and blue_m <= 900:
                ctx.pros.append(f"{blue_m} m walk to the future {blue} Blue line station (opening planned for 2031)")
            if rem_m is not None and rem_m <= 1000:
                ctx.pros.append(f"{rem_m} m walk to the {rem} REM station")
        if d.get("str", 0) >= 15:
            ctx.notes.append(f"{d['str']} entire homes listed for short stays on Airbnb within 300 m: tourist demand, and fewer long-term rentals nearby.")
        ctx.numbers["site"] = {"f": f, "e": e, "t": t, "d": d}


# ----- 9. Condo analyst --------------------------------------------------------------------------

CONDO_FLAGS = [
    (3, r"cotisations? sp[ée]ciales?|special assessments?", "A special assessment is mentioned: owners are being asked for extra money"),
    (2, r"fonds de pr[ée]voyance (?:insuffisant|[àa] renflouer|faible)|underfunded|insufficient (?:contingency|reserve)", "The contingency fund is described as low"),
    (2, r"litige|poursuite|recours (?:contre|collectif)|lawsuit|litigation", "A lawsuit or dispute is mentioned (often with the builder)"),
    (2, r"travaux majeurs|major (?:work|repairs)|ravalement|fa[çc]ade [àa] refaire", "Major work on the building is planned or mentioned"),
    (1, r"location (?:[àa] )?court terme (?:interdite|non permise)|airbnb (?:interdit|non permis|not allowed)|no short[- ]term", "Short-term rentals aren't allowed in the building"),
    (1, r"(?:aucun|sans|pas de) stationnement|no parking", "No parking with the unit"),
]


class CondoAnalyst:
    """For condos: the fees, the price per square foot and the building's own risks."""
    name = "Condo analyst"

    def run(self, ctx: Context) -> None:
        L = ctx.listing
        if L.get("type") != "Condo":
            return
        n = ctx.numbers
        area_m2 = L.get("area_m2") or (ctx.roll or {}).get("building_m2")
        fees = CostAnalyst.condo_fees(L)
        c = {"area_sqft": round(area_m2 * SQFT_PER_M2) if area_m2 else None, "fees_month": fees or None}
        if area_m2 and n.get("price"):
            c["price_sqft"] = round(n["price"] / (area_m2 * SQFT_PER_M2))
            st = ctx.boroughs.get(L.get("borough") or "", {}).get("Condo", {})
            if st.get("median_value_per_m2"):
                typical = st["median_value_per_m2"] * COMPARATIVE_FACTOR.get(ctx.assumptions.purchase_year, 1.0) / SQFT_PER_M2
                c["borough_sqft"] = round(typical)
                c["vs_borough_sqft_pct"] = round((c["price_sqft"] / typical - 1) * 100, 1)
                n["vs_borough_pct"] = c["vs_borough_sqft_pct"]
                if c["vs_borough_sqft_pct"] <= -15:
                    ctx.pros.append(f"${c['price_sqft']:,}/sq ft, below the typical ${c['borough_sqft']:,} for a condo in {L['borough']}")
                elif c["vs_borough_sqft_pct"] >= 40:
                    ctx.cons.append((1, f"${c['price_sqft']:,}/sq ft against a typical ${c['borough_sqft']:,} in {L['borough']}"))
        if fees and c["area_sqft"]:
            per = fees / c["area_sqft"]
            c["fees_sqft"] = round(per, 2)
            if per >= CONDO_FEE_HIGH:
                ctx.cons.append((1, f"High condo fees: ${per:.2f}/sq ft a month (typical is about ${CONDO_FEE_TYPICAL[0]:.2f} to ${CONDO_FEE_TYPICAL[1]:.2f})"))
            elif per <= CONDO_FEE_LOW:
                ctx.notes.append(f"Low condo fees (${per:.2f}/sq ft a month) can mean an underfunded contingency fund: check the fund study.")
        if fees and n.get("price"):
            c["fees_pct_price"] = round(fees * 12 / n["price"] * 100, 2)
        if not fees:
            ctx.notes.append("The listing doesn't give the condo fees: ask for them and for the syndicate's budget.")
        text = " ".join(str(L.get(k) or "") for k in ("description", "text"))
        for sev, rx, msg in CONDO_FLAGS:
            if re.search(rx, text, re.I):
                ctx.cons.append((sev, msg))
        if not re.search(r"fonds de pr[ée]voyance|contingency fund|reserve fund", text, re.I):
            ctx.notes.append("Ask for the contingency fund study and the maintenance log: Quebec law now requires both for condo syndicates.")
        n["condo"] = c


# ----- Orchestrator ------------------------------------------------------------------------------

TEAM = [ListingReader(), RevenueAnalyst(), CostAnalyst(), RiskInspector(), NeighbourhoodAnalyst(), RecordsAnalyst(), MarketAnalyst(), SiteInspector(), CondoAnalyst()]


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
        "records": ctx.records,
    }
