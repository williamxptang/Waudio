// The route line (css/hub.css): a service's backends as stations in the order calls go; the first filled (where calls
// go now), the next hollow (where a call goes if the one before fails), each with its health in one plain word.
// stops: [{name, model?, word, tone}]; fallback false: the line after the first is dashed and the rest faded.
import { h } from "../ui.js";

export function routeLine(stops, { fallback = true, label = "" } = {}) {
  if (!stops.length) return h("div", { class: "route-empty" }, "No backend set: calls are refused until one is chosen.");
  return h("div", { class: "route" + (fallback ? "" : " no-fallback"), role: "list", "aria-label": label },
    stops.map((s, i) => h("div", {
      class: `route-stop ${s.tone || ""}`, role: "listitem",
      title: i === 0 ? "Calls go here first" : fallback ? "Used if the one before fails" : "Not used: fallback is off",
    },
      h("span", { class: "route-pip" }),
      h("span", { class: "route-name" }, s.name),
      s.model ? h("span", { class: "route-model" }, s.model) : null,
      h("span", { class: "route-word" }, s.word))));
}
