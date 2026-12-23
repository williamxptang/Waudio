// LLM → Services: how each service is (its address, key, certificate and login), the list of services (Wbridge's backends: route.json's
// editable, the built-in ones shown as they are; GET/PUT /admin/backends) and under it each one's own controls. WHICH control a service gets is decided only by the `controls` list Wbridge sends for it,
// never by its name: "models" → its models with Load and Unload, "mode" → its modes with the one it runs and a switch. Nothing is
// loaded, unloaded or switched except by a click on its button; the lists are read again every few seconds, which changes nothing.
import { api } from "../../api.js";
import { h, toast } from "../../ui.js";
import { live, newest } from "../../live.js";
import { editor, isMap, split, tabs, text } from "./edit.js";
import { serviceStates } from "./facts.js";

export function serviceFacts(st) {
  const said = serviceStates(st);
  // a built-in service Wbridge gives no state for: its line from the list of services
  const more = (st.backends?.backends || []).filter((b) => b.source === "built-in" && !said.some((s) => s.name === b.name)).map((b) => ({ name: b.name, level: "",
    text: `${b.name}: ${[b.url || "no address", b.key_env && (b.key_set ? "key set" : "no key set"), b.pinned && "certificate pinned"].filter(Boolean).join(", ")}` }));
  const rows = [...said, ...more].map((s) => h("div", { class: `state-line ${s.level}`, "data-fact": s.name }, s.text));
  return rows.length ? h("section", { class: "opt-group" }, h("div", { class: "opt-group-h" }, "How each is"), h("div", { class: "field stack" }, ...rows)) : [];
}

export function backendsEditor(st, box, refresh) {
  const all = st.backends.backends || [];
  const items = all.filter((b) => b.source !== "built-in").map((b) => ({ ...b, _orig: b, models: Array.isArray(b.models) ? b.models.join(", ") : String(b.models ?? ""),
    _note: b.key_env && !b.key_set ? `No key yet: add ${b.key_env}=<key> to Wbridge's .env beside server.mjs.` : b.key_env ? "Key set." : "" }));
  const builtIn = all.filter((b) => b.source === "built-in").map((b) => b.name);
  return [st.backends.route_json_error ? h("div", { class: "state-line err" }, st.backends.route_json_error) : null,
    editor(box, { title: "Services", key: "services",
      desc: "Servers Wbridge can send calls to. A key is never typed here: a service's key goes in Wbridge's own .env file as ROUTE_<NAME>=<key>.",
      items, readOnly: builtIn.length ? [`Built in, not edited here: ${builtIn.join(", ")}.`] : [], columns: [["name", "Name"], ["kind", "Kind (openai or claude)"], ["url", "Address", true], ["models", "Models, separated by commas", true], ["key_env", "Key's name in .env (ROUTE_…)"]],
      blank: { name: "", kind: "openai", url: "", models: "", key_env: "" },
      save: (list, rows) => api.wbridgeBackends(list.map((b, i) => {
        // start from what Wbridge holds for it (whatever fields it has, an explicit wake_503: false too), drop what it derives
        // (source, key_set, pinned, login, controls), then lay the edited fields over
        const out = { ...(rows[i]._item?._orig || {}) };
        for (const k of ["source", "key_set", "pinned", "login", "controls"]) delete out[k];
        out.name = b.name; out.kind = b.kind || "openai";
        const set = (k, v) => { if (v) out[k] = v; else delete out[k]; };
        set("url", b.url); set("key_env", b.key_env);
        const models = split(b.models);
        if (models.length) out.models = models; else delete out.models;
        if (rows[i]._clearPin) delete out.cert_sha256;
        return out;
      })), saved: refresh }),
    ...controlCards(all)];
}

// each service's controls, from its `controls` list and nothing else
function controlCards(all) {
  const out = [];
  for (const b of all) {
    if (!isMap(b) || typeof b.name !== "string" || !Array.isArray(b.controls)) continue;
    if (b.controls.includes("models")) out.push(modelsCard(b.name));
    if (b.controls.includes("mode")) out.push(modeCard(b.name));
  }
  return out;
}

// what a click is doing now, by backend and model: kept across the redraws a refresh makes, so a button can't come back on mid-action
const acting = new Map();  // "backend/id" -> "load" | "unload"
// the last refusal or failure of a model's action (Wbridge's words) and the state the model was in when it was said: the words go
// when a read shows another state (the action they speak of has ended)
const said = new Map();  // "backend/id" -> {text, sig}
const modelSig = (m) => (m ? `${m.loaded}|${m.loading}` : "gone");

export const forget = () => { said.clear(); refused.clear(); };  // Wbridge stopped or restarted: old words are not about it

const STALE = "The last read of this list failed, so it may be out of date: its buttons stay off until Wbridge answers again.";

function modelsCard(name) {
  const list = h("div", { class: "stack" });
  const problem = h("div", { class: "state-line err", hidden: true });
  let last = null, stale = false;
  const rowsOf = (d) => (Array.isArray(d?.models) ? d.models.filter(isMap) : []);
  const draw = () => {
    const rows = rowsOf(last);
    list.toggleAttribute("data-stale", stale);
    list.replaceChildren(...(stale && last ? [h("div", { class: "opt-note", "data-stale-note": "1" }, STALE)] : []),
      ...(rows.length ? rows.map((m) => modelRow(name, m, stale, finish)) : [h("div", { class: "opt-note" }, last ? "This service lists no models." : "Asking…")]));
  };
  const fail = (msg) => { problem.textContent = msg; problem.hidden = false; stale = true; draw(); };
  const fill = (r) => {
    if (r && r.ok === false) return fail(r.message || "Wbridge didn't list the models");
    problem.hidden = true; stale = false; last = r;
    for (const [key, w] of [...said]) {  // words of an action that has ended with another state: gone
      if (!key.startsWith(`${name}/`)) continue;
      if (w.sig !== modelSig(rowsOf(r).find((m) => `${name}/${m.id}` === key))) said.delete(key);
    }
    draw();
  };
  const fetchNow = newest(() => api.wbridgeBackendModels(name), fill, fail);
  // an action ended (r: Wbridge's {ok, id, loaded}, or null; msg: its refusal or failure): the row shows the new state at once,
  // then the list is read again
  const finish = async (key, id, r, msg) => {
    acting.delete(key);
    const m = rowsOf(last).find((x) => x.id === id);
    if (m && r && r.ok !== false && typeof r.loaded === "boolean") { m.loaded = r.loaded; m.loading = false; }
    draw();
    await fetchNow();
    if (msg) { said.set(key, { text: msg, sig: modelSig(rowsOf(last).find((x) => x.id === id)) }); draw(); }
  };
  const el = h("div", { class: "field stack", "data-control": "models", "data-backend": name },
    h("div", { class: "field-label" }, `${name}: models`, h("span", { class: "field-desc" }, "Loaded models stay in memory. A model loads or unloads only when you click its button.")), problem, list);
  live(el, () => (!last || tabs.active === "services" ? fetchNow() : Promise.resolve()), () => {}, fail, 3000);
  return el;
}

function modelRow(backend, m, stale, finish) {
  const id = typeof m.id === "string" ? m.id : "";
  const key = `${backend}/${id}`;
  const label = text(m.label, id);
  const doing = acting.get(key);
  const busy = !!doing || m.loading === true;
  const slash = id.includes("/");  // an id with a slash can't be reached through Wbridge: no button
  const state = m.loading === true ? "loading…" : m.loaded === true ? "loaded" : m.loaded === false ? "not loaded" : "unknown";
  const btn = h("button", { class: "btn sm ghost", "aria-label": `${m.loaded ? "Unload" : "Load"} ${label}`, "data-model": id,
    disabled: busy || slash || !id || stale, onClick: async () => {
      if (acting.has(key)) return;
      const action = m.loaded ? "unload" : "load";
      acting.set(key, action); said.delete(key);
      let r = null, msg = "";
      btn.disabled = true; btn.textContent = action === "unload" ? "unloading…" : "loading…";
      try {
        r = await api.wbridgeModelAction(backend, id, action);
        if (r.ok === false) msg = r.message || "Wbridge refused it";
        else toast(`${label}: ${action === "load" ? "loaded" : "unloaded"}`);
      } catch (e) { msg = e.message; }
      await finish(key, id, r, msg);
    } }, doing === "unload" ? "unloading…" : busy ? "loading…" : m.loaded ? "Unload" : "Load");
  const words = said.get(key);
  return h("div", { class: "wb-row", "data-model-row": id },
    h("div", { class: "route-edit-row" }, h("div", { class: "route-edit-name" }, label, label !== id ? h("code", { class: "code" }, ` ${id}`) : null,
      h("span", { class: "field-desc" }, `${state}${typeof m.context === "number" ? `, context ${m.context}` : ""}${slash ? ", its id has a slash: Wbridge can't reach it" : ""}`)), btn),
    words ? h("div", { class: "state-line err" }, words.text) : null);
}

const gib = (mib) => (typeof mib === "number" ? `${(mib / 1024).toFixed(1)} GiB` : "unknown");
const secs = (s) => (typeof s === "number" ? `${s} s` : "unknown");

let switching = null;  // "backend/mode" while a switch is being asked
const refused = new Map();  // backend -> {text, sig}: Wbridge's words for the last switch it didn't take, and the state then
// next is a mode switch asked for and not done yet (queued, or under way); null, "" and "none" all mean none is waiting
const switchPending = (d) => !(d?.next == null || d.next === "" || d.next === "none");
const modeSig = (d) => `${d?.current}|${switchPending(d) ? d.next : ""}|${d?.state}`;

function modeCard(name) {
  const body = h("div", { class: "stack" });
  const problem = h("div", { class: "state-line err", hidden: true });
  let last = null, stale = false;
  const draw = () => body.replaceChildren(...modeBody(name, last, stale, again).filter(Boolean));  // (a null would be drawn as the word)
  const fail = (msg) => { problem.textContent = msg; problem.hidden = false; stale = true; draw(); };
  const fill = (r) => {
    if (r && r.ok === false) return fail(r.message || "Wbridge didn't say");
    problem.hidden = true; stale = false; last = r;
    if (refused.has(name) && refused.get(name).sig !== modeSig(r)) refused.delete(name);  // it moved on: the words are old
    draw();
  };
  const fetchNow = newest(() => api.wbridgeBackendModes(name), fill, fail);
  // a switch was asked (words: Wbridge's refusal, if any): the row shows it at once, then the state is read again
  async function again(words) {
    if (words === undefined) return draw();
    switching = null;
    draw();
    await fetchNow();
    if (words) { refused.set(name, { text: words, sig: modeSig(last) }); draw(); }
  }
  const el = h("div", { class: "field stack", "data-control": "mode", "data-backend": name },
    h("div", { class: "field-label" }, `${name}: mode`, h("span", { class: "field-desc" }, "The mode decides what the server runs. It switches only when you click a mode's button; it may wait for the server to be idle.")), problem, body);
  body.append(h("div", { class: "opt-note" }, "Asking…"));
  live(el, () => (!last || tabs.active === "services" ? fetchNow() : Promise.resolve()), () => {}, fail, 3000);
  return el;
}

function modeBody(name, d, stale, again) {
  if (!d) return [h("div", { class: "opt-note" }, "Asking…")];
  const unknown = (v) => (v == null || v === "" ? "unknown" : String(v));
  const pending = switchPending(d);  // nothing waiting: no Next line
  const facts = [["Now", unknown(d.current)], ["Running", unknown(d.running)], pending ? ["Next", String(d.next)] : null,
    ["State", unknown(d.state)], ["Default", unknown(d.default)]].filter(Boolean);
  const modes = Array.isArray(d.modes) ? d.modes.filter((m) => isMap(m) && typeof m.name === "string") : [];
  return [h("div", { class: "state-line", "data-mode-facts": "1" }, facts.map(([k, v]) => `${k}: ${v}`).join(" · ")),
    stale ? h("div", { class: "opt-note", "data-stale-note": "1" }, STALE) : null,
    d.problem ? h("div", { class: "state-line err" }, String(d.problem)) : null,
    refused.has(name) ? h("div", { class: "state-line err", "data-mode-refused": "1" }, refused.get(name).text) : null,
    ...modes.map((m) => {
      const key = `${name}/${m.name}`;
      const isNow = m.name === d.current && !pending;
      return h("div", { class: "wb-row", "data-mode": m.name },
        h("div", { class: "route-edit-row" }, h("div", { class: "route-edit-name" }, m.name, h("span", { class: "field-desc" }, text(m.about, "no description"))),
          h("button", { class: "btn sm ghost", "aria-label": `Switch to ${m.name}`, disabled: !!switching || isNow || stale, onClick: async () => {
            if (switching) return;
            switching = key; refused.delete(name); again();
            let words = "";
            try {
              const r = await api.wbridgeBackendMode(name, m.name);
              if (r.ok === false) words = r.message || "Wbridge refused it";
              else toast(`Asked for ${m.name}${r.when ? ` (${r.when})` : ""}`);
            } catch (e) { words = e.message; }
            await again(words);
          } }, switching === key ? "switching…" : isNow ? "Current" : `Switch to ${m.name}`)),
        h("div", { class: "opt-note" }, `model ${unknown(m.model)} · slots ${unknown(m.slots)} · ready in ${secs(m.ready_s)} · RAM ${gib(m.ram_mib)}`));
    })];
}
