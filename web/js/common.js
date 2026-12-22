"use strict";
/* Airtable migration control plane: shared front-end code (loaded by every page). No frameworks. All data is inserted with
   textContent (never innerHTML) so table or field names cannot inject markup. */

const $ = (id) => document.getElementById(id);
const EXPECTED_SERVER_VERSION = "1.16"; // must match APP_VERSION in server.py
const state = { ready: false, status: null, schema: [], pollTimer: null, lastJobId: null, lastJobStatus: null };

function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    n.appendChild(typeof kid === "string" || typeof kid === "number" ? document.createTextNode(String(kid)) : kid);
  }
  return n;
}
const clear = (n) => { while (n.firstChild) n.removeChild(n.firstChild); };
const fmt = (n) => (n === null || n === undefined ? "" : Number(n).toLocaleString());

/* A sentence from the server, shown with its names and codes made distinct (src/namedrefs.py writes them; keep the two patterns the same). A name is in square
   brackets and shown in bold; when its Airtable ID follows in parentheses, the ID is folded away until the name is clicked, then one click selects it for copying.
   Codes in parentheses (HTTP 400, INVALID_DATA) are shown in code style. Built from text nodes only, like everything else here. */
const REF_ID = "(?:tbl|fld)[A-Za-z0-9]+";
const REF_RE = new RegExp("\\[([^\\[\\]]*(?:\\[[^\\[\\]]*\\][^\\[\\]]*)*)\\](?: \\((" + REF_ID + ")\\))?", "g");
const CODE_ONE = "(?:HTTP \\d{3}|[A-Z][A-Z0-9.-]*_[A-Z0-9_.-]{1,58})";
const CODE_RE = new RegExp("\\((" + CODE_ONE + "(?:, " + CODE_ONE + ")*)\\)", "g");
function refEl(name, id) {
  if (!id) return el("b", { class: "ref", text: "[" + name + "]" });
  return el("details", { class: "ref" }, el("summary", { text: "[" + name + "]" }), " (", el("span", { class: "refid", text: id }), ")");
}
function codeText(s) {
  const out = [];
  let at = 0;
  for (const m of s.matchAll(CODE_RE)) {
    out.push(s.slice(at, m.index), "(");
    m[1].split(", ").forEach((c, i) => { if (i) out.push(", "); out.push(el("code", { class: "errcode", text: c })); });
    out.push(")");
    at = m.index + m[0].length;
  }
  out.push(s.slice(at));
  return out.filter((x) => x !== "");
}
function richText(text) {
  const s = text === null || text === undefined ? "" : String(text);
  const out = [];
  let at = 0;
  for (const m of s.matchAll(REF_RE)) {
    out.push(...codeText(s.slice(at, m.index)), refEl(m[1], m[2]));
    at = m.index + m[0].length;
  }
  out.push(...codeText(s.slice(at)));
  const frag = document.createDocumentFragment();
  out.forEach((x) => frag.appendChild(typeof x === "string" ? document.createTextNode(x) : x));
  return frag;
}
/* A name for a sentence built on the page, written as the server writes it (namedrefs.ref): "[name] (ID)", or "[name]" without an ID. Show the sentence with richText. */
const refText = (name, id) => (name ? "[" + name + "]" + (id ? " (" + id + ")" : "") : "[" + (id || "?") + "]");
/* A table cell holding a sentence from the server (see richText). */
const richTd = (text, cls) => el("td", { class: cls || null }, richText(text));

function setMsg(id, text, kind) {
  const n = $(id);
  clear(n);
  n.appendChild(richText(text || ""));
  n.className = "msg" + (kind ? " " + kind : "");
}
function showGlobalError(text) {
  const n = $("globalError");
  clear(n);
  n.appendChild(richText(text || ""));
  n.hidden = !text;
}

async function api(method, path, body) {
  const opts = { method, headers: {} };
  if (method === "POST") {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body || {});
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    throw new Error("Could not reach the local server. Is python server.py still running?");
  }
  let data = {};
  try { data = await res.json(); } catch (e) { /* non-JSON error */ }
  if (!res.ok) {
    const err = new Error(data.error || ("Request failed (" + res.status + ")"));
    if (Array.isArray(data.problems)) err.problems = data.problems;
    throw err;
  }
  return data;
}

/* ---------- shared: formatting ---------- */
/* The Planning stage picker (Git-R-Done, Re-key, Load a table): the stages config.json defines, each shown by the name config.json uses for it ("test" is stored as uat,
   "prod" as production). `chosen` is the stage to select when it is still on offer. */
function fillStageSelect(sel, setup, chosen) {
  const stages = (setup && setup.stages) || [], info = (setup && setup.stage_info) || {};
  clear(sel);
  if (!stages.length) sel.appendChild(el("option", { value: "", text: "(none defined)" }));
  stages.forEach((s) => sel.appendChild(el("option", { value: s, text: stageLabelOf(setup, s) })));
  sel.value = stages.includes(chosen) ? chosen : (stages[0] || "");
}
function stageLabelOf(setup, stage) {
  const lab = (((setup && setup.stage_info) || {})[stage] || {}).label || stage;
  return lab === stage ? stage : lab + " (" + stage + ")";
}
/* A real send to the production stage needs a typed phrase on top of the confirmation. Returns undefined for any other stage, null when the person cancels or types it
   wrong (the server checks it again). */
function productionPhrase(stage, want, what) {
  if (stage !== "production") return undefined;
  const typed = window.prompt("This " + what + " goes to the PRODUCTION Workspace. Type " + want + " exactly to go on.", "");
  if (typed === null) return null;
  if (typed.trim() !== want) { window.alert("The phrase did not match. Nothing was sent."); return null; }
  return typed.trim();
}

const fmtBytes = (n) => (n >= 1073741824 ? (n / 1073741824).toFixed(2) + " GB" : n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : n >= 1024 ? (n / 1024).toFixed(1) + " KB" : n + " B");

/* ---------- base picker: dropdown from config.json, typing still allowed ---------- */
let baseChoices = [];   // what the Base ID picker offers: config.json bases plus any base already in the database
let cfgBases = [];      // bases listed in config.json (the only place a base name comes from)
let baseActive = -1;
/* One label for a base everywhere: "Name - ID" when config.json knows the name, otherwise just the ID. */
function baseLabel(id) {
  const c = cfgBases.find((b) => b.baseId === id);
  return c && c.name ? c.name + " - " + id : id;
}
function refreshBaseChoices() {
  const inDb = (state.schema || []).map((b) => b.base_id).filter((id) => !cfgBases.some((b) => b.baseId === id));
  baseChoices = cfgBases.concat(inDb.map((id) => ({ name: "", baseId: id, fromDb: true })));
}
function baseMatches(filter) {
  const f = (filter || "").trim().toLowerCase();
  return f ? baseChoices.filter((b) => b.baseId.toLowerCase().includes(f) || (b.name || "").toLowerCase().includes(f)) : baseChoices;
}
function openBaseMenu(filter) {
  const menu = $("baseMenu"), list = baseMatches(filter);
  clear(menu);
  baseActive = -1;
  if (!baseChoices.length) {
    menu.appendChild(el("li", { class: "combo-empty", text: "No bases listed in config.json or the database. Type a base ID instead." }));
  } else if (!list.length) {
    menu.appendChild(el("li", { class: "combo-empty", text: "No configured base matches. The text you typed will be used as the base ID." }));
  }
  list.forEach((b, i) => {
    const li = el("li", { role: "option", "data-id": b.baseId },
      el("span", { class: "combo-name", text: b.name || (b.fromDb ? "(in database, not in config.json)" : "(no name)") }), el("code", { text: b.baseId }));
    li.addEventListener("mousedown", (ev) => { ev.preventDefault(); chooseBase(b.baseId); });
    menu.appendChild(li);
  });
  menu.hidden = false;
  $("baseId").setAttribute("aria-expanded", "true");
}
function closeBaseMenu() {
  $("baseMenu").hidden = true;
  $("baseId").setAttribute("aria-expanded", "false");
  baseActive = -1;
}
function chooseBase(id) {
  $("baseId").value = id;
  closeBaseMenu();
  $("baseId").dispatchEvent(new Event("input", { bubbles: true }));
}
function moveBaseActive(step) {
  const items = Array.from($("baseMenu").querySelectorAll("li[data-id]"));
  if (!items.length) return;
  baseActive = (baseActive + step + items.length) % items.length;
  items.forEach((li, i) => li.classList.toggle("active", i === baseActive));
  items[baseActive].scrollIntoView({ block: "nearest" });
}
function initBaseCombo() {
  const inp = $("baseId");
  $("baseToggle").addEventListener("click", () => { if ($("baseMenu").hidden) { openBaseMenu(""); inp.focus(); } else closeBaseMenu(); });
  inp.addEventListener("focus", () => { if (!inp.value) openBaseMenu(""); });
  inp.addEventListener("input", () => { saveBase(inp.value.trim()); openBaseMenu(inp.value); });
  inp.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowDown") { ev.preventDefault(); if ($("baseMenu").hidden) openBaseMenu(""); moveBaseActive(1); }
    else if (ev.key === "ArrowUp") { ev.preventDefault(); moveBaseActive(-1); }
    else if (ev.key === "Enter" && !$("baseMenu").hidden && baseActive >= 0) {
      ev.preventDefault();
      const li = $("baseMenu").querySelectorAll("li[data-id]")[baseActive];
      if (li) chooseBase(li.getAttribute("data-id"));
    } else if (ev.key === "Escape") closeBaseMenu();
  });
  document.addEventListener("mousedown", (ev) => { if (!$("baseCombo").contains(ev.target)) closeBaseMenu(); });
}

/* ---------- shared: remembered base choice ----------
   Only the base ID (metadata) is kept, in sessionStorage so it carries from page to page in this tab.
   Never the token, never record values. Every access is wrapped: storage can be blocked or empty. */
const BASE_KEY = "migrationControl.baseId";
function saveBase(id) { try { sessionStorage.setItem(BASE_KEY, id || ""); } catch (e) { /* storage unavailable: the page still works */ } }
function savedBase() { try { return sessionStorage.getItem(BASE_KEY) || ""; } catch (e) { return ""; } }

/* ---------- shared: left navigation ----------
   One list of pages. A page with no href is a planned slot (shown, not a link). The log page is pinned to the bottom. */
const NAV_PAGES = [
  { key: "setup", href: "/setup", label: "Setup", sub: "Database, token, base" },
  { key: "stage1", href: "/stage1", label: "Stage 1: Data", sub: "Steps 3 to 6" },
  { key: "fieldselect", href: "/fieldselect", label: "Field selection", sub: "Remove fields from the import" },
  { key: "stage2", href: "/stage2", label: "Stage 2: Forms", sub: "Form recorder" },
  { key: "stage3", href: "/stage3", label: "Stage 3: Automations", sub: "Automation recorder" },
  { key: "names", href: "/names", label: "Field names", sub: "Naming rules and review" },
  { key: "datatypes", href: "/datatypes", label: "Data types", sub: "Planning and Core types per field" },
  { key: "lookups", href: "/lookups", label: "Lookup lists", sub: "Long option lists as record types" },
  { key: "postman", href: "/postman", label: "Postman tests", sub: "Planning API checks" },
  { key: "load", href: "/load", label: "Stage 4: Map and load", sub: "Record map and attachments" },
  { key: "loadtable", href: "/loadtable", label: "Load a table", sub: "One table into Planning, step by step" },
  { key: "emergency", href: "/emergency", label: "\u{1F6A8} Git-R-Done", sub: "One table, whatever works" },
  { key: "runall", href: "/runall", label: "Run everything", sub: "Every table, in rounds, until done" },
  { key: "manualnextsteps", href: "/manualnextsteps", label: "Manual next steps", sub: "What is left to create in Planning, by hand" },
  { key: "reports", href: "/reports", label: "Migration reports", sub: "Overview and every report as one zip" },
  { key: "rekey", href: "/rekey", label: "Re-key record types", sub: "After the data is validated" },
  { key: "corefields", href: "/corefields", label: "Core fields in bulk", sub: "Custom fields from a CSV, with crosswalk" },
  { key: "calcfields", href: "/calcfields", label: "Calculated fields", sub: "Airtable formulas to Core calculated fields" },
  { key: "extractcsv", href: "/extractcsv", label: "Extract to CSV", sub: "Check an extract file in Excel" },
];
const NAV_BOTTOM = [{ key: "log", href: "/log", label: "API call log", sub: "Audit trail" }];

function renderNav(current) {
  const nav = $("sidenav");
  if (!nav) return;
  clear(nav);
  const item = (p) => {
    const body = [el("span", { class: "nav-label", text: p.label }), el("span", { class: "nav-sub", text: p.sub })];
    if (!p.href) return el("li", {}, el("span", { class: "nav-link planned", "aria-disabled": "true" }, body));
    return el("li", {}, el("a", { class: "nav-link" + (p.key === current ? " current" : ""), href: p.href, "aria-current": p.key === current ? "page" : false }, body));
  };
  nav.appendChild(el("ul", { class: "nav-main" }, NAV_PAGES.map(item)));
  nav.appendChild(el("ul", { class: "nav-bottom" }, NAV_BOTTOM.map(item)));
}

/* ---------- shared: connection state in the top bar ---------- */
let pageHooks = {};
function applyReady() {
  const dbBadge = $("dbBadge");
  dbBadge.textContent = "Database: " + (state.ready ? "connected" : "not connected");
  dbBadge.className = "badge " + (state.ready ? "ok" : "");
  const notice = $("dbNotice");
  if (notice) notice.hidden = state.ready;
  if (pageHooks.onReadyChange) pageHooks.onReadyChange();
}

/* The server holds the database connection. Each page asks for the status, re-checks the connection
   (the same call the single page made) and then lets the page load its own data.
   hooks: onStatus(status), onDbResult(result), onDbError(error), onReadyChange(), afterConnect(). */
async function bootstrap(hooks) {
  pageHooks = hooks || {};
  const s = await api("GET", "/api/status");
  state.status = s;
  if (s.version !== EXPECTED_SERVER_VERSION) {
    showGlobalError("The server is running an older version of server.py than this page (" + (s.version || "unknown") +
      " instead of " + EXPECTED_SERVER_VERSION + "). Some buttons will not work. Close the window or terminal running the server " +
      "(Ctrl+C), start it again with start.bat or python server.py, then reload this page.");
  }
  const tb = $("tokenBadge");
  tb.textContent = "Token: " + (s.token_configured ? "configured" : "not configured");
  tb.className = "badge " + (s.token_configured ? "ok" : "bad");
  const sb = $("setupBanner");
  sb.hidden = s.token_configured;
  sb.textContent = s.token_configured ? "" : ("Setup needed: " + (s.config_problem || "No token configured."));
  cfgBases = s.bases || [];
  refreshBaseChoices();
  const base = $("baseId");
  if (base && !base.value) base.value = savedBase() || (cfgBases.length === 1 ? cfgBases[0].baseId : "");
  if (pageHooks.onStatus) pageHooks.onStatus(s);
  if (s.db_path) {
    try {
      const r = await api("POST", "/api/db/connect", { path: s.db_path });
      state.ready = !!r.ready;
      if (pageHooks.onDbResult) pageHooks.onDbResult(r);
    } catch (e) {
      state.ready = false;
      if (pageHooks.onDbError) pageHooks.onDbError(e);
    }
  }
  applyReady();
  if (state.ready && pageHooks.afterConnect) await pageHooks.afterConnect();
}

/* Pages call this once the document is ready. */
/* Every scrolling window (class "tablewin") can take keyboard focus, so the arrow keys, Page Up/Down, Home and End pan and scroll it. Do not remove this: it is how a long
   grid is moved without the mouse. */
function focusableWindows() {
  document.querySelectorAll(".tablewin").forEach((w) => {
    if (!w.hasAttribute("tabindex")) w.setAttribute("tabindex", "0");
    w.setAttribute("role", "region");
    if (!w.getAttribute("aria-label")) {
      const h = (w.previousElementSibling && w.previousElementSibling.tagName === "H3") ? w.previousElementSibling : w.closest(".card") && w.closest(".card").querySelector("h2, h3");
      w.setAttribute("aria-label", (h ? h.textContent.trim() : "Table") + " (scrollable: use the arrow keys)");
    }
  });
}

function startPage(key, hooks, wire) {
  window.addEventListener("DOMContentLoaded", () => {
    focusableWindows();
    renderNav(key);
    if (wire) wire();
    applyReady();
    bootstrap(hooks).catch((e) => showGlobalError(e.message)).then(jumpToAnchor);
  });
}

/* A link from another page can name a place on this one (for example /stage1#linkdirections from Run everything). The page fills in after it loads its data, so the
   browser's own jump happens too early; this scrolls there once the data is in, and gives keyboard focus to the first scrolling window at or after it, so the arrow keys
   move that grid straight away. */
function jumpToAnchor() {
  const id = decodeURIComponent((location.hash || "").slice(1));
  const target = id && document.getElementById(id);
  if (!target) return;
  target.scrollIntoView({ block: "start" });
  const win = Array.from(document.querySelectorAll(".tablewin")).find((w) => w === target || target.contains(w) || (target.compareDocumentPosition(w) & Node.DOCUMENT_POSITION_FOLLOWING));
  if (win) win.focus({ preventScroll: true });
}

/* Known bases for the picker: the bases already in the database (names still come from config.json). */
async function loadKnownBases() {
  const data = await api("GET", "/api/schema");
  state.schema = data.bases;
  refreshBaseChoices();
}

/* Pages with nothing of their own to run (the placeholders) are marked data-plain and start here. */
if (document.body && document.body.hasAttribute("data-plain")) startPage(document.body.dataset.page, {});

/* How old is data that was pulled? Over 4 hours is stale (yellow); over 8 hours is obsolete (red). A time the browser cannot read gives no tag. */
const AGE_STALE_HOURS = 4, AGE_OBSOLETE_HOURS = 8;
function ageInfo(iso, now) {
  const t = Date.parse(iso || "");
  if (isNaN(t)) return null;
  const hours = Math.max(0, ((now === undefined ? Date.now() : now) - t) / 3600000);
  const mins = Math.floor(hours * 60);
  const text = mins < 60 ? mins + " min ago" : hours < 48 ? Math.floor(hours) + " h " + (mins % 60) + " min ago" : Math.floor(hours / 24) + " days ago";
  if (hours > AGE_OBSOLETE_HOURS) return { level: "obsolete", text: "obsolete: pulled " + text };
  if (hours > AGE_STALE_HOURS) return { level: "stale", text: "stale: pulled " + text };
  return { level: "fresh", text: "pulled " + text };
}
/* ---------- sortable grids: a header marked data-sort="text" or "num" sorts the table on click (ascending, descending, then back to the natural order) ---------- */
const sortStates = {};
function sortableTable(id) {
  const t = $(id);
  if (!t || t.dataset.sortable) return;
  t.dataset.sortable = "1";
  Array.from(t.tHead.rows[0].cells).forEach((th, col) => {
    if (!th.dataset.sort) return;
    th.classList.add("sortable");
    th.setAttribute("tabindex", "0");
    th.setAttribute("role", "button");
    th.setAttribute("title", "Click to sort");
    const go = () => {
      const s = sortStates[id];
      sortStates[id] = !s || s.col !== col ? { col, dir: 1 } : s.dir === 1 ? { col, dir: -1 } : null;
      applySort(id);
    };
    th.addEventListener("click", go);
    th.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
  });
}
function applySort(id) {
  const t = $(id);
  if (!t || !t.tBodies[0]) return;
  const body = t.tBodies[0], s = sortStates[id];
  const rows = Array.from(body.rows);
  rows.forEach((r, i) => { if (r._i === undefined) r._i = i; });
  Array.from(t.tHead.rows[0].cells).forEach((th, col) => {
    th.classList.toggle("sorted-asc", !!s && s.col === col && s.dir === 1);
    th.classList.toggle("sorted-desc", !!s && s.col === col && s.dir === -1);
    if (th.dataset.sort) th.setAttribute("aria-sort", s && s.col === col ? (s.dir === 1 ? "ascending" : "descending") : "none");
  });
  const kind = s ? t.tHead.rows[0].cells[s.col].dataset.sort : null;
  const val = (r) => { const c = r.cells[s.col]; const v = c ? (c.dataset.sort !== undefined ? c.dataset.sort : c.textContent) : ""; return kind === "num" ? (parseFloat(String(v).replace(/,/g, "")) || 0) : String(v).trim(); };
  rows.sort((a, b) => {
    if (!s) return a._i - b._i;
    const x = val(a), y = val(b);
    const c = kind === "num" ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true, sensitivity: "base" });
    return c ? c * s.dir : a._i - b._i;
  });
  rows.forEach((r) => body.appendChild(r));
}

/* Makes a grid sortable AND keeps its sort when the page redraws its rows (for grids the page fills with its own code). */
function watchSort(id) {
  const t = $(id);
  if (!t || t.dataset.watched) return;
  t.dataset.watched = "1";
  sortableTable(id);
  const obs = new MutationObserver(() => { obs.disconnect(); applySort(id); obs.observe(t.tBodies[0], { childList: true }); });
  obs.observe(t.tBodies[0], { childList: true });
}

function ageTag(iso) {
  const a = ageInfo(iso);
  return a ? el("span", { class: "tag age-" + a.level, text: a.text, title: "Data older than " + AGE_STALE_HOURS + " hours is stale; older than " + AGE_OBSOLETE_HOURS + " hours is obsolete. Pull it again before relying on it." }) : "";
}
