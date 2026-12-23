// Developer → General: this process (version, pid, server, Python, logs folder), each loaded model's
// memory, the keyboard hook test, the model server's engines and memory, and the hub's callers.
import { api } from "../../api.js";
import { group, h } from "../../ui.js";
import { NAME } from "../../name.js";
import { gb, kv, models, testButton } from "./common.js";
import { live } from "../../live.js";

export const id = "general";
export const title = "General";
export const note = `${NAME} itself: what is running, and whether its keyboard hook keeps up.`;
export const slice = (s) => [s.status?.loaded, s.status?.loaded_model, s.read?.loaded, s.hub?.settings?.server_url];

export function render(state) {
  const running = h("div", { class: "log-summary" }, h("div", { class: "empty" }, "Looking…"));
  models(running, (info) => {
    const p = info.process, m = info.memory_gb;
    running.replaceChildren(...kv([["version", `v${p.version}`], ["backend pid", p.pid], ["server", `127.0.0.1:${p.port}`],
      ["python", p.python], ["logs", p.log_dir], ["dictation model", info.asr.model ? `${info.asr.model} · ${gb(m.asr)}` : "not loaded"],
      ["voice model", info.tts.model ? `${info.tts.model} · ${gb(m.tts)}` : "not loaded"],
      ["last error", p.last_error ? `${p.last_error.time || "?"} — ${p.last_error.text}` : "none"]]));
  });
  const [btn, out] = testButton("Test keyboard hook", "Testing… (4 s)", api.hookTest, (r) =>
    `${r.ok ? "✓ OK" : "✗ Too slow"} — ${r.seen}/${r.sent} presses came through, typical ${r.p50_ms} ms, slowest ${r.max_ms} ms` +
    (r.model_busy ? ", model busy" : ", model not loaded (load it for a harder test)"));
  const pc = h("div", {}, h("div", { class: "empty" }, !state.hub?.on ? "The hub is off, so the model server isn't asked (see Hub)." : state.hub.settings?.server_url ? "Asking the model server…" : "The model server's address isn't set (Hub)."));
  if (state.hub?.settings?.server_url) {
    live(pc, api.server, (p) => pc.replaceChildren(
      ...kv([["server", `${p.server?.version || "?"}, ${p.server?.state || "?"}`],
        ["RAM free", p.ram_free_mib != null ? `${(p.ram_free_mib / 1024).toFixed(1)} GB` : "?"],
        ["GPU free", Object.entries(p.gpu_free_mib || {}).map(([c, v]) => `card ${c}: ${v != null ? (v / 1024).toFixed(1) + " GB" : "unreadable"}`).join(", ") || "?"],
        ["LLM mode", p.modes?.llm ? p.modes.llm.mode + (p.modes.llm.next ? ` (to ${p.modes.llm.next} when idle)` : "") : "none"]]),
      h("table", { class: "facts" }, h("tr", {}, h("th", {}, "Engine"), h("th", {}, "State"), h("th", {}, "On"), h("th", {}, "Why")),
        Object.entries(p.engines || {}).map(([n, e]) => h("tr", {}, h("td", {}, n), h("td", {}, e.state), h("td", {}, e.device), h("td", {}, e.reason || ""))))),
    (msg) => pc.replaceChildren(h("div", { class: "state-line err" }, msg)), 4000);
  }
  const callers = h("div", {}, h("div", { class: "empty" }, "Looking…"));
  api.hub().then((hub) => callers.replaceChildren(!hub.on ? h("div", { class: "state-line warn" }, "The hub is off (see Hub).") : hub.callers?.length ? h("table", { class: "facts" },
    h("tr", {}, h("th", {}, "Caller"), h("th", {}, "Kind"), h("th", {}, "May use"), h("th", { class: "num" }, "Cap"), h("th", { class: "num" }, "Today")),
    hub.callers.map((c) => h("tr", {}, h("td", {}, c.name), h("td", {}, c.kind), h("td", {}, c.services.join(", ")),
      h("td", { class: "num" }, c.daily_calls || "none"), h("td", { class: "num" }, hub.usage?.[c.name]?.calls || 0))))
    : h("div", { class: "empty" }, "No callers yet (Hub → Who can use it)."))).catch((e) => callers.replaceChildren(h("div", { class: "state-line err" }, e.message)));
  return [
    group("Running", running),
    group("The model server", pc),
    group("Hub callers", callers),
    group("Keyboard hook",
      h("div", { class: "field" },
        h("div", { class: "field-label" }, "Keyboard hook",
          h("span", { class: "field-desc" }, `Presses F18 (a key apps ignore) every 0.1 s for 4 s while the model works, and measures how long ${NAME}'s keyboard hook holds each press. Slow = typing lags everywhere.`), out),
        h("div", { class: "field-ctl" }, btn))),
  ];
}
