// System → Hub, in three tabs (panes/hub/): Overview (on / off, what needs you, the port), Model server (its addresses, its
// certificate, the search key, what happens when something fails) and Who can use it (the token rule, who is allowed,
// one-hour passes). The tab open is named in the URL (#hub/server);
// a link to the page alone opens Overview, where what needs you is. All three are drawn and two
// hidden, so a switch of tab loses nothing typed. The routes themselves are on the Model pages; the LLM goes to Wbridge.
import { api } from "../api.js";
import { h, header } from "../ui.js";
import { NAME } from "../name.js";
import { overview } from "./hub/overview.js";
import { serverTab } from "./hub/server.js";
import { accessTab, forgetToken } from "./hub/access.js";

export const id = "hub";
export const title = "Hub";
export const iconName = "hub";
export const slice = (s) => {
  const hub = s.hub || {};
  return hub.on ? [(hub.attention || []).map((i) => i.key), hub.settings.server_url, hub.settings.server_name, hub.settings.server_cert_sha256, hub.settings.tokens,
    hub.settings.server_away, hub.backends?.server?.state, hub.backends?.server?.detail,
    hub.settings.port, hub.settings.on, hub.settings.wait_s,
    hub.settings.fallback, hub.settings.max_hops, hub.settings.cooldown_s, hub.settings.timeout_s] : ["off", hub.problem, s.settings.hub];  // problems by key: their text ticks
};

const TABS = [["overview", "Overview"], ["server", "Model server"], ["access", "Who can use it"]];

let asked = 0;
// the callers, passes and keys, which the page's state doesn't carry; an older answer that comes late is never used
function hubNow() {
  const mine = ++asked;
  return api.hub().then((full) => {
    if (!full.on) throw new Error("The hub is off.");  // it stopped meanwhile: not "nobody is allowed"
    return mine === asked ? full : new Promise(() => {});
  });
}

// leaving the pane: a token shown once is gone for good (main.js calls left() when another pane is shown)
export function left() { forgetToken(); }

export function render(state, { save, rerender }) {
  const named = location.hash.split("/")[1];  // #hub/<tab>
  const active = TABS.some(([k]) => k === named) ? named : "overview";
  if (active !== "access") forgetToken();
  const full = state.hub?.on ? hubNow() : null;
  const open = (k) => {
    history.replaceState(null, "", location.search + `#hub/${k}`);
    if (k !== "access") forgetToken();
    for (const b of buttons) {
      const on = b.dataset.tab === k;
      b.className = `btn sm ${on ? "primary" : "ghost"}`;
      b.setAttribute("aria-selected", String(on));
    }
    for (const p of panels) p.hidden = p.dataset.panel !== k;
  };
  const buttons = TABS.map(([k, label]) => h("button", { class: `btn sm ${active === k ? "primary" : "ghost"}`, role: "tab",
    "data-tab": k, "aria-selected": String(active === k), onClick: () => open(k) }, label));
  const body = { overview: overview(state, full, { save, open }), server: serverTab(state, full, { save, rerender }),
    access: accessTab(state, full, { save, rerender, open }) };
  const panels = TABS.map(([k, label]) => h("div", { role: "tabpanel", "data-panel": k, "aria-label": label, hidden: active !== k }, body[k]));
  return h("div", {}, ...header("Hub", null, `Lets other programs and plugins use ${NAME}'s models.`),
    h("div", { class: "field" }, h("div", { class: "ctl-row llm-tabs", role: "tablist", "aria-label": "Hub sections" }, buttons)), ...panels);
}
