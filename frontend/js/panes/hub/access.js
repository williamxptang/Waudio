// Hub → Who can use it: the token rule, who is allowed (each one's daily cap and GPU priority under "Limits"), a new
// program (its token shown once) and the one-hour passes (hub/grants.py).
import { api } from "../../api.js";
import { segmented, select } from "../../components/controls.js";
import { ask, field, fold, group, h, toast } from "../../ui.js";

const SERVICES = [["asr", "Dictation"], ["tts", "Read-aloud"], ["ocr", "Page reading"], ["llm", "LLM"], ["speak", "Speak on this Mac"],
  ["search", "Search (the model server's collections)"]];
// a caller's class on the model server's GPU: who goes first when calls wait (hub/callers.py, call_class)
const CLASSES = [["", "As its kind"], ["live", "Live"], ["normal", "Normal"], ["background", "Background"]];
const CAPS = [[0, "No cap"], [100, "100 a day"], [200, "200 a day"], [500, "500 a day"], [2000, "2000 a day"]];
const labelled = (label, el) => { el.setAttribute("aria-label", label); return el; };
let shownToken = null;  // a new caller's token: shown once, gone when the tab or the pane is left
let limitsOpen = null;  // whose Limits row is open (one at a time, so the classes are explained once)
let picked = new Set(["asr", "tts", "ocr", "llm"]);  // what the new program may use, kept across redraws
let newCap = "200";
let seen = null;  // the last answer: drawn at once on a redraw (the page keeps its place), then replaced by the new one

export function forgetToken() {
  shownToken = null;
  document.querySelector("[data-token]")?.remove();
}

export function accessTab(state, full, { save, rerender, open }) {
  if (!state.hub?.on) {
    forgetToken();
    return [h("p", { class: "opt-note" }, "The hub is off, so no program can call it. ",
      h("button", { class: "btn sm ghost", onClick: () => open("overview") }, "Open Overview"))];
  }
  const allowed = h("div", {}), passes = h("div", {});
  const draw = (f) => { allowed.replaceChildren(callers(f, rerender)); passes.replaceChildren(grants(f, rerender)); };
  if (seen) draw(seen);
  else allowed.replaceChildren(h("div", { class: "empty" }, "Looking…"));
  full.then((f) => { seen = f; draw(f); })
    .catch((e) => { seen = null; passes.replaceChildren(); allowed.replaceChildren(h("div", { class: "state-line err" }, e.message)); });
  return [rule(state.hub, save, rerender), allowed, tokenOnce(), allowForm(rerender), passes];
}

function rule(hub, save, rerender) {
  const local = hub.settings.tokens === "local";
  return group("Rule", field("Programs on this Mac", local
    ? "Any program on this Mac may call without a token, plugins too, and their limits aren't enforced."
    : "Each program sends its own token: the hub knows who called and lets it use only what you gave it.",
  segmented(hub.settings.tokens, [["required", "Each needs a token"], ["local", "None needed"]], async (v) => {
    if (v === "local" && !(await ask("Let programs call without a token?",
      "Any program on this Mac could then use the hub, as much as it likes, and plugins' limits wouldn't hold.", "Allow without a token"))) {
      return rerender();  // nothing changed: the switch goes back
    }
    save("hub", "tokens", v);
  })));
}

function callers(full, rerender) {
  const list = full.callers || [];
  const used = full.usage || {};
  const rows = [], toggles = [];
  for (const c of list) {
    const detail = h("tr", { class: "limits", "data-limits": c.name }, h("td", { colspan: 4 }, limits(c, rerender)));
    const button = h("button", { class: "btn sm ghost", "aria-label": `Limits for ${c.name}`, onClick: () => {
      limitsOpen = limitsOpen === c.name ? null : c.name;
      toggles.forEach((t) => t());
    } }, "Limits");
    const show = () => { detail.hidden = limitsOpen !== c.name; button.setAttribute("aria-expanded", String(!detail.hidden)); };
    show();
    toggles.push(show);
    rows.push(h("tr", {},
      h("td", {}, c.name, c.kind === "plugin" ? h("span", { class: "field-desc" }, " (a plugin)") : null),
      h("td", {}, c.services.map((s) => SERVICES.find(([v]) => v === s)?.[1] || s).join(", ")),
      h("td", { class: "num" }, used[c.name]?.calls || 0),
      h("td", { class: "num" }, button)), detail);
  }
  return group("Allowed",
    full.callers_problem ? h("div", { class: "state-line err" }, `${full.callers_problem}: no program is let in until it is fixed.`) : null,
    list.length ? h("table", { class: "facts" },
      h("tr", {}, h("th", {}, "Name"), h("th", {}, "May use"), h("th", { class: "num" }, "Today"), h("th", {})), rows)
      : h("p", { class: "opt-note" }, "No program has a token yet."));
}

// one caller's daily cap and GPU priority, and Remove for a program that isn't a plugin
function limits(c, rerender) {
  const cap = labelled(`${c.name}'s daily cap`, select(String(c.daily_calls), [...CAPS, ...(CAPS.some(([v]) => v === c.daily_calls) ? [] : [[c.daily_calls, `${c.daily_calls} a day`]])]
    .map(([v, l]) => [String(v), l]), async (v) => {
    try { await api.hubCallerCap(c.name, Number(v)); c.daily_calls = Number(v); toast("Saved"); } catch (e) { toast(e.message, true); rerender(); }
  }));
  const priority = labelled(`${c.name}'s GPU priority`, select(c.priority || "", CLASSES, async (v) => {
    try { await api.hubCallerPriority(c.name, v); c.priority = v; toast("Saved"); } catch (e) { toast(e.message, true); rerender(); }
  }));
  return [h("div", { class: "ctl-row limits-row" }, h("label", {}, "Daily cap ", cap), h("label", {}, "GPU priority ", priority),
    c.kind === "plugin" ? null : h("button", { class: "btn sm ghost", "aria-label": `Remove ${c.name}`, onClick: async () => {
      if (!(await ask(`Remove ${c.name}?`, "Its token stops working at once; a program allowed again gets a new token.", "Remove program"))) return;
      try { await api.hubCallerRemove(c.name); limitsOpen = null; toast(`${c.name} removed`); rerender(); } catch (e) { toast(e.message, true); }
    } }, "Remove")),
  h("p", { class: "opt-note" }, "GPU priority: when calls wait for the model server's GPU, Live goes first (someone is waiting), then Normal, then Background (batch work). A call that has waited a minute moves up a class, so none waits forever. This app's own calls are Live; other programs are Normal unless you choose.")];
}

function tokenOnce() {
  if (!shownToken) return null;
  const box = h("section", { class: "opt-group", "data-token": "" }, h("div", { class: "opt-group-h" }, `${shownToken.name}'s token`),
    h("div", { class: "once" }, h("code", {}, shownToken.token),
      h("button", { class: "btn sm", onClick: async () => { await navigator.clipboard.writeText(shownToken.token); toast("Copied"); } }, "Copy")),
    h("p", { class: "opt-note" }, "Give it to the program now. It isn't shown again; if it is lost, remove the program and allow it again."));
  if (!shownToken.scrolled) {
    shownToken.scrolled = true;
    requestAnimationFrame(() => box.scrollIntoView({ block: "center" }));  // the one thing to see now
  }
  return box;
}

function allowForm(rerender) {
  const name = h("input", { class: "input", placeholder: "notes-app", "aria-label": "The program's name", maxlength: 48 });
  const boxes = h("div", { class: "checks" }, SERVICES.map(([v, label]) => h("label", {},
    h("input", { type: "checkbox", checked: picked.has(v), onChange: (e) => (e.target.checked ? picked.add(v) : picked.delete(v)) }), label)));
  const cap = labelled("The new program's daily cap", select(newCap, CAPS.map(([v, l]) => [String(v), l]), (v) => { newCap = v; }));
  const allow = h("button", { class: "btn sm primary", onClick: async () => {
    try {
      const r = await api.hubCallerAdd(name.value.trim(), [...picked], Number(cap.value));
      shownToken = { name: name.value.trim(), token: r.token };
      picked = new Set(["asr", "tts", "ocr", "llm"]);
      newCap = "200";
      rerender();
    } catch (e) { toast(e.message, true); }
  } }, "Allow");
  return fold("hub-allow", "Allow a program", h("div", { class: "field stack" }, h("div", { class: "field-label" }, "Its name",
    h("span", { class: "field-desc" }, "Lower-case letters, digits, . _ -. It may use only what you tick, and reads aloud on this Mac only if you tick that."), boxes),
  h("div", { class: "ctl-row limits-row" }, name, cap, allow)));
}

// one-hour passes (hub/grants.py's session grants): a program's short pass to one plugin, given by the owner's Allow
const minutes = (s) => `${Math.max(0, Math.round(s / 60))} min`;
function grants(full, rerender) {
  const list = full.grants || [];
  return group("One-hour passes",
    list.length ? h("table", { class: "facts" },
      h("tr", {}, h("th", {}, "Program"), h("th", {}, "Plugin"), h("th", {}, "Time left"), h("th", {}, "Unused for"), h("th", {})),
      list.map((g) => h("tr", {},
        h("td", {}, g.caller), h("td", {}, g.plugin), h("td", {}, minutes(g.left_s)), h("td", {}, minutes(g.idle_s)),
        h("td", { class: "num" }, h("button", { class: "btn sm ghost", onClick: async () => {
          try { await api.hubGrantRevoke(g.id); toast("Pass ended"); rerender(); } catch (e) { toast(e.message, true); rerender(); }
        } }, "End")))))
      : h("p", { class: "opt-note" }, "None now."),
    h("p", { class: "opt-note" }, "A program like Claude Code asks; you allow it only if its code matches the one in the dialog. A pass lasts an hour at most, ends after 10 minutes unused or when the hub restarts, and changes still ask you each time."));
}
