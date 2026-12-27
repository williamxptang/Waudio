// mac-driver ([mac_driver]): on / off, its shortcut, Start / Stop, Show only, pictures (and the Screen Recording
// permission), the model it uses, what it never touches and what it asks for first (the built-in lists in plain words,
// and your own apps, sites and words), and how to stop it.
import { api } from "../api.js";
import { toggle } from "../components/controls.js";
import { record } from "../components/shortcut-recorder.js";
import { field, group, h, header, toast } from "../ui.js";
import { caps } from "./shortcut.js";
import { NAME } from "../name.js";

export const id = "mac-driver";
export const title = "mac-driver";
export const iconName = "driver";
export const slice = (s) => [s.settings.mac_driver, s.settings.llm?.model, s.mac_driver, s.llm_here];

const DOING = { loading: "Getting ready…", listening: "Listening", hearing: "Hearing you", thinking: "Thinking",
  acting: "Working", showing: "Showing what it would do", asking: "Asking you", said: "Listening", trouble: "Something is wrong" };

const act = async (call) => { try { await call(); } catch (e) { toast(e.message, true); } };

export function render(state, { save, rerender }) {
  const d = state.settings.mac_driver || {};
  const now = state.mac_driver || {};
  const llm = state.llm_here || {};
  const label = now.label || d.keys || "—";
  return h("div", {},
    ...header("mac-driver", "talk, and it drives", "Say what you want done, and a language model on this Mac moves the pointer and types for you."),
    group("mac-driver",
      field("On", "Off: its shortcut does nothing.", toggle(!!d.on, (v) => save("mac_driver", "on", v))),
      shortcut(label, save, rerender),
      field("Now", [
        h("span", { class: "state-line " + (now.running ? "pass" : "") }, now.running ? DOING[now.state] || "On" : "Stopped"),
        now.problem ? h("span", { class: "state-line err" }, now.problem) : null],
      h("button", { class: "btn sm " + (now.running ? "outline" : "primary"), disabled: !now.running && !d.on,
        onClick: () => act(api.driverToggle) }, now.running ? "Stop" : "Start now")),
      field("Show only", "Rings what it would use and touches nothing. Leave it on until you trust it. (To read a window, it asks some apps for their full list of buttons, until you stop.)",
        toggle(d.show_only !== false, (v) => save("mac_driver", "show_only", v))),
      pictures(d, now, save)),
    model(state.settings.llm || {}, llm),
    group("What it never touches",
      h("p", { class: "opt-note" }, `Password fields and password managers, Terminal, System Settings, permission windows, bank, trading and payment apps and pages, WeChat, and ${NAME}'s own windows. Nothing while the screen is locked.`),
      own(d, save, "never_apps", "More apps", "An app's name, such as Mail."),
      own(d, save, "never_sites", "More sites", "A web site, such as example.com.")),
    group("What it asks you first",
      h("p", { class: "opt-note" }, "Before it sends, posts, deletes, buys, signs in, allows, installs, calls or quits something, and before it uses anything with no name. No answer means no."),
      own(d, save, "ask_words", "More words", "It asks before using anything whose name has one of these words.")),
    group("How to stop it",
      h("p", { class: "opt-note" }, `Press ${label} again, press Esc twice, click the button on the pill, or say “stop listening”.`)));
}

function pictures(d, now, save) {
  const allowed = now.picture_allowed;
  return field("Look at pictures too", [
    "Looks at the front window as well as its list of buttons and fields. Without the Screen Recording permission it works from the list alone.",
    h("span", { class: "ctl-row" }, "Screen Recording: ",
      allowed === true ? h("span", { class: "tag pass dot" }, "allowed")
        : allowed === false ? h("span", { class: "tag err dot" }, "not allowed") : h("span", { class: "tag warn dot" }, "not known yet")),
    allowed === false ? h("span", {}, `If you have just allowed it, restart ${NAME}.`) : null],
  allowed === true ? null : h("button", { class: "btn sm ghost", onClick: () => act(api.driverAskPicture) }, "Allow…"),
  toggle(d.pictures !== false, (v) => save("mac_driver", "pictures", v)));
}

const sameModel = (loaded, chosen) => !loaded || loaded.endsWith((chosen || "").replace(/^~/, ""));

function model(l, llm) {
  const name = (l.model || "").split("/").filter(Boolean).slice(-2).join("/");
  const [word, tone] = llm.engine === false ? ["The engine that runs it isn't copied yet: mac-driver can't run without it.", "err"]
    : llm.problem ? [llm.problem, "err"] : llm.loading ? ["Loading…", "warn"] : llm.loaded && sameModel(llm.model, l.model) ? ["Loaded", "pass"]
      : llm.loaded ? ["Used from the next load: another model is loaded now", "warn"]
      : ["Not loaded: it loads when mac-driver starts", ""];
  return group("Model", field(name || "No model chosen", h("span", { class: "state-line " + tone }, word),
    h("button", { class: "btn sm ghost", onClick: () => { location.hash = "model/llm"; } }, "Choose a model")));
}

// its shortcut, recorded as on the Shortcuts pane (the global shortcuts pause while it listens)
function shortcut(label, save, rerender) {
  let stop = null;
  const hint = h("span", { class: "shortcut-hint" }, "starts and stops it");
  const done = async () => { stop = null; card.classList.remove("recording"); await act(() => api.capture(false)); rerender(); };
  const button = h("button", { class: "btn sm primary", onClick: async () => {
    if (stop) { stop(); return done(); }
    await act(() => api.capture(true));
    card.classList.add("recording");
    button.textContent = "Cancel";
    stop = record({
      onHint: (t) => (hint.textContent = t),
      onDone: async (spec) => { await done(); save("mac_driver", "keys", spec); },  // a clash is refused, with why
      onCancel: done,
    });
  } }, "Record new shortcut");
  const card = h("div", { class: "shortcut-card" }, h("div", { class: "shortcut-now" }, caps(label), hint), button);
  return card;
}

// your own additions to a built-in list: each as a tag with ✕, and a box to add more (several with commas)
function own(d, save, key, label, hint) {
  const list = d[key] || [];
  const box = h("input", { class: "input", placeholder: "Add…", "aria-label": label });
  const add = () => {
    const more = box.value.split(/[,，]/).map((x) => x.trim()).filter(Boolean);
    if (more.length) save("mac_driver", key, [...list, ...more]);
  };
  box.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) add(); });
  return h("div", { class: "field" },
    h("div", { class: "field-label" }, label, h("span", { class: "field-desc" }, hint)),
    h("div", { class: "field-ctl ctl-stack" },
      h("div", { class: "own-list", "data-list": key }, list.map((x) => h("span", { class: "tag neu" }, x,
        h("button", { class: "tag-x", "aria-label": `Remove ${x}`, onClick: () => save("mac_driver", key, list.filter((y) => y !== x)) }, "✕")))),
      h("div", { class: "ctl-row" }, box, h("button", { class: "btn sm ghost", onClick: add }, "Add"))));
}
