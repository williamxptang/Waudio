// Model → LLM: This Mac (the language model mac-driver uses: its folder, the models in it, load / unload, idle unload,
// fast reading), its Advanced settings (thinking, sampling, lengths, memory, drafting, back to the usual values; closed
// until opened), then the model server's own LLM (its state, its mode cards, keep it on the GPU or unload it, keep the
// GPU free, empty it when idle). Programs' LLM calls go through Wbridge instead: the LLM section (panes/llm.js).
import { api } from "../../api.js";
import { select, slider, toggle } from "../../components/controls.js";
import { BACKEND, serverWords } from "../../hub.js";
import { live } from "../../live.js";
import { field, fold, group, h, toast } from "../../ui.js";
import { NAME } from "../../name.js";
import { engineFor, keyed, serverCards, withOptions } from "./choices.js";
import { hideSwitch, hiding, idleSelect } from "./common.js";

export const id = "llm";
export const title = "LLM";
export const note = "Language models: the one this Mac runs itself, and the model server's own.";
export const slice = (s) => {
  const hub = s.hub || {};
  const here = [s.settings.llm, s.llm_here, s.mac_driver?.running, s.settings.ui?.hide_unusable];
  return [here, hub.on ? [hub.settings.server_url, hub.settings.server_name, JSON.stringify(hub.server_models?.llm || {}),
    Object.fromEntries(Object.entries(hub.backends || {}).map(([n, b]) => [n, b.state]))] : "off"];
};

export function render(state, { save, rerender }) {
  const hub = state.hub;
  const body = !hub?.on ? group("LLM", h("p", { class: "opt-note" }, "The hub is off, so the model server can't be reached from here. Hub → Overview says why."))
    : serverLlm(hub, state, save, rerender);
  return [thisMac(state, save, rerender), advanced(state, save), body];
}

// --- this Mac's own model ---

// [llm]'s advanced settings: key -> [the usual value, the choices or a slider's range]; the same as OPTIONS in
// backend/waudio/mac_driver/options.py, which refuses anything else
const size = (n) => [n, `${n.toLocaleString("en")} tokens`];
export const ADVANCED = {
  thinking: ["low", [["off", "Off"], ["low", "Low"], ["high", "High"], ["xhigh", "Extra high"]]],
  temperature: [0, { min: 0, max: 2, step: 0.1 }], top_p: [1, { min: 0.05, max: 1, step: 0.05 }],
  top_k: [0, [[0, "Off"], [10, "10"], [20, "20"], [40, "40"], [100, "100"]]],
  answer_tokens: [300, [100, 300, 1000, 2000, 4000].map(size)],
  context_tokens: [9000, [6000, 9000, 16000, 32000, 64000].map(size)],
  draft: ["auto", [["off", "Off"], ["auto", "Automatic"], ["1", "1 ahead"], ["2", "2 ahead"], ["3", "3 ahead"], ["4", "4 ahead"]]],
  compress_bits: [8, [[0, "Off"], [8, "8-bit"], [4, "4-bit"]]],
  cache_gb: [8, [2, 4, 8, 16, 32].map((n) => [n, `${n} GB`])],
  fast_reading_from: [128, [32, 64, 128, 256, 512, 1024].map(size)],
};

function advanced(state, save) {
  const l = state.settings.llm || {};
  const pick = (key) => {
    const [usual, choices] = ADVANCED[key];
    const now = choices.some(([v]) => v === l[key]) ? l[key] : usual;
    return select(String(now), choices.map(([v, label]) => [String(v), v === usual ? `${label} (usual)` : label]),
      (v) => save("llm", key, choices.find(([c]) => String(c) === v)[0]));
  };
  const slide = (key, digits) => {
    const [usual, range] = ADVANCED[key];
    const now = l[key] >= range.min && l[key] <= range.max ? l[key] : usual;  // (the engine does the same)
    return slider(now, range, (v) => v.toFixed(digits), (v) => save("llm", key, v));
  };
  const changed = Object.keys(ADVANCED).filter((key) => l[key] !== undefined && l[key] !== ADVANCED[key][0]);
  const back = async () => {
    for (const key of changed) if (!(await save("llm", key, ADVANCED[key][0]))) return;  // (save says what went wrong)
    toast("Back to the usual values");
  };
  return fold("llm-here-advanced", "This Mac: advanced",
    h("p", { class: "opt-note" }, "The usual values are the ones chosen for Qwen4. Others can make mac-driver slower or less reliable."),
    field("Thinking", "Thinks before each answer. The higher, the slower it acts.", pick("thinking")),
    field("Temperature", "0 always takes the likeliest word, the usual for driving. Higher is more varied.", slide("temperature", 1)),
    field("Top-p", "Picks only among the likeliest words. Usually 1.00. Does nothing at temperature 0.", slide("top_p", 2)),
    field("Top-k", "Picks only among this many words. Does nothing at temperature 0.", pick("top_k")),
    field("Longest answer", "An answer that gets longer is cut off.", pick("answer_tokens")),
    field("Conversation length", "How much of the talk and the screens it keeps in mind. Counts from mac-driver's next start.", pick("context_tokens")),
    field("Fast writing", "Guesses words ahead and checks them. Takes effect at the next load.", pick("draft")),
    field("Compress the conversation", [
      "Takes less memory for a long conversation, may cost a little quality. Takes effect at the next load.",
      state.llm_here?.cannot_compress && l.compress_bits !== 0 ? h("span", { class: "state-line warn" }, "The loaded model can't do this: it runs without.") : null],
    pick("compress_bits")),
    field("Memory for text already read", "So that it needn't read the same text twice. Takes effect at the next load.", pick("cache_gb")),
    field("Fast reading starts at", "Shorter new text is read the usual way. Takes effect at the next load.", pick("fast_reading_from")),
    field("All of these", changed.length ? "Puts every setting under Advanced back." : "They are all at their usual values.",
      h("button", { class: "btn sm ghost usual-values", disabled: !changed.length, onClick: back }, "Back to the usual values")));
}

let cache = { dir: null, info: null };  // the last scan, so the polled redraws don't scan again
const forget = () => { cache = { dir: null, info: null }; };

const lastTwo = (path) => path.split("/").filter(Boolean).slice(-2).join("/");

function thisMac(state, save, rerender) {
  const l = state.settings.llm || {};
  const here = state.llm_here || {};
  const dir = l.models_dir || "";
  const list = h("div", { class: "model-list" }, h("div", { class: "empty" }, "Looking for models…"));
  const points = (p, m) => !!m && (p === m || p.endsWith(m.replace(/^~/, "")));
  const same = (p) => points(p, l.model);
  const loadedModel = here.model || l.model;  // the one really in memory, whichever card is chosen now
  const isLoaded = (m) => !!here.loaded && (points(m.path, loadedModel) || m.name === loadedModel);

  const other = h("p", { class: "opt-note", hidden: true }, "The model you chose is used at the next load.");
  const button = () => h("button", {
    class: "btn sm model-load" + (here.loaded ? " outline" : " primary"),
    disabled: here.loading || here.engine === false || (here.loaded && state.mac_driver?.running),
    onClick: async (ev) => {
      ev.stopPropagation();
      try {
        if (here.loaded) { await api.driverUnload(); toast("Language model unloaded"); }
        else { await api.driverLoad(); toast("Loading the language model…"); }
      } catch (err) { toast(err.message, true); }
    },
  }, here.loaded ? "Unload" : here.loading ? "Loading…" : "Load now");

  function card(m) {
    const on = same(m.path), ok = !m.why;
    const choose = () => ok && !on && save("llm", "model", m.path).then((saved) => saved && toast(`Language model: ${m.name}`));
    return withOptions(h("div", { class: "model" + (on ? " on" : "") + (ok || on ? "" : " unusable"), ...keyed(on, choose, ok || on), title: m.path,
      onClick: choose },
      h("span", { class: "model-radio" }),
      h("span", { class: "model-body" },
        h("span", { class: "model-name" }, m.name),
        h("span", { class: "model-tags" },
          m.size_gb ? h("span", { class: "tag" }, `${m.size_gb} GB`) : null,
          isLoaded(m) ? h("span", { class: "tag pass dot" }, "loaded") : null),
        ok ? null : h("span", { class: "model-note" }, m.why))), (here.loaded ? isLoaded(m) : on) ? button() : null);
  }

  function fill(info) {
    const hide = hiding(state);
    const models = info.models.filter((m) => !hide || !m.why || same(m.path) || isLoaded(m));
    if (here.loaded && !info.models.some(isLoaded))  // loaded from elsewhere: shown, so that it can be unloaded
      models.unshift({ path: loadedModel, name: lastTwo(loadedModel), why: "It isn't in this folder." });
    if (l.model && !info.models.some((m) => same(m.path)))  // the chosen one is elsewhere, or gone: shown, never offered
      models.unshift({ path: l.model, name: lastTwo(l.model), why: "It isn't in this folder." });
    const none = info.models.length ? [] : [h("div", { class: "empty" },
      info.found === false ? "This folder isn't there (moved, or on a drive that isn't connected)." : "No language model found in this folder.")];
    list.replaceChildren(...none, ...models.map(card));
    other.hidden = !here.loaded || models.some((m) => same(m.path) && isLoaded(m));
  }

  const scan = () => api.driverModels().then((info) => { cache = { dir, info }; fill(info); })
    .catch((err) => list.replaceChildren(h("div", { class: "state-line err" }, err.message)));
  if (cache.dir === dir) fill(cache.info); else scan();

  const takes = here.memory_gb ? ` It takes about ${here.memory_gb} GB of memory.` : "";
  const now = here.problem ? h("div", { class: "state-line err" }, here.problem)
    : here.loading ? h("div", { class: "state-line warn" }, "Loading…")
      : here.loaded ? h("div", { class: "state-line pass" }, `Loaded.${takes}`)
        : h("div", { class: "state-line" }, here.memory_gb ? `Not loaded. Loaded, it takes about ${here.memory_gb} GB of memory.` : "Not loaded.");

  return group("This Mac",
    here.engine === false ? h("div", { class: "state-line err" },
      `The engine that runs these models isn't copied into ${NAME} yet, so mac-driver can't run without it.`) : null,
    h("div", { class: "field stack" },
      h("div", { class: "folder-row" },
        h("span", { class: "code", title: dir }, dir),
        h("button", { class: "btn outline sm", onClick: async () => {
          try { forget(); await api.driverPickModelsDir(); rerender(); } catch (err) { toast(err.message, true); }
        } }, "Choose…"),
        h("button", { class: "btn ghost sm", onClick: () => { forget(); scan(); } }, "Rescan"))),
    list,
    now,
    other,
    hideSwitch(state, save),
    field("Unload when idle", "Free its memory after a while unused. The next use then waits while it loads again.",
      idleSelect(l.unload_after_minutes ?? 30, (v) => save("llm", "unload_after_minutes", v))),
    field("Fast reading", "Reads new text much faster on an M5, may cost a little quality. Takes effect at the next load.",
      toggle(l.fast_reading !== false, (v) => save("llm", "fast_reading", v))),
    h("p", { class: "opt-note", style: "margin: 12px 0 2px" }, "mac-driver uses this one. Other programs' LLM calls don't: they go through Wbridge. ",
      h("button", { class: "btn sm ghost", onClick: () => { location.hash = "llm/overview"; } }, "Open LLM")));
}

// --- the model server's LLM ---

function serverLlm(hub, state, save, rerender) {
  if (!hub.settings.server_url) {
    return group(`${BACKEND.server}'s LLM`, h("p", { class: "opt-note" }, "Its address isn't set: Hub → Model server."));
  }
  const box = h("div", { "aria-live": "polite" }, h("div", { class: "state-line" }, `Asking ${BACKEND.server}…`));
  let seen = "";
  live(box, api.server, (pc) => {
    const now = JSON.stringify([pc.modes, engineFor(pc, "llm"), pc.queue]);
    if (now !== seen && !box.querySelector(".model-options:not([hidden])")) {  // rebuilt only when it changed (focus kept), never
      seen = now; box.replaceChildren(...llmRows(pc, state, save, rerender));  // under an open ⚙︎ (its edits kept; redrawn once closed)
    }
  }, (msg) => { seen = ""; box.replaceChildren(h("div", { class: "state-line err" }, msg)); });
  return group(`${BACKEND.server}'s LLM`, box);
}

function llmRows(pc, state, save, rerender) {
  const e = engineFor(pc, "llm");  // by its role, as the model server's status says it
  const modes = e && pc.modes?.[e.name];
  const card = pc.queue?.["0"] || {};
  const [word, tone] = serverWords(e, pc.queue);
  const model = e?.model || pc.llm_model;
  const rows = [h("div", { class: "state-line " + tone }, `The LLM${model ? ` (${model})` : ""}: ${word}${modes ? `, in ${cap(modes.mode)}` : ""}`)];
  const holding = (card.holding || []).filter((n) => n !== e?.name);
  if (holding.length) rows.push(h("div", { class: "state-line warn" }, `The GPU is with ${holding.join(" and ")} now; the LLM gets it back when they're done.`));
  if (card.waiting?.length) rows.push(h("div", { class: "state-line" }, `${card.waiting.length} call${card.waiting.length > 1 ? "s" : ""} waiting for the GPU.`));
  if (card.pinned) rows.push(h("div", { class: "state-line" }, `Kept on the GPU: ${card.pinned}.`));
  const out = [h("div", { class: "field" }, h("div", { class: "field-label" }, "Now", ...rows))];
  // its model choices (its modes) as cards, with their options (the ⚙︎: its own effort levels and values, from its API)
  out.push(h("div", { class: "field stack" }, h("div", { class: "field-label" }, "Model",  // its cards under it, full width
    h("span", { class: "field-desc" }, [modes?.next ? `Changes to ${cap(modes.next)} when it is next idle (never mid-answer).` : "",
      modes?.problem || ""].filter(Boolean).join(" ") || `What ${BACKEND.server} runs, as it says.`)),
  h("div", { class: "model-list" }, ...serverCards(pc, "llm", { state, save, redraw: rerender }))));
  const pinned = Boolean(e) && card.pinned === e.name;
  const reserved = card.reserved_until;  // null, 0 (until let go) or its end (seconds since 1970)
  out.push(field("GPU", reserved != null ? `Kept free for your other work ${reserved === 0 ? "until you let it go" : `until ${clock(reserved)}`}: ${BACKEND.server}'s GPU calls go to the next backend meanwhile.`
    : pinned ? "Kept on the GPU: read-aloud waits until you let it go."
      : `${BACKEND.server} shares its GPU: calls wait by their caller's class (Hub → Who can use it), then in order.`,
    h("div", { class: "ctl-row" },
      h("button", { class: "btn sm ghost", disabled: !e || (!pinned && e.state !== "ready"), onClick: async () => {
        try { await api.serverPin(pinned ? null : e.name); toast(pinned ? "Let go: the GPU is shared again" : "Kept on the GPU"); } catch (err) { toast(err.message, true); }
      } }, pinned ? "Let go" : "Keep on the GPU"),
      h("button", { class: "btn sm ghost", disabled: !e || !["ready", "unloaded"].includes(e.state) || pinned, onClick: async () => {
        try { await api.serverFree(e.name); toast("The LLM is off the GPU: only its next call starts it again"); } catch (err) { toast(err.message, true); }
      } }, "Unload now"))));
  out.push(field("Keep the GPU free", reserved != null ? "Nothing loads on it now; calls that were running finished first."
    : "For your other work: everything on it stops once its running calls end, and nothing loads until you let it go.",
  h("div", { class: "ctl-row" }, ...(reserved != null
    ? [h("button", { class: "btn sm", onClick: () => reserve(null, "The GPU is shared again") }, "Let it go")]
    : [h("button", { class: "btn sm ghost", onClick: () => reserve(3600, "The GPU is kept free for an hour") }, "For an hour"),
      h("button", { class: "btn sm ghost", onClick: () => reserve(true, "The GPU is kept free until you let it go") }, "Until I let go")]))));
  const after = card.free_after_s ?? 60;
  out.push(field("Empty the GPU when idle", after < 0 ? "Never: what is loaded stays until another model needs the room."
    : `After ${after === 0 ? "each call" : `${words(after)} with no call`}, everything on it stops; the next call starts it again${pc.queue?.["0"]?.expect_s?.[e?.name]?.ready ? ` (about ${Math.round(pc.queue["0"].expect_s[e.name].ready)} s for the LLM)` : ""}.`,
  select(String(after), withNow(after, IDLE_CHOICES), async (v) => {
    try { await api.serverFreeAfter(Number(v)); toast("Saved"); } catch (err) { toast(err.message, true); }
  })));
  return out;
}

const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const IDLE_CHOICES = [["0", "At once"], ["60", "After 1 minute"], ["300", "After 5 minutes"], ["900", "After 15 minutes"], ["-1", "Never"]];
const withNow = (now, list) => (list.some(([v]) => Number(v) === now) ? list : [...list, [String(now), `After ${words(now)}`]]);
const words = (s) => (s % 60 === 0 && s >= 60 ? `${s / 60} minute${s === 60 ? "" : "s"}` : `${s} s`);
const clock = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

async function reserve(seconds, said) {
  try { await api.serverReserve(seconds); toast(said); } catch (err) { toast(err.message, true); }
}
