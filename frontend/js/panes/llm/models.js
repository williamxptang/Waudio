// LLM → Models: the models programs ask for (GET/PUT /admin/models), and the aliases it accepts. A model is a name and the
// services Wbridge tries in order, written service:model (or backend:* for whatever that server runs). route.json's are editable;
// a built-in one is shown with its source and can be replaced (edited and saved) but not removed. Aliases are Wbridge's, read-only.
import { api } from "../../api.js";
import { h } from "../../ui.js";
import { editor, isMap, split, text } from "./edit.js";

export function models(st, box, refresh) {
  const m = st.models || {};
  const all = isMap(m.models) ? m.models : {};
  const items = Object.entries(all).filter(([, x]) => isMap(x)).map(([name, x]) => ({
    name, tries: (Array.isArray(x.tries) ? x.tries : []).join(", "), label: text(x.label), help: text(x.help), _orig: x,
    _fixed: x.source === "built-in",
    _note: x.source === "built-in" ? "Built in: edit it and save to replace it (it can't be removed)." : `${text(x.source, "source unknown")}.` }));
  const aliases = isMap(m.aliases) ? Object.entries(m.aliases).map(([a, to]) => `${a} → ${String(to)}`) : [];
  return [m.route_json_error ? h("div", { class: "state-line err" }, m.route_json_error) : null,
    editor(box, { title: "Models", key: "models", noun: "model", kind: "model",
      desc: "A model is a name programs ask for; Wbridge tries its services in order, written service:model (for example alpha:some-model, beta:*).",
      items, columns: [["name", "Name"], ["tries", "Services in order, service:model, separated by commas", true], ["label", "Label"], ["help", "Help", true]],
      blank: { name: "", tries: "", label: "", help: "" },
      save: (list, rows) => {
        const names = list.map((x) => x.name);
        if (names.some((n, i) => n && names.indexOf(n) !== i)) return Promise.resolve({ ok: false, message: "A model name is used twice." });
        const out = {};
        list.forEach((x, i) => {
          const was = rows[i]._item?._orig || {};
          const one = { ...was, tries: split(x.tries) };  // (what the page doesn't edit, the params and the source, goes back as it was)
          if (!one.params) one.params = {};
          for (const k of ["label", "help"]) { if (x[k]) one[k] = x[k]; else delete one[k]; }
          out[x.name] = one;
        });
        return api.wbridgeModels(out);
      }, saved: refresh }),
    aliases.length ? h("div", { class: "field stack", "data-aliases": "1" }, h("div", { class: "field-label" }, "Aliases",
      h("span", { class: "field-desc" }, "Other names Wbridge accepts for a model (they are not listed to programs). Read-only here.")),
    ...aliases.map((t) => h("div", { class: "wb-row alias" }, h("div", { class: "opt-note" }, t)))) : null];
}
