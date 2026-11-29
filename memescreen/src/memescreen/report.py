"""Output: a terminal table and a self-contained HTML page."""

from __future__ import annotations

import html
import json
import time

from .screen import Row

GRADE_MARK = {"ok": "OK", "warn": "WARN", "danger": "DANGER", "unknown": "?"}


def money(x: float) -> str:
    if x >= 1e9:
        return f"${x / 1e9:.1f}B"
    if x >= 1e6:
        return f"${x / 1e6:.1f}M"
    if x >= 1e3:
        return f"${x / 1e3:.0f}K"
    return f"${x:.0f}"


def age(hours: float | None) -> str:
    if hours is None:
        return "?"
    if hours < 1:
        return f"{hours * 60:.0f}m"
    if hours < 48:
        return f"{hours:.0f}h"
    return f"{hours / 24:.0f}d"


def table(rows: list[Row]) -> str:
    head = f"{'#':>3} {'symbol':<12}{'chain':<10}{'mom':>5} {'safety':<7}{'liq':>8}{'mcap':>8}{'vol24':>8}{'1h%':>7}{'24h%':>8}{'buys1h':>7}{'age':>6}"
    lines = [head, "-" * len(head)]
    for i, r in enumerate(rows, 1):
        t = r.token
        lines.append(
            f"{i:>3} {t.symbol[:11]:<12}{t.chain[:9]:<10}{r.momentum['score']:>5.0f} {GRADE_MARK[r.safety.grade]:<7}"
            f"{money(t.liquidity_usd):>8}{money(t.market_cap or t.fdv):>8}{money(t.volume_h24):>8}"
            f"{t.change_h1:>7.1f}{t.change_h24:>8.1f}{r.momentum['buy_share_h1'] * 100:>6.0f}%{age(t.age_hours):>6}"
        )
    return "\n".join(lines)


def details(r: Row) -> str:
    t, s = r.token, r.safety
    out = [
        f"{t.symbol} ({t.name}) on {t.chain}/{t.dex}",
        f"  address:   {t.address}",
        f"  chart:     {t.url}",
        f"  price:     ${t.price_usd:.10g}   mcap {money(t.market_cap or t.fdv)}   liquidity {money(t.liquidity_usd)}",
        f"  volume:    1h {money(t.volume_h1)}   24h {money(t.volume_h24)}",
        f"  change:    5m {t.change_m5:+.1f}%   1h {t.change_h1:+.1f}%   6h {t.change_h6:+.1f}%   24h {t.change_h24:+.1f}%",
        f"  txns 1h:   {t.buys_h1} buys / {t.sells_h1} sells      age {age(t.age_hours)}",
        f"  socials:   {', '.join(t.socials) or 'none'}{'  + website' if t.has_website else ''}",
        f"  momentum:  {r.momentum['score']:.0f}/100  {r.momentum['parts']}",
        f"  safety:    {s.grade.upper()} via {s.source}"
        + (f"   LP locked {s.lp_locked_pct:.0f}%" if s.lp_locked_pct is not None else ""),
    ]
    out += [f"    [{lvl}] {msg}" for lvl, msg in s.flags] or ["    no flags found (not a guarantee)"]
    return "\n".join(out)


def to_records(rows: list[Row]) -> list[dict]:
    recs = []
    for r in rows:
        t, s = r.token, r.safety
        recs.append({
            "symbol": t.symbol, "name": t.name, "chain": t.chain, "address": t.address, "url": t.url,
            "momentum": r.momentum["score"], "parts": r.momentum["parts"],
            "safety": s.grade, "safety_source": s.source, "flags": [list(f) for f in s.flags],
            "lp_locked_pct": s.lp_locked_pct,
            "liquidity": t.liquidity_usd, "mcap": t.market_cap or t.fdv, "vol_h1": t.volume_h1, "vol_h24": t.volume_h24,
            "ch_m5": t.change_m5, "ch_h1": t.change_h1, "ch_h6": t.change_h6, "ch_h24": t.change_h24,
            "buy_share_h1": round(r.momentum["buy_share_h1"] * 100), "tx_h1": t.buys_h1 + t.sells_h1,
            "age_h": t.age_hours, "socials": t.socials, "website": t.has_website,
        })
    return recs


def html_page(rows: list[Row], filters_desc: str) -> str:
    data = json.dumps(to_records(rows)).replace("</", "<\\/")
    stamp = time.strftime("%Y-%m-%d %H:%M:%S %Z")
    return _TEMPLATE.replace("__DATA__", data).replace("__STAMP__", html.escape(stamp)).replace(
        "__FILTERS__", html.escape(filters_desc))


_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Memecoin Screener</title>
<style>
:root{--bg:#f7f7f5;--panel:#fff;--text:#1b1b1f;--muted:#6b6b76;--line:#e4e4e0;--ok:#1f7a4d;--warn:#a86200;--danger:#c0262d;--accent:#3a4ee0;--up:#1f7a4d;--down:#c0262d}
@media (prefers-color-scheme:dark){:root{--bg:#111214;--panel:#1a1b1f;--text:#ececf0;--muted:#9a9aa6;--line:#2c2d33;--ok:#4ccf8a;--warn:#f0a83a;--danger:#ff6b6b;--accent:#8c9bff;--up:#4ccf8a;--down:#ff6b6b}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
header{padding:20px 16px 8px;max-width:1400px;margin:auto}
h1{font-size:20px;margin:0 0 4px}
.meta{color:var(--muted);font-size:12px}
.warn-box{margin:12px 0 0;padding:10px 12px;border:1px solid var(--line);border-left:4px solid var(--warn);background:var(--panel);border-radius:6px;font-size:13px}
.controls{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}
.controls input,.controls select{font:inherit;padding:6px 8px;border:1px solid var(--line);border-radius:6px;background:var(--panel);color:var(--text)}
main{max-width:1400px;margin:auto;padding:0 16px 32px}
.wrap{overflow-x:auto;border:1px solid var(--line);border-radius:8px;background:var(--panel)}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th{position:sticky;top:0;background:var(--panel);cursor:pointer;user-select:none;font-size:12px;color:var(--muted);font-weight:600}
th:first-child,td:first-child,th:nth-child(2),td:nth-child(2){text-align:left}
tr.row:hover{background:color-mix(in srgb,var(--accent) 6%,transparent);cursor:pointer}
.sym{font-weight:600}.sym a{color:var(--text)}.chain{color:var(--muted);font-size:12px}
.badge{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;font-weight:700;border:1px solid currentColor}
.ok{color:var(--ok)}.warn{color:var(--warn)}.danger{color:var(--danger)}.unknown{color:var(--muted)}
.up{color:var(--up)}.down{color:var(--down)}
.bar{display:inline-block;width:46px;height:6px;border-radius:3px;background:var(--line);vertical-align:middle;margin-left:6px;overflow:hidden}
.bar i{display:block;height:100%;background:var(--accent)}
tr.detail td{text-align:left;white-space:normal;background:var(--bg);font-size:13px}
tr.detail ul{margin:6px 0;padding-left:18px}
code{font-size:12px;word-break:break-all}
</style>
</head>
<body>
<header>
<h1>Memecoin Screener</h1>
<div class="meta">Updated __STAMP__ · Filters: __FILTERS__ · Data: DexScreener, RugCheck, GoPlus</div>
<div class="warn-box"><b>Not financial advice.</b> Momentum measures how active a token is right now, not where it's going. Most memecoins lose most of their value, and safety scanners miss many scams. Click a row for its safety flags.</div>
<div class="controls">
<input id="q" placeholder="Search symbol, name or address" aria-label="Search">
<select id="safety" aria-label="Safety filter"><option value="">All safety grades</option><option value="ok">OK only</option><option value="okwarn">OK or warn</option></select>
<select id="chain" aria-label="Chain filter"><option value="">All chains</option></select>
</div>
</header>
<main>
<div class="wrap"><table>
<thead><tr>
<th data-k="symbol">Token</th><th data-k="safety">Safety</th><th data-k="momentum">Momentum</th>
<th data-k="mcap">Mcap</th><th data-k="liquidity">Liquidity</th><th data-k="vol_h24">Vol 24h</th>
<th data-k="ch_h1">1h</th><th data-k="ch_h24">24h</th><th data-k="buy_share_h1">Buys 1h</th><th data-k="tx_h1">Txns 1h</th><th data-k="age_h">Age</th>
</tr></thead>
<tbody id="rows"></tbody>
</table></div>
</main>
<script>
const DATA = __DATA__;
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const money = x => x>=1e9?`$${(x/1e9).toFixed(1)}B`:x>=1e6?`$${(x/1e6).toFixed(1)}M`:x>=1e3?`$${(x/1e3).toFixed(0)}K`:`$${(x||0).toFixed(0)}`;
const pct = x => `<span class="${x>=0?'up':'down'}">${x>=0?'+':''}${(x||0).toFixed(1)}%</span>`;
const age = h => h==null?'?':h<1?`${Math.round(h*60)}m`:h<48?`${Math.round(h)}h`:`${Math.round(h/24)}d`;
const rank = {ok:0,warn:1,unknown:2,danger:3};
let sortKey="momentum", dir=-1, open=new Set();
const chains=[...new Set(DATA.map(d=>d.chain))].sort();
document.getElementById("chain").innerHTML+=chains.map(c=>`<option>${esc(c)}</option>`).join("");
function render(){
  const q=document.getElementById("q").value.toLowerCase(), sf=document.getElementById("safety").value, cf=document.getElementById("chain").value;
  let rows=DATA.filter(d=>(!q||(d.symbol+" "+d.name+" "+d.address).toLowerCase().includes(q))
    &&(!cf||d.chain===cf)&&(!sf||(sf==="ok"?d.safety==="ok":["ok","warn"].includes(d.safety))));
  rows.sort((a,b)=>{let x=a[sortKey],y=b[sortKey]; if(sortKey==="safety"){x=rank[x];y=rank[y]}
    if(typeof x==="string")return dir*x.localeCompare(y); return dir*((x??-1e18)-(y??-1e18));});
  document.getElementById("rows").innerHTML=rows.map(d=>{
    const id=d.chain+":"+d.address;
    let h=`<tr class="row" data-id="${esc(id)}"><td><span class="sym"><a href="${esc(d.url)}" target="_blank" rel="noopener">${esc(d.symbol)}</a></span> <span class="chain">${esc(d.chain)}</span></td>
    <td><span class="badge ${d.safety}">${d.safety.toUpperCase()}</span></td>
    <td>${d.momentum.toFixed(0)}<span class="bar"><i style="width:${d.momentum}%"></i></span></td>
    <td>${money(d.mcap)}</td><td>${money(d.liquidity)}</td><td>${money(d.vol_h24)}</td>
    <td>${pct(d.ch_h1)}</td><td>${pct(d.ch_h24)}</td><td>${d.buy_share_h1}%</td><td>${d.tx_h1}</td><td>${age(d.age_h)}</td></tr>`;
    if(open.has(id)){
      const flags=d.flags.length?d.flags.map(([l,m])=>`<li class="${l}">${esc(m)}</li>`).join(""):"<li>No flags found (not a guarantee)</li>";
      h+=`<tr class="detail"><td colspan="11"><b>${esc(d.name)}</b> · <code>${esc(d.address)}</code><br>
      Safety via ${esc(d.safety_source)}${d.lp_locked_pct!=null?` · LP locked ${d.lp_locked_pct.toFixed(0)}%`:""} · Socials: ${esc(d.socials.join(", ")||"none")}${d.website?" + website":""}
      <ul>${flags}</ul>Momentum parts: ${Object.entries(d.parts).map(([k,v])=>`${esc(k)} ${v}`).join(" · ")}</td></tr>`;
    }
    return h;}).join("") || `<tr><td colspan="11">No tokens match.</td></tr>`;
}
document.querySelector("thead").addEventListener("click",e=>{const k=e.target.dataset.k;if(!k)return;
  if(k===sortKey)dir=-dir;else{sortKey=k;dir=["symbol","safety"].includes(k)?1:-1}render();});
document.getElementById("rows").addEventListener("click",e=>{if(e.target.closest("a"))return;
  const tr=e.target.closest("tr.row");if(!tr)return;const id=tr.dataset.id;open.has(id)?open.delete(id):open.add(id);render();});
["q","safety","chain"].forEach(id=>document.getElementById(id).addEventListener("input",render));
render();
</script>
</body>
</html>
"""
