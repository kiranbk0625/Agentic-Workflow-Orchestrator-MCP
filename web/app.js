"use strict";
/* Triage Desk. No framework, no build step. Every piece of text from the server goes through
   textContent (via h()), never as markup, so database text can not inject markup. */

const $ = (sel, root = document) => root.querySelector(sel);
const SVGNS = "http://www.w3.org/2000/svg";

function h(tag, attrs, ...kids) { return build(document.createElement(tag), attrs, kids); }
function s(tag, attrs, ...kids) { return build(document.createElementNS(SVGNS, tag), attrs, kids); }
function build(el, attrs, kids) {
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.setAttribute("class", v);
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

const store = {
  get(k) { try { return localStorage.getItem(k) || ""; } catch { return ""; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* storage blocked: fine */ } },
};

let token = ""; try { token = sessionStorage.getItem("token") || ""; } catch { /* ignore */ }
let current = null, data = null, tab = "result", timer = null, prevThresholds = null;
const autoOpened = new Set();

/* ------------------------------------------------------------------ wording */
const FLAG_TEXT = {
  instruction_override: "tries to override the agent's rules",
  role_hijack: "tries to change the agent's role",
  approval_bypass: "tries to skip the approval step",
  internal_names: "mentions internal tools or tables",
  sql_injection: "contains database commands",
  markup_breakout: "contains markup meant to break out of the prompt",
  bulk_write_request: "asks for a bulk change to data",
};
const STATUS_TEXT = {
  running: "Working", waiting_approval: "Needs your approval", done: "Finished",
  error: "Stopped by an error", interrupted: "Paused",
};
const ACTION_TEXT = {
  raise_reorder_threshold: "Raise reorder threshold", escalate_to_carrier: "Escalate to the carrier",
  consider_alternative_carrier: "Consider another carrier", notify_customers: "Notify customers",
  reorder_stock: "Reorder stock",
};
const ROOT_TEXT = { carrier: "Carrier", weather: "Weather", inventory: "Stock", mixed: "Several causes", unclear: "Unclear", none: "No problem found" };
const OUTCOME_TEXT = { executed: "Applied", rejected: "Rejected", failed: "Failed", not_executed: "Not applied" };
const EXAMPLES = ["Why are Chennai shipments delayed?", "Which items are low on stock?", "How is SouthLine Freight performing?", "What is wrong with shipment 1?"];

const cap = (t) => (t ? t[0].toUpperCase() + t.slice(1) : "");
const pct = (x) => (x == null ? "" : Math.round(x * 100) + "%");
function whenFromThread(id) {
  const m = /^run-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})/.exec(id || "");
  if (!m) return "";
  const d = new Date(+m[1], m[2] - 1, +m[3], +m[4], +m[5]);
  return d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

/* ------------------------------------------------------------------ api */
async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json" };
  if (token) headers.Authorization = "Bearer " + token;
  const res = await fetch(path, { ...opts, headers });
  if (res.status === 401) { await askToken(); return api(path, opts); }
  let body = null; try { body = await res.json(); } catch { /* empty body */ }
  if (!res.ok) { const err = new Error("Request failed"); err.status = res.status; err.body = body; throw err; }
  return body;
}
function askToken() {
  return new Promise((resolve) => {
    const dlg = $("#tokenDialog");
    $("#tokenForm").onsubmit = () => {
      token = $("#tokenInput").value.trim();
      try { sessionStorage.setItem("token", token); } catch { /* ignore */ }
      resolve();
    };
    if (!dlg.open) dlg.showModal();
  });
}
function messageFrom(err) {
  const d = err.body && err.body.detail;
  if (typeof d === "string") return d;
  if (d && d.message) {
    const why = (d.flags || []).map((f) => FLAG_TEXT[f]).filter(Boolean);
    return why.length ? `${d.message} It ${why.join(" and ")}.` : d.message;
  }
  return "Something went wrong. Try again.";
}

/* ------------------------------------------------------------------ sidebar */
async function refreshRuns() {
  try {
    const { runs } = await api("/api/runs");
    const list = $("#runList"); list.replaceChildren();
    $("#runsEmpty").hidden = runs.length > 0;
    for (const r of runs) {
      list.append(h("li", null, h("button", {
        type: "button", "data-status": r.status, "aria-current": r.thread_id === current ? "true" : "false",
        onclick: () => select(r.thread_id),
      }, h("span", { class: "q" }, r.request || "Starting"),
         h("span", { class: "m" }, STATUS_TEXT[r.status] || r.status, whenFromThread(r.thread_id) ? ", " + whenFromThread(r.thread_id) : ""))));
    }
  } catch { /* shown by the server pill */ }
}

async function refreshThresholds() {
  try {
    const { items } = await api("/api/thresholds");
    const now = new Map(items.map((i) => [i.warehouse + "|" + i.sku, i]));
    const table = $("#thresholds"); table.replaceChildren(
      h("tr", null, h("th", null, "Item"), h("th", null, "On hand"), h("th", null, "Threshold")));
    for (const i of items) {
      const key = i.warehouse + "|" + i.sku, was = prevThresholds && prevThresholds.get(key);
      const changed = was && was.reorder_threshold !== i.reorder_threshold;
      table.append(h("tr", { class: changed ? "changed" : "" },
        h("td", null, `${i.sku} in ${i.city}`), h("td", null, i.quantity),
        h("td", null, changed ? `${i.reorder_threshold} (was ${was.reorder_threshold})` : i.reorder_threshold)));
    }
    prevThresholds = now;
  } catch { /* ignore */ }
}

/* ------------------------------------------------------------------ run view */
async function select(thread) {
  current = thread; data = null; tab = "result";
  history.replaceState(null, "", "#" + thread);
  $("#welcome").hidden = true; $("#run").hidden = false;
  $("#runId").textContent = thread; $("#runRequest").textContent = "Loading"; $("#panel").replaceChildren();
  setTab("result", false);
  refreshRuns();
  await poll();
}

async function poll() {
  clearTimeout(timer);
  if (!current) return;
  const mine = current;
  let d;
  try { d = await api(`/api/runs/${mine}`); }
  catch (e) {
    if (mine !== current) return;
    if (e.status === 404) { $("#runRequest").textContent = "This investigation no longer exists"; return; }
    timer = setTimeout(poll, 2000); return;
  }
  if (mine !== current) return;
  const changed = !data || data.status !== d.status;
  data = d; render(d);
  if (d.status === "running") { timer = setTimeout(poll, 900); if (changed) refreshRuns(); return; }
  refreshRuns(); refreshThresholds();
  if (d.status === "waiting_approval" && !autoOpened.has(mine)) { autoOpened.add(mine); openReview(); }
}

function render(d) {
  $("#runId").textContent = d.thread_id;
  $("#runRequest").textContent = d.request || "Starting";
  const badge = $("#runStatus"); badge.textContent = STATUS_TEXT[d.status] || d.status; badge.dataset.status = d.status;
  drawRail(d);
  const gate = $("#gate"); gate.hidden = d.status !== "waiting_approval";
  if (!gate.hidden) $("#gateTitle").textContent = `${d.pending.length} change${d.pending.length === 1 ? "" : "s"} need your approval`;
  const err = $("#runError"); err.hidden = !d.error; err.textContent = d.error ? "The investigation stopped: " + d.error : "";
  $("#resumeRow").hidden = !(d.status === "interrupted" || d.status === "error");
  renderPanel();
}

/* the route map: one station per workflow stage; a loop-back arc for the evidence retry; a barrier for the human gate */
const STOPS = [
  { key: "intake", label: "Intake" }, { key: "retrieve", label: "Gather data" }, { key: "diagnose", label: "Diagnose" },
  { key: "draft", label: "Draft plan" }, { key: "gate", label: "Your approval" }, { key: "execute", label: "Apply" },
];
const NODE_TO_STOP = { intake: "intake", retrieve: "retrieve", diagnose: "diagnose", draft: "draft", register: "gate", review: "gate", execute: "execute", finalize: "execute" };

function drawRail(d) {
  const trace = d.trace || [];
  const seen = new Set(), rounds = trace.filter((t) => t.startsWith("retrieve[")).length;
  for (const line of trace) {
    const node = line.split(/[:\[]/)[0];
    if (node === "register") continue;           // arriving at the gate is not the same as being answered
    if (NODE_TO_STOP[node]) seen.add(NODE_TO_STOP[node]);
  }
  const waiting = d.status === "waiting_approval";
  const activeNode = d.status === "running" && d.next && d.next[0] ? NODE_TO_STOP[d.next[0]] : null;
  const finishedWithoutGate = d.status === "done" && !seen.has("gate");
  const x = (i) => 70 + i * 172, y = 62;
  const svg = $("#rail"); svg.replaceChildren();

  STOPS.slice(0, -1).forEach((st, i) => {
    svg.append(s("line", { class: "seg" + (seen.has(st.key) && (seen.has(STOPS[i + 1].key) || activeNode === STOPS[i + 1].key || (waiting && STOPS[i + 1].key === "gate")) ? " done" : ""),
      x1: x(i) + 14, y1: y, x2: x(i + 1) - 14, y2: y }));
  });
  const a = x(1), b = x(2);   // the retry arc runs from Diagnose back to Gather data
  svg.append(s("path", { class: "loop" + (rounds > 1 ? " used" : ""), d: `M ${b - 6} ${y - 14} C ${b - 12} 6, ${a + 12} 6, ${a + 6} ${y - 16}` },
    s("title", null, "When the diagnosis wants more evidence, the agent goes back and gathers it.")));
  svg.append(s("polygon", { points: `${a - 1},${y - 24} ${a + 13},${y - 24} ${a + 6},${y - 12}`, fill: rounds > 1 ? "var(--water)" : "var(--line)" }));
  if (rounds > 1) svg.append(s("text", { class: "loop-label", x: (a + b) / 2, y: 44, "text-anchor": "middle" }, `round ${rounds}`));

  STOPS.forEach((st, i) => {
    const isGate = st.key === "gate";
    const wait = isGate && waiting, active = activeNode === st.key, done = seen.has(st.key);
    const skipped = finishedWithoutGate && (isGate || st.key === "execute");
    const cls = ["stop", done ? "stop-done" : "", active ? "stop-active" : "", wait ? "stop-wait" : "", skipped ? "stop-skipped" : ""].join(" ");
    const g = s("g", { class: cls });
    if (isGate) {
      g.append(s("rect", { class: "barrier", x: x(i) - 14, y: y - 14, width: 28, height: 28, rx: 3 }));
      if (wait) { g.append(s("line", { class: "hazard", x1: x(i) - 9, y1: y + 9, x2: x(i) + 9, y2: y - 9 }), s("line", { class: "hazard", x1: x(i) - 9, y1: y + 1, x2: x(i) + 1, y2: y - 9 })); }
    } else {
      g.append(s("circle", { class: "dot", cx: x(i), cy: y, r: 11 }));
    }
    if (active || wait) g.append(s("circle", { class: "pulse", cx: x(i), cy: y, r: 12 }));
    g.append(s("text", { x: x(i), y: y + 42, "text-anchor": "middle" }, skipped ? `${st.label} (not needed)` : st.label));
    svg.append(g);
  });
  svg.setAttribute("aria-label", "Workflow progress: " + (STATUS_TEXT[d.status] || d.status));
}

/* ------------------------------------------------------------------ tabs */
function setTab(name, render = true) {
  tab = name;
  for (const b of document.querySelectorAll("#tabs button")) b.setAttribute("aria-selected", String(b.dataset.tab === name));
  if (render) renderPanel();
}
function renderPanel() {
  const panel = $("#panel");
  if (!data) return;
  if (tab === "result") panel.replaceChildren(...resultView(data));
  else if (tab === "evidence") panel.replaceChildren(...evidenceView(data));
  else if (tab === "steps") stepsView(panel);
  else panel.replaceChildren(h("pre", { class: "json" }, JSON.stringify(data.proposal || data, null, 2)));
}

function resultView(d) {
  const p = d.proposal;
  if (!p) return [h("p", { class: "empty" }, d.status === "running" ? "The agent is still working. The result appears here when the plan is ready." : "No result yet.")];
  const out = [
    h("p", null, p.summary),
    h("dl", { class: "verdict" },
      h("div", null, h("dt", null, "Likely cause"), h("dd", null, ROOT_TEXT[p.root_cause] || p.root_cause)),
      h("div", null, h("dt", null, "Confidence"), h("dd", null, cap(p.confidence))),
      h("div", null, h("dt", null, "Severity"), h("dd", null, cap(p.severity)))),
    h("h3", null, "What the agent found"),
    h("ul", { class: "findings" }, p.findings.map((f) => h("li", null, f))),
    h("h3", null, "Proposed actions"),
  ];
  if (!p.actions.length) out.push(h("p", { class: "empty" }, "No actions are needed."));
  for (const a of p.actions) {
    const advice = !a.requires_approval;
    const st = advice ? "Advice only" : (OUTCOME_TEXT[a.status] || "Waiting for you");
    out.push(h("div", { class: "action" + (advice ? "" : " needs") },
      h("div", { class: "bar" }),
      h("div", null, h("div", { class: "t" }, `${a.id}  ${ACTION_TEXT[a.type] || a.type}: ${a.target}`), h("div", { class: "why" }, a.rationale)),
      h("div", null,
        a.type === "raise_reorder_threshold" ? h("div", { class: "num" }, `${a.params.current_threshold} to ${a.params.new_threshold}`) : null,
        h("div", { class: "st " + (a.status || "") }, st))));
  }
  const notes = [...(p.limitations || []), ...(p.notes || [])];
  if (notes.length) out.push(h("h3", null, "Limits of this result"), h("ul", { class: "limits" }, notes.map((n) => h("li", null, n))));
  if (p.execution && p.execution.length) {
    out.push(h("h3", null, `Decisions recorded for ${p.decided_by || "you"}`),
      h("ul", { class: "findings" }, p.execution.map((r) => h("li", null, `${r.id}: ${OUTCOME_TEXT[r.outcome] || r.outcome}` + (r.outcome === "rejected" ? "" : `. ${cap(r.detail)}`)))));
  }
  out.push(h("div", { class: "dl" }, h("button", { type: "button", onclick: () => download(d) }, "Download report")));
  return out;
}

function download(d) {
  const url = URL.createObjectURL(new Blob([d.report_md || ""], { type: "text/markdown" }));
  const a = h("a", { href: url, download: `${d.thread_id}.md` }); document.body.append(a); a.click(); a.remove(); URL.revokeObjectURL(url);
}

function table(cols, rows) {
  return h("div", { class: "tablewrap" }, h("table", { class: "data" },
    h("thead", null, h("tr", null, cols.map(([, label]) => h("th", null, label)))),
    h("tbody", null, rows.map((r) => h("tr", null, cols.map(([key, , fmt]) => h("td", null, fmt ? fmt(r[key]) : (r[key] ?? ""))))))));
}
function evidenceView(d) {
  const ev = d.evidence || {}, out = [];
  const block = (title, tool, body) => out.push(h("h3", null, title), h("p", { class: "src" }, tool), body);
  if (ev.delayed) block(`Delayed shipments (${ev.delayed.length})`, "get_delayed_shipments", ev.delayed.length
    ? table([["shipment_id", "Shipment"], ["origin_city", "From"], ["destination_city", "To"], ["carrier", "Carrier"], ["days_overdue", "Days late"], ["delay_reason", "Logged reason"]], ev.delayed)
    : h("p", { class: "empty" }, "None match."));
  if (ev.low_stock) block(`Items below their reorder threshold (${ev.low_stock.length})`, "get_low_stock", ev.low_stock.length
    ? table([["warehouse", "Warehouse"], ["sku", "SKU"], ["product", "Product"], ["quantity", "On hand"], ["reorder_threshold", "Threshold"], ["shortfall", "Short by"]], ev.low_stock)
    : h("p", { class: "empty" }, "None."));
  if (ev.carriers) block("Carrier performance", "get_carrier_performance",
    table([["carrier", "Carrier"], ["advertised_on_time_rate", "Promised on time", pct], ["total_shipments", "Shipments"], ["delayed_shipments", "Delayed"], ["current_delay_rate", "Delayed now", pct]], ev.carriers));
  for (const [id, det] of Object.entries(ev.details || {})) {
    if (!det) { block(`Shipment ${id}`, "get_shipment_detail", h("p", { class: "empty" }, "Not found.")); continue; }
    block(`Shipment ${id}: ${det.origin_city} to ${det.destination_city}`, "get_shipment_detail",
      table([["sku", "SKU"], ["product", "Product"], ["quantity", "Quantity"]], det.items || []));
  }
  for (const [city, w] of Object.entries(ev.weather || {})) {
    block(`Weather in ${city}`, "get_weather_forecast", w.available
      ? table([["date", "Date"], ["rain_mm", "Rain (mm)"], ["rain_probability_pct", "Chance"], ["max_wind_kmh", "Wind (km/h)"], ["disruption_risk", "Risk"]], w.forecast)
      : h("p", { class: "empty" }, "The live forecast was not available."));
  }
  const problems = Object.entries(ev.errors || {});
  if (problems.length) out.push(h("h3", null, "Tool problems"), h("ul", { class: "limits" }, problems.map(([k, v]) => h("li", null, `${k}: ${v}`))));
  if ((d.security || []).length) out.push(h("h3", null, "Security notes"), h("ul", { class: "limits" }, [...new Set(d.security)].map((n) => h("li", null, n))));
  return out.length ? out : [h("p", { class: "empty" }, "No data has been gathered yet.")];
}
async function stepsView(panel) {
  panel.replaceChildren(h("p", { class: "empty" }, "Loading saved steps"));
  try {
    const { steps } = await api(`/api/runs/${current}/steps`);
    if (tab !== "steps") return;
    panel.replaceChildren(
      h("p", { class: "hint" }, `${steps.length} checkpoints are saved in PostgreSQL, so this run survives a restart.`),
      h("ol", { class: "steps" }, steps.map((st) => h("li", null,
        h("span", { class: "time" }, st.at ? new Date(st.at).toLocaleTimeString() : ""),
        h("span", null, st.note, st.next.length ? h("span", { class: "k" }, `  next: ${st.next.join(", ")}`) : null)))));
  } catch { panel.replaceChildren(h("p", { class: "error" }, "Could not load the saved steps.")); }
}

/* ------------------------------------------------------------------ approval dialog */
function openReview() {
  if (!data || data.status !== "waiting_approval") return;
  const box = $("#dlgActions"); box.replaceChildren();
  for (const a of data.pending) {
    const p = a.params;
    box.append(h("div", { class: "dlg-action" },
      h("div", { class: "t" }, `${a.id}  ${ACTION_TEXT[a.type] || a.type}: ${a.target}`),
      h("div", { class: "big" }, `${p.current_threshold} to ${p.new_threshold}`),
      h("div", { class: "why" }, a.rationale),
      h("div", { class: "choice", role: "radiogroup", "aria-label": `Decision for ${a.id}` },
        h("label", { class: "approve" }, h("input", { type: "radio", name: a.id, value: "approve" }), "Approve"),
        h("label", { class: "reject" }, h("input", { type: "radio", name: a.id, value: "reject", checked: true }), "Reject"))));
  }
  $("#decidedBy").value = store.get("decidedBy");
  $("#dlgError").hidden = true;
  const dlg = $("#reviewDialog"); if (!dlg.open) dlg.showModal();
}

async function submitDecisions(ev) {
  ev.preventDefault();
  const decisions = {};
  for (const a of data.pending) { const c = document.querySelector(`#dlgActions input[name="${a.id}"]:checked`); decisions[a.id] = c ? c.value : "reject"; }
  const who = $("#decidedBy").value.trim();
  const btn = $("#dlgConfirm"); btn.disabled = true;
  try {
    await api(`/api/runs/${current}/decisions`, { method: "POST", body: JSON.stringify({ decisions, decided_by: who }) });
    store.set("decidedBy", who);
    $("#reviewDialog").close();
    await poll();
  } catch (e) {
    const err = $("#dlgError"); err.textContent = messageFrom(e); err.hidden = false;
  } finally { btn.disabled = false; }
}

/* ------------------------------------------------------------------ start form */
async function startRun(ev) {
  ev.preventDefault();
  const text = $("#requestText").value.trim(), err = $("#startError"), btn = $("#startBtn");
  err.hidden = true; btn.disabled = true;
  try {
    const r = await api("/api/runs", { method: "POST", body: JSON.stringify({ request: text }) });
    $("#requestText").value = "";
    await select(r.thread_id);
  } catch (e) { err.textContent = messageFrom(e); err.hidden = false; }
  finally { btn.disabled = false; }
}

/* ------------------------------------------------------------------ boot */
async function boot() {
  const ex = $("#examples");
  for (const t of EXAMPLES) ex.append(h("button", { type: "button", onclick: () => { $("#requestText").value = t; $("#requestText").focus(); } }, t));
  $("#startForm").addEventListener("submit", startRun);
  $("#reviewForm").addEventListener("submit", submitDecisions);
  $("#dlgCancel").addEventListener("click", () => $("#reviewDialog").close());
  $("#reviewBtn").addEventListener("click", openReview);
  $("#resumeBtn").addEventListener("click", async () => { try { await api(`/api/runs/${current}/resume`, { method: "POST" }); await poll(); } catch (e) { $("#runError").textContent = messageFrom(e); $("#runError").hidden = false; } });
  $("#tabs").addEventListener("click", (e) => { const b = e.target.closest("button[data-tab]"); if (b) setTab(b.dataset.tab); });
  const pill = $("#serverState");
  try {
    const hl = await (await fetch("/api/health")).json();
    pill.textContent = `Connected, ${hl.reasoner} reasoner`; pill.className = "server ok";
  } catch { pill.textContent = "Server unreachable"; pill.className = "server bad"; return; }
  await Promise.all([refreshRuns(), refreshThresholds()]);
  const fromHash = location.hash.slice(1);
  if (fromHash) select(fromHash);
}
boot();
