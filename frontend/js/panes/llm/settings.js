// LLM → Settings: Wbridge's options (GET/PUT /admin/options) in three groups (what is changed often, Main defaults folded,
// every other one folded under Advanced, whether this page knows it or not), then Wbridge's key.
// An option is drawn from what Wbridge's admin door reports, in its order within a group. Wbridge may add `label`, `help` and
// `kind` ("text" | "number" | "bool"; "boolean" is taken as bool, "integer", "int" and "float" as number) to an option; without
// them the option's NAME is its label, it has no help, and its kind is guessed from its value, else in_force, else `default`
// (true/false: a three-way choice, a number: a number box, anything else, or nothing at all: text). An option whose value or
// in_force is an object or an array is shown read-only (kind "json"): it is never saved from here.
import { api } from "../../api.js";
import { select } from "../../components/controls.js";
import { fold, group, h, toast } from "../../ui.js";
import { mark } from "./edit.js";

const GENERAL = ["WBRIDGE_GENERIC_MAX", "WBRIDGE_CODEX", "WBRIDGE_AGY"];
const DEFAULTS = ["MAIN_MODEL", "MAIN_EFFORT", "AUX_MODEL", "AUX_EFFORT"];
const KINDS = { text: "text", number: "number", bool: "bool", boolean: "bool", integer: "number", int: "number", float: "number" };
const plain = (v) => v == null || ["string", "number", "boolean"].includes(typeof v);
const kindOf = (o) => {
  if (!plain(o.value) || !plain(o.in_force)) return "json";
  if (typeof o.kind === "string" && Object.hasOwn(KINDS, o.kind)) return KINDS[o.kind];
  const v = o.value ?? o.in_force ?? o.default;
  return typeof v === "boolean" ? "bool" : typeof v === "number" ? "number" : "text";
};

// a folded group says in its title what is in it that the owner should see: a refused save, an edit not saved, a Restart waited for
export function foldNotes(box) {
  for (const d of box.querySelectorAll("details[data-fold]")) {
    const rows = [...d.querySelectorAll("[data-setting]")];
    const some = (test) => rows.some(test);
    const said = [some((r) => r.querySelector(".state-line.err:not([hidden])")) && "a change wasn't saved",
      some((r) => box._dirty?.has(r.dataset.setting)) && "not saved yet",
      some((r) => r.querySelector(".warn-line")) && "Applies after Restart"].filter(Boolean);
    d.querySelector(".fold-note").textContent = said.length ? ` · ${said.join(" · ")}` : "";
  }
}

function row(key, o, box, refresh) {
  const label = typeof o.label === "string" && o.label ? o.label : key;
  const desc = typeof o.help === "string" ? o.help : "";
  const kind = kindOf(o);
  const msg = h("div", { class: "state-line err", hidden: true });
  const noted = (on) => { mark(box, key, on); foldNotes(box); };
  const say = (words) => { msg.textContent = words; msg.hidden = false; noted(true); };  // not saved: it and the reason stay
  let sending;  // the value on its way
  const commit = async (v) => {  // -> was it saved
    if (sending === JSON.stringify(v)) return true;
    sending = JSON.stringify(v);
    msg.hidden = true;
    try {
      const r = await api.wbridgeOptions({ [key]: v });
      if (r.ok) { noted(false); toast("Saved"); refresh(); return true; }
      say(r.message || "Wbridge didn't take that");
    } catch (e) { say(e.message); } finally { sending = undefined; }
    return false;
  };
  const secret = /(^|_)(KEY|TOKEN|SECRET|PASSWORD)(_|$)/i.test(key);  // by a word of its name (MAX_TOKENS isn't one): its value is never shown, and never remembered as typed
  let ctl;
  if (kind === "bool") {  // On, Off, or unset (the file beside Wbridge's code decides)
    const mode = (v) => (v === true || v === "true" ? "on" : v === false || v === "false" ? "off" : "file");
    let now = mode(o.value);
    ctl = select(now, [["on", "On"], ["off", "Off"], ["file", "Not set"]], async (v) => {
      if (!(await commit(v === "on" ? true : v === "off" ? false : null))) ctl.value = now;  // refused: back as it was
      else now = v;
    });
    ctl.setAttribute("aria-label", label);
  } else if (kind === "json") {  // an object or an array: shown, never saved from here
    ctl = h("code", { class: "opt-note", "aria-label": label }, secret ? "Not shown." : JSON.stringify(o.value == null ? o.in_force : o.value));
  } else {
    const saved = o.value == null ? "" : String(o.value);
    ctl = h("input", { class: "input", type: secret ? "password" : kind === "number" ? "number" : "text", "aria-label": label, value: saved,
      autocomplete: secret ? "off" : null, placeholder: secret || o.in_force == null ? "" : `${o.in_force}${o.source ? ` (${o.source})` : ""}`,
      onInput: (e) => {
        const changed = e.target.value !== saved || e.target.validity.badInput;
        if (!changed) msg.hidden = true;
        noted(changed);
      },
      onChange: (e) => {
        const t = e.target.value.trim();
        // (a number box gives "" for what it can't read: that is not the empty box that removes the saved value)
        if (e.target.validity.badInput || (kind === "number" && t !== "" && !Number.isFinite(Number(t)))) return say("That isn't a number: nothing was saved.");
        commit(t === "" ? null : kind === "number" ? Number(t) : t);
      } });
  }
  return h("div", { class: "field", "data-setting": key }, h("div", { class: "field-label" }, label,
    h("span", { class: "field-desc" }, desc, o.applies === "next start" && o.pending_restart ? h("span", { class: "warn-line" }, " Applies after Restart.") : null), msg),
  h("div", { class: "field-ctl" }, ctl));
}

// st: null when Wbridge can't be asked (only the key then); key: its field, kept whole through redraws
export function settings(st, box, refresh, key) {
  const options = Object.entries(st?.options?.options || {}).filter(([, o]) => o && typeof o === "object");
  const rows = (list) => list.map(([k, o]) => row(k, o, box, refresh));
  const named = (names) => rows(names.flatMap((n) => options.filter(([k]) => k === n)));
  const [general, defaults] = [named(GENERAL), named(DEFAULTS)];
  const rest = rows(options.filter(([k]) => !GENERAL.includes(k) && !DEFAULTS.includes(k)));
  const title = (text) => [text, h("span", { class: "fold-note" })];
  const intro = st?.options ? h("p", { class: "opt-note" }, "Saved in Wbridge itself. An empty box removes the saved value. A setting Wbridge reads only when it starts applies after Restart.") : null;
  return [st && !st.options ? h("div", { class: "state-line warn" }, st.options_problem || "Wbridge didn't say (it may need a newer Wbridge).") : null,
    st?.options?.file_error ? h("div", { class: "state-line err" }, st.options.file_error) : null,
    general.length ? group("Wbridge's settings", intro, ...general) : intro,
    defaults.length ? fold("llm-defaults", title("Main defaults"), ...defaults) : null,
    fold("llm-advanced", title("Advanced"), ...rest, key)].filter(Boolean);
}

// While something in Settings is typed or refused and not saved, the rest still follows Wbridge: each other row is drawn anew in
// its place, so nothing moves under the owner
export function patch(st, box, refresh) {
  const fresh = h("div", {}, ...settings(st, box, refresh, null));
  for (const next of fresh.querySelectorAll("[data-setting]")) {
    const old = box.querySelector(`[data-setting="${CSS.escape(next.dataset.setting)}"]`);
    if (old && !box._dirty?.has(next.dataset.setting) && !old.contains(document.activeElement)) old.replaceWith(next);
  }
  foldNotes(box);
}
