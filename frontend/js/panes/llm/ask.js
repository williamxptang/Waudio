// LLM → Overview's folded "Ask a question": one short question through the hub, as any program would ask it.
import { api } from "../../api.js";
import { BACKEND } from "../../hub.js";
import { fold, h } from "../../ui.js";

let tried = null;  // the last question's answer (kept across redraws)
let asking = false;  // a question on its way (its answer shows even if the page was redrawn meanwhile)
let question = "";  // the question asked last: it stays with its answer
let profileAsked = "";  // the model asked last
let view = null;  // the fold as last drawn: {out, go}

export function askFold(hub) {
  if (!hub.on) {
    return fold("llm-ask", "Ask a question", h("div", { class: "field" }, h("div", { class: "state-line warn" }, "The hub is off, so a question can't be asked through it. Hub → Overview says why.")));
  }
  const profile = h("input", { class: "input", value: profileAsked, placeholder: "default", "aria-label": "The model to ask", maxlength: 64, size: 14 });
  const q = h("textarea", { class: "textarea", rows: 2, placeholder: "In one sentence, what is a hub?", "aria-label": "A short question" }, question);
  q.addEventListener("input", () => { question = q.value; });  // typed, not yet asked: kept across a redraw
  profile.addEventListener("input", () => { profileAsked = profile.value.trim(); });
  const out = h("div", { "aria-live": "polite" }, answer());
  const go = h("button", { class: "btn sm primary", disabled: asking, onClick: async () => {
    asking = true; question = q.value; profileAsked = profile.value.trim(); go.disabled = true; go.textContent = "Asking…";
    try { tried = await api.hubLlmTest(profileAsked || "default", q.value); }
    catch (err) { tried = { error: err.message }; }
    asking = false;
    view.out.replaceChildren(...[answer()].filter(Boolean));  // the fold as it is now (redrawn meanwhile?): nothing else is
    view.go.disabled = false; view.go.textContent = "Ask";
  } }, asking ? "Asking…" : "Ask");
  view = { out, go };
  return fold("llm-ask", "Ask a question", h("div", { class: "field" }, h("div", { class: "field-label" }, "A short question",
    h("span", { class: "field-desc" }, "Asked through the hub, as any program would: it goes to Wbridge, which answers with the model you name (blank: its default). It shows in History → Calls as this app's."),
    q, out), h("div", { class: "field-ctl ctl-stack" }, profile, go)));
}

const answer = () => (tried ? (tried.error ? h("div", { class: "state-line err" }, tried.error) : shown(tried)) : null);

function shown(r) {
  const who = BACKEND[(r.backend || "").split(":")[0]] || r.backend;
  return h("div", {}, h("div", { class: "answer" }, r.text),
    h("div", { class: "answer-meta" }, `${who} answered in ${(r.ms / 1000).toFixed(1)} s`));
}
