// Model choices and model options, shared by the Model pages:
//   serverCards(pc, service, …)  the model server's models for one service, as its API says them (GET /status through
//                                the hub: each engine found by its role, its model choices = its modes, each named as the
//                                owner named it in the server's settings), never a list in this code
//   gear(service, backend, model, state, save)  the ⚙︎ after a voice model card's buttons: that model's sampling, kept on
//                                this Mac ([hub] model_options), sent with each reading by the hub (or this Mac's reader)
import { api } from "../../api.js";
import { ask, h, toast } from "../../ui.js";
import { BACKEND, serverWords } from "../../hub.js";

const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const UNNAMED = "Model not named";

// The engine that answers a service on the model server (by its role, as its status says it), or null.
export function engineFor(pc, service) {
  const found = Object.entries(pc?.engines || {}).find(([, e]) => e.role === service);
  return found ? { name: found[0], ...found[1] } : null;
}

// The model server's models for this service: one card per model choice (a mode), the one in use marked; a card with
// no choices is its one model. Choosing another asks first (what it costs is its "about"), then it changes at the
// server's next idle moment. state/save: for each card's ⚙︎ (services with options only).
export function serverCards(pc, service, { state, save, redraw }) {
  const e = engineFor(pc, service);
  if (!e) return [h("div", { class: "empty" }, `${BACKEND.server} has no model for this.`)];
  const modes = pc.modes?.[e.name];
  const [word, tone] = serverWords({ ...e, name: e.name }, pc.queue);
  const named = (m) => (m ? modes?.models?.[m] : e.model) || "";  // each mode its own (never the mode in use's); ""
  // when the server names none: never its engine's id
  const choices = modes ? Object.keys(modes.modes) : [null];
  const current = modes ? (modes.next || modes.mode) : null;
  return choices.map((m) => {
    const model = named(m) || e.name;  // the key its options (⚙︎) are kept under; shown only when it is a real name
    const shown = named(m) || UNNAMED;
    const on = !modes || m === current;
    const tags = [
      m ? h("span", { class: "tag" }, cap(m)) : null,
      on ? h("span", { class: `tag dot ${tone === "pass" ? "pass" : ""}` }, modes?.next && m === modes.next ? "next" : word) : null,
    ];
    const about = m ? modes.modes[m] : "";
    const [button, panel] = OPTIONS[service] ? gear(service, "server", model, state, save) : [null, null];
    const choose = async () => {
      if (!modes || m === current) return;
      if (!(await ask(`Switch ${BACKEND.server} to ${shown}${m ? ` (${cap(m)})` : ""}?`, about || "It changes at its next idle moment.", "Switch"))) return;
      try {
        const r = await api.serverMode(m, e.name);
        toast(r.when === "now" ? `${BACKEND.server} uses ${shown}` : `${BACKEND.server} switches to ${shown} when it is next idle`);
        redraw?.();
      } catch (err) { toast(err.message, true); }
    };
    const card = h("div", { class: "model" + (on ? " on" : "") + (modes ? "" : " static"), ...(modes ? keyed(on, choose) : {}),
      "aria-label": `${shown}${m ? `, ${cap(m)}` : ""}`, onClick: choose },
      h("span", { class: "model-radio" }),
      h("span", { class: "model-body" }, h("span", { class: "model-name" + (named(m) ? "" : " unnamed") }, shown), h("span", { class: "model-tags" }, ...tags),
        about ? h("span", { class: "model-note" }, about) : null,
        named(m) ? null : h("span", { class: "model-note" }, `${BACKEND.server} doesn't say which model this is: name it in its settings (model = "…" under the engine ${e.name}).`)));
    return withOptions(card, button, panel);
  });
}

// --- options per model ---

// Each option: [key, label, kind, range]. "own" = not set: the model's own value.
const OPTIONS = {  // (the LLM has none here: every LLM call goes to Wbridge, which keeps its own)
  tts: [["temperature", "Temperature", "number", [0, 2, 0.05]], ["top_p", "Top-p", "number", [0, 1, 0.01]],
    ["top_k", "Top-k", "number", [0, 1000, 1]]],
};

// A card one chooses (role="button"): Enter or Space on the card itself chooses it, as a click does; keys on its own
// buttons are theirs. -> the card's attributes.
export const keyed = (on, choose, usable = true) => ({ role: "button", tabindex: 0, "aria-pressed": String(on),
  ...(usable ? {} : { "aria-disabled": "true" }),
  onKeydown: (e) => { if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); choose(); } } });

// A model card with its own buttons (Load / Unload, its ⚙︎) beside it, never inside a card that is itself a button,
// and its options panel below.
export function withOptions(card, buttons, panel) {
  const own = [].concat(buttons).filter(Boolean);
  return own.length ? h("div", { class: "model-with-options" }, h("div", { class: "model-row" }, card, ...own), panel) : card;
}

let panels = 0;  // each panel its own id, for its ⚙︎'s aria-controls

function saved(state, service, key) {
  const all = (state.settings.hub || {}).model_options || {};
  return { all, mine: (all[service] || {})[key] || {} };
}

// The ⚙︎ button and its panel (hidden until pressed): a voice model's options.
export function gear(service, backend, model, state, save) {
  const key = `${backend}:${model}`;
  const id = `model-options-${++panels}`;
  const panel = h("div", { class: "model-options", id, role: "group", hidden: true, "aria-label": `Options for ${model}` });
  const button = h("button", { class: "btn sm ghost gear", title: `Options for ${model}`, "aria-label": `Options for ${model}`,
    "aria-expanded": "false", "aria-controls": id, onClick: (ev) => {
      ev.stopPropagation();
      panel.hidden = !panel.hidden;
      button.setAttribute("aria-expanded", String(!panel.hidden));
      if (!panel.hidden) panel.replaceChildren(...rows(service, backend, model, key, state, save));
    } }, "⚙︎");  // text style: the page's own colour, never an emoji's
  return [button, panel];
}

function rows(service, backend, model, key, state, save) {
  const { all, mine } = saved(state, service, key);
  const now = { ...mine };
  const controls = OPTIONS[service].map(([k, label, kind, range]) => {
    const ctl = h("input", { class: "input code", type: "number", min: range[0], max: range[1], step: range[2], value: now[k] ?? "",
      placeholder: "model's own", "aria-label": `${label} for ${model}`,
      onInput: (ev) => { const v = ev.target.value.trim(); if (v === "") delete now[k]; else now[k] = range[2] === 1 ? parseInt(v, 10) : parseFloat(v); } });
    return h("div", { class: "model-option" }, h("span", { class: "model-option-label" }, label), ctl);
  });
  const put = (options) => {
    const service_ = { ...(all[service] || {}) };
    if (Object.keys(options).length) service_[key] = options; else delete service_[key];
    const next = { ...all, [service]: service_ };
    if (!Object.keys(service_).length) delete next[service];
    return save("hub", "model_options", next);
  };
  const buttons = h("div", { class: "ctl-row" },
    h("button", { class: "btn sm primary", onClick: async () => { if (await put(now)) toast(`Options kept for ${model}`); } }, "Keep"),
    h("button", { class: "btn sm ghost", onClick: async () => {
      if (await put({})) toast(`${model}: the model's own again`);  // the page redraws with it (its slice holds model_options)
    } }, "Reset to the model's own"));
  const note = h("p", { class: "opt-note" }, `Kept on this Mac and used for each reading with ${model}.`);
  return [note, ...controls, buttons];
}
