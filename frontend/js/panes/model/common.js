// Shared by the Model pane's pages: idle unload, "Hide models this Mac can't run", and "Where it runs" (the hub's
// route for this kind of model: this Mac or the model server, and what happens when the model server fails).
import { api } from "../../api.js";
import { segmented, select, toggle } from "../../components/controls.js";
import { routeLine } from "../../components/route.js";
import { BACKEND, health } from "../../hub.js";
import { live } from "../../live.js";
import { field, group, h, toast } from "../../ui.js";
import { engineFor, serverCards } from "./choices.js";

// "Unload when idle" (minutes; 0 = never). A value set by hand in config.toml is kept as a choice.
const IDLE = [[0, "Never"], [1, "After 1 min"], [2, "After 2 min"], [5, "After 5 min"], [10, "After 10 min"], [15, "After 15 min"],
  [30, "After 30 min"], [60, "After 1 hour"], [180, "After 3 hours"]];
const idleChoices = (now) => (IDLE.some(([m]) => m === now) ? IDLE : [...IDLE, [now, `After ${now} min`]].sort((a, b) => a[0] - b[0]))
  .map(([m, label]) => [String(m), label]);

export const idleSelect = (now, onChange) => select(String(now), idleChoices(now), (v) => onChange(Number(v)));

// "Hide models this Mac can't run": one switch ([ui] hide_unusable, on by default) shown on every Model
// page; flipping it on one page flips it on all. The model in use always shows.
export const hiding = (state) => state.settings.ui?.hide_unusable !== false;

export function hideSwitch(state, save) {
  return field("Hide models this Mac can't run", hiding(state)
    ? "On — only models that run here are listed, on every Model page (the one in use always shows)."
    : "Off — every model in the folder is listed; the ones this Mac can't run are greyed out with the reason.",
    toggle(hiding(state), (v) => save("ui", "hide_unusable", v)));
}

// The part of the state "Where it runs" shows (a page re-renders when it changes): the route, fallback, the model server's address
// and each backend's health word.
export const routeSlice = (s, service) => {
  const hub = s.hub || {};
  const options = JSON.stringify(s.settings.hub?.model_options || {});  // a model's ⚙︎ options kept: redrawn with them
  if (!hub.on) return ["off", options];
  return [hub.settings[service], hub.settings.fallback, hub.settings.server_url, hub.settings.server_name, options, JSON.stringify(hub.server_models || {}),
    Object.fromEntries(Object.entries(hub.backends || {}).map(([n, b]) => [n, b.state]))];  // words only: no ticking redraws
};

// The route as stations: [{name, word, tone}]
export const stops = (hub, route) => route.map((b) => {
  const [backend, model] = b.includes(":") ? [b.slice(0, b.indexOf(":")), b.slice(b.indexOf(":") + 1)] : [b, ""];
  const [word, tone] = health(hub.backends?.[backend]);
  return { name: BACKEND[backend] || backend, model, word, tone };
});

// The model server's address and a connection test: the same row on every Model page (the address is changed in Hub → Model server)
let tested = null;  // {url, ok, text}: the last test, kept across redraws and pages
export function serverRow(url) {
  const said = (t) => h("div", { class: `state-line ${t.ok ? "pass" : "err"}` }, t.text);
  const result = h("div", { "aria-live": "polite" }, tested?.url === url ? said(tested) : null);
  const test = h("button", { class: "btn sm ghost", onClick: async () => {
    test.disabled = true; test.textContent = "Testing…";
    try { const r = await api.hubTest(url); tested = { url, ok: r.ok, text: r.message }; }
    catch (e) { tested = { url, ok: false, text: e.message }; }
    test.disabled = false; test.textContent = "Test connection";
    result.replaceChildren(said(tested));
  } }, "Test connection");
  return h("div", { class: "field" }, h("div", { class: "field-label" }, BACKEND.server,
    h("span", { class: "field-desc" }, h("code", { class: "code" }, url), " (change it in Hub → Model server)"), result),
  h("div", { class: "field-ctl" }, test));
}

// Model → ASR / TTS / OCR: where this kind of model runs. "Local" (this Mac) = ["mac"]; "The model server" = ["server", "mac"]
// (falls back to the local model) or ["server"] (shows an error): the hub's [hub] asr / tts / ocr.
export function whereItRuns(service, state, save, rerender) {
  const hub = state.hub;
  if (!hub?.on) {
    return group("Where it runs", h("div", { class: "field" }, h("div", { class: "field-label" }, "Local only",
      h("span", { class: "field-desc" }, `${hub?.problem || "The hub is off"}, so everything runs on this Mac. Hub → Overview has more.`))));
  }
  const route = hub.settings[service] || ["mac"];
  const onModelServer = route[0] === "server";
  const hasModelServer = Boolean(hub.settings.server_url);
  const fallsBack = onModelServer && route.includes("mac");
  const set = (list) => save("hub", service, list);
  const runOn = segmented(onModelServer ? "server" : "mac", [["mac", BACKEND.mac], ["server", BACKEND.server]], (v) => {
    if (v === "server" && !hasModelServer) { toast(`Set ${BACKEND.server}'s address first: Hub → Model server`, true); return rerender(); }  // the switch back
    set(v === "server" ? ["server", "mac"] : ["mac"]);
  });
  const rows = [
    field("Run on", hasModelServer ? `${BACKEND.server} runs on your network; the local models stay here too.`
      : `${BACKEND.server} needs its address first: Hub → Model server.`, runOn),
  ];
  if (onModelServer) {
    rows.push(field(`If ${BACKEND.server} fails`, fallsBack
      ? (hub.settings.fallback ? "The local model answers instead, before anything has been said back."
        : "The local model would answer instead, but fallback is off for every service (Hub → Model server, When something fails or is busy).")
      : "You see what went wrong, and nothing answers in its place.",
    segmented(fallsBack ? "mac" : "error", [["mac", "Use the local model"], ["error", "Show an error"]],
      (v) => set(v === "mac" ? ["server", "mac"] : ["server"]))));
  }
  rows.push(h("div", { class: "field" }, h("div", { class: "field-label" }, "Calls go",
    routeLine(stops(hub, route), { fallback: hub.settings.fallback, label: `Where ${service} calls go` }))));
  if (hasModelServer) rows.push(serverRow(hub.settings.server_url));
  if (onModelServer && hasModelServer) {  // its models as its API says them (each engine by its role), never a list here
    const box = h("div", { class: "model-list", "aria-live": "polite" }, h("div", { class: "state-line" }, `Asking ${BACKEND.server}…`));
    let seen = "";
    live(box, api.server, (pc) => {
      const now = JSON.stringify([pc.modes, engineFor(pc, service), pc.queue?.["0"]?.switching]);
      if (now !== seen && !box.querySelector(".model-options:not([hidden])")) {  // focus kept; never under an open ⚙︎
        seen = now; box.replaceChildren(...serverCards(pc, service, { state, save, redraw: rerender }));
      }
    }, (msg) => { seen = ""; box.replaceChildren(h("div", { class: "state-line err" }, msg)); });
    rows.push(h("div", { class: "field stack" }, h("div", { class: "field-label" }, `Model on ${BACKEND.server}`,  // its cards under it, full width
      h("span", { class: "field-desc" }, `What ${BACKEND.server} runs for this, as it says. Where it offers a choice, pick one: it changes when it is next idle.`)), box));
  }
  return group("Where it runs", ...rows);
}
