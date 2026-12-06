/* InsightPilot dashboard: plain JS + Chart.js. All data comes from the REST API under /api/v1. */
const API = "/api/v1";
const $ = (sel, el = document) => el.querySelector(sel);
let sessionId = localStorage.getItem("ip_session") || null;
const charts = {};

const EXAMPLES = [
  "Why did revenue drop in the West region in August 2026?",
  "Show monthly revenue by category for 2026",
  "Which marketing channel has the highest cost per lead?",
  "Top 5 products by revenue in the last 6 months",
  "What happened with support tickets in October 2026?",
  "Are we meeting our gross margin target this year?",
  "What is our return rate threshold?",
];

// ------------------------------------------------------------------ helpers
const css = (name) => getComputedStyle(document.body).getPropertyValue(name).trim();
const seriesColor = (i) => css(`--series-${(i % 8) + 1}`);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children) if (c != null) node.append(c);
  return node;
}

async function api(path, opts = {}) {
  const res = await fetch(API + path, { headers: { "Content-Type": "application/json" }, ...opts });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
  return body;
}

function fmt(v, format) {
  if (v == null || Number.isNaN(v)) return "–";
  if (format === "currency") {
    if (Math.abs(v) >= 1e6) return `$${(v / 1e6).toFixed(2)}M`;
    if (Math.abs(v) >= 1e4) return `$${(v / 1e3).toFixed(1)}K`;
    return `$${v.toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
  }
  if (format === "percent") return `${v.toFixed(1)}%`;
  if (format === "score") return v.toFixed(2);
  if (typeof v === "number") {
    if (Math.abs(v) >= 1e6) return `${(v / 1e6).toFixed(2)}M`;
    return v.toLocaleString(undefined, { maximumFractionDigits: 2 });
  }
  return String(v);
}

function guessFormat(name) {
  const n = (name || "").toLowerCase();
  if (/pct|rate|margin|share|ctr/.test(n)) return "percent";
  if (/revenue|spend|cost|profit|aov|value|price|sales/.test(n)) return "currency";
  return "number";
}

// Minimal, safe markdown: escape first, then **bold**, *italic*, `code`, bullets, paragraphs.
function renderMarkdown(md) {
  const esc = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const inline = (s) => esc(s)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*(?!\s)(.+?)\*(?!\*)/g, "$1<em>$2</em>")
    .replace(/`([^`]+)`/g, "<code>$1</code>");
  const out = [];
  let list = null;
  for (const raw of (md || "").split("\n")) {
    const line = raw.trimEnd();
    const m = line.match(/^\s*[-*•]\s+(.*)/);
    if (m) { if (!list) { list = []; } list.push(`<li>${inline(m[1])}</li>`); continue; }
    if (list) { out.push(`<ul>${list.join("")}</ul>`); list = null; }
    if (line.trim()) out.push(`<p>${inline(line.replace(/^#+\s*/, ""))}</p>`);
  }
  if (list) out.push(`<ul>${list.join("")}</ul>`);
  return out.join("");
}

// ------------------------------------------------------------------ charts
function baseOptions({ yFormat, legend }) {
  const text = css("--text-secondary"), grid = css("--grid"), axis = css("--axis");
  return {
    responsive: true, maintainAspectRatio: false, animation: false,
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: { display: legend, position: "top", align: "start",
        labels: { color: text, boxWidth: 14, boxHeight: 2, usePointStyle: false } },
      tooltip: {
        callbacks: { label: (ctx) => ` ${fmt(ctx.parsed.y ?? ctx.parsed.x, yFormat)}  ${ctx.dataset.label}` },
      },
    },
    scales: {
      x: { ticks: { color: text, maxRotation: 0, autoSkip: true }, grid: { display: false }, border: { color: axis } },
      y: { ticks: { color: text, callback: (v) => fmt(v, yFormat) }, grid: { color: grid }, border: { display: false } },
    },
  };
}

function drawChart(canvas, spec, key) {
  if (charts[key]) charts[key].destroy();
  if (!spec || !window.Chart || !["line", "bar"].includes(spec.type)) return false;
  const yFormat = guessFormat(spec.y);
  const multi = spec.series.length > 1;
  const datasets = spec.series.slice(0, 8).map((s, i) => {
    const c = seriesColor(i);
    return spec.type === "line"
      ? { label: s.name, data: s.data, borderColor: c, backgroundColor: c, borderWidth: 2, pointRadius: 0,
          pointHoverRadius: 4, cubicInterpolationMode: "monotone", spanGaps: true }
      : { label: s.name, data: s.data, backgroundColor: c, borderRadius: 4, borderSkipped: "start",
          borderColor: css("--surface-1"), borderWidth: { left: 1, right: 1 }, maxBarThickness: 28 };
  });
  const horizontal = spec.type === "bar" && !multi && spec.labels.length > 6;
  const options = baseOptions({ yFormat, legend: multi });
  if (horizontal) {
    options.indexAxis = "y";
    options.interaction = { mode: "nearest", axis: "y", intersect: false };
    [options.scales.x, options.scales.y] = [
      { ...options.scales.y, ticks: { ...options.scales.y.ticks } },
      { ...options.scales.x, ticks: { color: css("--text-secondary") } },
    ];
  }
  const labels = spec.labels.map((l) => (typeof l === "string" && /^\d{4}-\d{2}-01$/.test(l) ? l.slice(0, 7) : l));
  charts[key] = new Chart(canvas, { type: spec.type, data: { labels, datasets }, options });
  return true;
}

// ------------------------------------------------------------------ KPIs
function sparkline(values) {
  const vals = values.filter((v) => v != null);
  if (vals.length < 2) return null;
  const min = Math.min(...vals), max = Math.max(...vals), w = 160, h = 28;
  const pts = values.map((v, i) => [i / (values.length - 1) * w, h - 3 - ((v - min) / (max - min || 1)) * (h - 6)]);
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(""));
  path.setAttribute("vector-effect", "non-scaling-stroke");
  svg.append(path);
  return svg;
}

function deltaNode(pct, higherIsBetter, tag) {
  if (pct == null) return null;
  const arrow = pct > 0 ? "▲" : pct < 0 ? "▼" : "■";
  let cls = "";
  if (higherIsBetter != null && pct !== 0) cls = (pct > 0) === higherIsBetter ? "good" : "bad";
  return el("span", {}, el("span", { class: cls, text: `${arrow} ${Math.abs(pct).toFixed(1)}%` }), ` ${tag}  `);
}

async function loadKpis() {
  const box = $("#kpis");
  try {
    const data = await api("/kpis");
    $("#period").textContent = data.period;
    box.replaceChildren(...data.kpis.map((k) => el("div", { class: "kpi" },
      el("div", { class: "label", text: k.label }),
      el("div", { class: "value", text: fmt(k.value, k.format) }),
      el("div", { class: "delta" }, deltaNode(k.mom_change_pct, k.higher_is_better, "MoM"),
        deltaNode(k.yoy_change_pct, k.higher_is_better, "YoY")),
      sparkline(k.spark),
    )));
  } catch (e) {
    box.replaceChildren(el("div", { class: "error", text: `Could not load KPIs: ${e.message}` }));
  }
}

// ------------------------------------------------------------------ alerts & actions
let alertCache = [];
function renderAlerts() {
  const sev = $("#alert-filter").value;
  const items = alertCache.filter((a) => !sev || a.severity === sev);
  const list = $("#alerts");
  if (!items.length) { list.replaceChildren(el("li", { class: "skeleton", text: "No alerts." })); return; }
  list.replaceChildren(...items.map((a) => el("li", {},
    el("div", { class: "head" }, el("span", { class: `badge ${a.severity}`, text: a.severity }),
      el("span", { class: "period", text: `${a.period} · ${a.dimension.replace("_", " ")}` })),
    el("p", { class: "text", text: a.headline }),
    el("button", { class: "ask-link", type: "button", text: "Ask why →",
      onclick: () => ask(`Why did ${a.metric.replaceAll("_", " ").replace(" pct", "")} for ${a.segment} ` +
        `${a.direction === "drop" ? "drop" : "spike"} in ${a.period}? What should we do?`) }),
  )));
}

async function loadAlertsAndActions() {
  try {
    const [al, brief] = await Promise.all([api("/anomalies?limit=50"), api("/insights/briefing")]);
    alertCache = al.anomalies.sort((x, y) => y.period.localeCompare(x.period));
    renderAlerts();
    $("#actions").replaceChildren(...brief.actions.map((a) => el("li", {},
      el("span", { class: `badge ${a.priority}`, text: a.priority }), " ", a.action,
      el("span", { class: "because", text: a.because }))));
    drawGrowth(brief, await api("/trends?months=6"));
  } catch (e) {
    $("#alerts").replaceChildren(el("li", { class: "error", text: e.message }));
  }
}

function drawGrowth(_brief, trends) {
  const segs = trends.segments;
  const labels = segs.map((s) => `${s.segment} (${s.dimension})`);
  const data = segs.map((s) => s.growth_pct);
  const pos = css("--div-pos"), neg = css("--div-neg");
  if (charts.growth) charts.growth.destroy();
  const options = baseOptions({ yFormat: "percent", legend: false });
  options.indexAxis = "y";
  options.interaction = { mode: "nearest", axis: "y", intersect: false };
  [options.scales.x, options.scales.y] = [
    { ...options.scales.y, ticks: { color: css("--text-secondary"), callback: (v) => `${v}%` } },
    { ...options.scales.x, ticks: { color: css("--text-secondary") } },
  ];
  options.plugins.tooltip.callbacks.label = (ctx) => ` ${ctx.parsed.x > 0 ? "+" : ""}${ctx.parsed.x}% growth`;
  charts.growth = new Chart($("#growth-chart"), {
    type: "bar",
    data: { labels, datasets: [{ label: "Growth %", data, backgroundColor: data.map((v) => (v >= 0 ? pos : neg)),
      borderRadius: 4, borderSkipped: "start", maxBarThickness: 18 }] },
    options,
  });
}

// ------------------------------------------------------------------ monthly KPI chart
let monthly = null;
async function loadMonthly() {
  monthly = (await api("/kpis/monthly")).rows;
  drawMonthly();
}
function drawMonthly() {
  if (!monthly) return;
  const metric = $("#rev-metric").value;
  const label = $("#rev-metric").selectedOptions[0].textContent;
  $("#rev-title").textContent = `Monthly ${label.toLowerCase()}`;
  drawChart($("#rev-chart"), { type: "line", y: metric, labels: monthly.map((r) => r.month),
    series: [{ name: label, data: monthly.map((r) => r[metric]) }] }, "monthly");
}

// ------------------------------------------------------------------ knowledge base
async function loadDocs() {
  const tbody = $("#docs-table tbody");
  try {
    const { documents } = await api("/documents");
    tbody.replaceChildren(...documents.map((d) => el("tr", {},
      el("td", { text: d.source }), el("td", { text: d.title }), el("td", { class: "num", text: d.chunks }))));
  } catch (e) {
    tbody.replaceChildren(el("tr", {}, el("td", { colspan: 3, class: "error", text: e.message })));
  }
}

$("#doc-file").addEventListener("change", async (ev) => {
  const file = ev.target.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  const key = $("#api-key").value;
  const res = await fetch(`${API}/documents/upload`, { method: "POST", body: fd, headers: key ? { "X-API-Key": key } : {} });
  const body = await res.json().catch(() => ({}));
  alert(res.ok ? `Indexed ${body.source} (${body.chunks} chunks)` : `Upload failed: ${body.detail || res.status}`);
  ev.target.value = "";
  loadDocs();
});

// ------------------------------------------------------------------ ask
let turnCount = 0;
function renderTable(columns, rows) {
  const table = el("table", { class: "table" });
  table.append(el("thead", {}, el("tr", {}, ...columns.map((c) => el("th", { text: c })))));
  const tb = el("tbody");
  for (const r of rows.slice(0, 200)) {
    tb.append(el("tr", {}, ...columns.map((c) => {
      const v = r[c];
      const num = typeof v === "number";
      return el("td", { class: num ? "num" : "", text: num ? fmt(v, guessFormat(c)) : (v ?? "") });
    })));
  }
  table.append(tb);
  return table;
}

function renderTurn(node, r) {
  $(".meta", node).textContent = [
    r.intent && `intent: ${r.intent}`, r.mode && `engine: ${r.mode}`, `${r.latency_ms} ms`, r.cached && "cached",
    r.standalone_question !== r.question && `understood as: “${r.standalone_question}”`,
  ].filter(Boolean).join(" · ");
  $(".answer", node).innerHTML = renderMarkdown(r.answer);

  if (r.chart && ["line", "bar"].includes(r.chart.type)) {
    const box = $(".turn-chart", node);
    box.hidden = false;
    $("canvas", box).setAttribute("aria-label", `${r.chart.type} chart of ${r.chart.y}`);
    drawChart($("canvas", box), r.chart, `turn${turnCount}`);
  }
  if (r.key_insights?.length) {
    $(".insights", node).hidden = false;
    $(".insights ul", node).replaceChildren(...r.key_insights.map((t) => el("li", { text: t })));
  }
  if (r.recommendations?.length) {
    $(".recs", node).hidden = false;
    $(".rec-list", node).replaceChildren(...r.recommendations.map((x) => el("div", { class: "rec" },
      el("div", { class: "top" }, el("span", { class: `badge ${x.priority}`, text: x.priority }),
        el("span", { class: "action", text: x.action })),
      x.rationale ? el("div", { class: "why", text: x.rationale }) : null,
      el("div", { class: "kv", text: [x.owner && `Owner: ${x.owner}`, x.metric && `Metric: ${x.metric}`,
        x.target && `Target: ${x.target}`].filter(Boolean).join(" · ") }))));
  }
  if (r.sql) {
    const d = $(".sql", node);
    d.hidden = false;
    $("pre", d).textContent = r.sql + (r.sql_error ? `\n\n-- ${r.sql_error}` : "");
    if (r.rows?.length) $(".table-wrap", d).append(renderTable(r.columns, r.rows));
  }
  $(".trace ol", node).replaceChildren(...r.trace.map((s) => {
    const { node: name, ms, ...rest } = s;
    const detail = Object.entries(rest).map(([k, v]) => `${k}=${Array.isArray(v) ? v.join(", ") : v}`).join("; ");
    return el("li", { text: `${name} (${ms} ms)${detail ? ": " + detail : ""}` });
  }));
  if (r.sources?.length) {
    const s = $(".sources", node);
    s.hidden = false;
    s.textContent = `Sources: ${r.sources.join(", ")}`;
  }
  $(".followups", node).replaceChildren(...(r.follow_up_questions || []).map((q) =>
    el("button", { class: "chip", type: "button", text: q, onclick: () => ask(q) })));
}

async function ask(question) {
  question = question.trim();
  if (!question) return;
  $("#question").value = "";
  turnCount += 1;
  const node = $("#turn-tpl").content.firstElementChild.cloneNode(true);
  $(".q", node).textContent = question;
  $(".answer", node).replaceChildren(el("p", { class: "loading", text: "Thinking: routing, retrieving, querying, analysing…" }));
  $("#conversation").prepend(node);
  $("#ask-btn").disabled = true;
  try {
    const r = await api("/ask", { method: "POST", body: JSON.stringify({ question, session_id: sessionId }) });
    sessionId = r.session_id;
    localStorage.setItem("ip_session", sessionId);
    renderTurn(node, r);
  } catch (e) {
    $(".answer", node).replaceChildren(el("p", { class: "error", text: `Error: ${e.message}` }));
  } finally {
    $("#ask-btn").disabled = false;
  }
}

$("#ask-form").addEventListener("submit", (ev) => { ev.preventDefault(); ask($("#question").value); });
$("#new-session").addEventListener("click", async () => {
  if (sessionId) await api(`/sessions/${sessionId}`, { method: "DELETE" }).catch(() => {});
  sessionId = null;
  localStorage.removeItem("ip_session");
  $("#conversation").replaceChildren();
});
$("#alert-filter").addEventListener("change", renderAlerts);
$("#rev-metric").addEventListener("change", drawMonthly);
$("#theme-toggle").addEventListener("click", () => {
  const root = document.documentElement;
  const dark = root.dataset.theme ? root.dataset.theme === "dark"
    : matchMedia("(prefers-color-scheme: dark)").matches;
  root.dataset.theme = dark ? "light" : "dark";
  drawMonthly();
  loadAlertsAndActions();
});

async function loadHealth() {
  try {
    const h = await api("/health");
    const e = $("#engine-pill");
    e.textContent = h.llm_model ? `engine: ${h.llm_provider} · ${h.llm_model}` : "engine: offline rules";
    e.className = `pill ${h.llm_model ? "ok" : "warn"}`;
    const c = $("#cache-pill");
    c.textContent = `cache: ${h.cache_backend}`;
    c.className = `pill ${h.cache_backend === "redis" ? "ok" : "warn"}`;
  } catch { /* ignore */ }
}

$("#examples").replaceChildren(...EXAMPLES.map((q) => el("button", { class: "chip", type: "button", text: q, onclick: () => ask(q) })));
window.addEventListener("DOMContentLoaded", () => {
  loadHealth(); loadKpis(); loadMonthly(); loadAlertsAndActions(); loadDocs();
});
