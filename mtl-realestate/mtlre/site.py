"""Builds the website: one self-contained HTML page with the analysed listings,
the borough market view and the assumptions behind every number."""

from __future__ import annotations

import json
import time
from pathlib import Path

from .agents import analyse
from .rules import MARKET_RENT, NEW_LEASE_PREMIUM, TAL_GUIDELINE, VACANCY_RATE, WELCOME_TAX, Assumptions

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
            results.append(r)
    results.sort(key=lambda r: -r["score"])
    data = {
        "built": time.strftime("%Y-%m-%d"),
        "listings": results,
        "boroughs": boroughs,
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
    html = TEMPLATE.replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html)
    return {"listings": len(results), "bytes": len(html)}


TEMPLATE = r"""<title>Montreal Plex Finder</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap">
<style>
/* Layout: ranked listing cards, then a borough market table; black ground, colour only for good/warning/bad. */
:root {
  --bg: #000; --surface: #0b0b0d; --hover: #131316; --line: #1f1f23; --line2: #2c2c32;
  --text: #f4f4f5; --muted: #a1a1aa; --faint: #71717a;
  --good: #22c55e; --warn: #f59e0b; --bad: #f43f5e; --accent: #93c5fd;
  color-scheme: dark; font-family: "Inter", system-ui, -apple-system, "Segoe UI", sans-serif; font-size: 14px; line-height: 1.45;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text); -webkit-font-smoothing: antialiased; }
.wrap { max-width: 1120px; margin: 0 auto; padding: 28px max(20px, env(safe-area-inset-right, 0px)) 60px max(20px, env(safe-area-inset-left, 0px)); }
b, .num, td, .metric strong { font-variant-numeric: tabular-nums; }
h1 { font-size: 24px; letter-spacing: -.02em; margin: 0; text-wrap: balance; }
.sub { color: var(--muted); margin: 6px 0 0; max-width: 70ch; }
.note { margin-top: 14px; padding: 10px 14px; border: 1px solid var(--line); border-radius: 10px; color: var(--muted); font-size: 13px; }
.note b { color: var(--warn); font-weight: 600; }
nav { display: flex; gap: 6px; margin: 22px 0 18px; border-bottom: 1px solid var(--line); }
nav button { background: none; border: 0; border-bottom: 2px solid transparent; color: var(--faint); padding: 10px 4px; margin-right: 14px; font: inherit; font-weight: 500; cursor: pointer; }
nav button[aria-selected="true"] { color: var(--text); border-bottom-color: var(--text); }
nav button:focus-visible, button:focus-visible, select:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 6px; }
.controls { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; margin-bottom: 14px; color: var(--muted); font-size: 13px; }
select { background: var(--surface); color: var(--text); border: 1px solid var(--line); border-radius: 8px; padding: 6px 10px; font: inherit; }
.list { display: flex; flex-direction: column; gap: 10px; }
.card { border: 1px solid var(--line); border-radius: 14px; padding: 18px; display: grid; grid-template-columns: 64px minmax(0, 1fr); gap: 16px; }
.score { width: 64px; height: 64px; border-radius: 50%; display: grid; place-items: center; font-size: 22px; font-weight: 700; border: 2px solid var(--line2); }
.score.good { color: var(--good); border-color: var(--good); }
.score.ok { color: var(--warn); border-color: var(--warn); }
.score.bad { color: var(--bad); border-color: var(--bad); }
.head { display: flex; flex-wrap: wrap; gap: 8px 14px; align-items: baseline; }
.head h2 { margin: 0; font-size: 17px; letter-spacing: -.01em; }
.head .where { color: var(--muted); }
.head .price { margin-left: auto; font-size: 17px; font-weight: 600; }
.tag { font-size: 11px; font-weight: 600; color: var(--faint); border: 1px solid var(--line2); border-radius: 999px; padding: 1px 8px; }
.metrics { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 1px; background: var(--line); border: 1px solid var(--line); border-radius: 10px; overflow: hidden; margin: 14px 0; }
.metric { background: var(--bg); padding: 9px 12px; }
.metric span { display: block; color: var(--faint); font-size: 12px; }
.metric strong { font-size: 15px; font-weight: 600; }
.good-t { color: var(--good); } .bad-t { color: var(--bad); } .warn-t { color: var(--warn); }
.findings { display: grid; grid-template-columns: 1fr 1fr; gap: 6px 24px; }
.findings ul { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 5px; font-size: 13.5px; }
.findings li { display: flex; gap: 8px; }
.findings li::before { content: ""; flex: 0 0 7px; height: 7px; margin-top: 7px; border-radius: 50%; background: var(--faint); }
.findings li.pro::before { background: var(--good); }
.findings li.s1::before { background: var(--faint); }
.findings li.s2::before { background: var(--warn); }
.findings li.s3::before { background: var(--bad); }
.findings h3 { margin: 0 0 6px; font-size: 12px; font-weight: 600; color: var(--faint); }
details { margin-top: 12px; }
summary { cursor: pointer; color: var(--muted); font-size: 13px; }
.detail { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 16px; margin-top: 12px; font-size: 13px; }
.detail table { width: 100%; border-collapse: collapse; }
.detail td { padding: 4px 0; border-bottom: 1px solid var(--line); }
.detail td:last-child { text-align: right; }
.detail h4 { margin: 0 0 6px; font-size: 12px; color: var(--faint); font-weight: 600; }
.notes { color: var(--faint); font-size: 12.5px; margin: 10px 0 0; padding-left: 18px; }
.tablewrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 12px; }
table.market { width: 100%; border-collapse: collapse; font-size: 13.5px; min-width: 640px; }
table.market th { text-align: right; color: var(--faint); font-weight: 600; font-size: 12px; padding: 10px 12px; border-bottom: 1px solid var(--line); }
table.market th:first-child, table.market td:first-child { text-align: left; }
table.market td { text-align: right; padding: 9px 12px; border-bottom: 1px solid var(--line); }
table.market tr:last-child td { border-bottom: 0; }
.bar { display: inline-block; height: 4px; border-radius: 2px; background: var(--accent); vertical-align: middle; margin-left: 8px; opacity: .7; }
.assume { display: grid; grid-template-columns: max-content 1fr; gap: 8px 20px; font-size: 13.5px; }
.assume dt { color: var(--faint); }
.assume dd { margin: 0; }
p.explain { color: var(--muted); max-width: 70ch; }
@media (max-width: 760px) {
  .card { grid-template-columns: 1fr; }
  .score { width: 52px; height: 52px; font-size: 18px; }
  .head .price { margin-left: 0; width: 100%; }
  .metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .findings { grid-template-columns: 1fr; }
}
</style>

<div class="wrap">
  <h1>Montreal Plex Finder</h1>
  <p class="sub">Every listing is read by five agents (listing reader, revenue, cash flow, risk, neighbourhood) and scored on returns, price and risk. Market data covers all 372,000 matched properties in the city's 2026 roll and tax bills.</p>
  <p class="note"><b>Example listings.</b> These use real buildings from the city's roll (units, year built, valuation, taxes), with made-up asking prices, rents and descriptions to test the analysis. Addresses are hidden. Real listings appear here once the listing feed is connected.</p>
  <nav role="tablist">
    <button role="tab" aria-selected="true" data-tab="opps">Opportunities</button>
    <button role="tab" aria-selected="false" data-tab="market">Market by borough</button>
    <button role="tab" aria-selected="false" data-tab="how">Assumptions</button>
  </nav>

  <section id="opps">
    <div class="controls">
      <label for="sort">Sort by</label>
      <select id="sort"><option value="score">Score</option><option value="cap">Cap rate</option><option value="cf">Cash flow</option><option value="price">Price</option></select>
      <label for="type">Type</label>
      <select id="type"><option value="">All</option></select>
    </div>
    <div class="list" id="list"></div>
  </section>

  <section id="market" hidden>
    <div class="controls">
      <label for="mtype">Building type</label>
      <select id="mtype"><option>Duplex</option><option selected>Triplex</option><option>Fourplex</option><option>Fiveplex</option><option>6+ units</option><option>House</option><option>Condo</option></select>
    </div>
    <p class="explain">The city's valuation per unit by borough, cheapest first. Valuations trail market prices; use them to compare boroughs and to spot listings priced far from their building's value.</p>
    <div class="tablewrap"><table class="market"><thead><tr><th>Borough</th><th>Median per unit</th><th>Cheapest 25%</th><th>Top 25%</th><th>Buildings</th><th>Municipal tax</th></tr></thead><tbody id="mbody"></tbody></table></div>
  </section>

  <section id="how" hidden>
    <dl class="assume" id="assume"></dl>
    <p class="explain">Sources: City of Montreal open data (assessment roll and 2026 tax bills) and its welcome tax page; CMHC Rental Market Survey 2025; Tribunal administratif du logement 2026 guideline. Financing and operating costs are starting assumptions: change them to your bank's and insurer's numbers.</p>
    <p class="explain">The score (0-100) weighs cap rate, monthly cash flow, price per unit against the borough and rent upside, then subtracts for problems found. It sorts listings for a closer look; it isn't advice.</p>
  </section>
</div>

<script>
const DATA = __DATA__;
const $ = (s) => document.querySelector(s);
const money = (v) => v == null ? "—" : (v < 0 ? "−$" : "$") + Math.abs(Math.round(v)).toLocaleString("en-CA");
const pct = (v, d = 1) => v == null ? "—" : v.toFixed(d) + "%";
function el(tag, cls, text) { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }

function metric(label, value, cls) {
  const m = el("div", "metric");
  m.append(el("span", null, label));
  const s = el("strong", cls || null, value);
  m.append(s);
  return m;
}

function card(r) {
  const n = r.numbers, L = r.listing, roll = r.roll || {};
  const c = el("article", "card");
  const sc = el("div", "score " + (r.score >= 65 ? "good" : r.score >= 35 ? "ok" : "bad"), String(r.score));
  sc.title = "Score out of 100";
  c.append(sc);
  const body = el("div");
  const head = el("div", "head");
  head.append(el("h2", null, L.title || L.type));
  head.append(el("span", "where", [L.type, L.borough || roll.borough].filter(Boolean).join(" · ")));
  if (L.example) head.append(el("span", "tag", "Example"));
  head.append(el("span", "price", money(n.price)));
  body.append(head);

  const m = el("div", "metrics");
  m.append(metric("Cap rate", pct(n.cap_rate, 2), n.cap_rate >= 5 ? "good-t" : n.cap_rate < 3.5 ? "bad-t" : ""));
  m.append(metric("Cash flow / month", money(n.cash_flow_month), n.cash_flow_month >= 0 ? "good-t" : "bad-t"));
  m.append(metric("Cash needed", money(n.cash_needed)));
  m.append(metric("Price per unit", money(n.price_per_unit)));
  m.append(metric("vs borough", n.vs_borough_pct == null ? "—" : (n.vs_borough_pct > 0 ? "+" : "") + pct(n.vs_borough_pct, 0), n.vs_borough_pct < -10 ? "good-t" : n.vs_borough_pct > 25 ? "warn-t" : ""));
  body.append(m);

  const f = el("div", "findings");
  const good = el("div"); good.append(el("h3", null, "Good"));
  const ul1 = el("ul"); (r.pros.length ? r.pros : ["Nothing stands out"]).forEach((p) => ul1.append(el("li", r.pros.length ? "pro" : "", p)));
  good.append(ul1);
  const bad = el("div"); bad.append(el("h3", null, "Problems"));
  const ul2 = el("ul"); (r.cons.length ? r.cons : [{ severity: 1, text: "None found in the listing" }]).forEach((x) => ul2.append(el("li", "s" + x.severity, x.text)));
  bad.append(ul2);
  f.append(good, bad);
  body.append(f);

  const d = el("details");
  d.append(el("summary", null, "Full numbers"));
  const det = el("div", "detail");
  const t1 = el("div"); t1.append(el("h4", null, "Income and costs, per year"));
  const tb = el("table");
  const row = (k, v, cls) => { const tr = el("tr"); tr.append(el("td", null, k), el("td", cls || null, v)); tb.append(tr); };
  row("Gross rent", money(n.gross_year));
  row("Next year (TAL guideline)", money(n.gross_next_year));
  row("At market rents", money(n.market_gross_year));
  Object.entries(n.expenses || {}).forEach(([k, v]) => row(k, "−" + money(v).replace("$", "$")));
  row("Net operating income", money(n.noi));
  row("Mortgage", "−" + money(n.mortgage_month * 12));
  t1.append(tb);
  const t2 = el("div"); t2.append(el("h4", null, "Buying it"));
  const tb2 = el("table");
  const row2 = (k, v) => { const tr = el("tr"); tr.append(el("td", null, k), el("td", null, v)); tb2.append(tr); };
  row2("Down payment", money(n.down_payment)); row2("Welcome tax", money(n.welcome_tax)); row2("Closing costs", money(n.closing_costs));
  row2("Mortgage / month", money(n.mortgage_month)); row2("Cash-on-cash return", pct(n.cash_on_cash)); row2("Debt coverage", n.dscr == null ? "—" : n.dscr.toFixed(2));
  t2.append(tb2);
  const t3 = el("div"); t3.append(el("h4", null, "City record"));
  const tb3 = el("table");
  const row3 = (k, v) => { const tr = el("tr"); tr.append(el("td", null, k), el("td", null, v)); tb3.append(tr); };
  row3("Units on the roll", roll.units ?? "—"); row3("Year built", roll.year_built ?? "—"); row3("Floors", roll.floors ?? "—");
  row3("City valuation " + (roll.tax_year || ""), money(roll.value)); row3("Municipal tax " + (roll.tax_year || ""), money(roll.tax));
  row3("Price / valuation", n.price_to_city_value == null ? "—" : n.price_to_city_value.toFixed(2) + "×");
  t3.append(tb3);
  det.append(t1, t2, t3);
  d.append(det);
  if (r.notes.length) { const ul = el("ul", "notes"); r.notes.forEach((x) => ul.append(el("li", null, x))); d.append(ul); }
  body.append(d);
  c.append(body);
  return c;
}

function renderList() {
  const key = $("#sort").value, type = $("#type").value;
  const get = { score: (r) => r.score, cap: (r) => r.numbers.cap_rate ?? -99, cf: (r) => r.numbers.cash_flow_month ?? -1e9, price: (r) => -r.numbers.price };
  const rows = DATA.listings.filter((r) => !type || r.listing.type === type).sort((a, b) => get[key](b) - get[key](a));
  $("#list").replaceChildren(...rows.map(card));
}

function renderMarket() {
  const t = $("#mtype").value;
  const rows = Object.entries(DATA.boroughs).filter(([, v]) => v[t]).map(([b, v]) => [b, v[t]]).sort((a, b) => a[1].median_value_per_unit - b[1].median_value_per_unit);
  const max = Math.max(...rows.map(([, s]) => s.median_value_per_unit));
  $("#mbody").replaceChildren(...rows.map(([b, s]) => {
    const tr = el("tr");
    const med = el("td"); med.append(money(s.median_value_per_unit));
    const bar = el("span", "bar"); bar.style.width = Math.round(s.median_value_per_unit / max * 80) + "px"; med.append(bar);
    tr.append(el("td", null, b), med, el("td", null, money(s.p25_value_per_unit)), el("td", null, money(s.p75_value_per_unit)),
      el("td", null, s.count.toLocaleString("en-CA")), el("td", null, (s.tax_rate * 100).toFixed(2) + "%"));
    return tr;
  }));
}

for (const t of [...new Set(DATA.listings.map((r) => r.listing.type))]) $("#type").append(el("option", null, t));
for (const [k, v] of Object.entries(DATA.assumptions)) { $("#assume").append(el("dt", null, k), el("dd", null, v)); }
document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("nav button").forEach((o) => o.setAttribute("aria-selected", String(o === b)));
  for (const id of ["opps", "market", "how"]) document.getElementById(id).hidden = id !== b.dataset.tab;
}));
$("#sort").addEventListener("change", renderList);
$("#type").addEventListener("change", renderList);
$("#mtype").addEventListener("change", renderMarket);
renderList();
renderMarket();
</script>
"""
