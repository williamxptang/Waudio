// A plugin's "hosts" setting (docs/plugins.md, "format": "hosts"): its value is "" (no site), "*" (every site: a list
// kept beside it, "*, a.example, b.example", comes back when the owner picks a list again) or web hosts separated by
// commas. Read here only to draw the editor and warn early: the plugin checks what it gets itself.
const HOST = /^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?)*$/;

// Typed or pasted text -> { hosts, bad: [[entry, why]] }. Separated by commas, semicolons, spaces or new lines;
// "https://x.example/path" and "*.x.example" are taken as x.example; a port is dropped.
export function readHosts(text) {
  const hosts = [], bad = [];
  for (const raw of String(text ?? "").split(/[,;\s]+/)) {
    if (!raw || raw === "*") continue;
    let host = raw.toLowerCase().replace(/^[a-z]+:\/\//, "").split(/[/?#]/)[0].replace(/:\d+$/, "");
    if (host.startsWith("*.")) host = host.slice(2);
    host = host.replace(/\.+$/, "");
    if (!HOST.test(host)) bad.push([raw, "not a web host"]);
    else if (!host.includes(".") && host !== "localhost") bad.push([raw, "one word would allow every site under it"]);
    else if (!hosts.includes(host)) hosts.push(host);
  }
  return { hosts, bad };
}

// A saved value -> { mode: "none" | "all" | "list", hosts }
export function fromValue(value) {
  const text = String(value ?? "");
  const { hosts } = readHosts(text);
  const all = text.split(/[,;\s]+/).includes("*");
  return { mode: all ? "all" : hosts.length ? "list" : "none", hosts };
}

// The editor's choice -> the value saved. None clears the list; All keeps it, after the "*".
export function toValue(mode, hosts) {
  const list = [...new Set(hosts)].sort();
  if (mode === "all") return ["*", ...list].join(", ");
  if (mode === "list") return list.join(", ");
  return "";
}

// One line for the settings row.
export function summary(value) {
  const { mode, hosts } = fromValue(value);
  if (mode === "all") return "All sites on the web, except those the plugin never touches";
  if (mode === "none") return "None: it uses no site";
  const sorted = [...hosts].sort();
  const shown = sorted.slice(0, 3).join(", ");
  return `${hosts.length} site${hosts.length === 1 ? "" : "s"}: ${shown}${hosts.length > 3 ? ", …" : ""}`;
}
