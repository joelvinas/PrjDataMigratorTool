"use strict";
/* Migration reports: pick a Planning stage and Workspace that Git-R-Done loaded, then open the overview or download every report as one zip. The server builds them from the
   database only; this page only sets the links. */
const mr = { setup: null };

function chosenPair() {
  const v = $("wsSel").value;
  if (!v) return null;
  const [stage, ws] = v.split("|");
  return { stage, ws };
}

function setLink(id, href) {
  const a = $(id);
  a.classList.toggle("disabled", !href);
  if (href) { a.setAttribute("href", href); a.removeAttribute("aria-disabled"); }
  else { a.removeAttribute("href"); a.setAttribute("aria-disabled", "true"); }
}

function applyLinks() {
  const p = chosenPair();
  const q = p ? "?stage=" + encodeURIComponent(p.stage) + "&workspace_id=" + encodeURIComponent(p.ws) : "";
  setLink("lnkOverview", p ? "/api/reports/overview.html" + q : "");
  setLink("lnkOverviewDl", p ? "/api/reports/overview.html" + q + "&download=1" : "");
  setLink("lnkBundle", p ? "/api/reports/bundle.zip" + q + "&mode=" + encodeURIComponent($("modeSel").value) : "");
}

async function loadSetup() {
  const d = await api("GET", "/api/reports/setup");
  mr.setup = d;
  const sel = $("wsSel");
  const keep = sel.value;
  clear(sel);
  if (!d.workspaces.length) sel.appendChild(el("option", { value: "", text: "(nothing loaded yet)" }));
  d.workspaces.forEach((w) => sel.appendChild(el("option", { value: w.stage + "|" + w.workspace_id,
    text: w.stage + ": Workspace " + w.workspace_id + " (" + fmt(w.record_types) + " record type(s), " + fmt(w.bases) + " base(s))" })));
  if (keep && Array.from(sel.options).some((o) => o.value === keep)) sel.value = keep;
  const mode = $("modeSel");
  clear(mode);
  d.modes.forEach((m) => mode.appendChild(el("option", { value: m.key, text: m.name })));
  mode.value = d.mode;
  setMsg("pageMessage", d.workspaces.length ? "" : "Git-R-Done has not recorded a record type in any Workspace yet, so there is nothing to report.", d.workspaces.length ? "" : "warn");
  applyLinks();
}

const guarded = (fn) => () => fn().catch((e) => showGlobalError(e.message));

startPage("reports", { afterConnect: loadSetup }, () => {
  $("wsSel").addEventListener("change", applyLinks);
  $("modeSel").addEventListener("change", applyLinks);
  $("lnkBundle").addEventListener("click", () => { if ($("lnkBundle").hasAttribute("href")) setMsg("pageMessage", "Building the zip. Your browser saves it when it is ready.", ""); });
});
