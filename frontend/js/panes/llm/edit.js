// The LLM section's shared pieces: which tab is open, what is typed and not saved yet, and the row editor the Models, Programs and
// Services tabs use (backend/waudio/wbridge.py says what Wbridge sends). Everything Wbridge sends is drawn as text, never as markup.
import { h, toast } from "../../ui.js";

export const tabs = { active: "overview" };  // the tab open (the pane sets it from the URL)

// what is typed in a part and not saved yet, or was refused, by field: that part is not redrawn meanwhile (a value typed back
// to the saved one, or saved, no longer counts)
export const mark = (box, key, on) => {
  box._dirty ??= new Set();
  box._dirty[on ? "add" : "delete"](key);
  if (box._dirty.size) box.dataset.dirty = "1"; else delete box.dataset.dirty;
};

export const split = (text) => String(text || "").split(/[\s,]+/).filter(Boolean);
export const isMap = (x) => x && typeof x === "object" && !Array.isArray(x);
export const text = (v, fallback = "") => (typeof v === "string" && v ? v : fallback);  // a string Wbridge sent, else the fallback

// the row a refusal names, if it names one: "backends[2]" (the row's place), then the keyword this editor's rows are called by
// (`kind`: model "x" in Models, choice "x" in Choices; another keyword names another kind of row and is not looked at), else, for an
// editor with no kind (Services), a quoted name or (name)
const where = (rows, message, kind) => {
  const index = kind ? null : /\bbackends\[(\d+)\]/.exec(message);
  if (index && rows[Number(index[1])]) return rows[Number(index[1])];
  const named = (name) => rows.find((row) => row.querySelector('[data-key="name"]').value.trim() === name);
  if (kind) {
    for (const m of message.matchAll(new RegExp(`\\b${kind} "([^"]+)"`, "g"))) if (named(m[1])) return named(m[1]);
    return undefined;
  }
  return rows.find((row) => {
    const name = row.querySelector('[data-key="name"]').value.trim();
    return name && (message.includes(`"${name}"`) || message.includes(`(${name})`));
  });
};

// A list of rows saved back whole. o: {title, key (its mark in box), desc, items, readOnly (lines of text), columns [[key, label, wide?]],
// blank (a new row), save(list, rows) -> {ok, message?}, saved(), noun (for "Add …"), saveLabel, kind (what a refusal calls a row:
// "model", "choice"; none: any quoted name), a column's 4th item: the values it may take, drawn as a select}. An item with `_fixed` keeps its name and
// has no Remove (a built-in model); `_note` is a line under its row; `_item` is what it came from.
export function editor(box, o) {
  const { title, columns, items, readOnly = [], blank, save, saved } = o;
  const noun = o.noun || title.toLowerCase().replace(/s$/, "");
  const rows = h("div", { class: "route-edit" });
  let initial = "";
  const dirty = () => {
    const changed = JSON.stringify(collect()) !== initial;
    if (!changed) { note.hidden = true; for (const row of rows.children) row._msg.hidden = true; }  // typed back to what is saved
    mark(box, o.key || title, changed);
  };
  let saving = false;
  const note = h("div", { class: "state-line err", hidden: true });
  const addRow = (item) => {
    const msg = h("div", { class: "state-line err", hidden: true });
    const inputs = columns.map(([key, label, wide, choices]) => {
      if (!choices) return h("input", { class: "input", "aria-label": label, placeholder: label, "data-key": key,
        style: wide ? "flex:2" : "flex:1", value: item[key] ?? "", readonly: item._fixed && key === columns[0][0], onInput: dirty });
      const now = String(item[key] ?? "");  // a value that isn't one of these stays visible (and is sent as it is) until changed
      const pick = h("select", { class: "input", "aria-label": label, "data-key": key, style: "flex:1", onChange: dirty },
        ...["", ...choices, ...(now && !choices.includes(now) ? [now] : [])].map((v) => h("option", { value: v }, v || "(not set)")));
      pick.value = now;
      return pick;
    });
    const pinned = columns.some(([k]) => k === "url") && item.cert_sha256;
    const pinNote = h("div", { class: "opt-note", hidden: true }, "The old certificate pin stays: clear it if the new address has another certificate. ",
      h("button", { class: "btn sm ghost", onClick: () => { row._clearPin = true; pinNote.hidden = true; dirty(); } }, "Clear pin"));
    const host = (u) => { try { return new URL(u).host; } catch { return u; } };
    if (pinned) inputs.find((i) => i.dataset.key === "url").addEventListener("input", (e) => { pinNote.hidden = row._clearPin || host(e.target.value) === host(item.url); });
    const row = h("div", { class: "wb-row" }, h("div", { class: "route-edit-row" }, ...inputs,
      item._fixed ? null : h("button", { class: "btn sm ghost", "aria-label": `Remove ${noun} ${item[columns[0][0]] || ""}`.trim(), onClick: () => { row.remove(); dirty(); } }, "Remove")),
    item._note ? h("div", { class: "opt-note" }, item._note) : null, pinNote, msg);
    row._msg = msg;
    row._item = item;
    rows.append(row);
  };
  const collect = () => [...rows.children].map((row) => ({ ...Object.fromEntries(columns.map(([key]) => [key, row.querySelector(`[data-key="${key}"]`).value.trim()])), ...(row._clearPin ? { _pin: "cleared" } : {}) }));
  items.forEach(addRow);
  initial = JSON.stringify(collect());
  const go = async () => {
    if (saving) return;
    saving = true;
    note.hidden = true;
    for (const row of rows.children) row._msg.hidden = true;
    const sent = JSON.stringify(collect());
    try {
      const r = await save(collect(), [...rows.children]);
      if (r.ok) {
        initial = sent;
        mark(box, o.key || title, JSON.stringify(collect()) !== sent);  // (typed on meanwhile: still unsaved)
        toast(`${title} saved to Wbridge`); saved(); return;
      }
      const hit = where([...rows.children], r.message || "", o.kind);
      const there = hit ? hit._msg : note;  // Wbridge's own words, next to what was saved
      there.textContent = r.message || "Wbridge didn't take that"; there.hidden = false;
    } catch (e) { note.textContent = e.message; note.hidden = false; } finally { saving = false; }
    mark(box, o.key || title, true);  // not saved: the rows and the reason stay, whatever else is saved or changes
  };
  return h("div", { class: "field stack", "data-editor": o.key || title }, h("div", { class: "field-label" }, title, h("span", { class: "field-desc" }, o.desc)),
    ...readOnly.map((t) => h("div", { class: "wb-row builtin" }, h("div", { class: "opt-note" }, t))), rows, note,
    h("div", { class: "ctl-row" }, o.noAdd ? null : h("button", { class: "btn sm ghost", onClick: () => { addRow(blank); dirty(); } }, `Add ${noun}`),
      h("button", { class: "btn sm primary", "aria-label": o.saveAria, onClick: go }, o.saveLabel || `Save ${title.toLowerCase()}`)));
}
