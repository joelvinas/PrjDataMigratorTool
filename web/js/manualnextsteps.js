"use strict";
/* Manual next steps: what the build did not create in Planning, why, and what a person does by hand next, for ONE Workspace (the stage picked above, as on Git-R-Done and Run everything).
   The page loads by itself once the database is connected: it asks the server to read the saved database and shows the answer for that Workspace: table and field names, IDs, types, definitions, reasons and error codes. No record value and no token is ever in a reply.
   The two files (markdown and workbook) are plain downloads at the top. */
const ms = { lines: [], left_tables: [], no_record_type: [], left: null, setup: null, loading: false, loaded: false };
const stageNow = () => $("stageSel").value;
const LEVELS = ["Easy", "Medium", "Hard"];
const td = (text, cls) => el("td", { class: cls || null, text: text === null || text === undefined ? "" : String(text) });
const byName = (a, b) => a.toLowerCase().localeCompare(b.toLowerCase());

function applyState() {
  $("btnList").disabled = !state.ready || ms.loading;
  $("stageSel").disabled = ms.loading;
  const q = "&stage=" + encodeURIComponent(stageNow());
  $("dlMd").href = "/api/planning/checklist?format=md" + q;
  $("dlXlsx").href = "/api/planning/checklist?format=xlsx" + q;
  $("dlCsv").href = "/api/planning/checklist?format=csv" + q;
}

/* every Workspace named on a line, sorted; a line of a table in two Workspaces is in both groups */
function workspaces() { return Array.from(new Set(ms.lines.flatMap((r) => r.workspaces))).sort(byName); }
const counts = (rows) => LEVELS.map((l) => rows.filter((r) => r.level === l).length);

function fillSelect(id, entries) {
  const sel = $(id), keep = sel.value;
  Array.from(sel.options).slice(1).forEach((o) => o.remove());
  entries.forEach(([value, text]) => sel.appendChild(el("option", { value, text })));
  sel.value = entries.some(([v]) => v === keep) ? keep : "";
}

function renderSummary() {
  const tb = $("sumGrid").querySelector("tbody");
  clear(tb);
  workspaces().forEach((w) => {
    const c = counts(ms.lines.filter((r) => r.workspaces.includes(w)));
    tb.appendChild(el("tr", null, [td(w), td(c[0], "num"), td(c[1], "num"), td(c[2], "num"), td(c[0] + c[1] + c[2], "num")]));
  });
  const all = counts(ms.lines);
  setMsg("sumMsg", ms.lines.length ? ms.lines.length + " field(s) left to create by hand: " + all[0] + " Easy, " + all[1] + " Medium, " + all[2] + " Hard." : "Nothing is left to do by hand: every in-scope field is in Planning as itself.", ms.lines.length ? "warn" : "ok");
  const nr = $("noRtList");
  clear(nr);
  ms.no_record_type.forEach((t) => nr.appendChild(el("li", null, richText("Table [" + t.table + "] (" + t.table_id + ") has no record type in this Workspace yet, so its " + t.fields + " field(s) are all listed: run Git-R-Done for it in this stage first."))));
  const ul = $("leftList");
  clear(ul);
  ms.left_tables.forEach((t) => ul.appendChild(el("li", null, richText("Table [" + t.table + "] (" + t.table_id + ") is out of scope (" + t.fields + " field(s)): " + t.decision))));
  const l = ms.left;
  [[l.proxy, "field(s) are out of scope by proxy: they rely on a table set out of scope, and are never created."],
   [l.removed, "field(s) were removed by a person (each has who, when and why)."],
   [l.merged, "field(s) were merged into another field by a consolidation group."],
   [l.built, "formula(s) are already in Planning as real formulas."]].forEach(([n, t]) => ul.appendChild(el("li", { text: n + " " + t })));
}

/* One grid, rolled up by Workspace: a band row for each Workspace (with its counts), then its fields in the order to do them, table by table. The column headings stay in view (the window scrolls). */
function renderList() {
  const tb = $("listGrid").querySelector("tbody");
  clear(tb);
  const ft = $("fTable").value, fc = $("fCat").value, fl = $("fLevel").value, fp = $("fPhase").value;
  const pass = (r) => (!ft || r.table_id === ft) && (!fc || r.category === fc) && (!fl || r.level === fl) && (!fp || String(r.step) === fp);
  let shown = 0;
  workspaces().forEach((w) => {
    const rows = ms.lines.filter((r) => r.workspaces.includes(w) && pass(r));
    if (!rows.length) return;
    const c = counts(rows);
    tb.appendChild(el("tr", { class: "band" }, [el("td", { colspan: "10", text: w + ": " + rows.length + " field(s) (" + c[0] + " Easy, " + c[1] + " Medium, " + c[2] + " Hard)" })]));
    rows.forEach((r) => {
      shown += 1;
      tb.appendChild(el("tr", null, [td(r.id), td(r.table), td(r.field + " (" + r.field_id + ")"), td(r.category), td(r.step, "num"), td(r.level), richTd(r.why), richTd(r.todo), richTd(r.after), richTd(r.level_why)]));
    });
  });
  $("shown").textContent = "Showing " + shown + " of " + ms.lines.length + " line(s).";
}

function render(data) {
  ms.lines = data.lines; ms.no_record_type = data.no_record_type; ms.left_tables = data.left_tables; ms.left = data.left; ms.loaded = true;
  $("sumCard").hidden = false; $("listCard").hidden = !ms.lines.length;
  const tables = {};
  ms.lines.forEach((r) => { tables[r.table_id] = r.table; });
  fillSelect("fTable", Object.entries(tables).sort((a, b) => byName(a[1], b[1]) || a[0].localeCompare(b[0])));
  fillSelect("fCat", Array.from(new Set(ms.lines.map((r) => r.category))).sort().map((c) => [c, c]));
  fillSelect("fPhase", Array.from(new Set(ms.lines.map((r) => r.step))).sort((a, b) => a - b).map((p) => [String(p), "Phase " + p]));
  renderSummary();
  renderList();
}

async function makeList() {
  if (ms.loading || !state.ready) return;
  ms.loading = true; applyState();
  showGlobalError("");
  setMsg("pageMessage", "Reading the saved database...", "");
  try {
    const data = await api("GET", "/api/manualnextsteps/list" + (stageNow() ? "?stage=" + encodeURIComponent(stageNow()) : ""));
    ms.setup = data;
    fillStageSelect($("stageSel"), data, data.stage);
    $("wsId").textContent = data.workspace_id || "(not configured)";
    setMsg("pageMessage", "Read from the results saved in the database. Nothing was sent anywhere.", "ok");
    render(data);
  } finally { ms.loading = false; applyState(); }
}

const load = () => makeList().catch((e) => { setMsg("pageMessage", "", ""); showGlobalError(e.message); });
startPage("manualnextsteps", { onReadyChange: () => { applyState(); if (state.ready && !ms.loaded) load(); }, afterConnect: async () => { applyState(); if (!ms.loaded) await load(); } }, () => {
  ["fTable", "fCat", "fPhase", "fLevel"].forEach((id) => $(id).addEventListener("change", renderList));
  $("btnList").addEventListener("click", load);
  $("stageSel").addEventListener("change", load);
});
