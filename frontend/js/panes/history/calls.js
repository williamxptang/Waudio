// History → Calls: today's calls through the hub by program, and the newest ones. Asked only while this tab is open, and
// drawn again only when something changed. What was said, read or asked is never kept.
import { api } from "../../api.js";
import { BACKEND, SERVICE } from "../../hub.js";
import { live } from "../../live.js";
import { group, h } from "../../ui.js";

let last = null;  // what was drawn (a redraw shows it at once, never "Looking…" again)

export function calls(state) {
  if (!state.hub?.on) {
    last = null;
    return group("Calls", h("div", { class: "field" }, h("div", { class: "state-line warn" }, "The hub is off, so no program's calls go through it. Hub → Overview says why.")));
  }
  const today = h("div", {}, h("div", { class: "empty" }, "Looking…"));
  const newest = h("div", {});
  let seen = "";
  const draw = ([usage, list]) => {
    const rows = Object.entries(usage).sort((a, b) => (b[1].calls || 0) - (a[1].calls || 0));
    today.replaceChildren(rows.length ? h("table", { class: "facts" },
      h("tr", {}, h("th", {}, "Who"), h("th", { class: "num" }, "Calls"), h("th", { class: "num" }, "Failed"), h("th", { class: "num" }, "Refused"), h("th", { class: "num" }, "Tokens in / out")),
      rows.map(([who, u]) => h("tr", {}, h("td", {}, who), h("td", { class: "num" }, u.calls || 0), h("td", { class: "num" }, u.errors || 0),
        h("td", { class: "num" }, u.refused || 0), h("td", { class: "num" }, `${u.tokens_in || 0} / ${u.tokens_out || 0}`))))
      : h("div", { class: "empty" }, "No calls today yet."));
    newest.replaceChildren(list.length ? h("table", { class: "facts" },
      h("tr", {}, h("th", {}, "When"), h("th", {}, "Who"), h("th", {}, "What"), h("th", {}, "Answered by"), h("th", {}, "Result"), h("th", { class: "num" }, "Time")),
      list.map((c) => h("tr", {}, h("td", {}, (c.t || "").slice(11, 19)), h("td", {}, c.caller), h("td", {}, SERVICE[c.service] || c.service),
        h("td", {}, BACKEND[(c.backend || "").split(":")[0]] || c.backend || "nobody"), h("td", {}, result(c.status)), h("td", { class: "num" }, c.ms != null ? `${(c.ms / 1000).toFixed(1)} s` : ""))))
      : h("div", { class: "empty" }, "No calls yet."));
  };
  if (last) draw(last);
  live(today, async () => {
    const [hub, log] = [await api.hub(), await api.hubCalls(15)];
    return [hub.usage || {}, (log.calls || []).filter((c) => c.service !== "catalog" && c.service !== "status")];
  }, (data) => {
    const now = JSON.stringify(data);
    if (now === seen) return;
    seen = now;
    draw(last = data);
  }, (msg) => { seen = ""; today.replaceChildren(h("div", { class: "state-line err" }, msg)); }, 5000);
  return group("Calls", h("div", { class: "field" }, h("div", { class: "field-label" }, "Today",
    h("span", { class: "field-desc" }, "Every program that called the hub, this app included. What was said, read or asked is never kept."), today)),
  h("div", { class: "field" }, h("div", { class: "field-label" }, "Newest", newest)));
}

function result(status) {
  if (status === 200) return "Answered";
  if (status === 499) return "Caller left";
  if (status === 401 || status === 403) return "Refused";
  if (status === 429) return "Over its cap";
  if (status === 503) return "Busy";
  if (status === 400 || status === 404) return "Asked wrongly";
  return status ? "Failed" : "";
}
