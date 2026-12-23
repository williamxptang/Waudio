// The hub's words: backends named as the owner knows them, their health in one plain word, the services by what
// they do. Shared by the Model pages, the Hub pane and the Developer page.
export const BACKEND = { mac: "Local", server: "Model server", wbridge: "Wbridge" };
// The names: the model server's own (the name it gives itself, which the hub passes on as server_name); taken from the
// hub's settings before each draw
export function learnNames(settings) {
  if (settings?.server_name) BACKEND.server = settings.server_name;
}
export const SERVICE = { asr: "Dictation", tts: "Read-aloud", ocr: "Page reading", llm: "LLM" };

// [word, tone] for a backend's health (router.status: ready, busy = resting after a failure, offline, not ready, unknown)
export function health(h) {
  if (!h) return ["Not set up", "neutral"];
  switch (h.state) {
    case "ready": return ["Ready", "pass"];
    case "busy": return ["Resting after a failure", "warn"];  // (no countdown: the page isn't redrawn each second)
    case "offline": return ["Offline", "err"];
    case "not ready": return ["Not ready", "warn"];
    default: return ["Checking…", "neutral"];
  }
}

// A model server engine's state in words (its server's /status: ready, stopped, starting, unloaded …, and the GPU queue)
export function serverWords(engine, queue) {
  if (!engine) return ["Not on the model server", "neutral"];
  const card = queue?.["0"];
  const waiting = card?.waiting?.filter((w) => w.engine === engine.name).length || 0;
  const running = card?.running?.[engine.name] || 0;
  const where = engine.device === "cpu" ? "on its CPU" : "on its GPU";
  const off = engine.state === "stopped" || engine.state === "unloaded";
  if (off && !waiting && engine.device === "gpu") {  // emptied off the GPU: why, and that only a call brings it back
    if (card?.reserved_until != null) return ["Off: the GPU is kept free for you", "neutral"];
    if (card?.freed?.[engine.name] === "owner") return ["Unloaded by you: starts at its next call", "neutral"];
    if (card?.freed?.[engine.name] === "idle") return ["Off: the GPU was idle; starts at its next call", "neutral"];
  }
  switch (engine.state) {
    case "ready": return [running ? `Answering ${where}` : `Ready ${where}`, "pass"];
    case "starting": case "loading": return [`Getting ready ${where}`, "warn"];
    case "unloaded": return [waiting ? `Waiting for the GPU (${waiting} in line)` : "Resting: loads when asked", "neutral"];
    case "stopped": return [waiting ? `Waiting for the GPU (${waiting} in line)` : "Stopped: starts when asked", "neutral"];
    case "stopping": return ["Stopping", "neutral"];
    case "unloading": return ["Giving back its GPU memory", "neutral"];
    case "refused": return [`Can't start: ${engine.reason || "no room"}`, "err"];
    case "failed": return [`Failed: ${engine.reason || "see the model server's log"}`, "err"];
    default: return ["Changing", "neutral"];  // a state this page has no words for yet: never the raw name
  }
}
