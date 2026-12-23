// Model → LLM: the model server's own LLM (its state, its mode cards, keep it on the GPU or unload it, keep the GPU free,
// empty it when idle). Programs' LLM calls go through Wbridge instead: the LLM section (panes/llm.js).
import { api } from "../../api.js";
import { select } from "../../components/controls.js";
import { BACKEND, serverWords } from "../../hub.js";
import { live } from "../../live.js";
import { field, group, h, toast } from "../../ui.js";
import { engineFor, serverCards } from "./choices.js";

export const id = "llm";
export const title = "LLM";
export const note = "The model server's own LLM: what it runs, and its GPU.";
export const slice = (s) => {
  const hub = s.hub || {};
  return hub.on ? [hub.settings.server_url, hub.settings.server_name, JSON.stringify(hub.server_models?.llm || {}),
    Object.fromEntries(Object.entries(hub.backends || {}).map(([n, b]) => [n, b.state]))] : ["off"];
};

export function render(state, { save, rerender }) {
  const hub = state.hub;
  const through = h("p", { class: "opt-note" }, "Programs' LLM calls don't use this one: they go through Wbridge. ",
    h("button", { class: "btn sm ghost", onClick: () => { location.hash = "llm/overview"; } }, "Open LLM"));
  const body = !hub?.on ? group("LLM", h("p", { class: "opt-note" }, "The hub is off, so the model server can't be reached from here. Hub → Overview says why."))
    : serverLlm(hub, state, save, rerender);
  return [body, through];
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
