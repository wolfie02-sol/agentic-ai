"use strict";

/* memescreen web dashboard. Data arrives over a websocket twice a second; cards are
   kept by token and updated in place so logos and scroll positions don't jump.
   Token names and tweets are untrusted: they are only ever set as text. */

const $ = (sel, el = document) => el.querySelector(sel);
const COLS = ["new", "stretch", "migrated"];
const SHOW_PER_COLUMN = 40;

const ui = {
  snap: null,
  paused: false,
  sound: false,
  audio: null,
  search: "",
  filters: loadFilters(),
  cards: new Map(), // "col:mint" -> element
  seenNew: new Set(),
  started: false,
  lastAlert: 0,
  drawerMint: null,
  drawerTimer: null,
};

/* ---------- formatting ---------- */
function money(v) {
  if (v == null || !isFinite(v)) return "—";
  const a = Math.abs(v);
  if (a >= 1e9) return "$" + (v / 1e9).toFixed(2) + "B";
  if (a >= 1e6) return "$" + (v / 1e6).toFixed(a >= 1e7 ? 1 : 2) + "M";
  if (a >= 1e3) return "$" + (v / 1e3).toFixed(a >= 1e5 ? 0 : 1) + "K";
  return "$" + Math.round(v);
}
function count(n) {
  if (n == null || !isFinite(n)) return "—";
  if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (n >= 1e4) return Math.round(n / 1e3) + "K";
  if (n >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return String(Math.round(n));
}
function age(sec) {
  sec = Math.max(0, sec);
  if (sec < 60) return Math.floor(sec) + "s";
  if (sec < 3600) return Math.floor(sec / 60) + "m";
  if (sec < 172800) return Math.floor(sec / 3600) + "h";
  return Math.floor(sec / 86400) + "d";
}
function pct(v) {
  if (v == null || !isFinite(v)) return "—";
  const a = Math.abs(v);
  return (a >= 100 ? Math.round(v) : a >= 10 ? v.toFixed(0) : v.toFixed(1)) + "%";
}
function signed(v) {
  if (v == null || !isFinite(v)) return "";
  const a = Math.abs(v);
  const n = a >= 10000 ? Math.round(a / 1000) + "K" : a >= 100 ? Math.round(a) : a.toFixed(1);
  return (v >= 0 ? "+" : "−") + n + "%";
}
function clock(ts) {
  return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
function short(addr) {
  return addr.length > 12 ? addr.slice(0, 4) + "…" + addr.slice(-4) : addr;
}
function joinedYear(joined) {
  const y = /\b(20\d\d)\b/.exec(joined || "");
  return y ? y[1] : "";
}
function safeUrl(u) {
  try {
    const x = new URL(u);
    return x.protocol === "https:" || x.protocol === "http:" ? x.href : null;
  } catch {
    return null;
  }
}
function twimg(u) {
  return typeof u === "string" && /^https:\/\/(pbs|abs)\.twimg\.com\//.test(u) ? u : null;
}
function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}
function link(href, text, cls) {
  const url = safeUrl(href);
  const a = el(url ? "a" : "span", cls, text);
  if (url) {
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
  }
  return a;
}

/* ---------- filters (kept in this browser only) ---------- */
function loadFilters() {
  try {
    return JSON.parse(localStorage.getItem("memescreen.filters") || "{}") || {};
  } catch {
    return {};
  }
}
function saveFilters() {
  try {
    localStorage.setItem("memescreen.filters", JSON.stringify(ui.filters));
  } catch {
    /* private window: filters just won't be remembered */
  }
}
function activeFilterCount() {
  const f = ui.filters;
  return ["maxDev", "minMcap", "minHolders"].filter((k) => f[k] != null).length
    + ["hideDanger", "socials", "tweet"].filter((k) => f[k]).length;
}
function passes(t) {
  const f = ui.filters;
  if (ui.search) {
    const q = ui.search;
    if (!(t.symbol.toLowerCase().includes(q) || (t.name || "").toLowerCase().includes(q) || t.mint.toLowerCase().includes(q))) return false;
  }
  if (f.maxDev != null && t.dev != null && t.dev > f.maxDev) return false;
  if (f.minMcap != null && (t.mcap ?? 0) < f.minMcap) return false;
  if (f.minHolders != null && (t.holders ?? 0) < f.minHolders) return false;
  if (f.hideDanger && t.grade === "danger") return false;
  if (f.socials && Object.keys(t.socials || {}).length === 0) return false;
  if (f.tweet && !(t.x && t.x.kind === "tweet")) return false;
  return true;
}

/* ---------- cards ---------- */
const tpl = $("#cardTpl");

function makeCard(t) {
  const card = tpl.content.firstElementChild.cloneNode(true);
  card.dataset.mint = t.mint;
  const img = $(".logo img", card);
  img.addEventListener("error", () => { img.hidden = true; });
  img.addEventListener("load", () => { img.hidden = false; });
  card.addEventListener("click", (e) => {
    if (e.target.closest("a, button")) return;
    openDrawer(t.mint);
  });
  card.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target === card) openDrawer(t.mint);
  });
  return card;
}

function gauge(label, value, warnAt, dangerAt, extra) {
  const g = el("span", "gauge");
  g.append(label + " ");
  const b = el("b", null, value == null ? "—" : pct(value));
  g.append(b);
  if (extra) g.append(" " + extra);
  if (value != null) {
    if (value >= dangerAt) g.classList.add("danger");
    else if (value >= warnAt) g.classList.add("warn");
  }
  return g;
}

function sparkPaths(values, w, h) {
  if (!values || values.length < 2) return ["", "", 0];
  const lo = Math.min(...values), hi = Math.max(...values);
  const span = hi - lo || hi || 1;
  const step = w / (values.length - 1);
  const pts = values.map((v, i) => [i * step, h - 2 - ((v - lo) / span) * (h - 4)]);
  const line = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join("");
  const area = line + `L${w} ${h}L0 ${h}Z`;
  return [line, area, values[values.length - 1] - values[0]];
}

function updateCard(card, t, now) {
  card.dataset.grade = t.grade;
  card.classList.toggle("is-live", !!t.live);

  const img = $(".logo img", card);
  if (t.logo && !img.dataset.src) {
    img.dataset.src = "1";
    img.src = "/logo/" + encodeURIComponent(t.mint);
  }
  $(".initials", card).textContent = (t.symbol || "?").replace(/^\$/, "").slice(0, 2).toUpperCase();

  $(".sym", card).textContent = t.symbol || "?";
  $(".nm", card).textContent = t.name && t.name !== t.symbol ? t.name : "";
  const badge = $(".badge", card);
  badge.className = "badge";
  badge.textContent = "";
  if (t.complete && !t.migrated) { badge.textContent = "Completing"; badge.classList.add("complete"); }
  else if (t.mayhem) { badge.textContent = "Mayhem"; badge.classList.add("mayhem"); }
  const ageEl = $(".age", card);
  const since = now - (t.migrated || t.created);
  ageEl.textContent = (t.migrated ? "migrated " : "") + age(since);
  ageEl.classList.toggle("just", !t.migrated && since < 60);

  $(".mc", card).textContent = money(t.mcap);
  const volStat = $(".vol", card);
  if (t.vol5m != null) { volStat.textContent = money(t.vol5m); volStat.previousElementSibling.textContent = "V5m"; }
  else { volStat.textContent = money(t.vol1h); volStat.previousElementSibling.textContent = "V1h"; }
  $(".hold", card).textContent = t.holders == null ? "—" : count(t.holders) + (t.holdersCapped ? "+" : "");
  $(".tx", card).textContent = t.tx1h == null ? "—" : count(t.tx1h);

  const track = $(".track", card);
  const pctEl = $(".pct", card);
  if (t.migrated) {
    track.className = "track done";
    track.firstElementChild.style.width = "100%";
    pctEl.textContent = t.ch1h == null ? "" : "1h " + signed(t.ch1h);
    pctEl.className = "pct " + (t.ch1h == null ? "" : t.ch1h >= 0 ? "up" : "down");
  } else if (t.progress == null) {
    track.className = "track";
    track.firstElementChild.style.width = "0";
    pctEl.textContent = "curve ?";
    pctEl.className = "pct dim";
  } else {
    const p = Math.min(100, t.progress * 100);
    track.className = "track" + (p >= 99.9 ? " done" : p >= 80 ? " hot" : "");
    track.firstElementChild.style.width = p.toFixed(1) + "%";
    pctEl.textContent = p.toFixed(0) + "%";
    pctEl.className = "pct";
  }
  const vel = $(".vel", card);
  if (t.vel5m != null && Math.abs(t.vel5m) >= 0.5) {
    vel.textContent = (t.vel5m >= 0 ? "▲ " : "▼ ") + signed(t.vel5m).slice(1) + " 5m";
    vel.className = "vel " + (t.vel5m >= 0 ? "up" : "down");
  } else {
    vel.textContent = "";
  }

  const risk = $(".risk", card);
  const gauges = [];
  gauges.push(gauge("Top 10", t.top10, 30, 50));
  if (t.devSold) { const g = el("span", "gauge warn", "Dev sold"); gauges.push(g); }
  else gauges.push(gauge("Dev", t.dev, 10, 25));
  if (t.bundle != null) gauges.push(gauge("Bundle", t.bundle, 10, 20, t.bundleW ? `(${t.bundleW}w)` : ""));
  if (t.snipers != null) gauges.push(gauge("Snipers", t.snipers, 20, 35, t.snipersW ? `(${t.snipersW}w)` : ""));
  for (const [name, net] of t.tracked || []) {
    const g = el("span", "gauge " + (net >= 0 ? "good" : "warn"));
    g.append("★ " + name + " ");
    g.append(el("b", null, (net >= 0 ? "+" : "") + net.toFixed(1) + " SOL"));
    gauges.push(g);
  }
  if (t.devMigrated) gauges.push(el("span", "gauge good", `Dev has ${t.devMigrated} migrated`));
  if (t.devLaunches >= 2) gauges.push(el("span", "gauge" + (t.devLaunches >= 3 ? " warn" : ""), `Dev launch #${t.devLaunches}`));
  risk.replaceChildren(...gauges);

  const tw = $(".tweet", card);
  if (t.x) {
    tw.hidden = false;
    const av = $(".avatar", tw);
    const src = twimg(t.x.avatar);
    if (src && av.getAttribute("src") !== src) av.src = src;
    av.hidden = !src;
    $(".who", tw).textContent = "@" + t.x.handle;
    let said = "";
    if (!t.x.loaded) said = t.x.kind === "tweet" ? "loading the tweet…" : "loading the profile…";
    else if (t.x.kind === "tweet") said = t.x.text || "couldn't load the tweet";
    else if (t.x.followers != null) said = count(t.x.followers) + " followers" + (joinedYear(t.x.joined) ? ", joined " + joinedYear(t.x.joined) : "");
    else said = "couldn't load the profile";
    $(".said", tw).textContent = said;
  } else {
    tw.hidden = true;
  }

  const [line, area, delta] = sparkPaths(t.spark, 92, 34);
  const spark = $(".spark", card);
  spark.setAttribute("class", "spark " + (delta >= 0 ? "up" : "down"));
  $(".line", spark).setAttribute("d", line);
  $(".area", spark).setAttribute("d", area);

  const flow = $(".flow", card);
  if (t.buyRatio == null) { flow.firstElementChild.style.width = "0"; flow.lastElementChild.style.width = "0"; }
  else {
    flow.firstElementChild.style.width = (t.buyRatio * 100).toFixed(0) + "%";
    flow.lastElementChild.style.width = ((1 - t.buyRatio) * 100).toFixed(0) + "%";
  }
  flow.title = t.buyRatio == null ? "No trades yet" : `${Math.round(t.buyRatio * 100)}% buys`;

  const sig = JSON.stringify(t.socials || {});
  const acts = $(".acts", card);
  if (acts.dataset.sig !== sig) {
    acts.dataset.sig = sig;
    const chips = [];
    if (t.socials.x) chips.push(link(t.socials.x, "X", "chip x"));
    if (t.socials.telegram) chips.push(link(t.socials.telegram, "TG", "chip"));
    if (t.socials.website) chips.push(link(t.socials.website, "Web", "chip"));
    const copy = el("button", "chip", "Copy");
    copy.type = "button";
    copy.title = "Copy the contract address";
    copy.addEventListener("click", () => copyAddress(t.mint, card.querySelector(".sym").textContent));
    chips.push(copy);
    acts.replaceChildren(...chips);
  }
}

function render() {
  const snap = ui.snap;
  if (!snap) return;
  for (const col of COLS) {
    const list = $("#list-" + col);
    const empty = $(".empty", list);
    const all = snap.columns[col] || [];
    const tokens = all.filter(passes).slice(0, SHOW_PER_COLUMN);
    $("#n-" + col).textContent = tokens.length < all.length ? `${tokens.length} of ${all.length}` : String(all.length);
    empty.hidden = tokens.length > 0;
    if (all.length && !tokens.length) empty.textContent = "Nothing here matches your filters.";
    const keep = new Set();
    let prev = empty;
    for (const t of tokens) {
      const key = col + ":" + t.mint;
      let card = ui.cards.get(key);
      if (!card) {
        card = makeCard(t);
        ui.cards.set(key, card);
        if (col === "new" && ui.started && !ui.seenNew.has(t.mint)) card.classList.add("fresh");
      }
      if (col === "new") ui.seenNew.add(t.mint);
      updateCard(card, t, snap.t);
      keep.add(key);
      if (prev.nextElementSibling !== card) prev.after(card);
      prev = card;
    }
    for (const [key, card] of ui.cards) {
      if (key.startsWith(col + ":") && !keep.has(key)) {
        card.remove();
        ui.cards.delete(key);
      }
    }
  }
  ui.started = true;
}

/* ---------- header status ---------- */
function pill(cls, parts) {
  const s = el("span", cls);
  if (cls.includes("dotted")) s.append(el("i", "dot"));
  for (const p of parts) s.append(typeof p === "string" ? p : p);
  return s;
}
function renderStatus(h) {
  const out = [];
  const feedOn = h.feed === "live";
  out.push(pill("dotted" + (feedOn ? " on" : " warn"), [feedOn ? "Live feed" : "Feed " + h.feed]));
  out.push(pill("", [el("b", null, String(h.launches)), " launches a minute"]));
  if (h.sol) out.push(pill("", ["SOL ", el("b", null, "$" + h.sol.toFixed(2))]));
  if (h.stream) {
    const on = h.stream.status === "live";
    const parts = !on ? ["Live trades " + h.stream.status]
      : h.stream.live === 0 ? ["Live trades start when a token reaches Final Stretch"]
      : ["Following ", el("b", null, String(h.stream.live)), h.stream.live === 1 ? " token trade by trade" : " tokens trade by trade"];
    if (on && h.stream.creditsPerHour != null) parts.push(" (≈" + count(h.stream.creditsPerHour) + " credits/h)");
    out.push(pill("dotted" + (on ? " live" : " warn"), parts));
  }
  if (h.rpc) {
    if (h.rpc.holders) out.push(pill("", [h.rpc.label + " ", el("b", null, count(h.rpc.credits)), " credits used"]));
    else out.push(pill("warn", ["Add a free Helius key for holders and launch checks"]));
  }
  if (h.wallets) out.push(pill("", ["Tracking ", el("b", null, String(h.wallets)), " wallets"]));
  if (ui.paused) out.push(pill("warn", ["Paused: press space to resume"]));
  $("#status").replaceChildren(...out);
}

/* ---------- alerts ---------- */
const BELL_TEXT = /( bought | sold |dev sold|curve complete|migrated token)/;
function renderAlerts(alerts, now) {
  const list = $("#alerts");
  if (!alerts.length) return;
  const items = alerts.map((a) => {
    const li = el("li", a.level);
    li.append(el("time", null, clock(a.at)));
    li.append(el("span", "who", a.symbol && a.symbol !== "?" ? a.symbol : short(a.mint)));
    li.append(el("span", "what", a.text));
    li.addEventListener("click", () => openDrawer(a.mint));
    return li;
  });
  list.replaceChildren(...items);
  const fresh = alerts.filter((a) => a.at > ui.lastAlert);
  if (ui.lastAlert && ui.sound && fresh.some((a) => BELL_TEXT.test(a.text))) beep();
  ui.lastAlert = Math.max(ui.lastAlert, ...alerts.map((a) => a.at));
}
function beep() {
  try {
    const ctx = ui.audio || (ui.audio = new AudioContext());
    const o = ctx.createOscillator(), g = ctx.createGain();
    o.frequency.value = 880;
    g.gain.setValueAtTime(0.12, ctx.currentTime);
    g.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.18);
    o.connect(g).connect(ctx.destination);
    o.start();
    o.stop(ctx.currentTime + 0.2);
  } catch {
    /* no audio available */
  }
}

/* ---------- copy & toast ---------- */
let toastTimer = null;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 2600);
}
async function copyAddress(mint, symbol) {
  try {
    await navigator.clipboard.writeText(mint);
    toast(`Copied ${symbol || "the"} address`);
  } catch {
    toast(mint);
  }
}

/* ---------- drawer ---------- */
function chartSvg(hist) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 400 120");
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("class", "spark");
  if (!hist || hist.length < 2) return svg;
  const t0 = hist[0][0], t1 = hist[hist.length - 1][0] || t0 + 1;
  const vals = hist.map((p) => p[1]);
  const lo = Math.min(...vals), hi = Math.max(...vals), span = hi - lo || hi || 1;
  const pts = hist.map(([ts, v]) => [((ts - t0) / (t1 - t0 || 1)) * 400, 116 - ((v - lo) / span) * 110]);
  const line = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join("");
  const up = vals[vals.length - 1] >= vals[0];
  svg.setAttribute("class", "spark " + (up ? "up" : "down"));
  for (const [cls, d] of [["area", line + "L400 120L0 120Z"], ["line", line]]) {
    const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p.setAttribute("class", cls);
    p.setAttribute("d", d);
    svg.append(p);
  }
  return svg;
}

function tweetCard(x, fallbackUrl) {
  const box = el("div", "tw");
  if (!x) {
    box.append(el("p", "explain", "Couldn't load this from X. It may be deleted, private, or X may be limiting requests."));
    if (fallbackUrl) box.append(link(fallbackUrl, "Open it on X"));
    return box;
  }
  const a = x.author || {};
  const head = el("div", "tw-head");
  const av = el("img");
  av.alt = "";
  const src = twimg(a.avatar);
  if (src) av.src = src;
  head.append(av);
  const who = el("div");
  who.append(el("b", null, a.name || a.handle || ""));
  const meta = [];
  if (a.handle) meta.push("@" + a.handle);
  if (a.followers != null) meta.push(count(a.followers) + " followers");
  if (joinedYear(a.joined)) meta.push("on X since " + joinedYear(a.joined));
  who.append(el("span", null, meta.join(", ")));
  head.append(who);
  box.append(head);
  if (x.kind === "tweet") {
    box.append(el("p", "tw-text", x.text || ""));
    const media = (x.media || []).map((m) => twimg(m.thumb)).filter(Boolean);
    if (media.length) {
      const grid = el("div", "tw-media");
      for (const m of media) {
        const img = el("img");
        img.alt = "";
        img.loading = "lazy";
        img.src = m;
        grid.append(img);
      }
      box.append(grid);
    }
    if (x.quote && x.quote.text) {
      const q = el("div", "tw-quote");
      q.append(el("b", null, "@" + ((x.quote.author || {}).handle || "") + " "));
      q.append(x.quote.text);
      box.append(q);
    }
    const foot = el("div", "tw-foot");
    if (x.created_at) foot.append(el("span", null, new Date(x.created_at).toLocaleString()));
    for (const [k, label] of [["likes", "likes"], ["retweets", "reposts"], ["replies", "replies"], ["views", "views"]]) {
      if (x[k] != null) foot.append(el("span", null, count(x[k]) + " " + label));
    }
    foot.append(link(x.url, "Open on X"));
    box.append(foot);
  } else {
    if (x.bio) box.append(el("p", "tw-text", x.bio));
    const foot = el("div", "tw-foot");
    if (x.tweets != null) foot.append(el("span", null, count(x.tweets) + " posts"));
    foot.append(link(x.url, "Open on X"));
    box.append(foot);
  }
  return box;
}

function renderDrawer(d, now) {
  const body = $("#drawerBody");
  const keepScroll = $("#drawer").scrollTop;
  const parts = [];

  const head = el("div", "d-head");
  const logo = el("div", "logo");
  if (d.logo) {
    const img = el("img");
    img.alt = "";
    img.src = "/logo/" + encodeURIComponent(d.mint);
    img.addEventListener("error", () => { img.hidden = true; });
    logo.append(img);
  } else {
    logo.append(el("span", "initials", (d.symbol || "?").replace(/^\$/, "").slice(0, 2).toUpperCase()));
  }
  head.append(logo);
  const title = el("div");
  const h3 = el("h3", null, d.symbol || "?");
  h3.id = "d-symbol";
  title.append(h3);
  const since = now - (d.migrated || d.created);
  const grade = { ok: "No red flags found", warn: "Some warnings", danger: "Red flags", unknown: "Not checked yet" }[d.grade];
  title.append(el("p", null, [d.name, (d.migrated ? "migrated " : "launched ") + age(since) + " ago", grade].filter(Boolean).join(", ")));
  head.append(title);
  const close = el("button", "close", "×");
  close.type = "button";
  close.setAttribute("aria-label", "Close");
  close.addEventListener("click", closeDrawer);
  head.append(close);
  parts.push(head);

  const ca = el("div", "ca");
  ca.append(el("code", null, d.mint));
  const copy = el("button", "ctl", "Copy address");
  copy.type = "button";
  copy.addEventListener("click", () => copyAddress(d.mint, d.symbol));
  ca.append(copy);
  parts.push(ca);
  const links = el("div", "links");
  links.append(link(d.links.pump, "pump.fun"), link(d.links.dexscreener, "DexScreener"), link(d.links.solscan, "Solscan"));
  if (d.links.creator) links.append(link(d.links.creator, "Creator wallet"));
  for (const [k, label] of [["x", "X"], ["telegram", "Telegram"], ["website", "Website"]]) {
    if (d.socials[k]) links.append(link(d.socials[k], label));
  }
  parts.push(links);

  const chart = el("div", "d-chart");
  chart.append(el("div", "mc", money(d.mcap)));
  const axis = el("div", "axis");
  if (d.hist && d.hist.length > 1) {
    chart.append(chartSvg(d.hist));
    axis.append(el("span", null, age(now - d.hist[0][0]) + " ago"), el("span", null, "now"));
  } else {
    axis.append(el("span", null, "Market cap. The chart fills in as trades come in."));
  }
  chart.append(axis);
  parts.push(chart);

  const grid = el("div", "grid");
  const cell = (label, value) => { const c = el("div"); c.append(el("em", null, label), el("b", null, value)); return c; };
  grid.append(
    cell("Volume 5m", money(d.vol5m)), cell("Volume 1h", money(d.vol1h)), cell("Trades 1h", d.tx1h == null ? "—" : count(d.tx1h)),
    cell("Holders", d.holders == null ? "—" : count(d.holders) + (d.holdersCapped ? "+" : "")),
    cell("Top 10", d.top10 == null ? "—" : pct(d.top10)), cell("Dev holds", d.devSold ? "sold" : d.dev == null ? "—" : pct(d.dev)),
    d.migrated ? cell("Liquidity", money(d.liq)) : cell("Curve", d.progress == null ? "?" : pct(d.progress * 100)),
    cell(d.migrated ? "Change 1h" : "Change 5m", d.migrated ? signed(d.ch1h) || "—" : signed(d.vel5m) || "—"),
  );
  parts.push(grid);

  const risk = el("section");
  risk.append(el("h4", null, "Risk checks"));
  const flags = el("ul", "flags");
  if (d.flags.length) for (const [lvl, msg] of d.flags) flags.append(el("li", lvl, msg));
  else flags.append(el("li", d.grade === "unknown" ? "" : "ok", d.grade === "unknown" ? "Checks haven't run yet." : "No red flags found. That doesn't make it safe."));
  if (d.bundle != null) flags.append(el("li", "", `Launch: ${pct(d.bundle)} bought in the launch block by ${d.bundleW} other wallet(s), ${pct(d.snipers)} in the next second by ${d.snipersW}.`));
  risk.append(flags);
  risk.append(el("p", "explain", "Top 10 and dev shares leave out the bonding curve and pools. Bundles are buys by other wallets in the same block as the launch, often the creator's own wallets; snipers are bots buying in the first second."));
  parts.push(risk);

  if (d.socials.x) {
    const sec = el("section");
    const kind = d.x ? d.x.kind : "";
    sec.append(el("h4", null, kind === "tweet" ? "Linked tweet" : kind === "profile" ? "Linked X account" : "Linked on X"));
    if (kind === "tweet" || kind === "profile") sec.append(tweetCard(d.xFull, d.socials.x));
    else sec.append(link(d.socials.x, "Open the link on X"));
    parts.push(sec);
  }

  if (d.trades && d.trades.length) {
    const sec = el("section");
    sec.append(el("h4", null, "Latest trades"));
    const ul = el("ul", "trades");
    for (const [ago, isBuy, sol, , who, tracked] of d.trades.slice(0, 40)) {
      const li = el("li");
      li.append(el("span", "dim", age(ago) + " ago"), el("span", isBuy ? "up" : "down", isBuy ? "Buy" : "Sell"),
        el("b", null, sol.toFixed(sol >= 10 ? 1 : 3) + " SOL"), el("span", tracked ? "tracked" : "dim", (tracked ? "★ " : "") + who));
      ul.append(li);
    }
    sec.append(ul);
    parts.push(sec);
  }

  body.replaceChildren(...parts);
  $("#drawer").scrollTop = keepScroll;
}

async function loadDrawer(mint) {
  try {
    const res = await fetch("/api/token/" + encodeURIComponent(mint), { cache: "no-store" });
    if (!res.ok) throw new Error(res.status === 404 ? "That token isn't on the dashboard anymore." : "Couldn't load that token.");
    const d = await res.json();
    if (ui.drawerMint === mint) renderDrawer(d, ui.snap ? ui.snap.t : Date.now() / 1000);
  } catch (e) {
    if (ui.drawerMint === mint) {
      toast(e.message);
      closeDrawer();
    }
  }
}
function openDrawer(mint) {
  ui.drawerMint = mint;
  $("#drawerBody").replaceChildren(el("p", "explain", "Loading…"));
  $("#drawer").classList.add("open");
  $("#drawer").setAttribute("aria-hidden", "false");
  $("#scrim").hidden = false;
  $("#drawer").focus();
  loadDrawer(mint);
  clearInterval(ui.drawerTimer);
  ui.drawerTimer = setInterval(() => loadDrawer(mint), 3000);
}
function closeDrawer() {
  ui.drawerMint = null;
  clearInterval(ui.drawerTimer);
  $("#drawer").classList.remove("open");
  $("#drawer").setAttribute("aria-hidden", "true");
  $("#scrim").hidden = true;
}

/* ---------- connection ---------- */
let retry = 1000;
function connect() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.addEventListener("open", () => {
    $("#banner").hidden = true;
    retry = 1000;
  });
  ws.addEventListener("message", (e) => {
    let snap;
    try { snap = JSON.parse(e.data); } catch { return; }
    ui.snap = snap;
    renderStatus(snap.header);
    renderAlerts(snap.alerts || [], snap.t);
    if (!ui.paused) render();
  });
  ws.addEventListener("close", () => {
    const b = $("#banner");
    b.textContent = "Lost the connection to memescreen. Is it still running? Reconnecting…";
    b.hidden = false;
    setTimeout(connect, retry);
    retry = Math.min(retry * 2, 10000);
  });
}

/* ---------- controls ---------- */
function setPaused(p) {
  ui.paused = p;
  const btn = $("#pauseBtn");
  btn.setAttribute("aria-pressed", String(p));
  btn.textContent = p ? "Resume" : "Pause";
  if (ui.snap) renderStatus(ui.snap.header);
  if (!p) render();
}

function initFilters() {
  const f = ui.filters;
  const num = (id, key) => {
    const input = $(id);
    input.value = f[key] ?? "";
    input.addEventListener("input", () => {
      const v = input.value.trim() === "" ? null : Number(input.value);
      ui.filters[key] = v != null && isFinite(v) ? v : null;
      changed();
    });
  };
  const check = (id, key) => {
    const input = $(id);
    input.checked = !!f[key];
    input.addEventListener("change", () => { ui.filters[key] = input.checked; changed(); });
  };
  const changed = () => {
    saveFilters();
    const n = activeFilterCount();
    $("#filterCount").textContent = String(n);
    $("#filterCount").hidden = n === 0;
    render();
  };
  num("#fMaxDev", "maxDev");
  num("#fMinMcap", "minMcap");
  num("#fMinHolders", "minHolders");
  check("#fHideDanger", "hideDanger");
  check("#fSocials", "socials");
  check("#fTweet", "tweet");
  $("#fReset").addEventListener("click", () => {
    ui.filters = {};
    for (const id of ["#fMaxDev", "#fMinMcap", "#fMinHolders"]) $(id).value = "";
    for (const id of ["#fHideDanger", "#fSocials", "#fTweet"]) $(id).checked = false;
    changed();
  });
  changed();
}

function init() {
  initFilters();
  $("#filtersBtn").addEventListener("click", () => {
    const panel = $("#filters");
    panel.hidden = !panel.hidden;
    $("#filtersBtn").setAttribute("aria-expanded", String(!panel.hidden));
  });
  $("#pauseBtn").addEventListener("click", () => setPaused(!ui.paused));
  $("#soundBtn").addEventListener("click", () => {
    ui.sound = !ui.sound;
    $("#soundBtn").setAttribute("aria-pressed", String(ui.sound));
    $("#soundBtn").textContent = ui.sound ? "Sound on" : "Sound off";
    if (ui.sound) beep();
  });
  $("#search").addEventListener("input", (e) => { ui.search = e.target.value.trim().toLowerCase(); render(); });
  $("#scrim").addEventListener("click", closeDrawer);
  for (const b of document.querySelectorAll(".tabs button")) {
    b.addEventListener("click", () => {
      $("#board").dataset.tab = b.dataset.tab;
      for (const o of document.querySelectorAll(".tabs button")) o.setAttribute("aria-pressed", String(o === b));
    });
  }
  document.addEventListener("keydown", (e) => {
    const typing = e.target.matches("input, textarea");
    if (e.key === "Escape") {
      if (ui.drawerMint) closeDrawer();
      else if (!$("#filters").hidden) $("#filtersBtn").click();
    } else if (e.key === "/" && !typing) {
      e.preventDefault();
      $("#search").focus();
    } else if (e.key === " " && !typing && !e.target.closest("button")) {
      e.preventDefault();
      setPaused(!ui.paused);
    }
  });
  connect();
}

init();
