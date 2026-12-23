# Writing a plugin for Waudio

A plugin adds something to Waudio: a page in its settings window, actions the owner can run, jobs that take a while,
and calls to the hub's four services (dictation, read-aloud, reading pages, the LLM). Waudio defines how a plugin is
built and behaves; a plugin follows this guideline, and a wish it doesn't cover is either declined or, if it helps
every plugin, added here for all. Waudio's host checks every rule below that can be checked, before any plugin code
runs and on every call; a plugin that breaks one is refused with a plain reason.

## A plugin is a folder

    my-plugin/
      waudio-plugin.json    the manifest (below)
      strings.json          the texts the owner sees, by key (optional): {"greet": "Say hello"}; the manifest
                            names one as "@greet" (name, description, action labels, setting titles)
      ...                   its program, in any language

A plugin's folder holds its code only (Finder's `.DS_Store` and `._*` files don't count): it never writes there (its fingerprint would change, and it would need the
owner's approval again). Its data goes in `WAUDIO_PLUGIN_DATA`.

The owner adds a plugin by putting its folder in the default plugins folder
(`~/Library/Application Support/Waudio/plugins/installed`; Settings → Plugins → Show in Finder), or by adding the folder
that holds it with Add folder… there (config.toml `[plugins] dirs`). With no plugin in either, Waudio runs exactly as
without this feature. The example, `examples/hello-hub`, is in no plugins folder: copy it into one to try it.

## The manifest: `waudio-plugin.json`

Unknown keys are refused, so a typo never passes silently.

| Key | What it is |
|---|---|
| `id` | a stable name that never changes: 2 to 41 lower-case letters, digits, `.`, `-` (e.g. `example.hello`) |
| `name` | what the owner sees |
| `version` | the plugin's own version (`MAJOR.MINOR.PATCH`) |
| `waudio_api` | the guideline versions it was written for, `">=1,<2"` style; out of range: flagged and skipped |
| `description` | one plain sentence |
| `private` | required: `true` for a plugin of the owner's own (never in a public build), `false` for a public one |
| `run` | how to start it: a list, the program first (`["python3", "plugin.py"]`), run in the plugin's folder; optional for a plugin whose only part is `extension` (then it has no process and no actions) |
| `uses` | `{"required": [...], "optional": [...]}` of the hub's services: `asr`, `tts`, `ocr`, `llm`, `speak` |
| `devices` | the devices it needs, finely: `mic`, `speaker`, `airplay`, `bluetooth`, `serial`, `board:<id>` |
| `actions` | `[{"id", "label", "kind", "audible", "changes_state", "remember"?}]`: `kind` is `action` (up to 2 min) or `job` (up to 15 min); `remember` (only with `changes_state`): the label of the Allow dialog's third button, e.g. "Allow, and remember this site" |
| `extension` | its part of Waudio for Chrome: the path of its `part.json` (below, "An extension part") |
| `settings` | its settings, as a small JSON Schema: `{"key": {"type": "string" / "number" / "boolean", "title", "default", "enum"?, "format"?}}`; the owner sets the values in Settings → Plugins, and the plugin gets them in its hello. `"format": "hosts"` (a string setting): Settings shows a summary and an editor window with None, All sites and a list of web hosts; the value is `""` (none), `"*"` (every site of the web: a plugin still refuses this Mac, the home network and plain addresses unless listed by name) or the hosts separated by commas. The plugin still checks what it gets (a value may be edited by hand) |

A plugin never chooses its own time limits, quiet hours or whether an action needs the owner's yes: Waudio's settings
decide those. It only declares what its actions are (`audible`, `changes_state`).

## One process, its calls as lines of JSON

Waudio starts the plugin's program (`run`) the first time it is needed (after checking its fingerprint again) and
stops it after a while unused. It is one long-lived process per plugin, in its own process group, a child of Waudio
(never detached): no terminal, never a password prompt (a prompt is a failure). Its environment holds only what
Waudio gives it:

    WAUDIO_HUB_URL      the hub's address
    WAUDIO_PLUGIN_DIR   its folder
    WAUDIO_PLUGIN_DATA  a folder for its own data (kept between runs)
    WAUDIO_APP          the app's name in its paths (the hub's own: /v1/$WAUDIO_APP/ocr, /speak)
    PATH, HOME, LANG, TMPDIR   as Waudio's own; PYTHONDONTWRITEBYTECODE=1 (nothing compiled is written) and
                             PYTHONPYCACHEPREFIX in an empty folder of the host's for each run. Before every start,
                             the __pycache__ folders in the plugin's own folder go to the Trash; Python's own
                             compiled files beside their sources there aren't part of its fingerprint, anything else
                             in a __pycache__ (or reached through a link) is part of it. Don't run Python with -I or
                             -E: it then writes a __pycache__ beside your sources, which each start sends to the Trash
    SSH_AUTH_SOCK       the owner's ssh agent, when one runs, and only for a plugin that declares a board
                        (`board:<id>`: it reaches the board by ssh); the owner sees this when approving it

Its hub token is not in its environment (any program of the same user could read it there): it comes in the hello,
made for this run of its process, and is worth nothing once the process ends, however it ends.

It reads one JSON object per line on stdin and writes one per line on stdout (stderr goes to Waudio's log).

1. **Hello.** Waudio sends `{"hello": {"waudio_api": 1, "token": "wh_…", "granted": {"uses": [...], "devices": [...]},
   "settings": {...}}}`; the plugin keeps the token for its hub calls and answers `{"hello": {"ok": true}}` within 15 s
   (no answer counts as a crash).
2. **Calls.** `{"id": 7, "method": "status" | "check" | "action:<id>" | "job:<id>", "params": {...}}`; an action or a
   job also carries `"owner": {"asked", "remember"}` (see "Called from outside"). The plugin
   answers `{"id": 7, "result": ...}` or `{"id": 7, "error": {"kind", "message"}}`. A job may first send progress lines
   `{"id": 7, "progress": 0.4, "message": "…"}` at least every 10 s.
3. **Cancel.** `{"cancel": 7}`. A cancelled call still answers (`{"id": 7, "error": {"kind": "cancelled", ...}}`).
4. **Shutdown.** Waudio closes the plugin's stdin: the plugin finishes and exits.
5. **Asking the host.** The plugin may ask for a device: `{"request": "lease", "rid": "r1", "device": "mic",
   "exclusive": true, "priority": 0, "seconds": 120, "stream": true}`, or give one back:
   `{"request": "release", "rid": "r2", "device": "mic"}`. The host answers `{"reply": "r1", "result": {...}}` or
   `{"reply": "r1", "error": {"kind", "message"}}`; a mic lease with `"stream": true` names the Unix socket where the
   stream is read (by the plugin's own processes only). A device the plugin's manifest didn't declare is refused; so is
   a device that makes sound (`speaker`, `airplay`, `bluetooth`) in quiet hours.
6. **Its extension part** (with `"native": true` in its `part.json`). A message from its part comes as
   `{"part": <body>}`; the plugin sends one to its part with `{"request": "part", "rid": "r3", "body": {...}}`, answered
   `{"reply": "r3", "result": {"sent": 1}}` (how many browsers got it) or an error `not_ready` when no Waudio for
   Chrome is connected. Its process starts on its part's first message, like on a call.
7. **Being asked to let go.** When someone with a higher priority wants a device the plugin holds, the host sends
   `{"release_request": {"device": "mic", "by": "…"}}`; the plugin decides when to release it.
8. **A session grant.** When the owner Allows a program's session grant for the plugin, the host sends
   `{"granted": {"by": "<the program's name>"}}` (starting the process if need be): a moment to get ready for it.

### Time limits (the host's, by kind)

| Kind | Limit |
|---|---|
| `status`, `check` | 15 s |
| `action:<id>` | 2 min |
| `job:<id>` | 15 min, with a progress line at least every 10 s |

### The cancel ladder (the host's, for every plugin)

- **One call:** the cancel line → a grace set by kind (2 s for status and actions, 10 s for jobs, to hand back what
  they changed) → the plugin is restarted (its process group: SIGTERM, 2 s, SIGKILL).
- **Shutdown:** stdin closed → the same grace (a job's while one runs) → SIGTERM to the process group → 2 s →
  SIGKILL. Whatever it left running in its group ends too.
- A cancelled job that answers within its grace keeps its own answer (what it did, in its words).

Every wait is bounded. A cancel or a refusal ("denied") is a normal answer, not a crash.

### Crashes

A crash is an exit of its own, a missing hello, or a call that hung and had to be ended (an end the owner asked for,
by cancelling, is no crash). Whatever ends a plugin's process, its token, its leases and its mic stream end with it,
and what it left running in its process group too. A crashed plugin is started again on its next
use, at least 5 s later. After 5 crashes in 3 minutes it is turned off (it stays off when Waudio restarts) and listed
under **Hub → Overview** with the reason, until the owner turns it on again.

### Errors are typed

`{"kind": "not_ready" | "auth" | "fatal" | "user" | "cancelled" | "denied" | "timeout", "message": "…in plain words"}`
(any other kind is taken as `fatal`). A plugin never
retries in a loop: the host owns retries, their spacing and the "needs attention" list.

## What a plugin hands back

Waudio builds every page from its own parts; a plugin sends no HTML, CSS or script.

- `status` → `{"title": "…", "rows": [{"label", "value", "tone": "ok" | "warn" | "bad" | "info"}], "groups": [...]}`
- `check` → the same shape, as the answer to "is everything in place?"
- an action → `{"ok": true | false, "message": "…in plain words"}`
- a job → progress lines (`progress` 0 to 1, or null when it can't tell; a long hub call still sends one every few
  seconds: the host gives up on a job silent for 10 s), then `{"ok", "message"}`

Waudio rebuilds every answer in these shapes (anything else in it is dropped) and cuts long text: a title 120
characters, a label 80, a value 300, a message 500; at most 50 rows and 10 groups (a group holds no groups).

Text a plugin supplies is shown by Waudio; it is never given to a model as instructions.

## The hub

A plugin uses dictation, read-aloud, page reading and the LLM only through the hub's API (`WAUDIO_HUB_URL`), with its
own token, the one from its hello (`Authorization: Bearer <token>`). The hub lets it use only the services the owner granted (its
required `uses`, and the optional ones the owner didn't decline), up to the owner's daily cap for it (200 calls by
default), meters each call and logs it under the plugin's name. In quiet hours the hub refuses a plugin's `speak`,
whatever its action declared. A plugin never holds a backend's key.

One exception, the owner's choice: with `[hub] tokens = "local"` any program on this Mac may call the hub without a
token, a plugin too, and then its `uses` aren't enforced (Waudio lists this in **Hub → Overview**).

A plugin never guesses a name the hub didn't give it: a voice comes from `GET /v1/audio/voices`, an LLM profile from
`GET /v1/models`. The owner may route read-aloud to another backend at any time, and its voices go with it.

## Devices

Waudio owns every shared device: the microphone, the speakers and outputs, Bluetooth, AirPlay, serial ports, other
boards. A plugin never opens a shared device itself; it asks the host.

- **The registry.** Each device has a stable id and one entry; devices come and go (plugged in, unplugged: their
  leases end). Today Waudio registers this Mac's microphone (`mic`) and speakers (`speaker`). AirPlay receivers,
  Bluetooth speakers, serial ports and boards come with their drivers (a later plan); a plugin may declare them now,
  and the fake host has one of each.
- **Leases.** One lease per device, with its holder, a priority (0 to 10; the app's own uses stand above every plugin)
  and a release request (at most one every 5 s to the same holder). A lease ends on the plugin's release, its exit,
  the owner's cancel of one of its jobs, its time (on the second), or the device going; what came with it (the mic
  stream) ends with it. Only a plugin that is ready (approved as it is, not off) gets one. The settings window
  shows who holds what; Waudio's own dictation waits or says the mic is busy.
- **A measurement lease** (`mic`, exclusive): no other reader, and nothing of Waudio's records (dictation, a voice
  recording, the microphone check) while it lasts. It needs the owner's answer (Settings → Plugins): always, this time
  only, or no. The first ask puts it in **Hub → Overview**; after a No it isn't asked again. It is never granted
  while Waudio itself is recording.
- **The mic stream** (the same format for every reader; Waudio's own dictation still reads the mic itself today).
  The bytes, frame after frame: one kind byte (`H` a header, `C` a chunk), a 4-byte big-endian length, then the
  body. A header's body is JSON (below). A chunk's body is a 32-byte head, big-endian `>QQdII`: `seq`,
  `sample_index`, `host_time` (a double: seconds of the stream's own clock, as the header's `timebase` names it),
  `frames`, `flags` (1 gap, 2 overrun, 4 discontinuity), then the samples as 16-bit little-endian PCM. On this Mac the
  clock is PortAudio's stream time, the single latency is PortAudio's input latency, the safety offset is 0 (PortAudio
  doesn't give it), and `sample_index` counts the frames delivered (an overrun flag marks where some were lost).
  In words:
  `seq`, `sample_index`, `host_time` (when its first frame left the hardware), `frames`, `flags` (gap, overrun,
  discontinuity), then the 16-bit PCM. At the start and after every wake, a header: sample rate, channels, format, the
  clock's timebase, the device and stream latency and safety offset in frames, the buffer size, and one host-time ↔
  wall-clock pair. A slow reader never blocks the capture: its data is dropped and the gap flagged.

## The owner's policies

- An action with `changes_state` asks the owner each time (Settings can make it "always allowed").
- An `audible` action is refused in quiet hours (default 23:30–08:00, this Mac's time); a wrong `quiet_hours` setting
  turns plugins off rather than meaning "never quiet".
- A per-plugin cap on hub use (`[plugins] daily_calls`, 200 by default; the owner can change one plugin's in
  Settings → Hub → Who can use it, and a new approval keeps it).
- An optional `use` can be declined at approval; the measurement lease is answered separately (always, once, no).
- Forgetting a plugin forgets what the owner decided for it (grants, settings, off).
- "Off" stays off across restarts, until the owner turns the plugin on.

## Called from outside

A program of the owner's may run a plugin's actions through the hub: `POST /v1/waudio/plugins/<id>/actions/<action>`
with `{"params": {...}}`, and `GET /v1/waudio/plugins/jobs/<job>` for a job (docs/hub.md, "Session grants"). Only a
caller the owner let in may: one holding a session grant to that plugin (the owner's Allow in a dialog, an hour at
most), or one the owner gave `plugin:<id>`. Nothing changes for the plugin: the call comes to it as `action:<id>` or
`job:<id>` with the caller's `params`, under the same gates, limits and cap. The one difference is the owner's yes: an
action that `changes_state` (and isn't always allowed) asks the owner in a dialog at that moment, showing the caller's
name, the action and its params (whole: params too long to show are refused), and runs only on their Allow; no answer
within 2 minutes is a No, and a caller can never say yes itself. The call then tells the plugin what the owner
answered: `"owner": {"asked": true, "remember": false}` after Allow, `"remember": true` after the action's remember
button. `asked` is false for an action that is always allowed, and for the owner's own run in Settings. So a plugin meant to be called this way declares every action that changes something as
`changes_state`, and treats `params` as a stranger's input: checked, never run as code.

## An extension part

The public release's browser extension doesn't load plugin parts yet: there, everything else on this page works, this
part doesn't.

A plugin may add a part to Waudio for Chrome: a tab in its popup after Waudio's own (Read aloud, OCR), a background
module, content scripts, rule sets and pages of its own. Chrome loads one extension, so Waudio assembles it: its own
folder plus each approved, switched-on plugin's part under `plugins/<id>/`, the manifests merged, in the owner's order.
Approving, changing, turning off or forgetting a plugin assembles it again, and a connected Waudio for Chrome reloads
itself; Settings → Permissions → Browsers shows the folder to load (once, by hand: Chrome lets no app install it) and
what each part adds.

    my-plugin/extension/
      part.json        what it adds (below)
      tab.html         its tab, shown in an <iframe>; load /core/part-page.js first
      background.js    exports start(ctx)
      ...

`part.json` (unknown keys are refused):

| Key | What it is |
|---|---|
| `tab` | `{"label", "page"}`: its popup tab (label up to 24 characters) |
| `background` | one ES module exporting `start(ctx)`, called once, synchronously, when the service worker starts: add your Chrome listeners there |
| `content_scripts` | as Chrome's (`js`, `css`, `matches`, `exclude_matches`, `world`, `run_at`, `all_frames`, `match_about_blank`), paths inside the part |
| `rules` | static rule sets `[{"id", "path", "enabled"}]`; in Chrome their ids are `<plugin id>/<id>` (`ctx.rulesets(id)`) |
| `dynamic_rules`, `session_rules` | how many dynamic and session rule ids it needs: its own range |
| `permissions`, `host_permissions` | what it adds to the one extension, listed at approval |
| `web_accessible_resources` | as Chrome's, paths inside the part |
| `inbound` | `"messages"` (default) or `"none"`: then no message from a page, a content script or another part reaches it |
| `native` | `true`: it talks to its plugin's process over Waudio's link (the plugin needs `run`) |

Refused, with the reason in Settings: a key not in the table, a path outside the part, the permissions `background`
and `nativeMessaging`, a rule-set id used twice, and an assembly over Chrome's rule budgets (50 rule sets on, 30,000
static rules on, all parts' dynamic ranges 30,000, session ranges 5,000). A refused part is left out alone; the
others are assembled.

`ctx`, the part's view of the extension:

- `id`, `url(path)` (its own file's address), `path(p)` (its own file's path inside the extension, for
  `chrome.scripting.executeScript({files})`), `log(...)`;
- `storage` and `storage.session`: `get`, `set`, `remove` as `chrome.storage`, its keys stored as `plugin:<id>:<key>`;
  `storage.onChanged(fn)` hears its own keys only;
- `onMessage(fn)`: messages sent `{to: "<id>", ...}` (from its pages, its content scripts); `fn(message, sender)`
  returns the answer (or a promise of it);
- `rulesets(id)`, `dynamicIds` and `sessionIds` (`{first, last}`), `updateDynamicRules`, `updateSessionRules`,
  `getDynamicRules`, `getSessionRules`: a rule id outside its range is refused (a new assembly clears every dynamic rule
  once: add yours again in `start`; Waudio's own folder keeps no dynamic or session rules, so every id is a
  part's);
- `alarms.create(name, info)`, `alarms.clear(name)`, `onAlarm(fn)`: its own alarms only;
- `downloads.claim({origin, ms})` (the next downloads from that site, up to 10 s; no origin: any download),
  `downloads.expect(url, ms)` (that exact address, before any origin claim) and `downloads.own(downloadId)`,
  `onFilename(fn)`: Waudio keeps Chrome's one `onDeterminingFilename` listener and asks only the part that owns the
  download or claimed it last; `fn(item)` answers `{filename, conflictAction?}`, `"cancel"`, or nothing;
- `native.send(body)`, `native.onMessage(fn)`, `native.connected()` (with `native: true`).

Its pages load `/core/part-page.js`, which gives them `part.id`, `part.tab` (the browser tab the popup is for),
`part.storage` (the same keys), `part.send(message)` (to its background), `part.badge(text)` (its tab's count) and
`part.close()` (closes the popup).

**What a part is.** It runs inside Waudio for Chrome with all of the extension's combined permissions: there is no
browser sandbox between parts. What `ctx` keeps apart (storage keys, messages, alarms, rule ids, downloads) keeps parts
from colliding by accident, not a hostile one: any part's code could call Chrome itself, open Waudio's native port, or
read another part's keys. The guard is the owner's approval of exactly this code: the plugin's fingerprint covers its
part, and any change needs approving again before it is assembled.

## Trust and updates

At install the plugin's folder is fingerprinted (a hash of its files). Any change of code, `uses`, `devices` or
actions needs the owner's approval again. Nothing updates on its own. A private plugin is approved by the owner on
this Mac (no signature service).

**What these protections are, today.** A plugin runs as the owner's own user, so every limit above is a rule the
host enforces on what the plugin asks of it, not a wall: a plugin that set out to could read the owner's files, open
the microphone itself (macOS charges it to Waudio), write the host's own files, or reach the app through its other
local doors (the read-aloud socket other apps use). A plugin uses Waudio only through the hub and the host, as above.
What Waudio does about the rest: a plugin's token comes in its hello for one run and is never written down; the host's
records sit outside every plugin's data folder; and a changed plugin folder never starts again without the owner's new
approval (the fingerprint covers the folder: a program its `run` names elsewhere, or a file it loads from elsewhere,
is not covered). Install only plugins you trust, as with any program.

**Sandbox (proposed, pending a test).** On macOS each plugin may run under a profile Waudio writes: no microphone or
camera, no writes outside its own folders. The page shows "Sandboxed" or "Full access" for each plugin. Not in this
build: whether blocking the mic still lets sound play is still to be tested.

## Testing a plugin

Waudio ships a fake host and fake devices that speak this guideline (`python -m waudio.plugins.fakehost <folder>
status | check | run <action> [--yes]`): the same manifest check, process, protocol, gates and leases as the app, a
fake hub with the four services and a voice list (checking the plugin's token and uses), and a fake of every device
kind (a mic that hums; a speaker, an AirPlay receiver, a Bluetooth speaker, a serial port, a board). A plugin's tests
need no hardware and no running Waudio.

## Private plugins

A private plugin loads only from a folder in this Mac's own settings; a public build must contain no private plugin, no
path to one and no token.

## Changes to this guideline

A change a plugin would notice is announced with the version that removes the old way, at least 12 months ahead, with
warnings before errors.
