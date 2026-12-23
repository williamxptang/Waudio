// The LLM section: Wbridge's front end, the LLM bridge on this Mac (backend/waudio/wbridge.py describes what it expects of
// Wbridge's admin door). Every LLM call the hub gets goes to it. One row of tabs, one file each in panes/llm/: Overview (its state and
// one button, its services with a test each, today's calls, a question), Models, Programs, Services and Settings (the optional key last).
// The tab open is named in the URL (#llm/services; #llm alone: Overview); all five are drawn and four hidden, so a switch loses nothing
// typed. What Wbridge says is read every 2 s, and a part is redrawn only when what it shows changed, never while being typed in.
// The admin token is never on this page: the app's backend holds it. The page names no service, program or model: it draws what Wbridge says.
import { api } from "../api.js";
import { live, newest } from "../live.js";
import { h, header, unfold } from "../ui.js";
import { askFold } from "./llm/ask.js";
import { tabs } from "./llm/edit.js";
import { normal } from "./llm/facts.js";
import { keyField } from "./llm/key.js";
import { models } from "./llm/models.js";
import { button, forgetTests, serviceList, stateLines, tests, today } from "./llm/overview.js";
import { programs } from "./llm/programs.js";
import { backendsEditor, forget, serviceFacts } from "./llm/services.js";
import { foldNotes, patch, settings } from "./llm/settings.js";

export const id = "llm";
export const title = "LLM";
export const iconName = "llm";
export const slice = (s) => (s.hub?.on ? ["on", s.hub.wbridge_key] : ["off", s.hub?.problem]);

const TABS = [["overview", "Overview"], ["models", "Models"], ["programs", "Programs"], ["services", "Services"], ["settings", "Settings"]];
const EMPTY = { stopped: "Wbridge is stopped", starting: "Wbridge is starting", unreachable: "Wbridge isn't answering" };

let hubNow = {};  // the hub as the page's state last said (update() brings it)
let redraw = null;  // the drawn section's: what follows the hub
let lastState = null, started = null;  // Wbridge as last read (kept while the pane is away: its old results go if it changed)
export const update = (state) => { hubNow = state.hub || {}; redraw?.(); };  // the hub or its key changed: only what shows them is drawn anew

// the control last used here: a redraw that replaces it gives it the focus back (a confirm's buttons don't count as elsewhere)
let held = null;
document.addEventListener("focusin", (e) => { if (!e.target.closest?.(".ask")) held = e.target.closest?.(".wb") ? e.target.getAttribute("aria-label") : null; });
document.addEventListener("pointerdown", (e) => { if (!e.target.closest?.(".ask")) held = null; }, true);

export function render(state) {
  hubNow = state.hub || {};
  let [, named, into] = location.hash.split("/");  // #llm/<tab>[/advanced]
  if (named === "settings" && into === "advanced") {  // a link to what is folded there (the Wbridge key)
    unfold("llm-advanced");
    history.replaceState(null, "", location.search + "#llm/settings");
  }
  tabs.active = TABS.some(([k]) => k === named) ? named : "overview";
  const open = (k) => {
    history.replaceState(null, "", location.search + `#llm/${k}`);
    show(k);
  };
  const bar = h("div", { class: "ctl-row llm-tabs", role: "tablist", "aria-label": "LLM sections" }, TABS.map(([k, label]) => h("button", {
    class: "btn sm ghost", role: "tab", "data-tab": k, onClick: () => open(k) }, label)));
  const div = () => h("div", {});
  const parts = { line: h("div", { "data-line": "wbridge" }, "Asking Wbridge…"), button: h("div", { class: "field-ctl" }), list: div(), today: div(),
    models: div(), programs: div(), facts: div(), services: div(), empty: div(), settings: div() };
  const key = keyField(hubNow);
  const card = h("section", { class: "opt-group" }, h("div", { class: "field" },
    h("div", { class: "field-label" }, "Wbridge", parts.line), parts.button));
  const panel = (k, ...children) => h("div", { class: "wb-tab", role: "tabpanel", "data-tab-panel": k }, ...children);
  const panels = { overview: panel("overview", card, parts.list, parts.today, askFold(hubNow)), models: panel("models", parts.models),
    programs: panel("programs", parts.programs), services: panel("services", parts.facts, parts.services), settings: panel("settings", parts.empty, parts.settings) };
  const show = (k) => {
    tabs.active = k;
    for (const [name, el] of Object.entries(panels)) el.hidden = name !== k;
    for (const b of bar.children) { const on = b.dataset.tab === k; b.setAttribute("aria-selected", String(on)); b.classList.toggle("primary", on); b.classList.toggle("ghost", !on); }
  };
  show(tabs.active);
  const wrap = h("div", { class: "wb" }, ...Object.values(panels));
  const drawn = {};
  let good = null, trouble = "", first = true;
  const failLine = (words) => h("div", { class: "state-line err" }, words);
  // a part is redrawn only when what it shows changed, and never while the owner is typing in it; one that can't be drawn says
  // so in its own place, and the rest of the page stays
  const part = (name, data, build) => {
    const now = JSON.stringify(data);
    if (drawn[name] === now || parts[name].dataset.dirty) return false;
    drawn[name] = now;
    let made;
    try { made = [].concat(build() || []); }
    catch (e) { made = [failLine(`This can't be shown: ${e.message}`), name === "settings" ? key : null]; }
    parts[name].replaceChildren(...made.filter((x) => x != null && x !== false));  // (a null is not drawn as the word "null")
    return true;
  };
  const section = (...children) => h("section", { class: "opt-group" }, ...children);
  const openOverview = (why) => section(h("div", { class: "field" }, h("div", { class: "field-label" }, h("div", { class: "state-line warn" }, why)),
    h("div", { class: "field-ctl" }, h("button", { class: "btn sm ghost", onClick: () => open("overview") }, "Open Overview"))));
  function draw(st) {
    const hub = hubNow;
    const up = st.state === "running" || st.state === "stopping";
    const shown = up && st.door;  // the tabs besides Overview need a running Wbridge with its door
    const why = st.state === "failed" ? st.message : `${EMPTY[st.state] || st.message || "Wbridge has no control door yet (it needs a newer Wbridge)"}, so there is nothing to show here.`;
    part("line", [st.state, st.door, st.slow, st.message, st.problem, st.status, hub.on, hub.wbridge_key, trouble],
      () => [...stateLines(st, hub), trouble ? failLine(`Couldn't read Wbridge just now: ${trouble}`) : null]);
    if (!parts.button.querySelector(".wb-menu:not([hidden])") || drawn.state !== st.state) {  // an open menu is left alone
      part("button", [st.state, st.door, st.status?.inflight], () => button(st, refresh));
    }
    drawn.state = st.state;
    part("list", [up, up && st.status?.backends, up && st.backends, Object.entries(tests)], () => (up ? serviceList(st, refresh) : []));
    part("today", [up && st.status?.today], () => (up && st.status ? today(st.status) : []));
    const tab = (name, data, build, problem) => part(name, [shown, why, data, problem], () => (!shown ? openOverview(why)
      : data ? section(...[].concat(build()).filter(Boolean)) : section(h("div", { class: "field" },
        h("div", { class: "state-line warn" }, problem || "Wbridge didn't say (it may need a newer Wbridge).")))));
    tab("models", st.models, () => models(st, parts.models, refresh), st.models_problem);
    tab("programs", st.callers, () => programs(st, parts.programs, refresh, () => good?.callers?.callers), st.callers_problem);
    part("facts", [shown, shown && st.status?.backends, shown && st.backends], () => (shown && st.status ? serviceFacts(st) : []));
    tab("services", st.backends, () => backendsEditor(st, parts.services, refresh), st.backends_problem);
    part("empty", [shown, why], () => (shown ? [] : openOverview(why)));
    const options = [shown, shown && st.options, shown && st.options_problem];
    if (parts.settings.querySelector("[data-setting] .state-line.err:not([hidden])") && parts.settings.dataset.dirty) {  // a refused save is held: the other rows still follow Wbridge
      const now = JSON.stringify(options);
      if (shown && st.options && parts.settings._patched !== now) { parts.settings._patched = now; patch(st, parts.settings, refresh); }
    } else if (part("settings", options, () => settings(shown ? st : null, parts.settings, refresh, key))) foldNotes(parts.settings);
    if (held && document.activeElement === document.body) wrap.querySelector(`[aria-label="${CSS.escape(held)}"]:not([disabled])`)?.focus({ preventScroll: true });
  }
  function fill(raw) {
    if (raw.state === "failed" && good) {  // one read failed: what is shown and typed stays, and Overview says so
      trouble = raw.message;
      return draw(good);
    }
    const st = normal(raw);
    trouble = "";
    const began = st.status?.started ?? started;
    if (first || st.state !== lastState || began !== started) {  // Wbridge started, stopped, restarted or stopped answering: old results go,
      if (lastState !== null && (st.state !== lastState || began !== started)) { forgetTests(); forget(); }
      for (const box of Object.values(parts)) { box._dirty?.clear(); delete box.dataset.dirty; }  // and all is drawn anew, typed or not
      if (began !== started) for (const name of Object.keys(drawn)) delete drawn[name];
      lastState = st.state; started = began; first = false;
    }
    good = st.state === "failed" ? null : st;
    draw(st);
  }
  const fail = (message) => fill({ state: "failed", door: false, message, problem: "" });
  const refresh = newest(api.wbridge, fill, fail);
  redraw = () => {
    key.look(hubNow);
    panels.overview.querySelector('[data-fold="llm-ask"]')?.replaceWith(askFold(hubNow));
    if (good) draw(good);
  };
  parts.settings.replaceChildren(...settings(null, parts.settings, refresh, key));  // the key is there before Wbridge has answered
  for (const name of ["models", "programs", "services"]) parts[name].replaceChildren(section(h("div", { class: "field" }, h("div", { class: "state-line" }, "Asking Wbridge…"))));
  live(wrap, refresh, () => {}, fail, 2000);
  return h("div", {}, ...header("LLM", null, "Language models for your programs, through Wbridge on this Mac."),
    h("div", { class: "field" }, bar), wrap);
}
