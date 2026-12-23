// Permissions pane: what macOS has granted. "Allow" makes macOS show its own prompt; macOS asks
// only once per app, so if nothing is granted shortly after, the row offers System Settings.
// Browsers: the read-aloud extension in Safari (inside the app: Open in Safari, then tick it) and
// in each Chromium browser (no app may install one there: Set up registers the helper, opens the
// browser's extensions page and shows the folder to load). Optional: never a problem dot.
import { api } from "../api.js";
import { field, group, h, header, toast } from "../ui.js";
import { NAME } from "../name.js";

const ROWS = [
  ["microphone", "Microphone", "Hears you while you dictate."],
  ["accessibility", "Accessibility", "Notices your shortcut in any app and pastes the text where your cursor is."],
];
const asked = new Set();  // asked this session and still not granted -> offer System Settings

export const id = "permissions";
export const title = "Permissions";
export const iconName = "lock";
export const slice = (s) => [s.permissions, s.browsers, [...asked]];

const status = (ok) => ok === true ? h("span", { class: "tag pass dot" }, "allowed")
  : ok === false ? h("span", { class: "tag err dot" }, "not allowed") : h("span", { class: "tag warn dot" }, "not asked yet");

export function render(state, { rerender }) {
  const p = state.permissions;

  function button(key) {
    if (p[key] === true) return h("button", { class: "btn ghost sm", onClick: () => api.openPermission(key) }, "System Settings");
    if (asked.has(key)) {
      return h("button", { class: "btn primary sm", onClick: () => api.openPermission(key) }, "Open System Settings");
    }
    return h("button", { class: "btn primary sm", onClick: async () => {
      try {
        const r = await api.requestPermission(key);
        if (r.opened_settings) toast(`Switch ${NAME} on in System Settings`);
        else if (r.status !== true) toast("macOS is asking — choose Allow / Open System Settings");
      } catch (e) { toast(e.message, true); }
      setTimeout(() => { asked.add(key); rerender(); }, 2500);  // still not granted? offer the settings page
    } }, "Allow…");
  }

  const allOk = Object.values(p).every((v) => v === true);  // macOS permissions only: browsers are optional
  return h("div", {},
    ...header("Permissions", `for ${NAME}`,
      allOk ? `All set. ${NAME} can hear you, notice your shortcut and paste the text.`
        : "Click Allow for each one; macOS shows its own prompt. Changes are picked up within a second — no restart needed."),
    group("macOS", ...ROWS.map(([key, name, desc]) => field(h("span", { class: "perm-name" }, name, status(p[key])), desc, button(key)))),
    group("macOS Services",
      field(`Read Aloud with ${NAME}`, `Select text in any app → right-click → Services → Read Aloud with ${NAME} (Stop Reading with ${NAME} is there too). Works even where the read shortcut can't get the selection.`,
        h("button", { class: "btn ghost sm", title: `Ask macOS to read ${NAME}'s Services again`, onClick: async () => {
          try { await api.servicesRefresh(); toast("Services list refreshed"); } catch (e) { toast(e.message, true); }
        } }, "Refresh")),
      field("Give it a key", `System Settings → Keyboard → Keyboard Shortcuts… → Services → Text → Read Aloud with ${NAME}.`,
        h("button", { class: "btn outline sm", onClick: () => api.servicesOpen().catch((e) => toast(e.message, true)) }, "Open Keyboard settings"))),
    browsersGroup(state.browsers),
    asked.size && !allOk ? h("p", { class: "opt-note" },
      `No prompt? macOS asks only once per app. In System Settings, switch ${NAME} on — or if it isn't listed, click + and add it from your Applications folder.`) : null,
  );
}

const safariStatus = (on) => on === true ? h("span", { class: "tag pass dot" }, "on")
  : on === false ? h("span", { class: "tag warn dot" }, "off") : h("span", { class: "tag" }, "not known yet");
const extStatus = (b) => b.extension === "on" ? h("span", { class: "tag pass dot" }, "on")
  : b.extension === "elsewhere" ? h("span", { class: "tag warn dot" }, "loaded from another folder")
  : b.extension === "unknown" ? h("span", { class: "tag warn dot" }, "can't tell")
  : b.extension === "off" ? h("span", { class: "tag warn dot" }, "switched off")
  : h("span", { class: "tag warn dot" }, "not loaded");

function browsersGroup(info) {
  const b = info || { safari: null, chromium: [] };
  const rows = b.chromium.filter((row) => row.installed);  // used once but gone: nothing to set up
  const setUp = (row) => async () => {
    try {
      const r = await api.browserSetup(row.key);
      // the folder is under the hidden ~/Library: the keys that reach it in Chrome's own picker (its path is copied)
      const steps = `In ${row.name}: switch on Developer mode, click Load unpacked, then press ⌘⇧G, ⌘V, Return, and Select` +
        (r.shortcut ? ` (or pick “${NAME} for Chrome” in your home folder)` : "");
      // one message (a second toast would take the first's place): the steps, then what couldn't be done
      toast(r.unregistered?.length ? `${steps}. ${NAME} couldn't write its helper's registration for ${r.unregistered.join(", ")} (macOS keeps that browser's files from it): run install.sh again in Terminal.` : steps);
    } catch (e) { toast(e.message, true); }
  };
  return group("Browsers",
    field(h("span", { class: "perm-name" }, "Safari", safariStatus(b.safari)),
      b.safari === true ? "Reads web pages aloud in Safari. Safari asks which sites it may read the first time it is used on one."
        : `${NAME} for Safari comes with the app: open Safari's Extensions settings and tick it. Safari then asks which sites it may read.`,
      h("button", { class: b.safari === true ? "btn ghost sm" : "btn primary sm", onClick: async () => {
        try { await api.browserSafari(); toast("Tick it in Safari's Extensions settings"); } catch (e) { toast(e.message, true); }
      } }, "Open in Safari")),
    ...rows.map((row) => field(h("span", { class: "perm-name" }, row.name, extStatus(row)),
      row.extension === "on" ? `Reads web pages aloud in ${row.name}${row.helper ? "" : " — click Set up so it can reach the app"}.`
        : row.extension === "unknown" ? `macOS doesn't let ${NAME} read ${row.name}'s files, so it can't tell which folder ${row.name} runs it from. To have your plugins' tabs, Set up shows the folder to load; Load unpacked it (it takes the place of any other).`
        : row.extension === "elsewhere" ? `${row.name} runs it from another folder, so your plugins' tabs aren't in it: Set up shows the folder to load; Load unpacked it (it takes the other's place).`
        : `Load it by hand once (${row.name} lets no app install it): Set up opens its extensions page and shows the folder to load.`,
      h("button", { class: row.extension === "on" && row.helper ? "btn ghost sm" : "btn primary sm", onClick: setUp(row) }, "Set up"))),
    rows.length ? null : field("Chrome and others", "No Chromium browser (Chrome, Edge, Brave, Opera, Vivaldi, Arc) on this Mac.", null),
    partsField(b.assembled),
  );
}

// plan 8: Waudio for Chrome built with the approved plugins' parts (their tabs follow Waudio's own)
function partsField(a) {
  const refused = Object.entries(a?.refused || {});
  if (!a || (!a.parts.length && !refused.length)) return null;
  const tabs = a.parts.map((p) => `${p.id}${p.adds.length ? ` (adds: ${p.adds.join(", ")})` : ""}`);
  return field("Plugin tabs",
    [tabs.length ? `${NAME} for Chrome is built with ${tabs.join("; ")}, in ${a.folder}.` : `${NAME} for Chrome is built in ${a.folder}, with no plugin tabs.`,
     ...refused.map(([id, why]) => ` Left out: ${id}, ${why}.`),
     a.linked ? "" : " After a change, reload it on the browser's extensions page (it reloads itself while it is connected)."].join(""),
    null);
}
