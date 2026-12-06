"use strict";
// All dynamic text is inserted with textContent (never innerHTML) because market/news data is untrusted.
const $app = document.getElementById("app");
const state = { tab: "today", scan: null, scanStatus: null, pf: null, settings: null, lookup: null, busy: {} };
const H = { "X-Requested-With": "StockAdvisor" };

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "var") for (const [n, val] of Object.entries(v)) el.style.setProperty(n, val);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const inr = (n) => (n === null || n === undefined ? "–" : "₹" + Number(n).toLocaleString("en-IN", { maximumFractionDigits: 0 }));
const num = (n, d = 1) => (n === null || n === undefined ? "–" : Number(n).toFixed(d));
const sgn = (n, d = 1) => (n === null || n === undefined ? "–" : (n >= 0 ? "+" : "") + Number(n).toFixed(d));

async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: "same-origin", ...opts, headers: { ...H, ...(opts.headers || {}) } });
  if (r.status === 401 && path !== "/api/login") { renderLogin(); throw new Error("auth"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(data.error || "Request failed"), { data });
  return data;
}

// ------------------------------------------------------------------ components
const ICONS = {
  today: "M3 12l9-9 9 9M5 10v10h5v-6h4v6h5V10",
  check: "M11 4a7 7 0 100 14 7 7 0 000-14zM21 21l-5-5",
  portfolio: "M4 7h16v12H4zM9 7V4h6v3",
  settings: "M12 8a4 4 0 100 8 4 4 0 000-8zM4 12h2M18 12h2M12 4v2M12 18v2",
};
function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("fill", "none"); s.setAttribute("stroke", "currentColor");
  s.setAttribute("stroke-width", "2"); s.setAttribute("stroke-linecap", "round"); s.setAttribute("stroke-linejoin", "round");
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path"); p.setAttribute("d", ICONS[name]); s.append(p);
  return s;
}
function actionClass(a) {
  a = (a || "").toUpperCase();
  if (a.startsWith("BUY") || a.startsWith("HOLD / ADD") || a.includes("CONTINUE")) return "good";
  if (a.startsWith("SELL") || a.startsWith("EXIT") || a.includes("AVOID")) return "bad";
  if (a.startsWith("REDUCE") || a.startsWith("TRIM") || a.startsWith("PAUSE") || a.startsWith("WEAK") || a.includes("DO NOT ADD")) return "warn";
  return "";
}
function confLabel(c) { return c >= 65 ? "High" : c >= 40 ? "Moderate" : "Low"; }
function meter(v, cls) { return h("div", { class: "meter " + (cls || ""), role: "meter", "aria-valuenow": Math.round(v), "aria-valuemin": 0, "aria-valuemax": 100 }, h("i", { var: { "--v": Math.max(2, Math.min(100, v)) } })); }
function spark(vals) {
  if (!vals || vals.length < 2) return null;
  const ns = "http://www.w3.org/2000/svg";
  const min = Math.min(...vals), max = Math.max(...vals), w = 300, ht = 56;
  const pts = vals.map((v, i) => `${(i / (vals.length - 1) * w).toFixed(1)},${(ht - 4 - (v - min) / ((max - min) || 1) * (ht - 8)).toFixed(1)}`).join(" ");
  const s = document.createElementNS(ns, "svg"); s.setAttribute("viewBox", `0 0 ${w} ${ht}`); s.setAttribute("preserveAspectRatio", "none"); s.setAttribute("class", "spark"); s.setAttribute("role", "img"); s.setAttribute("aria-label", "90 day price chart");
  const p = document.createElementNS(ns, "polyline"); p.setAttribute("points", pts); s.append(p); return s;
}
function bullets(list, cls) { return list && list.length ? h("ul", { class: "pm " + cls }, list.map((t) => h("li", {}, t))) : null; }
function spin(msg) { return h("div", { class: "card row" }, h("span", { class: "spinner" }), h("span", { class: "mute" }, msg)); }
function disclaimer() { return h("p", { class: "mute small" }, "Research aid, not investment advice. Markets are uncertain and you can lose money. Never invest money you cannot afford to lose."); }

function priceLine(a, pc) {
  const chg = a.day_change_pct;
  const cls = pc && pc.status === "mismatch" ? "notice err" : pc && pc.status === "verified" ? "notice ok" : "notice";
  return h("div", {}, h("div", { class: "row sb" }, h("span", { class: "big" }, "₹" + a.price),
    chg != null ? h("span", { class: chg >= 0 ? "up" : "down" }, `${sgn(chg, 2)}% today (prev close ₹${a.prev_close})`) : null),
    pc ? h("div", { class: cls }, pc.text) : null);
}
function positionCard(p) {
  return h("div", { class: "card" }, h("h2", {}, "Your position"),
    h("div", { class: "row sb" }, h("span", { class: "big " + (p.pnl >= 0 ? "up" : "down") }, `${sgn(p.pnl_pct)}%`), h("span", { class: "pill " + actionClass(p.action) }, p.action)),
    h("dl", { class: "kv" }, h("dt", {}, "Bought at"), h("dd", {}, "₹" + p.avg_price), h("dt", {}, "Quantity"), h("dd", {}, p.qty), h("dt", {}, "Value now"), h("dd", {}, inr(p.value)),
      h("dt", {}, "Profit / loss"), h("dd", { class: p.pnl >= 0 ? "up" : "down" }, inr(p.pnl)), h("dt", {}, "Exit if it closes below"), h("dd", { class: "down" }, `₹${p.stop} (${p.stop_distance_pct}% away)`)),
    bullets(p.why, "neu"), h("p", { class: "mute small" }, "Source of buy price: " + p.source + ". Today's red/green change (as on Groww) is different from your overall profit or loss."));
}
function confidenceBlock(a) {
  const c = a.confidence, hist = c.history || {};
  const cls = c.score < 40 ? "red" : c.score < 65 ? "amber" : "";
  return h("div", {},
    h("div", { class: "row sb" }, h("strong", {}, `Conviction: ${confLabel(c.score)} (${c.score}/100)`), h("span", { class: "mute small" }, `score ${num(a.score, 0)}`)),
    meter(c.score, cls),
    h("p", { class: "mute small" }, "This is how strongly the signals line up and how much edge similar setups had historically. It is NOT a probability of profit."),
    hist.n ? h("p", { class: "small" }, `History: in ${hist.n.toLocaleString("en-IN")} similar past cases the stock was higher after ${hist.horizon_days} trading days ${num(hist.win_rate * 100, 0)}% of the time (all stocks: ${num(hist.base_rate * 100, 0)}%), average ${sgn(hist.avg_return * 100)}%.`) : null);
}
function planBlock(a) {
  const p = a.plan;
  return h("dl", { class: "kv" },
    h("dt", {}, "Price"), h("dd", {}, "₹" + p.price),
    h("dt", {}, "Entry zone"), h("dd", {}, `₹${p.entry_zone[0]} – ₹${p.entry_zone[1]}`),
    h("dt", {}, "Stop-loss (exit if hit)"), h("dd", { class: "down" }, `₹${p.stop_loss} (−${p.risk_pct}%)`),
    h("dt", {}, "Target 1 / Target 2"), h("dd", { class: "up" }, `₹${p.target_1} / ₹${p.target_2}`));
}
function analysisCard(a, title, sub) {
  return h("div", { class: "card" },
    h("div", { class: "row sb" }, h("div", {}, h("h2", {}, title), sub ? h("div", { class: "mute small" }, sub) : null), h("span", { class: "pill " + actionClass(a.action) }, a.action)),
    spark(a.spark),
    confidenceBlock(a),
    h("h3", {}, "Why"), bullets(a.reasons.positives, "pos"), bullets(a.reasons.negatives, "neg"),
    a.reasons.news ? [h("h3", {}, "Recent headlines"), bullets(a.reasons.news, "neu")] : null,
    h("h3", {}, "Trade plan"), planBlock(a),
    h("p", { class: "mute small" }, a.plan.entry_note), h("p", { class: "mute small" }, a.plan.trailing_stop_rule + " " + a.plan.time_stop));
}

// ------------------------------------------------------------------ views
function shell(content) {
  const regime = (state.scan && state.scan.regime) || null;
  const tabs = [["today", "Today"], ["check", "Check stock"], ["portfolio", "Portfolio"], ["settings", "Settings"]];
  return [
    h("header", { class: "top" }, h("h1", {}, "Stock Advisor"), regime ? h("span", { class: "pill " + (regime.bear ? "bad" : regime.label === "Bullish" ? "good" : "warn") }, "Market: " + regime.label) : null,
      h("button", { class: "sec", onclick: logout, "aria-label": "Sign out" }, "Sign out")),
    content,
    h("nav", { class: "tabs", "aria-label": "Sections" }, h("div", { class: "in" }, tabs.map(([k, t]) =>
      h("button", { "aria-current": state.tab === k ? "page" : null, onclick: () => { state.tab = k; render(); } }, icon(k === "check" ? "check" : k), t)))),
  ];
}
function mount(content) { $app.replaceChildren(...content.flat(Infinity).filter((x) => x && x.nodeType)); }

function renderLogin(msg) {
  mount([h("div", { class: "center" }, h("div", { class: "card" },
    h("h2", {}, "Stock Advisor"), h("p", { class: "mute" }, "Private dashboard. Sign in to continue."),
    h("form", { onsubmit: async (e) => {
      e.preventDefault();
      const pw = e.target.elements.pw.value;
      try { await api("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password: pw }) }); init(); }
      catch (err) { renderLogin(err.message); }
    } }, h("label", { for: "pw" }, "Password"), h("input", { id: "pw", name: "pw", type: "password", autocomplete: "current-password", required: true, autofocus: true }),
    msg ? h("div", { class: "notice err", role: "alert" }, msg) : null, h("p", {}, h("button", { type: "submit" }, "Sign in")))))]);
}
async function logout() { try { await api("/api/logout", { method: "POST" }); } catch (e) {} renderLogin(); }

function render() {
  const views = { today: viewToday, check: viewCheck, portfolio: viewPortfolio, settings: viewSettings };
  mount(shell(views[state.tab]()));
}

function ideaCard(b) {
  const p = b.plan;
  return h("div", { class: "card idea", role: "button", tabindex: "0", onclick: () => openLookup(b.symbol), onkeydown: (e) => { if (e.key === "Enter") openLookup(b.symbol); } },
    h("div", { class: "row sb" }, h("div", {}, h("strong", {}, b.symbol), h("div", { class: "mute small" }, b.name + (b.sector ? " · " + b.sector : ""))),
      h("span", { class: "pill " + actionClass(b.action) }, b.action)),
    h("div", { class: "row" }, h("span", { class: "small mute" }, "Conviction"), meter(b.confidence.score, b.confidence.score < 40 ? "red" : b.confidence.score < 65 ? "amber" : ""), h("strong", {}, b.confidence.score)),
    h("div", { class: "small mute" }, `₹${p.price} · entry ₹${p.entry_zone[0]}–${p.entry_zone[1]} · stop ₹${p.stop_loss} · target ₹${p.target_1}`));
}

function viewToday() {
  const s = state.scan, st = state.scanStatus || {};
  const out = [];
  if (!s) out.push(h("div", { class: "card" }, h("h2", {}, "No scan yet"), h("p", { class: "mute" }, "Scan the Nifty 500 to find today's best setups. It takes about a minute.")));
  else {
    const r = s.regime || {};
    out.push(h("div", { class: "card" }, h("div", { class: "row sb" }, h("h2", {}, "Market today"), h("span", { class: "mute small" }, new Date(s.generated_at).toLocaleString())),
      h("p", { class: "mute" }, r.note || ""),
      h("dl", { class: "kv" }, h("dt", {}, "Nifty 50"), h("dd", {}, r.nifty ? `${r.nifty} (${sgn(r.vs_200dma_pct)}% vs 200-day)` : "–"),
        h("dt", {}, "Stocks above 200-day avg"), h("dd", {}, s.breadth_above_200dma_pct != null ? s.breadth_above_200dma_pct + "%" : "–"),
        h("dt", {}, "Liquid stocks scored"), h("dd", {}, s.scored))));
  }
  out.push(h("div", { class: "row" }, h("button", { onclick: runScan, disabled: st.running }, st.running ? `Scanning… ${Math.round((st.progress || 0) * 100)}%` : "Run scan now")));
  if (st.error) out.push(h("div", { class: "notice err" }, st.error));
  if (s) {
    out.push(h("h2", {}, "Best setups right now"));
    out.push(s.buys.length ? s.buys.map(ideaCard) : h("div", { class: "card" }, "No strong setups today. Doing nothing is a valid position."));
    out.push(h("details", { class: "card" }, h("summary", {}, "Weakest trends (avoid / candidates to sell if you own them)"), s.avoid.map((b) =>
      h("div", { class: "row sb small" }, h("span", {}, b.symbol + " · " + b.name), h("span", { class: "pill bad" }, num(b.score, 0))))));
    out.push(h("p", { class: "mute small" }, "Tap an idea for the full analysis. Ideas are ranked by signal score weighted by conviction; the edge is modest, so always use the stop-loss and small position sizes."));
  }
  out.push(disclaimer());
  return out;
}

function viewCheck() {
  const L0 = state.lookup || {};
  const out = [h("div", { class: "card" }, h("h2", {}, "Is this stock a good buy (or hold)?"),
    h("form", { onsubmit: (e) => { e.preventDefault(); const f = e.target.elements; openLookup(f.q.value, f.price.value, f.qty.value); } },
      h("label", { for: "q" }, "Company name or NSE ticker"),
      h("input", { id: "q", name: "q", type: "text", placeholder: "e.g. RELIANCE, TCS, Engineers India", autocomplete: "off", autocapitalize: "characters", value: L0.q || "", maxlength: 40, required: true }),
      h("div", { class: "row" }, h("div", { class: "grow" }, h("label", { for: "price" }, "I own it: my buy price ₹ (optional)"), h("input", { id: "price", name: "price", type: "number", step: "any", min: "0", inputmode: "decimal", value: L0.price || "" })),
        h("div", { class: "grow" }, h("label", { for: "qty" }, "Quantity (optional)"), h("input", { id: "qty", name: "qty", type: "number", step: "any", min: "0", inputmode: "decimal", value: L0.qty || "" }))),
      h("p", {}, h("button", { type: "submit", disabled: state.busy.lookup }, "Analyse"))))];
  const L = state.lookup;
  if (state.busy.lookup) out.push(spin("Analysing…"));
  else if (L && L.error) out.push(h("div", { class: "notice err" }, L.error));
  else if (L && L.data) {
    const d = L.data, a = d.analysis;
    out.push(h("div", { class: "card" }, h("div", { class: "row sb" }, h("div", {}, h("div", { class: "big" }, d.verdict), h("div", { class: "mute" }, `${d.name} (${d.symbol})`))),
      priceLine(a, d.price_check)));
    if (d.position) out.push(positionCard(d.position));
    if (d.expectation) out.push(h("div", { class: "notice" }, d.expectation));
    out.push(analysisCard(a, d.name, d.symbol));
    if (d.sizing) out.push(h("div", { class: "card" }, h("h2", {}, "How much?"), d.sizing.qty ? [
      h("dl", { class: "kv" }, h("dt", {}, "Suggested quantity"), h("dd", {}, `${d.sizing.qty} share(s) ≈ ${inr(d.sizing.amount)}`),
        h("dt", {}, "Max loss if stop hits"), h("dd", { class: "down" }, inr(d.sizing.max_loss_at_stop)), h("dt", {}, "Charges (buy+sell, approx.)"), h("dd", {}, inr(d.sizing.est_round_trip_cost))),
      h("p", { class: "mute small" }, d.sizing.rule)] : h("p", { class: "mute" }, d.sizing.note)));
    if (d.fundamentals && (d.fundamentals.pe || d.fundamentals.roe)) out.push(h("div", { class: "card" }, h("h2", {}, "Fundamentals"), h("dl", { class: "kv" },
      h("dt", {}, "P/E"), h("dd", {}, num(d.fundamentals.pe)), h("dt", {}, "Return on equity"), h("dd", {}, d.fundamentals.roe != null ? num(d.fundamentals.roe * 100, 0) + "%" : "–"), h("dt", {}, "Sector"), h("dd", {}, d.fundamentals.sector || "–"))));
    if (d.candidates && d.candidates.length) out.push(h("p", { class: "mute small" }, "Other matches: ", d.candidates.map((c) => h("a", { href: "#", onclick: (e) => { e.preventDefault(); openLookup(c.symbol); } }, c.symbol + " "))));
  }
  out.push(disclaimer());
  return out;
}
async function openLookup(q, price, qty) {
  state.tab = "check"; state.lookup = { q, price, qty }; state.busy.lookup = true; render(); window.scrollTo(0, 0);
  let url = "/api/lookup?q=" + encodeURIComponent(q);
  if (price) url += "&price=" + encodeURIComponent(price);
  if (price && qty) url += "&qty=" + encodeURIComponent(qty);
  try { state.lookup = { q, price, qty, data: await api(url) }; }
  catch (e) { if (e.message !== "auth") state.lookup = { q, price, qty, error: e.message }; }
  state.busy.lookup = false; render();
}

async function runScan() {
  try { state.scanStatus = (await api("/api/scan/run", { method: "POST" })).status; render(); pollScan(); } catch (e) {}
}
async function pollScan() {
  for (let i = 0; i < 300; i++) {
    await new Promise((r) => setTimeout(r, 2500));
    try { const d = await api("/api/scan"); state.scan = d.scan; state.scanStatus = d.status; if (state.tab === "today") render(); if (!d.status.running) return; } catch (e) { return; }
  }
}

// ---- portfolio
function holdingCard(it) {
  const v = it.verdict || {}, a = it.analysis;
  const isMf = it.kind === "mf";
  return h("div", { class: "card" },
    h("div", { class: "row sb" }, h("div", {}, h("strong", {}, it.name), h("div", { class: "mute small" }, isMf ? `${it.category} · ${it.sub_category}` : `${it.qty} sh @ ₹${num(it.avg_price, 2)}`)),
      h("span", { class: "pill " + actionClass(v.action) }, v.action)),
    h("dl", { class: "kv" }, h("dt", {}, "Value"), h("dd", {}, inr(it.value)),
      it.day_change_pct != null ? [h("dt", {}, "Today"), h("dd", { class: it.day_change_pct >= 0 ? "up" : "down" }, `${sgn(it.day_change_pct, 2)}% (${inr(it.day_pnl)})`)] : null,
      h("dt", {}, "Total P&L (since you bought)"), h("dd", { class: it.pnl >= 0 ? "up" : "down" }, `${inr(it.pnl)} (${sgn(it.pnl_pct)}%)`),
      isMf && it.xirr_pct != null ? [h("dt", {}, "XIRR (annualised)"), h("dd", {}, sgn(it.xirr_pct) + "%")] : null,
      isMf && it.sip ? [h("dt", {}, "Active SIP"), h("dd", {}, `${inr(it.sip.monthly_amount)}/month`)] : null,
      a && a.score !== undefined ? [h("dt", {}, "Signal score / conviction"), h("dd", {}, `${num(a.score, 0)} / ${a.confidence.score}`)] : null,
      !isMf && it.trailing_stop ? [h("dt", {}, "Trailing stop"), h("dd", {}, "₹" + it.trailing_stop)] : null,
      isMf && it.performance && it.performance.from_peak_pct != null ? [h("dt", {}, "From 1-year peak"), h("dd", { class: "down" }, sgn(it.performance.from_peak_pct) + "%")] : null),
    it.price_check ? h("div", { class: "small " + (it.price_check.status === "mismatch" ? "down" : "mute") }, (it.price_check.status === "verified" ? "✓ " : it.price_check.status === "mismatch" ? "⚠ " : "") + it.price_check.text) : null,
    isMf && it.nav_date ? h("div", { class: "small mute" }, `NAV as of ${it.nav_date} (AMFI; funds update once a day, in the evening).`) : null,
    h("details", {}, h("summary", {}, "Why this verdict"), bullets(v.why, "neu"),
      isMf && v.sip && v.sip !== "n/a" ? h("p", { class: "small" }, "SIP: " + v.sip) : null,
      a && a.reasons ? [bullets(a.reasons.positives, "pos"), bullets(a.reasons.negatives, "neg")] : null));
}

function uploadCard(summary) {
  const input = h("input", { type: "file", accept: ".xlsx", multiple: true, id: "files", "aria-label": "Choose Groww export files" });
  const msg = h("div", { id: "upmsg" });
  const go = async () => {
    if (!input.files.length) return;
    const fd = new FormData(); for (const f of input.files) fd.append("files", f);
    msg.replaceChildren(h("span", { class: "spinner" }));
    try {
      const r = await api("/api/portfolio/upload", { method: "POST", body: fd });
      state.importMsg = r;                      // kept on screen: the page re-renders after loading the new portfolio
      state.pf = null; await loadPortfolio();
      window.scrollTo(0, 0);
    } catch (e) { msg.replaceChildren(h("div", { class: "notice err" }, e.message)); }
  };
  return h("div", { class: "card" }, h("h2", {}, summary && summary.has_data ? "Update your data" : "Import your Groww data"),
    h("p", { class: "mute small" }, "In Groww: Profile → Reports. Download: Stocks Holdings statement, Mutual Funds Holdings statement, Stocks Order history, Mutual Funds Order history, Stocks P&L. Select all files here. Your name/PAN/phone in the files are discarded; data is encrypted on this computer."),
    summary && summary.missing && summary.missing.length && summary.has_data ? h("p", { class: "mute small" }, "Not yet imported: " + summary.missing.join(", ").replaceAll("_", " ")) : null,
    h("div", { class: "drop" }, input), h("p", {}, h("button", { onclick: go }, "Import")), msg);
}

function importBanner() {
  const r = state.importMsg;
  if (!r) return null;
  return h("div", { class: "card" },
    ...r.imported.map((i) => h("div", { class: "notice ok" }, `✓ Imported ${i.type.replaceAll("_", " ")} (${i.rows} rows)`)),
    ...r.errors.map((e) => h("div", { class: "notice err" }, `${e.file}: ${e.error}`)),
    r.imported.length ? h("p", { class: "small" }, "Done. Scroll down to see what to do with each holding.") : null,
    h("button", { class: "sec", onclick: () => { state.importMsg = null; render(); } }, "OK"));
}

function viewPortfolio() {
  const P = state.pf;
  if (state.busy.pf) return [spin("Analysing your portfolio (fetching prices, trends, news)…")];
  if (!P) return [h("p", { class: "mute" }, "Loading…")];
  if (!P.analysis) return [importBanner(), uploadCard(P.summary), disclaimer()];
  const A = P.analysis, al = A.allocation;
  const out = [importBanner()];
  out.push(h("div", { class: "card" }, h("div", { class: "row sb" }, h("h2", {}, "Your portfolio"), h("span", { class: "mute small" }, "as of " + A.as_of)),
    h("div", { class: "big" }, inr(A.totals.value)),
    h("div", { class: A.totals.pnl >= 0 ? "up" : "down" }, `${sgn(A.totals.pnl, 0)} (${sgn(100 * A.totals.pnl / (A.totals.invested || 1))}%) since investing ${inr(A.totals.invested)}`),
    A.totals.day_pnl != null ? h("div", { class: "small " + (A.totals.day_pnl >= 0 ? "up" : "down") }, `Stocks today: ${sgn(A.totals.day_pnl, 0)} (one day only)`) : null,
    h("div", { class: "alloc", role: "img", "aria-label": "Allocation" },
      h("i", { class: "a1", var: { "--w": 100 * al.stocks / al.total } }), h("i", { class: "a2", var: { "--w": 100 * (al.mutual_funds - al.precious_metals) / al.total } }), h("i", { class: "a3", var: { "--w": 100 * al.precious_metals / al.total } })),
    h("div", { class: "small mute" }, `Stocks ${inr(al.stocks)} · Funds ${inr(al.mutual_funds - al.precious_metals)} · Gold/silver ${inr(al.precious_metals)} (${num(al.precious_metals_pct, 0)}%, suggested cap ${al.precious_metals_cap_pct}%)`)));
  out.push(h("h2", {}, "What to do"));
  out.push(A.actions.length ? A.actions.map((a) => h("div", { class: "card" }, h("div", { class: "row" }, h("span", { class: "pill " + (a.type === "SELL" ? "bad" : a.type === "SIP" ? "warn" : "") }, a.type), h("strong", {}, a.target.length > 60 ? "" : a.target)),
    h("p", {}, a.text), h("details", {}, h("summary", {}, "Why"), bullets(a.why, "neu")))) : h("div", { class: "card" }, "No urgent actions. Keep your plan and review weekly."));
  const R = A.redeploy;
  if (R && (R.freed_now || R.freed_monthly || (R.picks && R.picks.length))) {
    const freed = (R.freed_now || R.freed_monthly) ? `Freed up: ${inr(R.freed_now)} now + ${inr(R.freed_monthly)}/month of SIPs. ` : "";
    out.push(h("div", { class: "card" }, h("h2", {}, (R.freed_now || R.freed_monthly) ? "Where could that money go?" : "Today's stock ideas"),
      h("p", { class: "mute small" }, `${freed}Budget ${inr(R.budget)}. ${R.split_note || ""}`),
      R.core_suggestion ? h("p", {}, R.core_suggestion) : null, R.note ? h("div", { class: "notice" }, R.note) : null,
      R.picks.length ? [h("h3", {}, "Optional stock ideas (satellite)"), R.picks.map((p) => h("div", { class: "row sb small" }, h("span", {}, h("strong", {}, p.symbol), ` ${p.qty} sh ≈ ${inr(p.amount)}`),
        h("span", { class: "mute" }, `stop ₹${p.stop} · risk ${inr(p.max_loss)} · conv ${p.confidence}`)))] : null));
  }
  if (A.insights.length) out.push(h("div", { class: "card" }, h("h2", {}, "Things worth knowing"), bullets(A.insights, "neu")));
  out.push(h("h2", {}, "Stocks"), A.stocks.map(holdingCard), h("h2", {}, "Mutual funds & SIPs"), A.mutual_funds.map(holdingCard));
  out.push(h("p", {}, h("button", { class: "sec", onclick: () => loadPortfolio(true) }, "Refresh prices")));
  out.push(uploadCard(P.summary), disclaimer());
  return out;
}
async function loadPortfolio(refresh) {
  state.busy.pf = true; if (state.tab === "portfolio") render();
  try { state.pf = await api("/api/portfolio" + (refresh ? "?refresh=1" : "")); } catch (e) { if (e.message !== "auth") state.pf = { summary: {}, analysis: null }; }
  state.busy.pf = false; if (state.tab === "portfolio") render();
}

// ---- settings
function viewSettings() {
  const S = state.settings; if (!S) return [h("p", { class: "mute" }, "Loading…")];
  const f = (id, label, val, step) => [h("label", { for: id }, label), h("input", { id, type: "number", step: step || "any", value: val, min: "0" })];
  const msg = h("div", {});
  const out = [h("div", { class: "card" }, h("h2", {}, "Your rules"), h("form", { onsubmit: async (e) => {
    e.preventDefault(); const g = (n) => parseFloat(e.target.elements[n].value);
    try { await api("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ capital: g("capital"), risk_per_trade_pct: g("risk"), max_position_pct: g("maxpos"), max_precious_metals_pct: g("metals"), min_daily_turnover_cr: g("turn") }) });
      state.settings = await api("/api/settings"); state.pf = null; msg.replaceChildren(h("div", { class: "notice ok" }, "Saved.")); } catch (er) { msg.replaceChildren(h("div", { class: "notice err" }, er.message)); } } },
    f("capital", "Extra cash you can invest (₹), on top of your portfolio", S.capital), f("risk", "Max loss per trade (% of capital)", S.risk_per_trade_pct, "0.1"),
    f("maxpos", "Max % of portfolio in one stock", S.max_position_pct), f("metals", "Max % in gold + silver", S.max_precious_metals_pct), f("turn", "Ignore stocks trading less than (₹ crore/day)", S.min_daily_turnover_cr, "0.5"),
    h("p", {}, h("button", { type: "submit" }, "Save")), msg))];
  out.push(h("div", { class: "card" }, h("h2", {}, "Telegram alerts"), h("p", { class: S.telegram_configured ? "up" : "mute" }, S.telegram_configured ? "Connected" : "Not connected. Run setup.bat → Telegram step, or: python -m advisor telegram-setup"),
    S.telegram_configured ? h("button", { class: "sec", onclick: async () => { const r = await api("/api/notify/test", { method: "POST" }); alert(r.ok ? "Sent! Check Telegram." : r.error); } }, "Send test message") : null));
  out.push(h("div", { class: "card" }, h("h2", {}, "How good is this, really?"), state.backtest ? backtestView(state.backtest) : h("p", { class: "mute" }, "Loading…")));
  out.push(h("div", { class: "card" }, h("h2", {}, "Privacy & data"), h("p", { class: "mute small" }, "Everything runs on your computer. Your portfolio is stored encrypted (Windows DPAPI) outside the code folder, never uploaded or committed. Only public market data is requested from Yahoo Finance, AMFI (mfapi.in) and Google News."),
    h("button", { class: "danger", onclick: async () => { if (confirm("Delete your imported portfolio from this computer?")) { await api("/api/portfolio/clear", { method: "POST" }); state.pf = null; alert("Deleted."); } } }, "Delete my portfolio data")));
  return out;
}
function backtestView(B) {
  const c = B.calibration, r = B.report; if (!c) return h("p", {}, "No back-test data.");
  const top = c.buckets[c.buckets.length - 1], oos = r && r.simulation && r.simulation.out_of_sample;
  const o = r && r.oos && r.oos.out_of_sample, otop = o && o.buckets[o.buckets.length - 1];
  return h("div", {}, h("p", { class: "small" }, `We tested these exact rules on ${c.universe_size} Nifty 500 stocks over ~6 years (${c.n_samples.toLocaleString("en-IN")} observations).`),
    h("ul", { class: "pm neu" },
      h("li", {}, `Strongest signals (score ≥ 45) were higher after 20 trading days ${num(top.win_rate * 100, 0)}% of the time vs ${num(c.base_win_rate * 100, 0)}% for all stocks: a small edge.`),
      otop ? h("li", {}, `On data the rules never saw (2024 onward): ${num(otop.win_rate * 100, 0)}% vs ${num(o.base_win_rate * 100, 0)}% base rate.`) : null,
      oos ? h("li", {}, `Simulated trades with stop-loss and costs, 2024 onward: win rate ${num(oos.win_rate * 100, 0)}%, average ${sgn(oos.avg_return_pct)}% per trade, worst ${oos.worst_trade_pct}%.`) : null),
    h("div", { class: "notice" }, "Honest summary: this tool gives you a modest statistical tilt, risk limits and discipline. It cannot predict the market, and no tool reliably delivers big profits. Results are flattered by survivorship bias."),
    r && r.caveats ? bullets(r.caveats, "neu") : null);
}

// ------------------------------------------------------------------ init
async function init() {
  try {
    await api("/api/me");
  } catch (e) { return; }
  render();
  api("/api/scan").then((d) => { state.scan = d.scan; state.scanStatus = d.status; render(); if (d.status.running) pollScan(); }).catch(() => {});
  api("/api/settings").then((s) => { state.settings = s; if (state.tab === "settings") render(); }).catch(() => {});
  api("/api/backtest").then((b) => { state.backtest = b; if (state.tab === "settings") render(); }).catch(() => {});
  loadPortfolio();
}
document.addEventListener("visibilitychange", () => {});
init();
