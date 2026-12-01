"use strict";
/* Recalculation candidates, in step 2 of Prune stale fields on the Git-R-Done page (loaded after prune.js, whose name, initials and audit it reads). For each field that is out of
   scope by proxy: what it computed, what could be rebuilt from the inputs that remain, and a Drop box, ticked by default; unticked means "rebuild later" and needs a reason.
   A table box sets every row of its table. Save writes the choices (migration 033); without it the boxes are disabled and the panel says so. Run prune also saves them first.
   Formula text is shown as plain text (Table[Field] is never read as a bracketed name); sentences go through richTd. Names, IDs, formula text and choices only: no record value. */
const rc = { data: null, st: {}, runId: null };
const RC_CLASS = { REDUCIBLE_ADDITIVE: "Reducible: partial total", REDUCIBLE_CHANGED_MEANING: "Reducible: meaning changes", NOT_REDUCIBLE: "Not reducible", "": "Broken link" };
const rcDefault = (r) => "Default: dropped with its out-of-scope source " + (r.out_of_scope_tables || "table") + ".";
const rcDecidable = (r) => r.kind !== "link";
const rcReady = () => !!(rc.data && rc.data.ledger_ready);

async function loadRecalc(runId) {
  rc.runId = runId || null;
  const d = await api("POST", "/api/prune/recalc", { base_id: baseNow(), stage: stageNow(), run_id: rc.runId });
  rcTake(d);
}

function rcTake(d) {
  rc.data = d;
  rc.st = {};
  d.rows.filter(rcDecidable).forEach((r) => { rc.st[r.field_id] = { drop: r.decision !== "rebuild_later", level: r.saved ? r.level : "default", reason: r.reason || rcDefault(r) }; });
  $("recalcPanel").hidden = false;
  $("recalcLedger").hidden = !d.ledger_note;
  $("recalcLedger").textContent = d.ledger_note || "";
  const notes = $("recalcNotes");
  clear(notes);
  (d.provisional || []).forEach((n) => notes.appendChild(el("li", { text: n })));
  $("recalcCsv").href = "/api/prune/recalc.csv?base_id=" + encodeURIComponent(baseNow()) + "&stage=" + encodeURIComponent(stageNow()) + (rc.runId ? "&run_id=" + encodeURIComponent(rc.runId) : "");
  renderRecalc();
}

function rcTables() {
  const by = {};
  rc.data.rows.forEach((r) => (by[r.table_id] = by[r.table_id] || { table_id: r.table_id, table_name: r.table_name, rows: [] }).rows.push(r));
  return Object.values(by).sort((x, y) => x.table_name.toLowerCase().localeCompare(y.table_name.toLowerCase()) || (x.table_id < y.table_id ? -1 : 1));
}

function rcSyncRow(r) {
  const s = rc.st[r.field_id], row = document.querySelector('#recalcGroups tr[data-fid="' + CSS.escape(r.field_id) + '"]');
  if (!s || !row) return;
  row.querySelector("input[type=checkbox]").checked = s.drop;
  const box = row.querySelector("textarea");
  box.value = s.reason;
  box.placeholder = s.drop ? "" : "Why rebuild it later? (required)";
  box.required = !s.drop;
  box.classList.toggle("needed", !s.drop && !s.reason.trim());
  row.classList.toggle("out-hold", !s.drop);
}

function rcSyncTable(t) {
  const box = document.querySelector('#recalcGroups input[data-rc-table="' + CSS.escape(t.table_id) + '"]');
  const rows = t.rows.filter(rcDecidable);
  if (box) {
    const on = rows.filter((r) => rc.st[r.field_id].drop).length;
    box.checked = rows.length > 0 && on === rows.length;
    box.indeterminate = on > 0 && on < rows.length;
  }
  rows.forEach(rcSyncRow);
}

function rcSetDrop(r, drop, level) {
  const s = rc.st[r.field_id];
  s.drop = drop;
  s.level = level;
  if (!drop && s.reason === rcDefault(r)) s.reason = "";            // unticked: the default sentence no longer applies, a reason must be typed
  if (drop && !s.reason.trim()) s.reason = rcDefault(r);
}

function renderRecalc() {
  const host = $("recalcGroups"), off = !rcReady();
  clear(host);
  const c = rc.data.counts;
  $("recalcSummary").textContent = rc.data.rows.length
    ? fmt(rc.data.rows.length) + " field(s) are out of scope by proxy: " + fmt(c.classes.REDUCIBLE_ADDITIVE) + " partial total(s), " + fmt(c.classes.REDUCIBLE_CHANGED_MEANING) + " with a changed meaning, "
      + fmt(c.classes.NOT_REDUCIBLE) + " not reducible, " + fmt(c.links) + " broken link(s)." + (c.predates ? " " + fmt(c.predates) + " saved choice(s) predate a change to the formula." : "")
    : "No field is out of scope by proxy, so there is nothing to recalculate.";
  rcTables().forEach((t) => {
    const rows = t.rows.filter(rcDecidable);
    const tbox = el("input", { type: "checkbox", "data-rc-table": t.table_id, "aria-label": "Drop every recalculation candidate of " + t.table_name, disabled: off || !rows.length ? "disabled" : null });
    tbox.addEventListener("click", (ev) => ev.stopPropagation());
    tbox.addEventListener("change", () => { rows.forEach((r) => rcSetDrop(r, tbox.checked, "table")); rcSyncTable(t); rcLive(); });
    const tb = el("tbody");
    t.rows.forEach((r) => {
      let first;
      if (rcDecidable(r)) {
        const fbox = el("input", { type: "checkbox", "aria-label": "Drop " + r.field_name, disabled: off ? "disabled" : null });
        fbox.addEventListener("change", () => { rcSetDrop(r, fbox.checked, "field"); rcSyncTable(t); rcLive(); });
        first = el("td", null, [fbox]);
      } else {
        first = prTd("(none)");
      }
      const reason = el("textarea", { rows: "2", cols: "40", class: "prune-reason", "aria-label": "Reason for " + r.field_name, disabled: off || !rcDecidable(r) ? "disabled" : null });
      reason.addEventListener("input", () => { const s = rc.st[r.field_id]; if (s) { s.reason = reason.value; reason.classList.toggle("needed", !s.drop && !s.reason.trim()); } });
      const planning = r.remainder_planning ? r.remainder_planning + " (" + r.remainder_return_type + ")" : r.remainder_planning_note;
      const saved = r.saved ? (r.decided_by + ", " + r.decided_at + (r.predates_change ? " (predates a change)" : "")) : (rcDecidable(r) ? "not saved yet" : "");
      tb.appendChild(el("tr", { "data-fid": r.field_id }, [first, prTd(r.field_name + " (" + r.field_id + ")"), prTd(r.kind), prTd(RC_CLASS[r.class] || r.class),
        prTd(r.source_readable, "formula"), prTd(r.remainder_readable, "formula"), prTd(planning, "formula"), richTd(r.consequence), richTd(r.lost_inputs), richTd(r.downstream_of),
        richTd(r.planning_status), prTd(saved), el("td", null, rcDecidable(r) ? [reason] : [])]));
    });
    const win = el("div", { class: "tablewin", tabindex: "0", role: "region", "aria-label": t.table_name + " recalculation candidates (scrollable: use the arrow keys)" },
      [el("table", { class: "grid compact" }, [el("thead", null, [el("tr", null, ["Drop", "Field", "Kind", "Class", "Formula", "What could be rebuilt", "As Planning would be sent it",
        "What it would mean", "Lost inputs", "Downstream of", "In Planning", "Saved", "Reason"].map((h) => el("th", { text: h })))]), tb])]);
    const head = el("summary", null, [tbox, " ", el("strong", { text: t.table_name }), " (" + t.table_id + "): " + fmt(t.rows.length) + " candidate(s)"]);
    const det = el("details", { class: "prune-group recalc-group", "data-table-id": t.table_id }, [head, win]);
    det.open = t.rows.length <= 5;
    host.appendChild(det);
    rcSyncTable(t);
  });
  $("recalcSave").disabled = off || !rc.data.rows.some(rcDecidable);
  $("recalcSave").title = off ? (rc.data.ledger_note || "") : "";
  rcLive();
}

function rcLive() {
  if (!rc.data) return;
  const rows = rc.data.rows.filter(rcDecidable);
  const later = rows.filter((r) => !rc.st[r.field_id].drop).length;
  $("recalcLive").textContent = fmt(rows.length - later) + " to drop, " + fmt(later) + " to rebuild later" + (rcReady() ? "." : ". These choices are not being saved: the ledger is missing.");
}

function rcMissingReasons() {
  return rc.data.rows.filter((r) => rcDecidable(r) && !rc.st[r.field_id].drop && !rc.st[r.field_id].reason.trim());
}

/* the choices as the server wants them; null when they cannot be saved (no ledger, nothing loaded) so Run prune sends none */
function recalcChoices() {
  if (!rcReady()) return null;
  return rc.data.rows.filter(rcDecidable).map((r) => {
    const s = rc.st[r.field_id];
    return { field_id: r.field_id, decision: s.drop ? "drop" : "rebuild_later", level: s.level, reason: s.reason.trim() };
  });
}

async function recalcSave() {
  const missing = rcMissingReasons();
  if (missing.length) {
    setMsg("recalcMsg", "Say why " + missing.map((r) => refText(r.field_name, r.field_id)).join(", ") + " should be rebuilt later: an unticked box needs a reason.", "err");
    missing.forEach(rcSyncRow);
    return;
  }
  const r = await api("POST", "/api/prune/recalc/save", { base_id: baseNow(), stage: stageNow(), run_id: rc.runId, choices: recalcChoices(), actor_name: prName(), actor_initials: prInitials() });
  rcTake(Object.assign({}, rc.data, { rows: r.rows, counts: r.counts, ledger_ready: r.ledger_ready }));
  setMsg("recalcMsg", "Saved: " + fmt(r.written) + " choice(s) recorded, " + fmt(r.unchanged) + " unchanged.", "ok");
}

window.addEventListener("DOMContentLoaded", () => {
  $("recalcSave").addEventListener("click", () => recalcSave().catch((e) => setMsg("recalcMsg", e.message, "err")));
});
