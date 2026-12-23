// Hub → Overview: the hub itself on or off, what needs you now (or why it is off), how the model server is and who is
// allowed (each with its tab), and its port.
import { toggle } from "../../components/controls.js";
import { BACKEND } from "../../hub.js";
import { field, fold, group, h } from "../../ui.js";
import { NAME } from "../../name.js";

let lastAt = null;  // the address in use, as last said (drawn at once on a redraw)

export function overview(state, full, { save, open }) {
  const hub = state.hub;
  const s = hub?.on ? hub.settings : state.settings.hub || {};  // off: as saved, so what broke it can still be changed
  const link = (tab, what) => h("button", { class: "btn sm ghost", "aria-label": `Open ${what}`, onClick: () => open(tab) }, "Open");
  return [h("section", { class: "opt-group" }, field("The hub", s.on === false
    ? "Off: other programs and plugins can't reach dictation, read-aloud, pages or the LLM through it."
    : "On: other programs and plugins on this Mac reach the models through it.", toggle(s.on !== false, (v) => save("hub", "on", v)))),
  hub?.on ? now(hub, full, link) : off(state), port(s, save, hub?.on)];
}

function off(state) {
  return group("Now", h("div", { class: "state-line err" }, state.hub?.problem || "The hub is off."),
    h("p", { class: "opt-note" }, state.settings.hub?.on === false
      ? `${NAME}'s own dictation and read-aloud run on this Mac. Switch the hub on above to reach the model server and let other programs in.`
      : `${NAME}'s own dictation and read-aloud run on this Mac meanwhile. Change what's wrong here or in the other tabs, or in config.toml's [hub] if it isn't there, and the hub starts again.`));
}

function now(hub, full, link) {
  const items = hub.attention || [];
  const server = h("div", { "data-line": "server" });
  const put = (at) => {
    const [words, tone] = serverLine(hub, at);
    server.className = `state-line ${tone}`;
    server.replaceChildren(`${BACKEND.server}: ${words}. `, link("server", "Model server"));
  };
  put(lastAt);
  const allowed = h("div", { class: "state-line", "data-line": "allowed" }, "Allowed: looking…");
  full.then((f) => {
    put(lastAt = f.server_at);  // which address is in use: GET hub says it, the page's state doesn't
    const list = f.callers || [], plugins = list.filter((c) => c.kind === "plugin").length, others = list.length - plugins;
    const count = (n, one) => `${n} ${one}${n === 1 ? "" : "s"}`;
    allowed.className = `state-line ${f.callers_problem ? "err" : ""}`;
    allowed.replaceChildren(f.callers_problem ? "Allowed: no program is let in. " : `Allowed: ${count(plugins, "plugin")}, ${count(others, "other program")}. `,
      link("access", "Who can use it"));
  }).catch((e) => { allowed.className = "state-line err"; allowed.textContent = `Allowed: ${e.message}`; });
  return group("Now", items.length
    ? h("div", { class: "attention" }, items.map((i) => h("div", { class: "attention-item" },
      h("div", { class: "attention-what" }, i.what), i.fix ? h("div", { class: "attention-fix" }, i.fix) : null)))
    : h("div", { class: "state-line pass" }, "Nothing needs you."),
  server, allowed);
}

// -> [words, tone] from what the hub already holds (nothing asked of the server here); at: the address in use
function serverLine(hub, at) {
  const s = hub.settings, b = hub.backends?.server;
  if (!s.server_url) return ["not set up", ""];
  if (s.server_url.startsWith("https") && !s.server_cert_sha256) return ["not trusted yet", "warn"];
  switch (b?.state) {
    case "ready": return [at === "away" ? "connected, the away address in use" : at || !s.server_away ? "connected at home" : "connected", "pass"];
    case "offline": return ["not reachable", "err"];
    case "not ready": return [`not ready: ${b.detail}`, "warn"];  // (its certificate changed: the detail says so)
    case "busy": return ["resting after a failure", "warn"];
    default: return ["set up, not checked yet", ""];  // no route uses it, or the first look isn't done
  }
}

// (off: open, as it may be what stops the hub)
function port(s, save, on) {
  const box = h("input", { class: "input code", type: "number", min: 1024, max: 65535, value: s.port ?? 8686, "aria-label": "The hub's port", size: 6 });
  const row = field("Port", "Where other programs find it, at 127.0.0.1; change it only if another program holds this one.",
    h("div", { class: "ctl-row" }, box, h("button", { class: "btn sm", "aria-label": "Save the port", onClick: () => save("hub", "port", Number(box.value)) }, "Save")));
  return on ? fold("hub-port", "Advanced", row) : group("Advanced", row);
}
