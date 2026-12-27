// Talks to backend/waudio/server/api.py. The page URL carries ?t=<token>; every call sends it
// back, so other web pages on this machine can't use the API. Once read it leaves the address (history,
// screen shares, copied links) and is kept for a reload of this tab only.
const KEPT = "waudio-token";
const given = new URLSearchParams(location.search);
const token = given.get("t") || sessionStorage.getItem(KEPT) || "";
if (given.has("t")) {
  sessionStorage.setItem(KEPT, token);
  given.delete("t");
  const rest = given.toString();
  history.replaceState(null, "", location.pathname + (rest ? `?${rest}` : "") + location.hash);
}

// A read the pages poll is given up on after this long: longer than the backend's own bounds (GET wbridge is the longest: five
// reads of 15 s from Wbridge's door), so only a call that would never answer is cut. Changing calls (a test, a load, a mode
// switch, a question) are never cut here: the backend bounds them
export const limits = { read: 120000 };
async function call(method, path, body, { read, ...opts } = {}) {
  const res = await fetch(`/api/${path}`, {
    ...(method === "GET" || read ? { signal: AbortSignal.timeout(limits.read) } : {}),
    method,
    headers: { "X-W-Token": token, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    ...opts,
  }).catch(noAnswer);
  const data = await res.json().catch((e) => (e.name === "TimeoutError" ? noAnswer(e) : { error: `HTTP ${res.status}` }));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function noAnswer(e) {
  throw e.name === "TimeoutError" ? new Error("No answer in time") : e;
}

export const api = {
  state: () => call("GET", "state"),
  set: (section, key, value) => call("POST", "settings", { section, key, value }),
  checkShortcut: (keys, mode) => call("POST", "shortcut/check", { keys, mode }),
  capture: (active, opts) => call("POST", "shortcut/capture", { active }, opts),
  models: (dir) => call("GET", "models" + (dir ? `?dir=${encodeURIComponent(dir)}` : "")),
  pickModelsDir: () => call("POST", "models/pick", {}),
  loadModel: () => call("POST", "model/load", {}),
  tryModel: (path, unloadCurrent = false) => call("POST", "model/try", { path, unload_current: unloadCurrent }),
  unloadModel: () => call("POST", "model/unload", {}),
  openPermission: (name) => call("POST", "permission/open", { name }),
  requestPermission: (name) => call("POST", "permission/request", { name }),
  browserSetup: (browser) => call("POST", "browsers/setup", { browser }),
  browserSafari: () => call("POST", "browsers/safari", {}),
  setLogin: (enable) => call("POST", "login", { enable }),
  openLogsFolder: () => call("POST", "open-logs-folder", {}),
  openCrashReport: () => call("POST", "crash-report/open", {}),
  previewPill: (body = {}) => call("POST", "pill/preview", body),
  placePill: (on, opts) => call("POST", "pill/place", { on }, opts),
  previewSound: (name, volume) => call("POST", "sound/preview", { name, volume }),
  logs: (offsets = {}) => call("GET", "logs?" + new URLSearchParams(offsets)),
  restart: () => call("POST", "restart", {}),
  runChecks: () => call("POST", "health/run", {}),
  hookTest: () => call("POST", "dev/hook-test", {}),
  devModels: () => call("GET", "dev/models"),
  devAsrTest: () => call("POST", "dev/asr-test", {}),
  devTtsTest: () => call("POST", "dev/tts-test", {}),
  devHarness: () => call("GET", "dev/harness"),
  devHarnessRun: (opts) => call("POST", "dev/harness/run", opts),
  devHarnessStop: () => call("POST", "dev/harness/stop", {}),
  readPreview: (mood) => call("POST", "read/preview", mood ? { mood } : {}),
  readStop: () => call("POST", "read/stop", {}),
  readRecord: (seconds) => call("POST", "read/record", { seconds }),
  readVoiceText: (name, text) => call("POST", "read/voice-text", { name, text }),
  readVoicePersona: (name, text, speed = 1) => call("POST", "read/voice-persona", { name, text, speed }),
  readMoods: (moods) => call("POST", "read/moods", { moods }),
  readPersonas: (personas) => call("POST", "read/personas", { personas }),
  readVoiceAge: (name, age) => call("POST", "read/voice-age", { name, age }),
  readLoad: () => call("POST", "read/load", {}),
  readUnload: () => call("POST", "read/unload", {}),
  ocrModels: () => call("GET", "ocr/models"),
  ocrPickModelsDir: () => call("POST", "ocr/models/pick", {}),
  // mac-driver and this Mac's language model (backend/waudio/server/driver_api.py)
  driverModels: () => call("GET", "driver/models"),
  driverPickModelsDir: () => call("POST", "driver/models/pick", {}),
  driverLoad: () => call("POST", "driver/load", {}),
  driverUnload: () => call("POST", "driver/unload", {}),
  driverToggle: () => call("POST", "driver/toggle", {}),
  driverAskPicture: () => call("POST", "driver/ask-picture", {}),
  history: (q, offset, limit) => call("GET", "history?" + new URLSearchParams({ q: q || "", offset: offset || 0, limit: limit || 200 })),
  historyCopy: (id) => call("POST", "history/copy", { id }),
  historyAgain: (id) => call("POST", "history/again", { id }),
  historySaid: (id, text) => call("POST", "history/said", { id, text }),
  historyAudio: async (id) => {  // a kept recording, as a blob URL for <audio>
    const res = await fetch("/api/history/audio?" + new URLSearchParams({ id }), { headers: { "X-W-Token": token } });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || `HTTP ${res.status}`);
    return URL.createObjectURL(await res.blob());
  },
  servicesOpen: () => call("POST", "services/open", {}),
  servicesRefresh: () => call("POST", "services/refresh", {}),
  historyDelete: (id) => call("POST", "history/delete", { id }),
  historyClear: () => call("POST", "history/clear", {}),
  // the hub and the model server (backend/waudio/server/hub_api.py)
  hub: () => call("GET", "hub"),
  hubCalls: (limit = 30) => call("GET", `hub/calls?limit=${limit}`),
  hubTest: (url) => call("POST", "hub/test", { url }),
  hubServerTrust: (url, fingerprint) => call("POST", "hub/server-trust", { url, fingerprint }),
  hubSearchTest: () => call("POST", "hub/search-test", {}),
  hubKey: (name, value) => call("POST", "hub/key", { name, value }),
  hubCallerAdd: (name, services, dailyCalls) => call("POST", "hub/callers/add", { name, services, daily_calls: dailyCalls }),
  hubCallerRemove: (name) => call("POST", "hub/callers/remove", { name }),
  hubCallerCap: (name, dailyCalls) => call("POST", "hub/callers/cap", { name, daily_calls: dailyCalls }),
  hubCallerPriority: (name, priority) => call("POST", "hub/callers/priority", { name, priority }),
  hubGrantRevoke: (id) => call("POST", "hub/grants/revoke", { id }),
  hubLlmTest: (profile, prompt) => call("POST", "hub/llm-test", { profile, prompt }),
  // Wbridge, the LLM bridge on this Mac (backend/waudio/wbridge.py): never its admin token
  wbridge: () => call("GET", "wbridge"),
  wbridgeStart: () => call("POST", "wbridge/start", {}),
  wbridgeRestart: () => call("POST", "wbridge/restart", {}),
  wbridgeStop: (when) => call("POST", "wbridge/stop", { when }),
  wbridgeOptions: (values) => call("POST", "wbridge/options", { values }),
  wbridgeBackends: (backends) => call("POST", "wbridge/backends", { backends }),
  wbridgeModels: (models) => call("POST", "wbridge/models", { models }),
  wbridgeCallers: (callers) => call("POST", "wbridge/callers", { callers }),
  wbridgeBackendModels: (backend) => call("POST", "wbridge/backend/models", { backend }, { read: true }),
  wbridgeModelAction: (backend, id, action) => call("POST", "wbridge/backend/model", { backend, id, action }),
  wbridgeBackendModes: (backend) => call("POST", "wbridge/backend/modes", { backend }, { read: true }),
  wbridgeBackendMode: (backend, mode) => call("POST", "wbridge/backend/mode", { backend, mode }),
  wbridgeTest: (backend) => call("POST", "wbridge/test", { backend }),
  wbridgeKey: (value) => call("POST", "wbridge/key", { value }),
  server: () => call("GET", "server"),
  serverMode: (mode, engine = "llm") => call("POST", "server/mode", { mode, engine }),
  serverPin: (engine) => call("POST", "server/pin", { engine }),
  serverFree: (engine) => call("POST", "server/free", { engine }),
  serverFreeAfter: (seconds) => call("POST", "server/free-after", { seconds }),
  serverReserve: (seconds) => call("POST", "server/reserve", { seconds }),
  // plugins (backend/waudio/plugins)
  plugins: () => call("GET", "plugins"),
  pluginsRescan: () => call("POST", "plugins/rescan", {}),
  pluginApprove: (id, decline = []) => call("POST", "plugins/approve", { id, decline }),
  pluginOff: (id) => call("POST", "plugins/off", { id }),
  pluginOn: (id) => call("POST", "plugins/on", { id }),
  pluginMove: (id, earlier) => call("POST", "plugins/move", { id, earlier }),
  pluginAddFolder: () => call("POST", "plugins/add-folder", {}),
  pluginRemoveFolder: (path) => call("POST", "plugins/remove-folder", { path }),
  pluginShowFolder: (path) => call("POST", "plugins/show-folder", { path }),
  pluginForget: (id) => call("POST", "plugins/forget", { id }),
  pluginSettings: (id, values) => call("POST", "plugins/settings", { id, values }),
  pluginGrant: (id, permission, answer) => call("POST", "plugins/grant", { id, permission, answer }),
  pluginPage: (id) => call("GET", `plugins/page?${new URLSearchParams({ id })}`),
  pluginCheck: (id) => call("POST", "plugins/check", { id }),
  pluginRun: (id, action, confirmed = false) => call("POST", "plugins/run", { id, action, confirmed }),
  pluginJob: (id) => call("GET", `plugins/job?${new URLSearchParams({ id })}`),
  pluginCancel: (id) => call("POST", "plugins/cancel", { id }),
};
