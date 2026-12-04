"use strict";
/* Run everything: every in-scope table into the Workspace of the chosen Planning stage, in rounds (src/orchestrator.py). The page asks the server to plan, run, resume, cancel, end an
   unfinished run or record a Try again, and shows the answer: table and field names, counts, classes, error codes and durations. No record value and no token is ever in a reply. */
const ra = { setup: null, proven: "", job: null, timer: null, liveJob: null, result: null, box: null, saving: false };
const baseNow = () => $("baseId").value.trim();
const stageNow = () => $("stageSel").value;
const wsNow = () => (ra.setup && ra.setup.workspace_id) || "";
const nameNow = () => $("actorName").value.trim();
const initialsNow = () => $("actorInitials").value.trim();
const actor = () => ({ actor_name: nameNow(), actor_initials: initialsNow() });
const q = () => "base_id=" + encodeURIComponent(baseNow()) + "&stage=" + encodeURIComponent(stageNow());
const td = (text, cls) => el("td", { class: cls || null, text: text === null || text === undefined ? "" : String(text) });
/* What unblocks a table: the fix, then a link to the page where it is made (a new tab, so this run's result stays on screen for Try again). */
const fixCell = (t) => el("td", {}, [richText(t.fix || "")].concat(t.fix_link ? [" ", el("a", { href: t.fix_link.href, target: "_blank", rel: "noopener", class: "fix-link", text: "Open " + t.fix_link.label })] : []));
/* One cause as a sentence: its text (names bracketed by the server) and its codes in parentheses, which richTd shows in code style. */
const causeText = (c) => c.text + (c.codes.length ? " (" + c.codes.join(", ") + ")" : "");
/* The step log's error codes: each one in code style. */
const codesTd = (codes) => el("td", {}, String(codes || "").split(", ").filter(Boolean).map((c, i) => [i ? ", " : "", el("code", { class: "errcode", text: c })]).flat());
const CLASS_ORDER = ["needs_decision", "structural", "data", "transient", "partial", "waiting", "cancelled", "done"];
const CLASS_NAME = { needs_decision: "needs decision", structural: "structural", data: "data", transient: "transient", partial: "partial", waiting: "waiting", cancelled: "cancelled", done: "done", skipped: "skipped" };
const CLASS_ROW = { done: "out-ok", needs_decision: "out-fail", structural: "out-fail", data: "out-fail", transient: "out-hold", partial: "out-hold", waiting: "out-hold" };
const STATUS_NAME = { converged: "converged: every table is done", stopped_no_progress: "stopped: a round made no progress", round_cap: "stopped at the round cap", cancelled: "cancelled",
  failed: "failed", stale: "ended as stale", ended_by_person: "ended by a person", unfinished: "unfinished" };
const ACTION_NAME = { run_table: "Go (record type, fields, records)", run_links: "Links pass" };
const NAME_KEY = "migrationControl.actorName", INITIALS_KEY = "migrationControl.actorInitials";
const remember = (k, v) => { try { sessionStorage.setItem(k, v); } catch (e) { /* storage unavailable: the page still works */ } };
const recall = (k) => { try { return sessionStorage.getItem(k) || ""; } catch (e) { return ""; } };

const busy = () => !!(ra.job && ra.job.status === "running");
const allowed = () => !!(ra.setup && ra.setup.configured && !ra.setup.stage_refused);
const provenNow = () => ra.proven === stageNow() + "|" + wsNow();

function applyState() {
  const ready = allowed() && provenNow() && !!baseNow();
  const who = !!(nameNow() && initialsNow());
  const blocked = !!(ra.setup && ra.setup.unfinished);
  $("btnProve").disabled = !allowed() || busy();
  $("btnPlan").disabled = !ready || busy();
  $("btnGo").disabled = !ready || !who || busy() || blocked;
  $("btnResume").disabled = !ready || !who || busy() || !$("resumeSel").value;
  $("btnCancel").hidden = !busy();
  $("stageSel").disabled = busy();
  $("btnEnd").disabled = !who || !$("endReason").value.trim() || busy();
  document.querySelectorAll("#notDoneGrid button.needs-who").forEach((b) => { b.disabled = !who || busy() || ra.saving; });
  let why = "";
  if (ra.setup && ra.setup.stage_refused) why = ra.setup.stage_refused;
  else if (allowed() && !provenNow()) why = "Check the Workspace first: the buttons unlock once Workfront answers.";
  else if (ready && !who) why = "Enter your name and initials to run.";
  if (!busy()) setMsg("pageMessage", why || (ra.setup && !ra.setup.configured ? ra.setup.problem : ""), why || (ra.setup && !ra.setup.configured) ? "warn" : "");
}

function fillResume(runs) {
  const sel = $("resumeSel"), keep = sel.value;
  clear(sel);
  sel.appendChild(el("option", { value: "", text: "Run to resume..." }));
  (runs || []).filter((r) => ["cancelled", "failed", "stale", "ended_by_person"].includes(r.status)).forEach((r) =>
    sel.appendChild(el("option", { value: r.run_id, text: r.run_id + " (" + (STATUS_NAME[r.status] || r.status) + ")" })));
  sel.value = Array.from(sel.options).some((o) => o.value === keep) ? keep : "";
}

function renderRuns(runs) {
  $("runsCard").hidden = !(runs && runs.length);
  const tb = $("runsGrid").querySelector("tbody");
  clear(tb);
  (runs || []).forEach((r) => tb.appendChild(el("tr", { class: r.status === "converged" ? "out-ok" : r.status === "unfinished" ? "out-hold" : null }, [td(r.run_id), td(r.run_at),
    td(r.actor_name + " (" + r.actor_initials + ")"), td(STATUS_NAME[r.status] || r.status), td(r.rounds_run, "num"), td(r.seconds, "num"), td(r.tables_done, "num"), td(r.tables_not_done, "num"),
    td(r.resumed_from_run_id || "")])));
}

function renderUnfinished(u) {
  $("unfinishedCard").hidden = !u || u.live;
  if (!u || u.live) return;
  $("unfinishedText").textContent = "Run " + u.run_id + " (started " + u.run_at + " UTC by " + u.actor_name + ") has not ended. Its last event was at " + u.last_at + " UTC. " +
    (u.stale ? "It is stale: the next Go or Resume records it as stale first." : "It may still be running in another copy of the app, so Go waits. It becomes stale at " + u.stale_at +
    " UTC (" + ra.setup.stale_hours + " hours after its last event). If you know it has stopped, end it now: your name, initials and reason are recorded.");
}

async function loadSetup() {
  const d = await api("GET", "/api/runall/setup?" + q());
  ra.setup = d;
  fillStageSelect($("stageSel"), d, d.stage);
  showGlobalError("");
  $("wsId").textContent = d.workspace_id || "(not configured)";
  $("roundCap").textContent = d.round_cap;
  $("memoryNote").hidden = !d.memory_note;
  $("memoryNote").textContent = d.memory_note || "";
  if (!provenNow()) $("wsStatus").textContent = "";
  fillResume(d.runs);
  renderRuns(d.runs);
  renderUnfinished(d.unfinished && d.unfinished.stale ? null : d.unfinished);
  applyState();
  await follow();
}

async function prove() {
  $("wsStatus").textContent = "Reading the Workspace...";
  const r = await api("POST", "/api/runall/workspace", { stage: stageNow() });
  ra.proven = r.ok ? stageNow() + "|" + wsNow() : "";
  $("wsStatus").textContent = r.ok ? "Workfront answered: " + r.name : r.problem;
  $("wsStatus").className = r.ok ? "hint ok" : "hint err";
  applyState();
}

/* ---------- fields out of scope by proxy (one row per field and origin decision) ---------- */
function fillOutOfScope(id, rows) {
  const tb = $(id).querySelector("tbody");
  clear(tb);
  (rows || []).forEach((x) => {
    const rel = x.chain.concat([x.link_target_table_name || "?"]).join(" -> ");
    (x.origins.length ? x.origins : [{ table_name: x.link_target_table_name || "?", decided_by: "", decided_at: "", reason: "" }]).forEach((o) =>
      tb.appendChild(el("tr", { class: "out-hold" }, [td(x.table_name), td(x.field_name), td(x.kind), td(rel), td(o.table_name), td(o.decided_by), td(o.decided_at), td(o.reason)])));
  });
  if (!tb.children.length) tb.appendChild(el("tr", {}, [el("td", { colspan: "8", text: "None." })]));
}

/* ---------- Plan ---------- */
async function plan() {
  const d = await api("GET", "/api/runall/plan?" + q() + ($("ignoreMem").checked ? "&ignore_memory=1" : ""));
  $("planCard").hidden = false;
  setMsg("planMsg", d.steps.length ? d.steps.filter((s) => s.run).length + " step(s) would run and " + d.steps.filter((s) => !s.run).length + " would be skipped in round 1." : "Nothing to do: every table is done.", "ok");
  const tb = $("planGrid").querySelector("tbody");
  clear(tb);
  d.steps.forEach((s, i) => tb.appendChild(el("tr", { class: s.run ? null : "out-hold" }, [td(i + 1, "num"), td(s.phase), td(s.table_name), td(ACTION_NAME[s.action] || s.action),
    td(s.run ? "yes" : "skipped"), richTd(s.reason || (s.changed || []).join("; "))])));
  const tt = $("planTablesGrid").querySelector("tbody");
  clear(tt);
  d.tables.forEach((t) => tt.appendChild(el("tr", { class: t.state === "done" ? "out-ok" : t.state === "again" ? "out-hold" : null }, [td(t.table_name), td(t.state), td(t.link_fields, "num"), richTd((t.reasons || []).join("; "))])));
  const kb = $("knownGrid").querySelector("tbody");
  clear(kb);
  d.known_good.sequence.forEach((x) => kb.appendChild(el("tr", {}, [td(x.round, "num"), td(x.phase), td(x.table_name), td(ACTION_NAME[x.action] || x.action), td(x.run_id)])));
  fillOutOfScope("planOutGrid", d.out_of_scope);
  clear($("alwaysSkipped"));
  $("alwaysSkipped").appendChild(richText(d.known_good.always_skipped.length ? "Never finished on this Workspace: " + d.known_good.always_skipped.map((x) => refText(x.table_name, x.table_id) + " (" + (ACTION_NAME[x.action] || x.action) + ")").join(", ") + "." : ""));
}

/* ---------- the job ---------- */
function stopTimer() { if (ra.timer) { clearInterval(ra.timer); ra.timer = null; } }

function progressText(j) {
  const p = j.progress || {};
  const parts = ["Run " + (j.run_id || "starting"), p.round ? "round " + p.round + " of " + ra.setup.round_cap : "", p.phase ? "phase " + p.phase : "", p.table ? "table " + refText(p.table) : "",
    p.steps_done !== undefined ? p.steps_done + " step(s) done" : "", p.elapsed_seconds !== undefined ? p.elapsed_seconds + " s" : ""];
  return parts.filter(Boolean).join(", ");
}

/* The steps finished so far, while the run goes. Only rows not shown yet are added, so a long run does not redraw the whole table every poll, and the window keeps its scroll
   position unless it was already at the bottom (then it follows the newest step). */
function renderLive(j) {
  const steps = j.status === "running" ? (j.live_steps || []) : [];
  $("liveCard").hidden = j.status !== "running";
  const tb = $("liveGrid").querySelector("tbody"), win = $("liveWin");
  if (j.id !== ra.liveJob) { clear(tb); ra.liveJob = j.id; }
  const atEnd = win.scrollTop + win.clientHeight >= win.scrollHeight - 4;
  for (let n = tb.rows.length; n < steps.length; n++) {
    const s = steps[n];
    tb.appendChild(el("tr", { class: CLASS_ROW[s.outcome_class] || null }, [td(n + 1, "num"), td(s.round, "num"), td(s.phase), td(s.table_name), td(ACTION_NAME[s.action] || s.action),
      td(CLASS_NAME[s.outcome_class] || s.outcome_class), td(s.seconds, "num"), td(s.calls, "num"), td(s.calls_failed, "num"), td(s.records_done, "num"), td(s.links_set, "num"),
      codesTd(s.error_codes), richTd(s.detail)]));
  }
  if (atEnd) win.scrollTop = win.scrollHeight;
  const count = {};
  steps.forEach((s) => { count[s.outcome_class] = (count[s.outcome_class] || 0) + 1; });
  $("liveSummary").textContent = steps.length ? steps.length + " step(s) finished: " + CLASS_ORDER.concat(["skipped"]).filter((c) => count[c]).map((c) => count[c] + " " + (CLASS_NAME[c] || c)).join(", ") + "." : "No step has finished yet.";
}

/* The progress meter: blue = the current round and phase, yellow = the whole run as known so far (the goal grows when a later round starts; the time left is an estimate). */
const fmtTime = (s) => (s < 90 ? Math.max(1, Math.round(s)) + " s" : s < 5400 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " h");
function setBar(id, pct) {
  const v = Math.max(0, Math.min(100, Number(pct) || 0));
  $(id + "Fill").style.width = v + "%";
  $(id).setAttribute("aria-valuenow", String(Math.round(v)));
}
function renderMeter(j) {
  const m = j.status === "running" ? j.meter : null;
  $("xpWrap").hidden = !m;
  if (!m) return;
  setBar("xpBlue", m.phase_pct);
  setBar("xpYellow", m.goal_pct);
  const what = m.phase === "B" ? "records whose links to set" : "records to load";
  $("xpBlueText").textContent = m.phase ? "Round " + m.round + " of at most " + m.round_cap + ", phase " + m.phase + ": " + fmt(m.phase_records_done) + " of " + fmt(m.phase_records_total) + " " + what +
    " (" + m.phase_tables_done + " of " + m.phase_tables_total + " tables), " + m.phase_pct + "%" : "Starting...";
  $("xpBlueText").parentNode.title = "Blue: the current round and phase.";
  $("xpYellowText").textContent = "Whole run, as known so far: " + m.goal_pct + "%" + (m.eta_seconds === null || m.eta_seconds === undefined ? "" : ", about " + fmtTime(m.eta_seconds) + " left (estimate from this run's pace)") +
    ". A later round, if one is needed, adds to the goal.";
  $("xpBlue").setAttribute("aria-valuetext", $("xpBlueText").textContent);
  $("xpYellow").setAttribute("aria-valuetext", $("xpYellowText").textContent);
}

function renderJob(j) {
  ra.job = j;
  renderLive(j);
  renderMeter(j);
  if (j.status === "running") {
    clear($("progress"));
    $("progress").appendChild(richText(progressText(j) + "..."));
  } else {
    $("progress").textContent = "";
    stopTimer();
    if (j.error) setMsg("pageMessage", j.error, "err");
    if (j.result) renderResult(j.result, j.file);
  }
  applyState();
}

async function poll() {
  const s = await api("GET", "/api/runall/status");
  if (!s.job) return;
  const was = ra.job && ra.job.status;
  renderJob(s.job);
  if (was === "running" && s.job.status !== "running") await loadSetup();
}

async function follow() {
  const s = await api("GET", "/api/runall/status");
  if (!s.job) return;
  renderJob(s.job);
  if (s.job.status === "running" && !ra.timer) ra.timer = setInterval(() => poll().catch((e) => { stopTimer(); showGlobalError(e.message); }), 1500);
}

async function start(resumeOf) {
  const what = resumeOf ? "Resume run " + resumeOf : "Run every in-scope table";
  if (!window.confirm(what + " in the " + stageLabelOf(ra.setup, stageNow()) + " Workspace " + wsNow() + "?\n\nThis creates record types, fields and reference fields, loads records and sets links in Workfront Planning, for up to " +
    ra.setup.round_cap + " rounds. It never deletes a record or a record type.")) return;
  showGlobalError("");
  $("resultCard").hidden = true;
  const body = Object.assign({ base_id: baseNow(), stage: stageNow(), workspace_id: wsNow(), ignore_memory: $("ignoreMem").checked }, actor());
  const r = resumeOf ? await api("POST", "/api/runall/resume", Object.assign(body, { run_id: resumeOf })) : await api("POST", "/api/runall/start", body);
  if (r.note) setMsg("pageMessage", r.note, "warn");
  await follow();
}

/* ---------- tables not done, and the fields their causes name ---------- */
function renderNotDone() {
  const nb = $("notDoneGrid").querySelector("tbody");
  clear(nb);
  /* The table most links of other tables wait on first; then by class (needs decision first), then by name. */
  const notDone = ra.result.tables.filter((t) => t.class !== "done");
  notDone.sort((a, b) => b.links_waiting_on - a.links_waiting_on || CLASS_ORDER.indexOf(a.class) - CLASS_ORDER.indexOf(b.class) || a.table_name.localeCompare(b.table_name)).forEach((t) => {
    const btns = el("td", {}, ["run_table", "run_links"].map((a) => el("button", { type: "button", class: "small", "data-table": t.table_id, "data-action": a,
      text: a === "run_table" ? "Go step" : "Links step", title: "Record that you fixed something the tool cannot see, so this step runs on the next Go" })));
    nb.appendChild(el("tr", { class: CLASS_ROW[t.class] || null }, [td(CLASS_NAME[t.class] || t.class), td(t.table_name), td(t.refused, "num"), td(t.links_waiting_on, "num"), richTd(t.causes.map(causeText).join("; ")), fixCell(t), fieldsCell(t), btns]));
    const o = ra.box && ra.box.table === t.table_id && (t.abandon || []).find((x) => x.field_id === ra.box.field);
    if (o) nb.appendChild(boxRow(o));
  });
  nb.querySelectorAll("button[data-action]").forEach((b) => b.addEventListener("click", guarded(() => retry(b.dataset.table, b.dataset.action))));
  applyState();
}

/* One field named in a table's causes: what a person can do with it, or what was done, or (folded away) why it cannot be abandoned. */
function fieldsCell(t) {
  const cell = el("td", {}), no = [];
  const button = (o, text, cls, run) => {
    const b = el("button", { type: "button", class: "small " + cls, "data-field": o.field_id, text: text });
    b.addEventListener("click", run);
    return b;
  };
  const open = (o, kind) => () => { ra.box = { table: t.table_id, field: o.field_id, kind: kind, text: "", focus: true }; setMsg("abandonMsg", "", ""); renderNotDone(); };
  (t.abandon || []).forEach((o) => {
    const name = refText(o.field_name, o.field_id) + (o.table_id === t.table_id ? "" : " in " + refText(o.table_name, o.table_id));
    if (o.abandoned) {
      cell.appendChild(el("div", { class: "abandon-item" }, richText(name + ": abandoned by " + (o.abandoned.by || "?") + " on " + (o.abandoned.at || "?") + " UTC. "),
        el("span", { class: "hint", text: o.abandoned.reason || "" }), " ", button(o, "Undo", "needs-who undo", open(o, "undo"))));
    } else if (o.can_abandon) {
      cell.appendChild(el("div", { class: "abandon-item" }, richText(name + ": empty (null count " + fmt(o.nulls) + " of " + fmt(o.rows) + " rows) "),
        button(o, "Abandon", "needs-who abandon", () => decideField("abandon", o, undefined)), " ", button(o, "Abandon with reason...", "needs-who abandon-reason", open(o, "abandon"))));
    } else {
      no.push(el("div", {}, richText(name + ": " + o.why_not + (o.why_not === "has values" ? " (" + fmt(o.rows - o.nulls) + " of " + fmt(o.rows) + " rows)" : ""))));
    }
  });
  if (no.length) cell.appendChild(el("details", { class: "abandon-no" }, el("summary", { text: no.length + " field(s) that cannot be abandoned" }), no));
  return cell;
}

/* The box under a row where a person types a reason: to abandon with their own words, or to undo. What is typed is kept in ra.box, so redrawing the grid never loses it. */
function boxRow(o) {
  const undo = ra.box.kind === "undo";
  const input = el("input", { type: "text", id: "abandonReason", class: "wide", maxlength: String(undo ? 500 : o.reason_room), "aria-label": "Reason",
    placeholder: undo ? "Why is this field being restored? (required)" : "Your reason (stored after the null count)" });
  input.value = ra.box.text;
  const confirm = () => {
    if (!input.value.trim()) { setMsg("abandonMsg", undo ? "Type why the field is being restored." : "Type a reason, or press Cancel and use Abandon.", "warn"); input.focus(); return; }
    decideField(undo ? "unabandon" : "abandon", o, input.value);
  };
  const cancel = () => { ra.box = null; setMsg("abandonMsg", "", ""); renderNotDone(); };
  input.addEventListener("input", () => { ra.box.text = input.value; });
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") { ev.preventDefault(); confirm(); } else if (ev.key === "Escape") { ev.preventDefault(); cancel(); }
  });
  const ok = el("button", { type: "button", class: "small needs-who", id: "abandonConfirm", text: "Confirm" });
  ok.addEventListener("click", confirm);
  const no = el("button", { type: "button", class: "small", id: "abandonCancel", text: "Cancel" });
  no.addEventListener("click", cancel);
  if (ra.box.focus) { ra.box.focus = false; setTimeout(() => input.focus(), 0); }
  return el("tr", { class: "reason" }, el("td", { colspan: "8" }, el("div", { class: "row" },
    el("b", {}, richText((undo ? "Restore " : "Abandon ") + refText(o.field_name, o.field_id))), input, ok, no)));
}

/* Record one decision. A refusal is shown beside the grid and the box stays open with what was typed. */
async function decideField(kind, o, reason) {
  if (ra.saving) return;
  if (!nameNow() || !initialsNow()) { setMsg("abandonMsg", "Enter your name and initials first.", "warn"); return; }
  ra.saving = true;
  applyState();
  const body = Object.assign({ run_id: ra.result.run_id, field_id: o.field_id }, actor());
  if (reason !== undefined) body.reason = reason;
  try {
    const d = await api("POST", "/api/runall/" + kind, body);
    ra.result.tables.forEach((t) => { t.abandon = d.abandon[t.table_id] || []; });
    ra.box = null;
    ra.saving = false;
    renderNotDone();
    setMsg("abandonMsg", refText(o.field_name, o.field_id) + (kind === "abandon" ? " was abandoned and recorded. Its table is run again on the next Go." : " was restored and recorded."), "ok");
  } catch (e) {
    ra.saving = false;
    setMsg("abandonMsg", e.message, "err");
    applyState();
  }
}

/* ---------- the result ---------- */
function renderResult(r, file) {
  $("resultCard").hidden = false;
  setMsg("resultMsg", "Run " + r.run_id + ": " + (STATUS_NAME[r.status] || r.status) + (r.memory_note ? ". " + r.memory_note : "."), r.status === "converged" ? "ok" : r.status === "failed" ? "err" : "warn");
  const notDone = r.tables.filter((t) => t.class !== "done");
  const rows = [["Status", STATUS_NAME[r.status] || r.status], ["Rounds run (cap)", r.rounds_run + " (" + r.round_cap + ")"], ["Total seconds", r.total_seconds],
    ["Seconds to the last progress (time to converge)", r.time_to_converge === null ? "no progress" : r.time_to_converge], ["Tables done", r.tables.length - notDone.length], ["Tables not done", notDone.length],
    ["Steps run", r.steps.filter((s) => s.outcome_class !== "skipped").length], ["Steps skipped", r.steps.filter((s) => s.outcome_class === "skipped").length],
    ["Ignore failure memory", r.ignore_memory ? "yes" : "no"], ["Resumed from", r.resumed_from || ""]];
  const sb = $("sumGrid").querySelector("tbody");
  clear(sb);
  rows.forEach(([k, v]) => sb.appendChild(el("tr", {}, [td(k), td(v, "num")])));
  $("reportLink").textContent = "";
  if (file) $("reportLink").appendChild(el("a", { href: "/api/runall/report?file=" + encodeURIComponent(file), text: "Download the report (" + file + ")" }));
  if (!ra.result || ra.result.run_id !== r.run_id) { ra.box = null; setMsg("abandonMsg", "", ""); }
  ra.result = r;
  renderNotDone();
  setMsg("uncountedMsg", (r.uncounted_links || []).length ? "Links from these tables are not counted, because their saved record file could not be read: " +
    r.uncounted_links.map((x) => refText(x.table_name, x.table_id)).join(", ") + "." : "", "warn");
  const kb = $("skipGrid").querySelector("tbody");
  clear(kb);
  r.steps.filter((s) => s.outcome_class === "skipped").forEach((s) => kb.appendChild(el("tr", {}, [td(s.round), td(s.table_name), td(ACTION_NAME[s.action] || s.action), richTd(s.detail)])));
  const tb = $("timeGrid").querySelector("tbody");
  clear(tb);
  const GREW = { planning_items: "Planning items created", records_loaded: "records loaded", records_linked: "records with all links set" };
  const grewText = (t) => !t.progress ? "no (nothing new recorded)" : "yes: " + (t.grew || []).map((k) => GREW[k] || k).concat(t.newly_done ? [t.newly_done + " table(s) newly done"] : []).join(", ");
  r.timings.forEach((t) => tb.appendChild(el("tr", {}, [td(t.round, "num"), td(t.phase || "whole round"), td(t.seconds, "num"), td(t.phase ? "" : grewText(t))])));
  tb.appendChild(el("tr", {}, [td("", "num"), td("whole run"), td(r.total_seconds, "num"), td("")]));
  const hb = $("heldGrid").querySelector("tbody");
  clear(hb);
  r.held_back.forEach((h) => hb.appendChild(el("tr", {}, [td(h.table_name), td(h.field_name), td(h.kind), td(h.through), td(h.target_table_name)])));
  fillOutOfScope("outGrid", r.out_of_scope);
  const st = $("stepGrid").querySelector("tbody");
  clear(st);
  r.steps.forEach((s) => st.appendChild(el("tr", { class: CLASS_ROW[s.outcome_class] || null }, [td(s.round, "num"), td(s.phase), td(s.table_name), td(ACTION_NAME[s.action] || s.action),
    td(CLASS_NAME[s.outcome_class] || s.outcome_class), td(s.seconds, "num"), td(s.calls, "num"), td(s.calls_failed, "num"), td(s.records_done, "num"), td(s.links_set, "num"), codesTd(s.error_codes), richTd(s.detail)])));
}

async function retry(table, action) {
  if (!nameNow() || !initialsNow()) { setMsg("pageMessage", "Enter your name and initials first.", "warn"); return; }
  const reason = window.prompt("What did you fix that the tool cannot see? (recorded with your name and initials)");
  if (!reason) return;
  await api("POST", "/api/runall/retry", Object.assign({ base_id: baseNow(), stage: stageNow(), table_id: table, action: action, reason: reason }, actor()));
  setMsg("pageMessage", "Recorded: the step runs on the next Go.", "ok");
}

async function endRun() {
  const u = ra.setup && ra.setup.unfinished;
  if (!u) return;
  if (!window.confirm("End run " + u.run_id + "? Only do this if you know it is not running any more.")) return;
  await api("POST", "/api/runall/end", Object.assign({ stage: stageNow(), run_id: u.run_id, reason: $("endReason").value }, actor()));
  setMsg("endMsg", "Run " + u.run_id + " was recorded as ended by you.", "ok");
  $("endReason").value = "";
  await loadSetup();
}

const guarded = (fn) => () => fn().catch((e) => { showGlobalError(e.message); applyState(); });
async function afterConnect() { await loadKnownBases(); await loadSetup(); }

startPage("runall", { afterConnect }, () => {
  initBaseCombo();
  $("actorName").value = recall(NAME_KEY);
  $("actorInitials").value = recall(INITIALS_KEY);
  $("actorName").addEventListener("input", () => { remember(NAME_KEY, nameNow()); applyState(); });
  $("actorInitials").addEventListener("input", () => { remember(INITIALS_KEY, initialsNow()); applyState(); });
  $("endReason").addEventListener("input", applyState);
  $("resumeSel").addEventListener("change", applyState);
  $("baseId").addEventListener("input", guarded(loadSetup));
  $("stageSel").addEventListener("change", guarded(async () => { ra.proven = ""; $("planCard").hidden = true; $("resultCard").hidden = true; await loadSetup(); }));
  $("btnProve").addEventListener("click", guarded(prove));
  $("btnPlan").addEventListener("click", guarded(plan));
  $("btnGo").addEventListener("click", guarded(() => start(null)));
  $("btnResume").addEventListener("click", guarded(() => start($("resumeSel").value)));
  $("btnEnd").addEventListener("click", guarded(endRun));
  $("btnCancel").addEventListener("click", guarded(async () => { await api("POST", "/api/runall/cancel", actor()); $("progress").textContent = "Stopping after the current step..."; }));
});
