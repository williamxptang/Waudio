// What Wbridge says of each service (its backends), drawn by the fields each one has (login, health, key; no service is known by
// name): those of its status, then route.json's from its list. A service may bring its own `label`. Overview shows `short`,
// the Services tab the whole `text` (address, key, certificate and login).
import { isMap } from "./edit.js";

// What Wbridge sends, made safe once: a list that isn't one (or a map that isn't) counts as "didn't say", with a line saying
// so (never an empty editor that a Save would write back), and a null entry is dropped
const LISTS = [["backends", "services", Array.isArray], ["models", "models", isMap], ["callers", "programs", isMap], ["options", "settings", isMap]];
export function normal(st) {
  const out = { ...st };
  for (const [name, word, right] of LISTS) {
    const v = st[name];
    if (v == null) continue;
    if (!isMap(v) || !right(v[name])) {
      out[name] = null;
      out[`${name}_problem`] = (isMap(v) && typeof v.route_json_error === "string" && v.route_json_error) || `Wbridge's ${word} can't be read: it sent something else.`;
    } else if (name === "backends") out[name] = { ...v, backends: v.backends.filter(isMap) };
  }
  if (st.status != null) out.status = isMap(st.status) ? { ...st.status, backends: isMap(st.status.backends) ? st.status.backends : {} } : null;
  return out;
}

export function serviceStates(st) {
  const out = [];
  // a service Wbridge marks wake_503 answers 503 while it is asleep or loading: that is no failure
  const wakes = new Set((st.backends?.backends || []).filter((b) => b?.wake_503 === true).map((b) => b.name));
  for (const [name, b] of Object.entries(st.status?.backends || {})) {
    if (!b || typeof b !== "object") continue;
    const label = typeof b.label === "string" && b.label ? b.label : name;
    const where = b.url || "no address";
    let level = "pass", text, short;
    if (b.login != null) {
      const refused = b.login === "refused";
      level = refused ? "err" : "pass";
      short = refused ? "login refused" : "logged in";
      text = refused ? "its login was refused (log in again, or save a new token)" : `login from ${b.login === "saved token" ? "a saved token" : "the keychain"}`;
    } else if (b.health != null || b.served != null) {  // a missing health is "unknown": red, as a service that doesn't answer
      const health = typeof b.health === "string" ? b.health : "unknown";
      const key = b.key == null ? "" : b.key ? ", key set" : ", no key set";
      // (what it serves: only when it said so; a service that doesn't answer serves nothing now)
      const serving = b.served && b.served !== "unknown" && !health.startsWith("not answering") ? `, serving ${b.served}` : "";
      const asleep = wakes.has(name) && /^HTTP 503\b/.test(health);
      level = asleep ? "warn" : !health.startsWith("answers") ? "err" : b.key === false ? "warn" : "pass";
      short = asleep ? "asleep or loading" : health.replace(/, certificate pinned$/, "") + (b.key === false ? ", no key set" : "");
      text = `${asleep ? "asleep or loading: " : ""}${health}${serving}${key}, ${where}`;
    } else if (b.key != null) {
      level = b.key ? "pass" : "warn";
      short = b.key ? "set up" : "no key set";
      text = `${b.key ? "key set" : "no key set"}, ${where}`;
    } else {
      short = b.url ? "set up" : "no details";
      text = b.url || "no details";
    }
    // a test spends a real call: the service says so (`spends_call`), else it has a login (as a service that logs in does)
    out.push({ name, label, level, text: `${label}: ${text}`, short, spends: b.spends_call == null ? b.login != null : b.spends_call === true });
  }
  for (const x of (st.backends?.backends || []).filter((x) => x.source === "route.json")) {
    const missing = Boolean(x.key_env && !x.key_set);
    out.push({ name: x.name, label: x.name, level: missing ? "warn" : "pass", short: missing ? "no key yet" : "set up", spends: false,
      text: `${x.name}: ${x.url || x.kind}${x.key_env ? (x.key_set ? ", key set" : ", no key yet") : ""}` });
  }
  return out;
}
