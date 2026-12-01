"use strict";
/* Prune stale fields, on the Git-R-Done page (loaded after emergency.js, whose job status, Cancel and helpers it shares). Three steps: 1 Audit (reads only), 2 Review (a decision per
   field, everything pre-selected to delete; a kept field needs a reason), 3 Sign off and run (a background Git-R-Done job of kind "prune"). The server re-audits before the first delete
   and refuses a stale approval. Field and table names, IDs, types, decisions and error codes only: no record value and no token ever reaches this page. */
const pr = { setup: null, audit: null, proven: false, step: 1, st: {}, tableReason: {}, open: false };
const PR_NAME_KEY = "migrationControl.actorName", PR_INITIALS_KEY = "migrationControl.actorInitials";      // shared with Run everything (sessionStorage: this browser tab)
const prRemember = (k, v) => { try { sessionStorage.setItem(k, v); } catch (e) { /* storage unavailable: the page still works */ } };
const prRecall = (k) => { try { return sessionStorage.getItem(k) || ""; } catch (e) { return ""; } };
const prName = () => $("pruneName").value.trim();
const prInitials = () => $("pruneInitials").value.trim();
const prBusy = () => !!(em.job && em.job.status === "running");
const prKeepReason = (c) => (pr.st[c.planning_field_id].keep || "").trim() || ((pr.st[c.planning_field_id].level === "table" && (pr.tableReason[c.table_id] || "").trim()) || "");
const prTd = (text, cls) => el("td", { class: cls || null, text: text === null || text === undefined ? "" : String(text) });

/* ---------- open and close the focused view: the other Git-R-Done cards are hidden and restored exactly as they were ---------- */
function openPrune() {
  document.querySelectorAll("main > section.card").forEach((s) => { if (s.id !== "pruneCard") { s.dataset.pruneWasHidden = s.hidden ? "1" : "0"; s.hidden = true; } });
  $("pruneCard").hidden = false;
  pr.open = true;
  $("pruneCard").scrollIntoView({ block: "start" });
  $("pruneBack").focus();
  return loadPruneSetup();
}

function closePrune() {
  document.querySelectorAll("main > section.card").forEach((s) => { if (s.id !== "pruneCard" && s.dataset.pruneWasHidden !== undefined) { s.hidden = s.dataset.pruneWasHidden === "1"; delete s.dataset.pruneWasHidden; } });
  $("pruneCard").hidden = true;
  pr.open = false;
  $("btnPrune").focus();
}

function setPruneStep(n) {
  pr.step = n;
  [1, 2, 3].forEach((i) => { $("prunePanel" + i).hidden = i !== n; $("pruneStep" + i).className = i === n ? "active" : i < n ? "done" : ""; });
  $("pruneStep" + n).setAttribute("aria-current", "step");
  [1, 2, 3].filter((i) => i !== n).forEach((i) => $("pruneStep" + i).removeAttribute("aria-current"));
  applyPrune();
}

async function loadPruneSetup() {
  const d = await api("GET", "/api/prune/setup?base_id=" + encodeURIComponent(baseNow()) + "&stage=" + encodeURIComponent(stageNow()));
  pr.setup = d;
  pr.proven = false;
  pr.audit = null;
  $("pruneWsBadge").textContent = "Workspace: not checked"; $("pruneWsBadge").className = "badge";
  $("pruneWhere").textContent = "Base " + (baseNow() || "(none)") + ", Planning stage " + stageLabel() + ", Workspace " + (d.workspace_id || "(not configured)") + ". Change these with Back.";
  $("pruneLedger").hidden = !d.ledger_note;
  $("pruneLedger").textContent = d.ledger_note || "";
  $("pruneSummary").textContent = "";
  $("pruneResult").hidden = true;
  setMsg("pruneMsg", d.stage_refused || (d.configured ? "" : d.problem), d.stage_refused || !d.configured ? "err" : "");
  setPruneStep(1);
}

/* ---------- step 1: the Workspace proof and the audit ---------- */
async function pruneProve() {
  const r = await api("POST", "/api/prune/workspace", { stage: stageNow() });
  pr.proven = !!r.ok;
  $("pruneWsBadge").textContent = r.ok ? "Workspace: " + (r.name || r.workspace_id) : "Workspace: not reachable";
  $("pruneWsBadge").className = "badge " + (r.ok ? "ok" : "bad");
  setMsg("pruneMsg", r.ok ? "" : r.problem, r.ok ? "" : "err");
  applyPrune();
}

async function pruneAudit() {
  setMsg("pruneMsg", "Reading the record types...", "");
  const a = await api("POST", "/api/prune/audit", { base_id: baseNow(), stage: stageNow() });
  pr.audit = a; pr.st = {}; pr.tableReason = {};
  a.candidates.forEach((c) => { pr.st[c.planning_field_id] = { del: true, level: "field", rationale: c.rationale_text_default, keep: "" }; });
  const c = a.counts;
  $("pruneSummary").textContent = "Audit " + a.run_id + ": " + fmt(c.tables_checked) + " table(s) checked, " + fmt(c.tables_with_candidates) + " with candidates, " + fmt(c.fields_proposed) + " field(s) proposed ("
    + fmt(c.reference_candidates) + " reference), " + fmt(c.fields_unrecognized) + " unrecognized field(s)" + (c.read_errors ? ", " + fmt(c.read_errors) + " record type(s) could not be read" : "") + ".";
  pr.setup.ledger_ready = a.ledger_ready;
  $("pruneLedger").hidden = !a.ledger_note; $("pruneLedger").textContent = a.ledger_note || "";
  setMsg("pruneMsg", c.fields_proposed ? "" : "Nothing to prune: no field this tool made is out of scope now. The read-only lists are in step 2.", c.fields_proposed ? "" : "ok");
  renderPruneGroups();
  renderReadOnly();
  setPruneStep(2);
  if (typeof loadRecalc === "function") await loadRecalc(a.run_id).catch((e) => setMsg("recalcMsg", e.message, "err"));      // the recalculation candidates (recalc.js)
}

/* ---------- step 2: the review, grouped by table ---------- */
function pruneTables() {
  const a = pr.audit, by = {};
  a.tables.forEach((t) => { by[t.table_id] = { table_id: t.table_id, table_name: t.table_name, fields: [] }; });
  a.candidates.forEach((c) => (by[c.table_id] = by[c.table_id] || { table_id: c.table_id, table_name: c.table_name, fields: [] }).fields.push(c));
  return Object.values(by).sort((x, y) => x.table_name.toLowerCase().localeCompare(y.table_name.toLowerCase()) || (x.table_id < y.table_id ? -1 : 1));
}

function reasonBox(c) {
  const s = pr.st[c.planning_field_id];
  const box = el("textarea", { rows: "2", cols: "48", class: "prune-reason", "data-pid": c.planning_field_id, "aria-label": "Reason for " + c.field_display_name });
  box.addEventListener("input", () => { if (s.del) s.rationale = box.value; else s.keep = box.value; });
  return box;
}

function syncRow(c) {
  const s = pr.st[c.planning_field_id];
  const row = document.querySelector('tr[data-pid="' + CSS.escape(c.planning_field_id) + '"]');
  if (!row) return;
  row.querySelector("input[type=checkbox]").checked = s.del;
  const box = row.querySelector("textarea");
  box.value = s.del ? s.rationale : s.keep;
  box.placeholder = s.del ? "" : "Why keep it? (required)";
  box.required = !s.del;
  box.classList.toggle("needed", !s.del && !prKeepReason(c));
  row.classList.toggle("out-hold", !s.del);
}

function syncTable(t) {
  const box = document.querySelector('input[data-table="' + CSS.escape(t.table_id) + '"]');
  if (!box) return;
  const on = t.fields.filter((c) => pr.st[c.planning_field_id].del).length;
  box.checked = on > 0 && on === t.fields.length;
  box.indeterminate = on > 0 && on < t.fields.length;
  const reason = document.querySelector('input[data-table-reason="' + CSS.escape(t.table_id) + '"]');
  if (reason) reason.hidden = !(t.fields.length && on === 0);
  t.fields.forEach(syncRow);
}

function renderPruneGroups() {
  const host = $("pruneGroups");
  clear(host);
  pruneTables().forEach((t) => {
    const n = t.fields.length;
    const tbox = el("input", { type: "checkbox", "data-table": t.table_id, "aria-label": "Delete the proposed fields of " + t.table_name, disabled: n ? null : "disabled" });
    tbox.addEventListener("click", (ev) => ev.stopPropagation());
    tbox.addEventListener("change", () => { t.fields.forEach((c) => { pr.st[c.planning_field_id].del = tbox.checked; pr.st[c.planning_field_id].level = "table"; }); syncTable(t); prLive(); });
    const treason = el("input", { type: "text", "data-table-reason": t.table_id, placeholder: "Why keep this table's fields? (required)", "aria-label": "Why keep the fields of " + t.table_name, hidden: "hidden" });
    treason.addEventListener("click", (ev) => ev.stopPropagation());
    treason.addEventListener("input", () => { pr.tableReason[t.table_id] = treason.value; t.fields.forEach(syncRow); });
    const head = el("summary", null, [tbox, " ", el("strong", { text: t.table_name }), " (" + t.table_id + "): " + fmt(n) + " candidate(s) ", treason]);
    const tb = el("tbody");
    t.fields.forEach((c) => {
      const s = pr.st[c.planning_field_id];
      const fbox = el("input", { type: "checkbox", "aria-label": "Delete " + c.field_display_name });
      fbox.addEventListener("change", () => { s.del = fbox.checked; s.level = "field"; syncTable(t); prLive(); });
      tb.appendChild(el("tr", { "data-pid": c.planning_field_id, "data-name": c.field_display_name.toLowerCase() }, [el("td", null, [fbox]), prTd(c.field_display_name + " (" + c.planning_field_id + ")"),
        prTd(c.field_type + (c.is_reference ? " (reference: see the warning above)" : "")), richTd(c.rationale_text_default), el("td", null, [reasonBox(c)])]));
    });
    const win = el("div", { class: "tablewin", tabindex: "0", role: "region", "aria-label": t.table_name + " fields (scrollable: use the arrow keys)" },
      [el("table", { class: "grid compact" }, [el("thead", null, [el("tr", null, ["Delete", "Field", "Planning type", "Rationale", "Reason"].map((h) => el("th", { text: h })))]), tb])]);
    const det = el("details", { class: "prune-group", "data-table-id": t.table_id, "data-count": String(n) }, [head, n ? win : el("p", { class: "hint", text: "No field to prune in this table." })]);
    det.open = n > 0 && n <= 5;                                     // collapsed by default when the table has more than a handful of fields
    host.appendChild(det);
    syncTable(t);
  });
  prFilter();
  prLive();
}

function prFilter() {
  const only = $("pruneOnly").checked, text = $("pruneSearch").value.trim().toLowerCase();
  document.querySelectorAll("#pruneGroups details.prune-group").forEach((d) => {
    let shown = 0;
    d.querySelectorAll("tr[data-pid]").forEach((r) => { const hit = !text || r.dataset.name.includes(text); r.hidden = !hit; if (hit) shown++; });
    d.hidden = (only && d.dataset.count === "0") || (!!text && shown === 0);
  });
}

function prLive() {
  if (!pr.audit) return;
  const del = pr.audit.candidates.filter((c) => pr.st[c.planning_field_id].del);
  const tables = new Set(del.map((c) => c.table_id));
  $("pruneLive").textContent = fmt(del.length) + " field(s) in " + fmt(tables.size) + " table(s) selected for removal, " + fmt(pr.audit.candidates.length - del.length) + " kept.";
}

function renderReadOnly() {
  const a = pr.audit, host = $("pruneReadOnlyBody");
  clear(host);
  const n = a.unrecognized.length + a.other_excluded.length + a.map_missing.length + a.record_types_remaining.length + a.read_errors.length;
  $("pruneReadOnlyCount").textContent = "(" + fmt(n) + ")";
  const grid = (title, heads, rows) => {
    host.appendChild(el("h4", { text: title + " (" + fmt(rows.length) + ")" }));
    if (!rows.length) { host.appendChild(el("p", { class: "hint", text: "None." })); return; }
    host.appendChild(el("div", { class: "tablewin", tabindex: "0", role: "region", "aria-label": title + " (scrollable: use the arrow keys)" },
      [el("table", { class: "grid compact" }, [el("thead", null, [el("tr", null, heads.map((h) => el("th", { text: h })))]), el("tbody", null, rows.map((r) => el("tr", null, r)))])]));
  };
  grid("Not created by this tool, not deletable here", ["Table", "Field", "Planning ID", "Type"], a.unrecognized.map((x) => [prTd(x.table_name), prTd(x.field_display_name + (x.primary ? " (primary field)" : "")), prTd(x.planning_field_id), prTd(x.field_type)]));
  grid("Made by this tool, excluded another way", ["Table", "Field", "Planning ID", "Why it is listed"], a.other_excluded.map((x) => [prTd(x.table_name), prTd(x.field_display_name), prTd(x.planning_field_id), richTd(x.note)]));
  grid("In this tool's map, no longer in Planning", ["Table", "Field", "Planning ID", "Note"], a.map_missing.map((x) => [prTd(x.table_name), prTd(x.field_display_name), prTd(x.planning_field_id), richTd(x.note)]));
  grid("Record types of tables set out of scope (record type remains, owner decision)", ["Table", "Record type", "Set out by", "Decided at", "Reason given"],
    a.record_types_remaining.map((x) => [prTd(x.table_name + " (" + x.table_id + ")"), prTd(x.record_type_id), prTd(x.decided_by), prTd(x.decided_at), prTd(x.reason)]));
  if (a.read_errors.length) grid("Record types not checked", ["Table", "Record type", "Why"], a.read_errors.map((x) => [prTd(x.table_name), prTd(x.record_type_id), richTd(x.error)]));
}

function pruneToSign() {
  const missing = pr.audit.candidates.filter((c) => !pr.st[c.planning_field_id].del && !prKeepReason(c));
  if (missing.length) {
    setMsg("pruneMsg", "Say why you keep " + missing.map((c) => refText(c.field_display_name)).join(", ") + ": a kept field needs a reason.", "err");
    missing.forEach((c) => syncRow(c));
    const first = document.querySelector('tr[data-pid="' + CSS.escape(missing[0].planning_field_id) + '"] textarea');
    if (first) { first.closest("details").open = true; first.focus(); }
    return;
  }
  setMsg("pruneMsg", "", "");
  renderSignOff();
  setPruneStep(3);
}

/* ---------- step 3: the recap, the sign-off tick and the run ---------- */
function renderSignOff() {
  const a = pr.audit, rows = {};
  a.candidates.forEach((c) => { const r = rows[c.table_id] = rows[c.table_id] || { name: c.table_name, del: 0, keep: 0 }; r[pr.st[c.planning_field_id].del ? "del" : "keep"]++; });
  const tb = $("pruneRecapGrid").querySelector("tbody");
  clear(tb);
  Object.keys(rows).sort((x, y) => rows[x].name.toLowerCase().localeCompare(rows[y].name.toLowerCase()) || (x < y ? -1 : 1)).forEach((k) => tb.appendChild(el("tr", null, [prTd(rows[k].name + " (" + k + ")"), prTd(rows[k].del, "num"), prTd(rows[k].keep, "num")])));
  const db = $("pruneDelGrid").querySelector("tbody");
  clear(db);
  a.candidates.filter((c) => pr.st[c.planning_field_id].del).forEach((c) => db.appendChild(el("tr", null, [prTd(c.table_name), prTd(c.field_display_name + " (" + c.planning_field_id + ")"), prTd(c.field_type), richTd(pr.st[c.planning_field_id].rationale)])));
  $("pruneSigner").textContent = "Signing as " + (prName() || "(no name)") + " (" + (prInitials() || "no initials") + ") at " + new Date().toISOString().replace(/\.\d+Z$/, "Z") + " (UTC). The run reads Planning again before the first delete and refuses if anything changed since audit " + a.run_id + ".";
  $("pruneApprove").checked = false;
  applyPrune();
}

function pruneRunBlock() {
  if (!pr.setup || pr.setup.stage_refused) return (pr.setup && pr.setup.stage_refused) || "Open the prune view again.";
  if (!pr.setup.ledger_ready) return pr.setup.ledger_note || "The prune ledger is missing.";
  if (!prName() || !prInitials()) return "Enter your name and initials in step 1: they are recorded with the sign-off.";
  if (!pr.proven) return "Check the Workspace in step 1 first.";
  if (prBusy()) return "Another Git-R-Done job is going.";
  if (!pr.audit || !pr.audit.candidates.some((c) => pr.st[c.planning_field_id].del)) return "Nothing is selected for removal.";
  if (!$("pruneApprove").checked) return "Tick \"I reviewed this list and approve it\" to enable Run prune.";
  return "";
}

function applyPrune() {
  if (!pr.setup) return;
  const refused = !!pr.setup.stage_refused || !pr.setup.configured;
  $("pruneProve").disabled = refused || prBusy();
  $("pruneAudit").disabled = refused || prBusy() || !pr.proven || !baseNow();
  $("pruneAudit").title = pr.proven ? "" : "Check the Workspace first";
  const why = pruneRunBlock();
  $("pruneRun").disabled = !!why;
  $("pruneRunWhy").textContent = why;
}

async function pruneRun() {
  const a = pr.audit;
  const n = a.candidates.filter((c) => pr.st[c.planning_field_id].del).length;
  if (!window.confirm("Delete " + n + " field(s) in Workfront Planning (" + stageLabel() + " Workspace " + wsNow() + ")?\n\nDeleting a field deletes its values in Planning. This cannot be undone.")) return;
  const decisions = a.candidates.map((c) => {
    const s = pr.st[c.planning_field_id];
    return { planning_field_id: c.planning_field_id, decision: s.del ? "delete" : "keep", level: s.level, rationale_text_final: s.rationale === c.rationale_text_default ? "" : s.rationale, keep_reason: s.del ? "" : prKeepReason(c) };
  });
  $("pruneResult").hidden = true;
  const choices = typeof recalcChoices === "function" ? recalcChoices() : null;      // the recalculation choices are saved first, with this audit's run ID
  await api("POST", "/api/prune/run", { base_id: baseNow(), stage: stageNow(), run_id: a.run_id, decisions, choices, approved: true, workspace_id: wsNow(), actor_name: prName(), actor_initials: prInitials() });
  setMsg("pruneMsg", "Running: reading Planning again, then deleting the approved fields one at a time...", "");
  await follow();
  if (!em.timer && em.job && em.job.status === "running") em.timer = setInterval(() => poll().catch((e) => { stopTimer(); showGlobalError(e.message); }), 1500);
}

const PR_OUTCOME = { deleted: "deleted", already_gone: "already gone", failed: "failed", skipped: "kept", cancelled: "cancelled (not reached)" };

/* called by emergency.js when a prune job ends */
function pruneJobDone(j) {
  if (!pr.open) { setMsg("pageMessage", "The last Prune stale fields run ended (" + j.status + "). Open Prune stale fields to run a new audit.", j.status === "done" ? "ok" : "warn"); return; }
  $("pruneResult").hidden = false;
  const r = j.result;
  if (!r) { setMsg("pruneResultMsg", "The prune run did not finish: " + (j.error || "no reason given"), "err"); setPruneStep(1); return; }
  const c = r.counts;
  if (r.status === "refused_stale") {
    setMsg("pruneResultMsg", r.note, "err");
  } else {
    setMsg("pruneResultMsg", (r.status === "cancelled" ? "Cancelled after the current field. " : "") + fmt(c.deleted) + " deleted, " + fmt(c.already_gone) + " already gone, " + fmt(c.failed) + " failed, " + fmt(c.kept) + " kept"
      + (c.cancelled ? ", " + fmt(c.cancelled) + " not reached" : "") + ". A failed field is not retried; the next audit proposes it again.", c.failed || r.status === "cancelled" ? "warn" : "ok");
  }
  const tb = $("pruneOutGrid").querySelector("tbody");
  clear(tb);
  (r.items || []).forEach((x) => tb.appendChild(el("tr", { class: x.outcome === "failed" ? "out-fail" : x.outcome === "skipped" || x.outcome === "cancelled" ? "out-hold" : "out-ok" },
    [prTd(x.table_name), prTd(x.field_display_name + " (" + x.planning_field_id + ")"), prTd(x.decision), prTd(PR_OUTCOME[x.outcome] || x.outcome), prTd(x.error_code || "")])));
  $("pruneOutWin").hidden = !(r.items || []).length;
  const v = $("pruneVerify");
  clear(v);
  if (r.verify) {
    v.appendChild(el("p", { class: "hint", text: "Read again afterwards: " + fmt(r.verify.checked) + " record type(s)." }));
    r.verify.still_present.forEach((x) => v.appendChild(el("div", { class: "banner warn" }, richText("Still listed by Planning after its delete: " + refText(x.field_display_name) + " in " + refText(x.table_name, x.table_id) + "."))));
    r.verify.also_gone.forEach((x) => v.appendChild(el("div", { class: "banner warn" }, richText("Also gone, without a delete from this run (provisional: a reference field's counterpart?): " + refText(x.field_display_name) + " in " + refText(x.table_name, x.table_id) + "."))));
  }
  const pf = $("pruneFiles");
  clear(pf);
  (r.files || []).forEach((f) => { pf.appendChild(document.createTextNode("Report (also saved in the out/prune folder): ")); pf.appendChild(el("a", { href: "/api/prune/report?file=" + encodeURIComponent(f), text: f })); });
  pr.audit = null;                                                   // an audit is used for one run: the next run starts with a new audit
  setPruneStep(1);
  $("pruneSummary").textContent = r.status === "refused_stale" ? "Run the audit again: the approval was for a state that no longer exists." : "Run a new audit to check again.";
}

window.addEventListener("DOMContentLoaded", () => {
  $("pruneName").value = prRecall(PR_NAME_KEY);
  $("pruneInitials").value = prRecall(PR_INITIALS_KEY);
  $("pruneName").addEventListener("input", () => { prRemember(PR_NAME_KEY, prName()); applyPrune(); });
  $("pruneInitials").addEventListener("input", () => { prRemember(PR_INITIALS_KEY, prInitials()); applyPrune(); });
  const g = (fn) => () => fn().catch((e) => { setMsg("pruneMsg", e.message, "err"); applyPrune(); });
  $("btnPrune").addEventListener("click", g(openPrune));
  $("pruneBack").addEventListener("click", closePrune);
  $("pruneProve").addEventListener("click", g(pruneProve));
  $("pruneAudit").addEventListener("click", g(pruneAudit));
  $("pruneOnly").addEventListener("change", prFilter);
  $("pruneSearch").addEventListener("input", prFilter);
  $("pruneExpand").addEventListener("click", () => document.querySelectorAll("#pruneGroups details").forEach((d) => { d.open = true; }));
  $("pruneCollapse").addEventListener("click", () => document.querySelectorAll("#pruneGroups details").forEach((d) => { d.open = false; }));
  $("pruneToSign").addEventListener("click", pruneToSign);
  $("pruneBackReview").addEventListener("click", () => setPruneStep(2));
  $("pruneApprove").addEventListener("change", applyPrune);
  $("pruneRun").addEventListener("click", g(pruneRun));
});
