// System → Plugins (docs/plugins.md): the plugins in your folders, each with what it may use and which devices, your
// approval (an optional use can be declined), off / on, forget, its microphone-alone answer, its settings, its page
// (built here from its rows: a plugin sends no HTML), its actions (a yes asked here for one that changes something)
// and its jobs (real progress, Cancel); problems found before any plugin code ran; who holds which device.
import { api } from "../api.js";
import { segmented, select, toggle } from "../components/controls.js";
import { live } from "../live.js";
import { ask, field, group, h, header, toast } from "../ui.js";
import { NAME } from "../name.js";
import { fromValue, readHosts, summary, toValue } from "../hosts.js";

export const id = "plugins";
export const title = "Plugins";
export const iconName = "plugin";
export const slice = (s) => [s.plugins_on, s.settings.plugins, s.plugins_state];  // a plugin turned off or changed shows

const STATE = { ready: ["Ready", "pass"], "needs approval": ["Needs your approval", "warn"], changed: ["Changed: approve again", "warn"], off: ["Off", "neutral"] };
const USE = { asr: "dictation", tts: "read-aloud", ocr: "page reading", llm: "the LLM", speak: "speaking on this Mac" };
const ANSWERS = [["ask", "Ask me"], ["always", "Always"], ["once", "This time only"], ["no", "No"]];
const jobs = {};  // "plugin:action" -> its running job's id (kept across redraws)
const checks = {};  // plugin id -> its last Check's answer: shown in the status lines' place, kept across redraws
const answers = {};  // "plugin:action" -> its last answer { ok, message }, kept across redraws until its next run
const shown = {};  // what is on the page now, by key: how to show an answer that comes after a redraw

export function render(state, { save, rerender }) {
  const top = header("Plugins", `following ${NAME}'s guideline`,
    "A plugin adds pages and actions here, and uses the hub with its own token. It runs only once you approve it, and again after any change to it.");
  const folders = folderRow(state, save, rerender);
  if (!state.plugins_on) {
    return h("div", {}, ...top, group("Plugins", folders, h("p", { class: "opt-note" }, "Plugins are off: their settings have a mistake, named in the list of problems.")));
  }
  const body = h("div", {}, h("div", { class: "empty" }, "Looking for plugins…"));
  const fill = async () => {
    try {
      const [found, hub] = await Promise.all([api.plugins(), api.hub().catch(() => ({}))]);
      found.usage = hub.usage || {};
      body.replaceChildren(...all(found, state, save, fill));
    }
    catch (e) { body.replaceChildren(h("div", { class: "state-line err" }, e.message)); }
  };
  fill();
  return h("div", {}, ...top, group("Plugins", folders, policies(state, save)), body);
}

function folderRow(state, save, rerender) {  // the default folder, then the owner's: picked in a folder window, never typed
  const list = h("div", { class: "folder-list" });
  const show = (folders) => list.replaceChildren(...folders.map((f) => h("div", { class: "folder-row" },
    h("span", { class: "code", title: f.path }, f.path),
    h("button", { class: "btn ghost sm", onClick: () => api.pluginShowFolder(f.path).catch((e) => toast(e.message, true)) }, "Show in Finder"),
    f.default ? h("span", { class: "field-desc" }, "default")
      : h("button", { class: "btn ghost sm", onClick: async () => {
        try { await api.pluginRemoveFolder(f.path); rerender(); } catch (e) { toast(e.message, true); }
      } }, "Remove"))));
  api.plugins().then((r) => show(r.folders || [])).catch((e) => list.replaceChildren(h("div", { class: "state-line err" }, e.message)));
  const field_ = field("Folders", "Each holds one plugin per subfolder. Put a plugin in the default folder, or add a folder that holds yours.",
    list, h("div", { class: "ctl-row" }, h("button", { class: "btn outline sm", onClick: async () => {
      try { await api.pluginAddFolder(); rerender(); } catch (e) { toast(e.message, true); }
    } }, "Add folder…")));
  field_.classList.add("stack");
  return field_;
}

function policies(state, save) {
  const p = state.settings.plugins || {};
  const quiet = h("input", { class: "input code", value: p.quiet_hours || "23:30-08:00", "aria-label": "Quiet hours", size: 11 });
  return [
    field("Quiet hours", "No plugin makes a sound then: its sound actions, its speaking on this Mac, a speaker it asks for.",
      h("div", { class: "ctl-row" }, quiet, h("button", { class: "btn sm", onClick: () => save("plugins", "quiet_hours", quiet.value.trim()) }, "Save"))),
    field("Each plugin's hub calls", "A day, unless you set one plugin's own in Hub → Who can use it (Limits).",
      select(String(p.daily_calls ?? 200), withNow(p.daily_calls ?? 200, [[0, "No cap"], [100, "100 a day"], [200, "200 a day"], [500, "500 a day"]], (v) => `${v} a day`),
        (v) => save("plugins", "daily_calls", Number(v)))),
    field("Stop a plugin unused for", "It starts again on its next use; one busy with a call is never stopped.",
      select(String(p.idle_stop_s ?? 300), withNow(p.idle_stop_s ?? 300, [[120, "2 min"], [300, "5 min"], [900, "15 min"], [3600, "1 hour"]], (v) => `${v} s`),
        (v) => save("plugins", "idle_stop_s", Number(v)))),
  ];
}

// a select's choices with the value set now among them (one set by hand in config.toml stays a choice)
const withNow = (now, list, label) => (list.some(([v]) => v === now) ? list : [...list, [now, label(now)]])
  .sort((a, b) => a[0] - b[0]).map(([v, l]) => [String(v), l]);

function all(found, state, save, again) {
  const out = [];
  for (const p of found.plugins) out.push(plugin(p, again, state, save, found.usage?.[`plugin.${p.id}`]));
  if (!found.plugins.length) out.push(group("Found", h("p", { class: "opt-note" }, "No plugin in these folders yet. A plugin is a folder with a waudio-plugin.json (docs/plugins.md).")));
  if (found.problems?.length) {
    out.push(group("Not loaded", ...found.problems.map((x) => h("div", { class: "attention-item" },
      h("div", { class: "attention-what" }, x.why), h("div", { class: "attention-fix" }, x.folder)))));
  }
  const held = Object.entries(found.devices || {}).filter(([, d]) => d.leases?.length);
  out.push(group("Devices", held.length
    ? held.map(([n, d]) => h("div", { class: "state-line warn" }, `${d.name}: in use by ${d.leases.map((l) => nameOf(found, l.holder)).join(", ")}${d.leases.some((l) => l.exclusive) ? " (alone)" : ""}`))
    : h("p", { class: "opt-note" }, "No plugin holds a device now.")));
  out.push(h("div", { class: "ctl-row" }, h("button", { class: "btn sm ghost", onClick: async () => {
    try { await api.pluginsRescan(); toast("Looked again"); again(); } catch (e) { toast(e.message, true); }
  } }, "Look again")));
  return out;
}

const nameOf = (found, holder) => found.plugins.find((p) => `plugin.${p.id}` === holder)?.name || holder;

function plugin(p, again, state, save, used) {
  const [word, tone] = STATE[p.state] || [p.state, "neutral"];
  const act = (fn, done) => async () => {
    try { const r = await fn(); if (r?.ok === false) toast(r.message, true); else if (done) toast(done); } catch (e) { toast(e.message, true); }
    again();
  };
  const rows = [
    h("div", { class: "plugin-h" }, h("span", { class: `tag ${tone} dot` }, word),
      h("span", { class: "field-desc" }, `version ${p.version}${p.private ? ", your own" : ""}`)),
    h("p", { class: "plugin-desc" }, p.description),
  ];
  if (p.off) rows.push(h("div", { class: "state-line warn" }, `Off: ${p.off}`));
  const granted = p.approved ? p.granted : p.uses;  // not approved yet: what it asks for
  const declined = p.uses.filter((u) => !granted.includes(u));
  rows.push(field("May use", "Through the hub, with its own token." + (declined.length ? ` Not ${declined.map((u) => USE[u] || u).join(" or ")}: you declined it.` : ""),
    h("span", {}, granted.map((u) => USE[u] || u).join(", ") || "nothing")));
  if (p.extension?.length) {  // a long list: under its label, at full width, wrapping (never squeezing the label)
    const adds = field(`Adds to ${NAME} for Chrome`, "Its part, built into the one extension: approving it is "
      + "the only guard between it and the other parts.", h("span", { class: "adds" }, p.extension.join(", ")));
    adds.classList.add("stack");
    rows.push(adds);
  }
  if (p.place && p.place[1] > 1) rows.push(field(`Its place in ${NAME} for Chrome`, "Its tab, among the plugins' tabs.",
    h("div", { class: "ctl-row" }, h("span", { class: "field-desc" }, `${p.place[0] + 1} of ${p.place[1]}`),
      h("button", { class: "btn sm ghost", disabled: p.place[0] === 0, onClick: act(() => api.pluginMove(p.id, true)) }, "Earlier"),
      h("button", { class: "btn sm ghost", disabled: p.place[0] === p.place[1] - 1, onClick: act(() => api.pluginMove(p.id, false)) }, "Later"))));
  if (p.devices.length) rows.push(field("Devices", "It asks for them; it never opens them itself.", h("span", {}, p.devices.join(", "))));
  if (p.state === "ready" || used) rows.push(field("Today", "Its calls through the hub.",
    h("span", {}, used ? `${used.calls || 0} call${used.calls === 1 ? "" : "s"}${used.refused ? `, ${used.refused} refused` : ""}` : "None yet")));
  const boards = p.devices.filter((d) => d.startsWith("board:"));
  rows.push(h("div", { class: "state-line warn" }, "It runs as you, with your files" + (boards.length
    ? ` and your ssh agent (to reach ${boards.map((b) => b.slice(6)).join(", ")}): it could reach any machine your keys open.`
    : `. The limits above are kept by ${NAME}, not walls: approve only plugins you trust.`)));

  if (p.state === "needs approval" || p.state === "changed") {
    const optional = p.uses.filter((u) => !p.required.includes(u));
    const declined = new Set();
    const choices = optional.map((u) => h("label", { class: "ctl-row" },
      h("input", { type: "checkbox", checked: true, onChange: (e) => (e.target.checked ? declined.delete(u) : declined.add(u)) }), `Let it use ${USE[u] || u}`));
    rows.push(field(p.state === "changed" ? "It changed since you approved it" : "Approve it",
      "It runs as it is now: any change to it asks you again.", h("div", { class: "ctl-stack" }, ...choices,
        h("button", { class: "btn sm primary", onClick: act(() => api.pluginApprove(p.id, [...declined]), `${p.name} approved`) }, "Approve"))));
  } else if (p.state === "ready") {
    rows.push(...ready(p, act, state, save));
  }
  rows.push(h("div", { class: "ctl-row" },
    p.state === "off" ? h("button", { class: "btn sm", onClick: act(() => api.pluginOn(p.id), `${p.name} is on`) }, "Turn on")
      : p.state === "ready" ? h("button", { class: "btn sm ghost", onClick: act(() => api.pluginOff(p.id), `${p.name} is off`) }, "Turn off") : null,
    p.state !== "needs approval" ? h("button", { class: "btn sm ghost", onClick: async () => {
      if (!(await ask(`Forget ${p.name}?`, "Its approval, its settings and what you allowed it go; its folder stays. It asks again before it runs.", "Forget it"))) return;
      act(() => api.pluginForget(p.id), `${p.name} forgotten`)();
    } }, "Forget…") : null));
  return group(p.name, ...rows);
}

function ready(p, act, state, save) {
  const out = [];
  if (p.devices.includes("mic")) {
    out.push(field("The microphone alone", "For a measurement: no other reader, and your dictation waits while it lasts.",
      segmented(p.grants?.["mic-exclusive"] || "ask", ANSWERS, (v) => act(() => api.pluginGrant(p.id, "mic-exclusive", v), "Saved")())));
  }
  const settings = Object.entries(p.settings || {});
  if (settings.length) out.push(...settings.map(([k, s]) => settingRow(p, k, s, act)));
  if (!p.process) {  // only a part: no process to ask, nothing wrong; its status is in its tab
    out.push(field("Where it runs", "", h("span", {}, `In ${NAME} for Chrome: its status is in its tab there`)));
    for (const a of p.actions) out.push(actionRow(p, a, act, state, save));
    return out;
  }
  const page = h("div", { class: "now-status" }, h("div", { class: "empty" }, "Asking the plugin…"));
  live(page, () => api.pluginPage(p.id), (r) => page.replaceChildren(r.ok === false ? h("div", { class: "state-line err" }, r.message) : pageOf(r)),
    (msg) => page.replaceChildren(h("div", { class: "state-line err" }, msg)), 10000);
  const checked = h("div", { class: "now-check" });
  const showCheck = (r) => {  // its answer takes the status lines' place (never the same lines twice), until the next
    checked.replaceChildren(r.ok === false ? h("div", { class: "state-line err" }, r.message) : pageOf(r));
    page.hidden = true;
  };
  shown[p.id] = showCheck;
  if (checks[p.id]) showCheck(checks[p.id]);
  out.push(h("div", { class: "field" }, h("div", { class: "field-label" }, "Now", page, checked),
    h("div", { class: "field-ctl" }, h("button", { class: "btn sm ghost", onClick: async () => {
      try {
        checks[p.id] = await api.pluginCheck(p.id);
        shown[p.id](checks[p.id]);  // (the page may have been redrawn while it was asked)
      }
      catch (e) { toast(e.message, true); }
    } }, "Check"))));
  for (const a of p.actions) out.push(actionRow(p, a, act, state, save));
  return out;
}

function settingRow(p, key, s, act) {
  const value = p.values?.[key] ?? s.default;
  const put = (v) => act(() => api.pluginSettings(p.id, { ...p.values, [key]: v }), "Saved")();
  let ctl;
  if (s.format === "hosts") {
    const all = fromValue(value).mode === "all";
    ctl = h("div", { class: "ctl-row" },
      h("span", { class: "hosts-summary" + (all ? " warn-line" : "") }, summary(value)),
      h("button", { class: "btn sm", "aria-label": `${p.name}: edit ${s.title || key}`,
                    onClick: () => editHosts(s.title || key, value, put) }, "Edit…"));
    return field(s.title || key, null, ctl);
  }
  if (s.enum) ctl = select(String(value), s.enum.map((v) => [String(v), String(v)]), (v) => put(s.type === "number" ? Number(v) : v));
  else if (s.type === "boolean") ctl = toggle(Boolean(value), put);
  else {
    const input = h("input", { class: "input", value: value ?? "", type: s.type === "number" ? "number" : "text", "aria-label": `${p.name}: ${s.title || key}` });
    ctl = h("div", { class: "ctl-row" }, input, h("button", { class: "btn sm", onClick: () => put(s.type === "number" ? Number(input.value) : input.value) }, "Save"));
  }
  return field(s.title || key, null, ctl);
}

// The window for a "hosts" setting: None / Only these sites / All sites, the list (add, remove, filter), Cancel, Save.
// Nothing is saved until Save.
function editHosts(title, value, put) {
  const start = fromValue(value);
  let mode = start.mode, hosts = [...start.hosts];
  const close = () => { overlay.remove(); document.removeEventListener("keydown", onKey, true); };
  const onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); close(); } };
  const list = h("ul", { class: "hosts-list" });
  const count = h("div", { class: "field-desc" });
  const bad = h("div", { class: "warn-line hosts-bad" });
  const filter = h("input", { class: "input", placeholder: "Filter", "aria-label": "Filter the sites", onInput: () => draw() });
  const add = h("input", { class: "input", placeholder: "Add sites: wikipedia.org, reddit.com, …", "aria-label": "Sites to add",
                           onKeydown: (e) => { if (e.key === "Enter") { e.preventDefault(); addTyped(); } } });
  const addTyped = () => {
    const got = readHosts(add.value);
    for (const x of got.hosts) if (!hosts.includes(x)) hosts.push(x);
    const star = add.value.split(/[,;\s]+/).includes("*") ? ["* (for every site, choose All sites)"] : [];
    bad.textContent = got.bad.length || star.length ? "Not added: " + [...got.bad.map(([raw, why]) => `${raw} (${why})`), ...star].join("; ") : "";
    add.value = [...got.bad.map(([raw]) => raw), ...(star.length ? ["*"] : [])].join(", ");
    draw();
  };
  const listPart = h("div", { class: "hosts-part" }, filter, list, count,
    h("div", { class: "ctl-row" }, add, h("button", { class: "btn sm", onClick: addTyped }, "Add")), bad);
  const allPart = h("p", { class: "ask-text warn-line" },
    "Every site on the web, except those the plugin itself never touches. " +
    "This Mac, your home network and plain addresses still need listing by name. " +
    "Each action that changes something still waits for your Allow.");
  const nonePart = h("p", { class: "ask-text" }, "It uses no site until you list some.");
  const draw = () => {
    listPart.hidden = mode !== "list"; allPart.hidden = mode !== "all"; nonePart.hidden = mode !== "none";
    filter.hidden = hosts.length < 8;
    const f = filter.hidden ? "" : filter.value.trim().toLowerCase();
    const shown = [...hosts].sort().filter((x) => x.includes(f));
    list.replaceChildren(...shown.map((x) => h("li", {}, h("span", {}, x),
      h("button", { class: "btn sm ghost", "aria-label": `Remove ${x}`, onClick: () => { hosts = hosts.filter((y) => y !== x); draw(); } }, "✕"))));
    count.textContent = hosts.length ? `${hosts.length} site${hosts.length === 1 ? "" : "s"}` +
      (shown.length < hosts.length ? `, ${shown.length} shown` : "") : "No sites yet: add some below.";
  };
  let pressed = null;  // (a drag from a text box out to the backdrop is no click on it)
  const overlay = h("div", { class: "ask-overlay", onMousedown: (e) => { pressed = e.target; },
                             onClick: (e) => e.target === overlay && pressed === overlay && close() },
    h("div", { class: "ask hosts-ask", role: "dialog", "aria-label": title },
      h("div", { class: "ask-title" }, title),
      segmented(mode, [["none", "None"], ["list", "Only these sites"], ["all", "All sites"]], (v) => { mode = v; draw(); }),
      nonePart, listPart, allPart,
      h("div", { class: "ask-buttons" },
        h("button", { class: "btn sm ghost", onClick: close }, "Cancel"),
        h("button", { class: "btn sm primary", onClick: () => {
          if (mode === "list" && add.value.trim()) {  // typed but not yet added: taken in, or the window stays to say why not
            addTyped();
            if (add.value.trim()) return;
          }
          const next = toValue(mode === "list" && !hosts.length ? "none" : mode, hosts);
          close();
          if (next !== String(value ?? "")) put(next);  // (unchanged: nothing saved, the plugin not restarted)
        } }, "Save"))));
  document.addEventListener("keydown", onKey, true);
  document.body.append(overlay);
  draw();
  (mode === "list" ? add : overlay.querySelector(".btn.primary")).focus();
}

// a plugin's status or check, built from its rows (title, rows of label + value + tone, groups)
function pageOf(r) {
  const rows = (list) => list.map((x) => h("div", { class: `state-line ${x.tone === "ok" ? "pass" : x.tone === "bad" ? "err" : x.tone === "warn" ? "warn" : ""}` },
    `${x.label}: ${x.value}`));
  return h("div", {}, ...rows(r.rows || []), ...(r.groups || []).map((g) => h("div", {}, h("div", { class: "field-desc" }, g.title), ...rows(g.rows || []))));
}

function actionRow(p, a, act, state, save) {
  const key = `${p.id}:${a.id}`;
  const desc = [a.kind === "job" ? "Takes a while; you can cancel it." : null, a.changes_state ? "It changes something: you are asked first." : null,
    a.audible ? "It makes a sound: not in quiet hours." : null].filter(Boolean).join(" ");
  const progress = h("div", {});
  const run = async () => {
    if (a.changes_state && !a.always && !(await ask(`${a.label}?`, `${p.name} will change something when it does this.`, a.label))) return;
    delete answers[key];
    try {
      const r = await api.pluginRun(p.id, a.id, a.changes_state);
      if (r.job) jobs[key] = r.job;
      else answers[key] = { ok: r.ok !== false, message: r.message };
    } catch (e) { answers[key] = { ok: false, message: e.message }; }
    shown[key]();  // (the page may have been redrawn while it ran)
  };
  shown[key] = () => {
    if (jobs[key]) follow(key, jobs[key], progress);
    else if (answers[key]) progress.replaceChildren(answerLine(answers[key]));
  };
  shown[key]();
  const always = (state.settings.plugins?.always_allow || []).includes(key);
  const trust = a.changes_state ? h("label", { class: "checks" }, h("input", { type: "checkbox", checked: always, onChange: (e) => {
    const list = (state.settings.plugins?.always_allow || []).filter((k) => k !== key);
    save("plugins", "always_allow", e.target.checked ? [...list, key] : list);
  } }), "Don't ask me each time") : null;
  return field(a.label, desc || null, h("div", { class: "ctl-stack" },
    h("button", { class: "btn sm", "aria-label": a.label, onClick: run }, a.kind === "job" ? "Start" : "Run"), trust, progress));
}

const answerLine = (r) => h("div", { class: `state-line ${r.tone || (r.ok ? "pass" : "err")}` }, r.message || "Done");

function follow(key, jid, box) {
  const bar = h("span", {});
  const meter = h("div", { class: "progress" }, bar);
  const words = h("div", { class: "field-desc" }, "Starting…");
  const cancel = h("button", { class: "btn sm ghost", onClick: async () => {
    try { await api.pluginCancel(jid); words.textContent = "Cancelling…"; } catch (e) { toast(e.message, true); }
  } }, "Cancel");
  box.replaceChildren(meter, words, cancel);
  live(box, () => api.pluginJob(jid), (j) => {
    meter.className = "progress" + (j.progress == null ? " unknown" : "");
    bar.style.width = j.progress == null ? "" : `${Math.round(j.progress * 100)}%`;
    words.textContent = j.message || "";
    if (j.done) {
      delete jobs[key];
      answers[key] = { ok: !!j.result?.ok, message: j.result?.message };
      box.replaceChildren(answerLine(answers[key]));
      return false;  // ended: no more asking
    }
  }, (msg) => {
    if (/no job/.test(msg)) {  // the plugin host started again (a setting changed): the job ended with it
      delete jobs[key];
      answers[key] = { tone: "warn", message: "It stopped: its plugin was started again." };
      box.replaceChildren(answerLine(answers[key]));
      return;
    }
    words.textContent = msg;
  }, 1000);
}
