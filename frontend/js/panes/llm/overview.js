// LLM → Overview: Wbridge's state in one line (with the calls running and today's), the one button that follows it (Start, Restart,
// "Starting…", "Stopping…") with a ▾ menu for Stop, its services each with a test button, and today's calls by program. All drawn
// from what its admin door reports (backend/waudio/wbridge.py).
import { api } from "../../api.js";
import { ask, fold, group, h, toast } from "../../ui.js";
import { isMap } from "./edit.js";
import { serviceStates } from "./facts.js";

export const tests = {};  // service -> the last test's answer {ok, text} (kept across redraws)
export const forgetTests = () => { for (const name of Object.keys(tests)) if (!tests[name].testing) delete tests[name]; };

const when = (t) => (typeof t === "string" && !Number.isNaN(Date.parse(t)) ? new Date(t).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : null);
// calls running now, as Wbridge counts them by profile: a number, or null when it didn't say
const running = (st) => (st.status?.inflight && typeof st.status.inflight === "object" ? Object.values(st.status.inflight).reduce((a, b) => a + (Number(b) || 0), 0) : null);
const count = (n, word) => `${n ?? "unknown"} ${word}${n === 1 ? "" : "s"}`;

// --- its state ---

const DOWN = { starting: ["warn", "Starting: it answers in about 10 seconds. Programs' LLM calls fail until then."],
  stopped: ["warn", "Stopped: Wbridge isn't running, so programs' LLM calls fail until you start it."],
  unreachable: ["err", "Wbridge isn't answering, so programs' LLM calls fail until it does."] };

export function stateLines(st, hub) {
  const s = st.status;
  const line = (tone, text) => h("div", { class: `state-line ${tone}` }, text);
  const out = [];
  const up = st.state === "running" || st.state === "stopping";
  const n = running(st);
  const busy = `Calls running now: ${n ?? "unknown"}${n > 0 ? ` (${Object.entries(s.inflight).map(([k, v]) => `${k} ${v}`).join(", ")})` : ""}.`;
  const total = s?.today ? countLines(s.today).reduce((a, l) => a + (l.sub ? 0 : Number(l.x?.calls) || 0), 0) : null;
  const made = total == null ? "Today's calls: unknown." : `Today: ${count(total, "call")}.`;
  if (st.state === "failed") out.push(line("err", st.message));
  else if (st.state === "no_door") out.push(line("warn", st.message || "Wbridge has no control door yet (it needs a newer Wbridge)"));
  else if (st.state === "running") out.push(line("pass", s ? `Running. ${busy} ${made}` : "Running."));
  else if (st.state === "stopping") out.push(line("warn", `Stopping: it ends when the calls running now have finished; programs' LLM calls fail once it has. ${s ? `${busy} ${made}` : ""}`));
  else out.push(line(...(DOWN[st.state] || ["", "Asking Wbridge…"])));
  if (!st.door && ["stopped", "starting", "unreachable"].includes(st.state)) out.push(h("div", { class: "opt-note" }, "Wbridge has no control door yet (it needs a newer Wbridge): Start works, Stop doesn't."));
  if (st.problem) out.push(line("err", st.problem));
  if (st.slow) out.push(line("warn", "Wbridge is slow to answer: this is how it was."));
  if (up && s) {
    const since = when(s.started);
    out.push(h("span", { class: "field-desc" }, `Version ${s.version ?? "unknown"}${since ? `, running since ${since}` : ""}.`));
  }
  if (hub.on && !hub.wbridge_key) out.push(h("span", { class: "field-desc" }, "No Wbridge key is saved: only needed when a program, or the question below, asks the LLM through the hub (Settings → Advanced)."));
  return out;
}

// --- the one button ---

// the ▾ menu closes on a click anywhere and on Escape (once for the page, however often the button is drawn)
function closeMenus() {
  for (const m of document.querySelectorAll(".wb-menu:not([hidden])")) { m.hidden = true; m.previousElementSibling?.setAttribute("aria-expanded", "false"); }
}
document.addEventListener("click", closeMenus);
document.addEventListener("keydown", (e) => {
  const open = e.key === "Escape" && document.querySelector(".wb-menu:not([hidden])");
  if (open) { closeMenus(); open.previousElementSibling?.focus(); }
});

let acting = false;  // a Start, Restart or Stop is being asked or confirmed: a second click does nothing
const once = (fn, refresh) => async () => {
  if (acting) return;
  acting = true;
  try { await fn(); } catch (e) { toast(e.message, true); } finally { acting = false; }
  refresh();
};

export function button(st, refresh) {
  const n = running(st);
  const calls = n == null ? "Wbridge didn't say how many calls are running" : n === 0 ? "No calls are running now"
    : `${n} call${n === 1 ? " is" : "s are"} running now`;
  const run = (fn) => once(fn, refresh);
  const stopNow = run(async () => {
    const going = st.state === "stopping" ? "It is stopping and waiting for the calls to finish. " : "";
    if (await ask("Stop Wbridge now?", `${going}${calls}${n > 0 ? ": they end without an answer" : ""}. Programs get no LLM until you start it again.`, "Stop now")) await api.wbridgeStop("now");
  });
  const restart = run(async () => {
    const text = st.state === "unreachable" ? "Wbridge isn't answering, so there are no calls to wait for: Restart just starts it. Programs get no LLM answers until it is up (about 10 seconds)."
      : `${calls}. Restart waits for them to finish, then starts Wbridge again; programs get no LLM answers for about 10 seconds.`;
    if (await ask("Restart Wbridge?", text, "Restart")) await api.wbridgeRestart();
  });
  const door = st.door;  // Stop when idle needs the door; without it only Start, and Stop now when it isn't answering
  const [label, onClick, menu, off] = {
    stopped: ["Start", run(() => api.wbridgeStart()), [], false],
    running: ["Restart", restart, door ? [["Stop when idle", run(() => api.wbridgeStop("idle"))], ["Stop now", stopNow]] : [], false],
    starting: ["Starting…", null, [], true],
    stopping: ["Stopping…", null, door ? [["Stop now", stopNow]] : [], true],  // (Wbridge takes "now" during a pending "idle")
    unreachable: ["Restart", restart, [["Stop now", stopNow]], false],  // (Stop now only sets its stopped file: no door needed)
  }[st.state] || ["Start", null, [], true];
  if (st.state === "no_door" || st.state === "failed") return [];  // it runs, with no door to ask it anything (or nothing is known): nothing to press
  const list = h("div", { class: "wb-menu", role: "menu", hidden: true }, menu.map(([text, fn]) => h("button", {
    class: "btn sm ghost", role: "menuitem", onClick: () => { closeMenus(); fn(); } }, text)));
  const caret = menu.length ? h("button", { class: "btn sm primary wb-caret", "aria-label": "More Wbridge actions", "aria-haspopup": "true", "aria-expanded": "false",
    onClick: (e) => {
      e.stopPropagation();
      const opening = list.hidden;
      closeMenus();
      list.hidden = !opening;
      caret.setAttribute("aria-expanded", String(opening));
    } }, "▾") : null;
  return h("div", { class: "ctl-row wb-split" }, h("button", { class: "btn sm primary", "aria-label": "Wbridge", disabled: off || !onClick, onClick }, label), caret, list);
}

// --- its services, each in a line with a test ---

const resultText = (r) => (r.ok ? `Answered${r.seconds != null ? ` in ${r.seconds} s` : ""}.` : `Failed: ${r.error || "no reason given"}${r.seconds != null ? ` (${r.seconds} s)` : ""}`);

export function serviceList(st, refresh) {
  const rows = serviceStates(st).map(({ name, label, level, short, spends }) => {
    const said = tests[name];
    return h("div", { class: "field", "data-service": name }, h("div", { class: "field-label" },
      h("div", { class: `state-line ${level}` }, `${label}: ${short}`),
      said && said.text ? h("div", { class: `state-line ${said.ok ? "pass" : "err"}` }, said.text) : null,
      spends ? h("span", { class: "field-desc" }, "A test spends one small real call.") : null),
    // drawn from the flag: a redraw while the test runs can't make a second click possible
    h("div", { class: "field-ctl" }, h("button", { class: "btn sm ghost", "aria-label": `Test ${label}`, disabled: !!said?.testing, onClick: async (e) => {
      if (tests[name]?.testing) return;
      e.currentTarget.disabled = true;
      tests[name] = { ...(tests[name] || {}), testing: true };
      refresh();
      try {
        const r = await api.wbridgeTest(name);
        tests[name] = { ok: r.ok, text: resultText(r) };
      } catch (err) { tests[name] = { ok: false, text: err.message }; }
      refresh();
    } }, "Test")));
  });
  return rows.length ? group("Services", ...rows) : [];
}

// --- today's calls ---

// every group of today's counts but `date` ({calls, fallbacks} and any maps of named sub-counts beside them), by its key or its `label`
// ("wbridge", the calls programs make through it, is "Programs")
const counts = (x) => isMap(x) && typeof x.calls === "number";
const named = (key, x) => (typeof x.label === "string" && x.label ? x.label : key);
function countLines(t) {
  const out = [];  // {label, x, sub}: a sub line is part of the one above it
  for (const [key, g] of Object.entries(t)) {
    if (key === "date" || !isMap(g)) continue;
    if (typeof g.calls !== "number" && Object.values(g).some(counts)) {  // a map of named counts: its children are the lines
      for (const [name, x] of Object.entries(g)) if (counts(x)) out.push({ label: named(name, x), x });
      continue;
    }
    out.push({ label: named(key === "wbridge" ? "Programs" : key, g), x: g });
    for (const sub of Object.values(g)) {
      if (!isMap(sub)) continue;
      for (const [name, x] of Object.entries(sub)) if (isMap(x)) out.push({ label: named(name, x), x, sub: true });
    }
  }
  return out;
}

export function today(s) {
  const t = s.today;
  if (!t) return [];  // (the state line says they are unknown)
  const lines = countLines(t);
  if (!lines.length) return [];
  const rows = h("div", { class: "field stack" }, ...lines.map(({ label, x, sub }) => h("div", {
    class: `state-line${x?.fallbacks > 0 ? " warn" : ""}`, style: sub ? "margin-left:1em" : null },
  `${label}: ${count(x?.calls, "call")}, ${count(x?.fallbacks, "fallback")}`)));
  const title = `Today${t.date ? ` (${t.date})` : ""}`;
  if (lines.length <= 6) return group(title, rows);
  const fell = lines.reduce((a, l) => a + (l.sub ? 0 : Number(l.x?.fallbacks) || 0), 0);  // folded: still said
  return fold("llm-today", [title, fell ? h("span", { class: "fold-note" }, ` · ${count(fell, "fallback")}`) : null], rows);
}
