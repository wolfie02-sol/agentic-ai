import json
from pathlib import Path

import pytest

from mtlre.agents import ListingReader, analyse
from mtlre.market import street_key
from mtlre.rules import monthly_payment, welcome_tax

ROOT = Path(__file__).resolve().parent.parent
BOROUGHS = json.loads((ROOT / "data" / "boroughs.json").read_text())


def test_welcome_tax_matches_city_example():
    assert welcome_tax(700_000, 2027) == pytest.approx(9_303.50)


def test_mortgage_semi_annual_compounding():
    assert monthly_payment(400_000, 0.05, 25) == pytest.approx(2_326.42, abs=0.01)


def test_street_key_normalises():
    assert street_key("avenue du Mont-Royal Est  (MTL)") == street_key("MONT-ROYAL", "E") == "mont royal est"


def test_parse_centris_text():
    out = ListingReader().parse_text("Prix demandé\n1 049 000 $\nRevenus bruts potentiels\n57 600 $\nUnités résidentielles\n4 x 5 ½")
    assert out["price"] == 1_049_000
    assert out["gross_income"] == 57_600
    assert len(out["units"]) == 4 and all(u["bedrooms"] == 3 for u in out["units"])  # 5½ = 3 bedrooms


def base(**kw):
    listing = {"type": "Triplex", "price": 700_000, "units": [{"bedrooms": 2, "rent": 1300}] * 3, "description": ""}
    listing.update(kw)
    return listing


def test_red_flags_found():
    r = analyse(base(description="Vente sans garantie légale. Présence de pyrite."), boroughs=BOROUGHS)
    text = " ".join(c["text"].lower() for c in r["cons"])
    assert "legal warranty" in text or "garantie" in text
    assert "pyrite" in text


def test_clean_listing_scores_higher_than_flagged():
    clean = analyse(base(), boroughs=BOROUGHS)
    flagged = analyse(base(description="Sans garantie légale, pyrite, fondation fissurée, réservoir d'huile."), boroughs=BOROUGHS)
    assert clean["score"] > flagged["score"]


@pytest.mark.skipif(not (ROOT / "data" / "market.sqlite").exists(), reason="run python -m mtlre.build_data first")
def test_more_units_than_roll_is_flagged():
    examples = json.loads((ROOT / "listings" / "examples.json").read_text())
    six = next(e for e in examples if e["id"] == "ex-villeray-sixplex")
    r = analyse(six, db_path=ROOT / "data" / "market.sqlite", boroughs=BOROUGHS)
    assert any("legal" in c["text"].lower() for c in r["cons"])


def test_foundation_feature_is_not_a_red_flag():
    r = analyse(base(description="Fondation: béton coulé. Toiture: bardeaux d'asphalte."), boroughs=BOROUGHS)
    assert not any("foundation" in c["text"].lower() for c in r["cons"])
    r = analyse(base(description="Some foundation cracks in the basement."), boroughs=BOROUGHS)
    assert any("foundation" in c["text"].lower() for c in r["cons"])


def test_condo_analyst_fees_and_flags():
    L = {"type": "Condo", "borough": "Ville-Marie", "price": 500_000, "area_m2": 80, "condo_fees": 500,
         "units": [{"bedrooms": 2, "rent": None}], "description": "Cotisation spéciale votée. Location court terme interdite."}
    r = analyse(L, boroughs=BOROUGHS)
    c = r["numbers"]["condo"]
    assert c["area_sqft"] == 861 and c["fees_sqft"] == 0.58
    text = " ".join(x["text"] for x in r["cons"])
    assert "special assessment" in text and "High condo fees" in text and "Short-term" in text
    assert "vs_borough_sqft_pct" in c


def test_records_analyst_reads_lead_and_permits():
    from mtlre.agents import Context, RecordsAnalyst
    from mtlre.rules import Assumptions
    ctx = Context(listing={"year_built": 1925}, assumptions=Assumptions())
    ctx.numbers = {}
    ctx.records = {"p": [["2021-05", "TR", "Réfection de la toiture et remplacement des fenêtres", 0]], "pc": 1,
                   "l": ["yes", "2023-06-01"], "n": ["Mont-Royal", 450, "IGA", 300, "Dépanneur", 50, "CPE", 200, "Parc", 150, "Bixi", 90],
                   "k": ["resident,cleaning", ["No parking 9h-23h except resident permits"]]}
    RecordsAnalyst().run(ctx)
    assert any("roof (2021)" in p and "windows (2021)" in p for p in ctx.pros)
    assert any("lead service line" in c[1] for c in ctx.cons)
    assert any("450 m walk to Mont-Royal metro" in p for p in ctx.pros)
