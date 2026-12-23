// Hub → Model server: its two addresses (with a test; its certificate is trusted here), its name, the search key, and what
// happens when a backend fails or is busy (dictation, read-aloud, page reading).
import { api } from "../../api.js";
import { select, toggle } from "../../components/controls.js";
import { ask, field, fold, group, h, toast } from "../../ui.js";

const SEARCH_KEY = "server:search";  // the model server's search key's name in the keychain (hub/settings.py)
let tested = null;  // the last connection test's answer, kept across redraws
let awayTested = null;  // the away address's
let searchTested = null;  // the search key's
let searchOpen = false;  // the box for a key is open
// what only GET hub says, not the page's state: the server's own name, which address is in use, whether a search key is saved.
// The last answer: drawn at once on a redraw, then brought up to date
let known = {};

export function serverTab(state, full, { save, rerender }) {
  const hub = state.hub;
  if (!hub?.on) {
    const s = state.settings.hub || {};
    return [h("p", { class: "opt-note" }, "The hub is off: the model server's addresses and tests are here once it is on (or in config.toml's [hub])."),
      fails(s, save, false)];
  }
  const name = h("span", { class: "server-name" });
  const now = h("span", {});
  let key = searchKey(known.search_key, rerender);
  const put = () => {
    name.textContent = known.name || "Model server";
    now.textContent = known.server_at === "away" ? " In use now: this one (home can't be reached)." : known.server_at === "home" ? " In use now: home." : "";
  };
  put();
  full.then((f) => {
    const was = known.search_key;
    known = { name: f.settings?.server_name, server_at: f.server_at, search_key: f.search_key };
    put();
    if (known.search_key !== was) {  // only then: a key being pasted isn't cleared
      const next = searchKey(known.search_key, rerender);
      key.replaceWith(next);
      key = next;
    }
  }).catch((e) => {
    if (known.search_key !== undefined) return;  // (as last known; the Who can use it tab says what went wrong)
    const next = keyRow(h("div", { class: "state-line err" }, e.message));
    key.replaceWith(next);
    key = next;
  });
  return [group("Connection", home(hub, save, rerender), away(hub, save, now),
    field("Name", "The name it gives itself (its machine's), or its address's until it has said it.", name),
    key), fails(hub.settings, save, true)];
}

// a certificate's SHA-256 as its install says it (openssl's form): AB:CD:…, to compare at a glance
const colons = (hex) => hex.toUpperCase().match(/../g).join(":");

function home(hub, save, rerender) {
  const { server_url: saved, server_cert_sha256: cert } = hub.settings;
  const url = h("input", { class: "input code", value: saved, placeholder: "https://10.0.0.5:8080", "aria-label": "The model server's address", spellcheck: "false" });
  const trust = (t) => h("div", { class: "ctl-stack" },
    h("div", { class: "state-line warn" }, t.text),
    h("code", { class: "fingerprint", "aria-label": "Its certificate's fingerprint" }, colons(t.fingerprint)),
    h("button", { class: "btn sm primary", onClick: async (e) => {
      const b = e.currentTarget;  // (gone from the event once it has waited)
      b.disabled = true;
      try {
        await api.hubServerTrust(t.url, t.fingerprint);
        tested = null;
        toast("Trusted: its address is saved with its certificate");
        rerender();
      } catch (err) { toast(err.message, true); b.disabled = false; }
    } }, "Trust this server"));
  const said = (t) => t.fingerprint ? trust(t) : h("div", { class: `state-line ${t.ok ? "pass" : "err"}` }, t.text);
  const result = h("div", { "aria-live": "polite" }, tested?.url === url.value ? said(tested) : null);  // only this address's
  url.addEventListener("input", () => result.replaceChildren(tested?.url === url.value ? said(tested) : ""));
  const test = h("button", { class: "btn sm ghost", "aria-label": "Test the home address", onClick: async () => {
    const asked = url.value;  // the answer is this address's, whatever is typed meanwhile
    test.disabled = true; test.textContent = "Testing…";
    try {
      const r = await api.hubTest(asked);
      tested = { url: asked, ok: r.ok, fingerprint: r.untrusted ? r.fingerprint : null,
        text: r.ok ? `${r.message}: server ${r.version || "?"}, ${Object.entries(r.engines || {}).map(([n, s]) => `${n} ${s}`).join(", ")}` : r.message };
    } catch (e) { tested = { url: asked, ok: false, text: e.message }; }
    test.disabled = false; test.textContent = "Test";
    result.replaceChildren(url.value === asked ? said(tested) : "");  // (kept: a redraw meanwhile shows it too)
  } }, "Test");
  return h("div", { class: "field" },
    h("div", { class: "field-label" }, "Home address", h("span", { class: "field-desc" },
      "Its https address on your network. Test, then save; the first time, compare the fingerprint with the one its install said before you trust it."),
    h("span", { class: "field-desc", "data-trusted": "" }, cert ? `Trusted: ${colons(cert).slice(0, 23)}…`
      : saved.startsWith("https") ? "Not trusted yet: nothing is sent to it until you do." : ""), result),
    h("div", { class: "field-ctl ctl-stack" }, url, h("div", { class: "ctl-row" }, test,
      h("button", { class: "btn sm", "aria-label": "Save the home address", onClick: () => save("hub", "server_url", url.value.trim()) }, "Save"))));
}

// the same server's other address (Tailscale): used only while the home address can't be reached
function away(hub, save, now) {
  const url = h("input", { class: "input code", value: hub.settings.server_away || "", placeholder: "https://100.64.0.1:8080", "aria-label": "The model server's away address", spellcheck: "false" });
  const line = (t) => h("div", { class: `state-line ${t.ok ? "pass" : "err"}` }, t.text);
  const result = h("div", { "aria-live": "polite" }, awayTested?.url === url.value ? line(awayTested) : null);
  url.addEventListener("input", () => result.replaceChildren(awayTested?.url === url.value ? line(awayTested) : ""));
  const test = h("button", { class: "btn sm ghost", "aria-label": "Test the away address", onClick: async () => {
    const asked = url.value;  // the answer is this address's, whatever is typed meanwhile
    test.disabled = true; test.textContent = "Testing…";
    try {
      const r = await api.hubTest(asked);
      awayTested = { url: asked, ok: r.ok, text: r.untrusted
        ? (hub.settings.server_cert_sha256 ? "It shows another certificate than the one you trusted: it isn't the same server, so it isn't used"
          : "Trust the server at its home address first: this one must show the same certificate")
        : r.ok ? `${r.message}: server ${r.version || "?"}` : r.message };
    } catch (e) { awayTested = { url: asked, ok: false, text: e.message }; }
    test.disabled = false; test.textContent = "Test";
    result.replaceChildren(url.value === asked ? line(awayTested) : "");
  } }, "Test");
  return h("div", { class: "field" },
    h("div", { class: "field-label" }, "Away address", h("span", { class: "field-desc" },
      "Its Tailscale address, used only while home can't be reached; same certificate.", now), result),
    h("div", { class: "field-ctl ctl-stack" }, url, h("div", { class: "ctl-row" }, test,
      h("button", { class: "btn sm", "aria-label": "Save the away address", onClick: () => save("hub", "server_away", url.value.trim()) }, "Save"))));
}

// the hub's own key to the model server's search (its collections), for callers granted "search"
const keyRow = (said) => field("Search key (optional)", "", said);
function searchKey(state, rerender) {
  if (state === undefined) return keyRow(h("span", { class: "field-desc" }, "Looking…"));  // not known yet: never "not saved"
  const has = state === "saved", elsewhere = state === "elsewhere";
  const key = h("input", { class: "input code", type: "password", autocomplete: "off", "aria-label": "Search key",
    placeholder: has ? "A new key replaces the saved one" : "The key its install gave this app" });
  const box = h("div", { class: "ctl-stack", hidden: !searchOpen }, key, h("button", { class: "btn sm", "aria-label": "Save the search key", onClick: async () => {
    if (!key.value.trim()) return toast("Paste the key first", true);
    try { await api.hubKey(SEARCH_KEY, key.value); searchTested = null; searchOpen = false; toast("Search key saved"); rerender(); } catch (e) { toast(e.message, true); }
  } }, "Save key"));
  const label = has ? "Replace" : "Add a key";
  const opener = h("button", { class: "btn sm ghost", "aria-label": has ? "Replace the search key" : "Add the search key", "aria-expanded": String(searchOpen),
    onClick: () => {
      searchOpen = !searchOpen;
      box.hidden = !searchOpen;
      opener.setAttribute("aria-expanded", String(searchOpen));
      if (searchOpen) key.focus();
      else key.value = "";
    } }, label);
  const said = (t) => h("div", { class: `state-line ${t.ok ? "pass" : "err"}` }, t.text);
  const line = h("div", { "aria-live": "polite" }, searchTested && has ? said(searchTested) : null);
  const test = h("button", { class: "btn sm ghost", "aria-label": "Test the search key", onClick: async () => {
    test.disabled = true;
    try { const r = await api.hubSearchTest(); searchTested = { ok: r.ok, text: r.ok ? `${r.message}: ${(r.collections || []).join(", ")}` : r.message }; }
    catch (e) { searchTested = { ok: false, text: e.message }; }
    test.disabled = false;
    line.replaceChildren(said(searchTested));
  } }, "Test");
  const remove = h("button", { class: "btn sm ghost", "aria-label": "Remove the search key", onClick: async () => {
    if (!(await ask("Remove the search key?", "Search stops answering until a key is saved again.", "Remove key"))) return;
    try { await api.hubKey(SEARCH_KEY, ""); searchTested = null; searchOpen = false; toast("Search key removed"); rerender(); } catch (e) { toast(e.message, true); }
  } }, "Remove");
  return h("div", { class: "field" },
    h("div", { class: "field-label" }, "Search key (optional)", h("span", { class: "field-desc" }, has
      ? "Kept in this Mac's keychain, never shown again. Programs you allow Search use the server's collections with it and never see it."
      : elsewhere ? "The saved key was for a server trusted before this one, so it isn't sent: save this server's key."
        : "Not saved, and not needed unless you let a program search the server's collections. It goes into this Mac's keychain, never into a file."),
    has ? h("div", { class: "state-line pass" }, "Saved") : null, line),
    h("div", { class: "field-ctl ctl-stack" }, h("div", { class: "ctl-row" }, has ? test : null, opener, has || elsewhere ? remove : null), box));
}

// when a backend fails or is busy (this Mac and the model server). on: the hub runs (off: only the queue wait, as before)
function fails(s, save, on) {
  const choice = (now, list) => (list.some(([v]) => v === now) ? list : [...list, [now, `${now} s`]]);
  const pick = (key, now, list) => select(String(now), list.map(([v, l]) => [String(v), l]), (v) => save("hub", key, Number(v)));
  const wait = field("Wait for a busy server", "How long a call waits for the model server's GPU before it is told the server is busy.",
    pick("wait_s", s.wait_s ?? 60, [[15, "15 s"], [30, "30 s"], [60, "1 min"], [120, "2 min"]]));
  if (!on) return group("When the server is busy", wait);  // open: its value may be what stops the hub
  return fold("hub-fails", "When something fails or is busy", [
    field("Try the next one", s.fallback
      ? "On: if a backend fails before saying anything, the next answers (dictation, read-aloud and page reading)."
      : "Off: a failure is shown as it is; nothing answers in its place.", toggle(s.fallback, (v) => save("hub", "fallback", v))),
    field("How many more to try", "After the first backend fails.",
      pick("max_hops", s.max_hops, [[0, "None"], [1, "One"], [2, "Two"]])),
    field("Rest a failed backend for", "Skipped this long, longer if it keeps failing (10 minutes at most).",
      pick("cooldown_s", s.cooldown_s, choice(s.cooldown_s, [[10, "10 s"], [30, "30 s"], [60, "1 min"], [120, "2 min"]]))),
    field("Give up on a silent backend after", "One that sends nothing this long has failed.",
      pick("timeout_s", s.timeout_s, choice(s.timeout_s, [[30, "30 s"], [60, "1 min"], [120, "2 min"], [300, "5 min"]])))], wait);
}
