"use strict";
/* Field selection: remove fields from the import, with a reason each and one sign-off for the page. Table and field names, types, counts and decisions only; no record value and
   no token is ever in a reply. */
const fsel = { data: null, picked: new Map(), restore: new Set(), open: new Set(), review: null, setup: null };
const baseNow = () => $("baseId").value.trim();
const who = () => ({ actor_name: $("actorName").value.trim(), actor_initials: $("actorInitials").value.trim() });
const td = (text, cls) => el("td", { class: cls || null, text: text === null || text === undefined ? "" : String(text) });
const values = (f) => (f.profiled ? fmt(f.populated) + " of " + fmt(f.rows) : "not profiled");
const fieldRefs = (list) => list.map((x) => refText(x.field_name, x.field_id) + " in " + refText(x.table_name, x.table_id)).join(", ");

function allFields() { return fsel.data ? fsel.data.tables.flatMap((t) => t.fields) : []; }

function applyState() {
  const n = fsel.picked.size;
  $("btnReview").disabled = !n;
  $("pickCount").textContent = n ? n + " field(s) ticked" : "";
  $("btnRestore").disabled = !fsel.restore.size;
}
/* Any change to the ticks or reasons withdraws an open review: what is confirmed is always what was shown. */
function changed() { closeReview(); applyState(); }
function closeReview() { fsel.review = null; $("reviewCard").hidden = true; setMsg("reviewMsg", "", ""); }

function fieldRow(f) {
  if (f.removed) {
    return el("tr", { class: "out-hold" }, [td(""), td(f.field_name), td(f.data_type), td(values(f)), td(""), td((f.created_in || []).join(", ")),
      el("td", {}, richText("Removed by " + f.removed.by + " on " + f.removed.at + " UTC. " + f.removed.reason))]);
  }
  const box = el("input", { type: "checkbox", "data-field": f.field_id, "aria-label": "Remove " + f.field_name, disabled: f.primary || f.grouped });
  const input = el("input", { type: "text", size: "36", maxlength: String(f.reason_room), "data-reason": f.field_id, "aria-label": "Reason for removing " + f.field_name, disabled: true });
  if (fsel.picked.has(f.field_id)) { box.checked = true; input.disabled = false; input.value = fsel.picked.get(f.field_id); }
  box.addEventListener("change", () => {
    if (box.checked) fsel.picked.set(f.field_id, input.value); else fsel.picked.delete(f.field_id);
    input.disabled = !box.checked;
    if (box.checked) input.focus();
    changed();
  });
  input.addEventListener("input", () => { fsel.picked.set(f.field_id, input.value); changed(); });
  const rel = el("td", {});
  if (f.linked_table_name) rel.appendChild(el("div", {}, richText("Links to " + refText(f.linked_table_name))));
  if (f.partner) rel.appendChild(el("div", { class: "hint" }, richText((f.partner_removed ? "One-way: the other side is removed, " : "Two-way with ") + fieldRefs([f.partner]))));
  if (f.read_by.length) rel.appendChild(el("div", { class: "hint" }, richText("Read by " + fieldRefs(f.read_by))));
  if (f.length_hint) rel.appendChild(el("div", { class: "hint" }, richText("Suggestion: " + f.length_hint.text)));
  if (f.primary) rel.appendChild(el("div", { class: "hint", text: "Primary field: cannot be removed." }));
  if (f.grouped) rel.appendChild(el("div", { class: "hint", text: "In a consolidation group: dissolve it on the Field names page first." }));
  if (f.out_by_proxy) rel.appendChild(el("div", { class: "hint" }, richText(f.out_by_proxy)));
  return el("tr", {}, [el("td", {}, box), td(f.field_name), td(f.data_type), td(values(f)), rel, td((f.created_in || []).join(", ")), el("td", {}, input)]);
}

function tableBlock(t) {
  const sum = el("summary", {}, el("b", { text: t.table_name }), el("span", { class: "hint", text: " " + t.fields.length + " field(s)" + (t.removed ? ", " + t.removed + " removed" : "") }));
  const box = el("details", { "data-table": t.table_id }, sum);
  const fill = () => {
    if (box.querySelector("table")) return;
    const head = el("tr", {}, ["Remove", "Field", "Type", "Records with values", "Links and readers", "Created in Planning", "Reason"].map((h) => el("th", { text: h })));
    box.appendChild(el("div", { class: "tablewin", "aria-label": "Fields of " + t.table_name + " (scrollable: use the arrow keys)" },
      el("table", { class: "grid compact" }, el("thead", {}, head), el("tbody", {}, t.fields.map(fieldRow)))));
    focusableWindows();
  };
  box.addEventListener("toggle", () => { if (box.open) { fsel.open.add(t.table_id); fill(); } else fsel.open.delete(t.table_id); });
  if (fsel.open.has(t.table_id)) { box.open = true; fill(); }
  return box;
}

function renderTables() {
  const list = $("tableList");
  clear(list);
  fsel.data.tables.forEach((t) => list.appendChild(tableBlock(t)));
  focusableWindows();                                       // a table left open is filled before it is on the page
}

function renderRemoved() {
  const d = fsel.data;
  $("removedCard").hidden = !d.removed.length;
  $("scanCard").hidden = !d.removed.length;
  const s = $("strandedBox"); clear(s);
  if (d.stranded.length) {
    const pick = el("button", { type: "button", id: "btnStranded", text: "Tick these for removal" });
    pick.addEventListener("click", () => { d.stranded.forEach((x) => { if (!fsel.picked.has(x.field_id)) fsel.picked.set(x.field_id, ""); fsel.open.add(x.table_id); }); renderTables(); changed(); $("tablesCard").scrollIntoView(); });
    s.appendChild(el("div", { class: "banner warn" }, el("div", { text: "These fields are still included, although they read a removed field. They cannot be built as they are:" }),
      el("ul", {}, d.stranded.map((x) => el("li", {}, richText(fieldRefs([x]) + " relies on " + fieldRefs(x.relies_on))))), pick));
  }
  const c = $("convertedBox"); clear(c);
  if (d.converted.length) {
    c.appendChild(el("p", { class: "hint", text: "Links that are now one-way (no direction to decide):" }));
    c.appendChild(el("ul", {}, d.converted.map((x) => el("li", {}, richText(fieldRefs([x]) + " stays, because " + refText(x.removed_field_name, x.removed_field_id) + " in " + refText(x.removed_table_name) + " was removed")))));
  }
  const tb = $("removedGrid").querySelector("tbody"); clear(tb);
  d.removed.forEach((f) => {
    const box = el("input", { type: "checkbox", "data-restore": f.field_id, "aria-label": "Restore " + f.field_name });
    box.checked = fsel.restore.has(f.field_id);
    box.addEventListener("change", () => { if (box.checked) fsel.restore.add(f.field_id); else fsel.restore.delete(f.field_id); applyState(); });
    tb.appendChild(el("tr", {}, [el("td", {}, box), td(f.table_name), td(f.field_name), td(f.removed.by), td(f.removed.at), richTd(f.removed.reason)]));
  });
  applySort("removedGrid");
}

async function loadOverview() {
  if (!baseNow() || !state.ready) { ["tablesCard", "removedCard", "scanCard", "outCard"].forEach((i) => { $(i).hidden = true; }); return; }
  const d = await api("GET", "/api/fieldselect/overview?base_id=" + encodeURIComponent(baseNow()));
  fsel.data = d;
  const live = new Set(allFields().filter((f) => !f.removed).map((f) => f.field_id));
  Array.from(fsel.picked.keys()).forEach((i) => { if (!live.has(i)) fsel.picked.delete(i); });
  const gone = new Set(d.removed.map((f) => f.field_id));
  Array.from(fsel.restore).forEach((i) => { if (!gone.has(i)) fsel.restore.delete(i); });
  $("tablesCard").hidden = false;
  setMsg("pageMessage", d.counts.tables ? fmt(d.counts.fields) + " field(s) in " + fmt(d.counts.tables) + " in-scope table(s), " + fmt(d.counts.removed) + " removed." : "No fields yet: ingest the schema in Stage 1.", "");
  renderTables();
  renderRemoved();
  $("outCard").hidden = !d.out_of_scope_tables.length;
  const ul = $("outList"); clear(ul);
  d.out_of_scope_tables.forEach((o) => ul.appendChild(el("li", {}, richText(o.text))));
  applyState();
}

function simpleGrid(label, heads, rows) {
  return el("div", { class: "tablewin", "aria-label": label + " (scrollable: use the arrow keys)" },
    el("table", { class: "grid compact" }, el("thead", {}, el("tr", {}, heads.map((h) => el("th", { text: h })))), el("tbody", {}, rows)));
}

function renderReview(p) {
  const b = $("reviewBody"); clear(b);
  if (p.blockers.length) b.appendChild(el("div", { class: "banner error" }, el("div", { text: "Nothing can be removed until this is sorted out:" }), el("ul", {}, p.blockers.map((x) => el("li", {}, richText(x))))));
  b.appendChild(el("h3", { text: "You ticked " + p.selected.length + " field(s)" }));
  b.appendChild(simpleGrid("Ticked fields", ["Table", "Field", "Records with values", "Reason"], p.selected.map((f) => el("tr", {}, [td(f.table_name), td(f.field_name), td(values(f)), td(f.reason)]))));
  if (p.by_proxy.length) {
    b.appendChild(el("h3", { text: p.by_proxy.length + " more field(s) will ALSO be removed, because they rely on the ones you ticked" }));
    b.appendChild(simpleGrid("Fields removed by proxy", ["Table", "Field", "Type", "Records with values", "Why"], p.by_proxy.map((f) => el("tr", { class: "out-hold" }, [td(f.table_name), td(f.field_name), td(f.data_type), td(values(f)), richTd(f.why)]))));
  } else b.appendChild(el("p", { class: "hint", text: "No other field relies on them." }));
  if (p.converted.length) {
    b.appendChild(el("h3", { text: "Two-way links that become one-way" }));
    b.appendChild(el("ul", {}, p.converted.map((x) => el("li", {}, richText(fieldRefs([x]) + " stays, as a one-way link, without " + refText(x.removed_field_name, x.removed_field_id))))));
  }
  if (p.already_created.length) {
    b.appendChild(el("h3", { text: "Already created in Planning: you will need to delete these by hand" }));
    b.appendChild(el("ul", {}, p.already_created.map((x) => el("li", {}, richText(fieldRefs([x]) + " (stage: " + x.stages.join(", ") + ")")))));
  }
  const n = p.selected.length + p.by_proxy.length;
  $("btnConfirm").textContent = "Remove " + n + " field(s), signed off by me";
  $("btnConfirm").disabled = !p.ok;
  $("reviewCard").hidden = false;
  focusableWindows();
  $("reviewCard").scrollIntoView();
  $("btnBackOut").focus();
}

const items = () => Array.from(fsel.picked, ([field_id, reason]) => ({ field_id, reason }));

async function review() {
  setMsg("removeMsg", "", "");
  if (!who().actor_name || !who().actor_initials) { setMsg("removeMsg", "Enter your name and initials first: they sign off the removal.", "warn"); return; }
  try {
    const p = await api("POST", "/api/fieldselect/preview", { base_id: baseNow(), items: items() });
    fsel.review = { preview: p, items: items() };
    setMsg("reviewMsg", "", "");
    renderReview(p);
  } catch (e) { setMsg("removeMsg", e.message, "err"); }
}

async function confirmRemoval() {
  if (!fsel.review) return;
  $("btnConfirm").disabled = true;
  try {
    const r = await api("POST", "/api/fieldselect/remove", Object.assign({ base_id: baseNow(), items: fsel.review.items, fingerprint: fsel.review.preview.fingerprint }, who()));
    fsel.picked.clear();
    closeReview();
    await loadOverview();
    setMsg("removeMsg", fmt(r.removed) + " field(s) removed" + (r.removed_by_proxy ? ", and " + fmt(r.removed_by_proxy) + " more by proxy" : "") + ". Recorded with your sign-off.", "ok");
    if (fsel.setup && fsel.setup.configured) await scan();
  } catch (e) { setMsg("reviewMsg", e.message, "err"); }
}

async function restore() {
  if (!who().actor_name || !who().actor_initials) { setMsg("restoreMsg", "Enter your name and initials first.", "warn"); return; }
  if (!$("restoreReason").value.trim()) { setMsg("restoreMsg", "Type why the fields are being restored.", "warn"); return; }
  try {
    const r = await api("POST", "/api/fieldselect/restore", Object.assign({ base_id: baseNow(), field_ids: Array.from(fsel.restore), reason: $("restoreReason").value.trim() }, who()));
    fsel.restore.clear();
    $("restoreReason").value = "";
    closeReview();
    clearScan();
    await loadOverview();
    setMsg("restoreMsg", fmt(r.restored) + " field(s) restored" + (r.with_them ? ", " + fmt(r.with_them) + " of them because they had been removed by proxy" : "") + ".", "ok");
  } catch (e) { setMsg("restoreMsg", e.message, "err"); }
}

function clearScan() { clear($("scanGrid").querySelector("tbody")); $("scanWin").hidden = true; setMsg("scanMsg", "", ""); }

async function loadSetup() {
  const d = await api("GET", "/api/fieldselect/setup?stage=" + encodeURIComponent($("stageSel").value));
  showGlobalError("");
  fsel.setup = d;
  fillStageSelect($("stageSel"), d, d.stage);
  $("wsId").textContent = d.workspace_id || "(not configured)";
  $("btnScan").disabled = !d.configured;
  if (!d.configured) setMsg("scanMsg", d.problem, "warn");
}

const TODO = { delete_by_hand: "Delete this field by hand in Planning", check_by_name: "A field with this name is there, but this tool has no record of creating it: check it by hand", not_there: "Nothing to do: it is not there" };

async function scan() {
  const tb = $("scanGrid").querySelector("tbody"); clear(tb);
  $("scanWin").hidden = true;
  setMsg("scanMsg", "Reading the record types...", "");
  try {
    const r = await api("POST", "/api/fieldselect/scan", { base_id: baseNow(), stage: $("stageSel").value });
    const c = r.counts;
    r.tables.forEach((t) => {
      if (t.error) tb.appendChild(el("tr", { class: "out-fail" }, [td(t.table_name), td(""), td(""), richTd(t.error), td(""), td("")]));
      t.fields.forEach((f) => tb.appendChild(el("tr", { class: f.status === "not_there" ? null : "out-hold" }, [td(t.table_name), td(f.field_name), td(f.planning_name), td(TODO[f.status]), td(f.removed_by + " on " + f.removed_at), richTd(f.reason)])));
    });
    $("scanWin").hidden = !tb.children.length;
    const missing = r.not_in_planning.map((t) => refText(t.table_name, t.table_id));
    setMsg("scanMsg", (c.delete_by_hand || c.check_by_name ? "Reminder: delete " + fmt(c.delete_by_hand) + " field(s) by hand in Planning" + (c.check_by_name ? ", and check " + fmt(c.check_by_name) + " found by name only" : "") + "."
      : "No removed field was found in the record types that were read.") + (c.read_errors ? " " + fmt(c.read_errors) + " record type(s) could not be read." : "") + (missing.length ? " No record type in this stage yet for: " + missing.join(", ") + "." : ""),
      c.delete_by_hand || c.check_by_name || c.read_errors ? "warn" : "ok");
    applySort("scanGrid");
    focusableWindows();
  } catch (e) { setMsg("scanMsg", e.message, "err"); }
}

async function afterConnect() { showGlobalError(""); await loadKnownBases(); await loadSetup(); await loadOverview(); }
const guarded = (fn) => () => fn().catch((e) => showGlobalError(e.message));
/* A different base: the ticks, the review and the scan belonged to the other one. */
async function baseChanged() { fsel.picked.clear(); fsel.restore.clear(); fsel.open.clear(); closeReview(); clearScan(); await loadOverview(); }

startPage("fieldselect", { afterConnect }, () => {
  initBaseCombo();
  watchSort("removedGrid");
  watchSort("scanGrid");
  $("baseId").addEventListener("input", guarded(baseChanged));
  $("btnShared").addEventListener("click", () => {
    const text = $("sharedReason").value.trim();
    if (!text) { setMsg("removeMsg", "Type the shared reason first.", "warn"); return; }
    fsel.picked.forEach((v, k) => { if (!v.trim()) fsel.picked.set(k, text); });
    renderTables(); changed();
  });
  $("btnReview").addEventListener("click", review);
  $("btnBackOut").addEventListener("click", () => { closeReview(); setMsg("removeMsg", "Backed out: nothing was changed.", ""); $("tablesCard").scrollIntoView(); });
  $("btnConfirm").addEventListener("click", confirmRemoval);
  $("btnRestore").addEventListener("click", restore);
  $("btnScan").addEventListener("click", scan);
  $("stageSel").addEventListener("change", guarded(async () => { clearScan(); await loadSetup(); }));
});
