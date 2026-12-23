// LLM → Programs: each program Wbridge knows by a name (GET/PUT /admin/callers), with its label and help. The one that has
// no `choices` (the template every other program gets) is shown as that and nothing to edit; a program with choices gets one row per
// choice, every field of it editable, saved back as the GET's own body with that program's choices replaced (read-only fields are
// ignored by Wbridge). Wbridge's refusal of a choice that would not work is shown next to the choices.
import { api } from "../../api.js";
import { h } from "../../ui.js";
import { editor, isMap, text } from "./edit.js";

const FIELDS = ["gm", "aux", "gm_effort", "aux_effort", "gm_fallback", "aux_fallback", "length", "label", "help"];  // as Wbridge names them
const LENGTHS = ["dynamic", "short", "long", "none"];  // `length` is one of these words (a string, never a number)
const plain = (v) => ["string", "number", "boolean"].includes(typeof v);

// A field this page doesn't know is not drawn: it goes back as Wbridge sent it (the choice's own copy, `_orig`), with its own JSON type.
function choices(name, c, st, box, refresh, latest) {
  const mine = isMap(c.choices) ? c.choices : {};
  const label = text(c.label, name);
  const items = Object.entries(mine).filter(([, x]) => isMap(x)).map(([n, x]) => ({
    ...Object.fromEntries(FIELDS.map((k) => [k, plain(x[k]) ? String(x[k]) : ""])), name: n, _orig: x, _fixed: x.source === "built-in",
    _note: x.source === "built-in" ? "Built in: edit it and save to replace it." : `${text(x.source, "source unknown")}.` }));
  const wide = ["help"];
  return editor(box, { title: "Choices", key: `choices:${name}`, noun: "choice", kind: "choice", saveLabel: "Save choices", saveAria: `Save ${label} choices`,
    desc: `${label}'s choices: each is a name the program picks, with the models for its main and helper calls.`,
    items, columns: [["name", "Choice name"], ...FIELDS.map((k) => [k, k, wide.includes(k), k === "length" ? LENGTHS : undefined])], blank: { name: "", length: "" },
    save: (list, rows) => {
      const out = {};
      const names = list.map((x) => x.name);
      if (names.some((n, i) => n && names.indexOf(n) !== i)) return Promise.resolve({ ok: false, message: "A choice name is used twice." });
      list.forEach((x, i) => {
        const one = { ...(rows[i]._item?._orig || {}) };
        delete one.source;
        for (const k of FIELDS) {
          if (x[k] === "") delete one[k];
          else if (String(one[k]) !== x[k]) one[k] = x[k];  // (a field left as it was keeps its own type)
        }
        out[x.name] = one;
      });
      // the GET's own body as it is now (another program's choices may have been saved since this editor was drawn), these replaced
      const body = JSON.parse(JSON.stringify(latest() ?? st.callers.callers));
      body[name] = { ...body[name], choices: out };
      return api.wbridgeCallers(body);
    }, saved: refresh });
}

export function programs(st, box, refresh, latest = () => null) {
  const all = isMap(st.callers?.callers) ? st.callers.callers : {};
  const out = [];
  for (const [name, c] of Object.entries(all)) {
    if (!isMap(c)) continue;
    out.push(h("div", { class: "field stack", "data-caller": name },
      h("div", { class: "field-label" }, text(c.label, name), h("span", { class: "field-desc" }, text(c.help))),
      c.route_json_error ? h("div", { class: "state-line err" }, String(c.route_json_error)) : null,
      isMap(c.choices) ? choices(name, c, st, box, refresh, latest)
        : h("div", { class: "opt-note" }, "No choices: every program that isn't named gets this one, as a template. Nothing to edit here.")));
  }
  return out.length ? out : [h("div", { class: "opt-note" }, "Wbridge listed no programs.")];
}
