// Wbridge's optional key (LLM → Settings → Advanced): the hub's own, so it is there whatever Wbridge is doing.
import { api } from "../../api.js";
import { ask, h, toast } from "../../ui.js";

export function keyField(hub) {
  const line = h("span", { class: "field-desc" }, "Looking in the keychain…");
  let now = hub;
  const look = (hubNow) => {
    now = hubNow;
    if (!now.on) { line.textContent = "The hub is off, so no call uses it now (Hub → Overview says why). It goes into this Mac's keychain, never into a file."; return; }
    api.hub().then((full) => { line.textContent = full.wbridge_key ? "Saved in this Mac's keychain, never shown again. A new key replaces it."
      : "Not saved, and not needed unless a program, a plugin or the Overview tab's question asks the LLM through the hub. It is the one in Wbridge's token.txt; it goes into this Mac's keychain, never into a file."; }).catch(() => { line.textContent = ""; });
  };
  look(hub);
  const key = h("input", { class: "input code", type: "password", autocomplete: "off", "aria-label": "Wbridge key", placeholder: "Wbridge's own key" });
  const el = h("div", { class: "field" }, h("div", { class: "field-label" }, "Wbridge key (optional)", line),
    h("div", { class: "field-ctl ctl-stack" }, key, h("div", { class: "ctl-row" },
      h("button", { class: "btn sm", "aria-label": "Save the Wbridge key", onClick: async () => {
        if (!key.value.trim()) return toast("Paste the key first", true);
        try { await api.wbridgeKey(key.value); toast("Wbridge key saved"); key.value = ""; look(now); } catch (e) { toast(e.message, true); }
      } }, "Save key"),
      h("button", { class: "btn sm ghost", "aria-label": "Remove the Wbridge key", onClick: async () => {
        if (!(await ask("Remove Wbridge's key?", "Programs can't reach Wbridge through the hub until a key is saved again.", "Remove key"))) return;
        try { await api.wbridgeKey(""); toast("Wbridge key removed"); look(now); } catch (e) { toast(e.message, true); }
      } }, "Remove key"))));
  el.look = look;  // the hub went on or off, or its key changed: the line follows
  return el;
}
