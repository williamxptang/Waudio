# Calling the hub

The hub is Waudio's one local API for dictation, read-aloud, page reading and the LLM, at `http://127.0.0.1:8686`
(this Mac only). Every call sends its caller's token (`Authorization: Bearer wh_…`, made in Settings → Hub → Who can use it).
The calls themselves are listed in `backend/waudio/hub/server.py`; this page is for programs that use the LLM.

## The LLM goes to Wbridge

Wbridge is a separate program, not part of this repository and not published yet. Without it the hub's dictation, read-aloud and
page reading work as they do with it; its LLM calls answer `503`.

Every LLM call (`/v1/chat/completions`, `/v1/completions`, `/v1/models`) goes to Wbridge, the LLM bridge on this Mac
(below): the hub has no LLM profiles, providers or routing of its own. A program asks for a **Wbridge profile** by its
name in `"model"` (`default` when it names none); `GET /v1/models` lists the profiles this caller may use (only to a caller allowed the LLM; with Wbridge down the list is empty and a short `wbridge` note says why: the dictation, read-aloud and page-reading catalog is there all the same), as Wbridge
names them. A caller's grants by profile name (`profiles` in `callers.json`) are checked against those names.

## What each answer says

- `X-Waudio-Backend`: `wbridge`, or `wbridge:<backend>` when Wbridge says which of its own backends answered.
- The answer is Wbridge's own: its status, content type and body, streamed as it arrives (event streams, error events and
  non-200 answers as they are). What a prompt too long for a model looks like is Wbridge's to say.

## OpenCode

Add the hub as a provider in `~/.config/opencode/opencode.jsonc`, one model per Wbridge profile. OpenCode picks its small
model for titles and summaries only from names it knows (Haiku, Flash, Nano …), so a hub profile is used for them only
when `small_model` names it; its conversation summaries (compaction) use the `compaction` agent's model. Keep that on a
profile with a large context: a summary's input is the whole conversation.

```jsonc
{
  "provider": {
    "hub": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Waudio hub",
      "options": { "baseURL": "http://127.0.0.1:8686/v1", "apiKey": "wh_…" },
      "models": {
        "default": { "limit": { "context": 98304, "output": 8192 } },
        "small": { "limit": { "context": 32768, "output": 2048 } }
      }
    }
  },
  "model": "hub/default",
  "small_model": "hub/small",
  "agent": { "compaction": { "model": "hub/default" } }
}
```

`limit.context` is what lets OpenCode summarize a conversation before it is too long: set it to the context of the
profile's model. `small` here is a Wbridge profile the owner made; sub-agents can use another through `agent.<name>.model`.

## Wbridge: the LLM through the bridge on this Mac

Every LLM call (`/v1/chat/completions`, `/v1/completions`, `/v1/models`) goes to Wbridge's pass-through at
`http://127.0.0.1:11434/route/v1` (`wbridge_url`: plain http on this Mac only, any port), after the hub's own token check and count. The request goes on byte for byte (a body with no `model` gets `"model": "default"` written in, nothing else changed; a `model` that is
not a non-empty string is a `400`);
`model` names a **Wbridge profile**; the hub's fallback and cool-downs play no part in the LLM (they route dictation, read-aloud and page reading); the answer
is piped back as it arrives, unparsed: Wbridge's own status, content type and body (event streams, error events and
non-200 answers included), with no stall limit of the hub's, only a 10-minute read limit; a caller that leaves closes the connection to Wbridge.
Which backend answered: if Wbridge's answer carries `X-Waudio-Backend` or `X-Wbridge-Backend` (a short name such as `claude`,
`gpubox`; Wbridge should send one of them), the hub's own `X-Waudio-Backend` says `wbridge:<that>`, else `wbridge`. Wbridge's key is in this Mac's keychain under the name
`wbridge` (Settings → LLM → Settings); it is optional: only a program or plugin asking the LLM through the hub needs it, so without one that call is refused and nothing else is said. A saved key Wbridge refuses is on the attention list; Wbridge being off is not (its page says it). An older config.toml's `llm`, `llm_profiles`, `providers` and `llm_via` are still read, and ignored, whatever they hold. A key an old provider left in the keychain is never deleted by the hub: the start names such providers once in the log, and the owner removes one by saving it an empty key (`POST hub/key`, a name like an old provider's) or in Keychain Access. Wbridge not answering is a `503`: `{"error": {"message": "Wbridge isn't running", "type": "busy", "code": 503}}`.
Dictation, read-aloud and page reading are not touched.

Settings → LLM → Overview starts and stops it and edits its settings through its **admin door**
(`backend/waudio/wbridge.py`; what a program must answer to stand in Wbridge's place).
Unknown fields are ignored, missing ones are shown as unknown. Every call: `Authorization: Bearer <contents of
~/Library/Application Support/Wbridge/admin-token>` (read on each call, never sent to the page), no `Origin`, and
`Host: 127.0.0.1:<the port of the configured address>`.

| Call | Answer |
|---|---|
| `GET /admin/status` | `{version, pid, started (ISO), options: {NAME: {value, source}}, inflight: {profile: n}, stopped_mark, stopping: "idle" \| "now" \| null, today: {date, <group>: {label?, calls, fallbacks, <map>?: {name: {calls, fallbacks}}}, ..}, backends: {<name>: {label?, login?, health?, served?, key?, url?, spends_call?}, ..}}`. No ok/error per backend: that comes from the test call. The page names no group or backend: it draws each one listed, a backend by the fields it has (`login` `"keychain" \| "saved token" \| "refused"`, else `health` or `served` where `answers…` is good and a missing `health` is "unknown" and red, with the key note added when `key` is there; else `key`). A test spends one real call when `spends_call` is true (a backend with a `login` and no `spends_call` is taken to): a backend that makes real calls should send `label`, `login` and `spends_call` and each group or backend by its `label`, else its key (the group `wbridge`, the calls programs make through it, is shown as "Programs"). |
| `GET /admin/options` | `{options: {NAME: {value (saved or null), in_force, source, applies: "live" \| "next start", pending_restart?, label?, help?, kind?, default?}}, file_error?}`. The page draws every option listed, in the order listed. `label` (text), `help` (text) and `kind` (`"text"` \| `"number"` \| `"bool"`) are optional: without them it shows the NAME, no help, and a kind guessed from `value` (else `in_force`, else `default`; Wbridge should send `kind` for an option whose value can be null; `"boolean"` is taken as bool, `"integer"`, `"int"` and `"float"` as number): `true`/`false` a three-way choice (On, Off, the file beside Wbridge's code), a number a number box, anything else text; an option whose value is an object or an array is shown read-only. A group of today's counts that is only a map of named counts is drawn as one line per count. |
| `PUT /admin/options` `{NAME: value \| null}` | only the changed names, `null` removes a saved value; answers like `GET` |
| `GET /admin/backends` | `{backends: [{name, kind, source: "built-in" \| "route.json", url?, models?, key_env?, key_set, pinned, cert_sha256?, wake_503?}], route_json_error?}`; `PUT {backends: [..]}` holds route.json's backends only (its built-in backends are shown, not edited) and answers like `GET`. Fields: `name`, `kind`, `url`, `models`, `key_env` (`ROUTE_<NAME>`), `cert_sha256`, `wake_503` |
| `GET /admin/models` | `{models: {name: {tries: ["backend:model", ..], params, label?, help?, source: "built-in" \| "route.json"}}, aliases: {alias: model}, route_json_error?}`; `PUT {models: {..}}` is route.json's whole set of models (a built-in one is replaced, not removed) and answers the same view; a save that would leave a caller's choice with no working model is a `400` naming the choice |
| `GET /admin/callers` | `{callers: {<name>: {label, help, choices?: {<choice>: {gm, aux, gm_effort?, aux_effort?, gm_fallback?, aux_fallback?, length ("dynamic" \| "short" \| "long" \| "none"), label?, help?, source}}, builtin_choices?, from_route_json?, route_json_error?}}}`; a caller with no `choices` (the template for every other program) takes no PUT; `PUT {callers: {<name>: {choices: {..}}}}` is that caller's whole set of choices (the GET's own body can go back) |
| `GET /admin/backends/<name>/models`, `POST .../models/<id>/load`, `.../unload` | a backend whose `controls` list has `"models"`: `{models: [{id, loaded, loading, label, context?}]}`; `{ok, id, loaded}`; one action at a time per model (`409`), an id has no slash, `?`, `#`, `%`, `..` or control character (`400`) |
| `GET /admin/backends/<name>/modes`, `POST .../mode` `{mode}` | a backend whose `controls` has `"mode"`: `{current, default, next, problem, state, running, modes: [{name, about, model, slots, ready_s, ram_mib}]}` (absent values `null`); the switch is answered as the backend answers, its `400`, `409` and `403` with their own words |
| `POST /admin/test/<backend>` | `{ok, seconds, error?}` (names `[a-z0-9._-]`; Claude: one small real call) |
| `POST /admin/stop` `{when: "idle" \| "now"}` | `202 {stopping}`; a repeat is `409`, "now" after "idle" is allowed; Wbridge writes its `stopped` mark, then exits |

`/admin/profiles` is the old name of `/admin/models` and is not used. Each backend in `GET /admin/backends` and `GET /admin/status` has a `controls` list (`[]` for none); a control it lacks is a `404`, a backend that is off or refuses is a `502` with a plain reason. A `403` under `/admin/backends/` that carries an `error.message` is the backend's refusal and is shown in its words; only a `401`, or a `403` with no message, is taken as the control token being wrong. The page reads a list within 15 s; a load or a switch may take up to 120 s, and one that runs out of time says it is still working and that the list shows the result when it ends.

Errors are `{"error": {"message": "…"}}` with no field: `400` a refused value (the page shows the message next to the setting or
row it saved), `401` token, `403` Origin or Host, `404` on the public port or with no door, `409` a broken `options.json` or
`route.json` (shown as it is, e.g. "options.json is broken: …") or a second stop. A `404` on `/admin/status`, or no `admin-token`
file, is "Wbridge has no control door yet". **A key is never typed in the app**: a route backend's key goes in Wbridge's own `.env`
beside `server.mjs` as `ROUTE_<NAME>=<key>`; the page shows `key_set` and says so. (The hub's own `wbridge` key, for `/route/v1`,
is a different thing and stays in this Mac's keychain.) The page's state also follows `stopped_mark` and `stopping`.
**Start** removes `~/Library/Application Support/Wbridge/stopped` and runs `launchctl kickstart gui/<uid>/com.wbridge.watchdog`
(Wbridge answers about 10 s later); **Restart** stops when idle, waits until it no longer answers (at most 15 minutes), then starts.
The app's own endpoints: `GET wbridge`, `POST wbridge/start`, `wbridge/restart`, `wbridge/stop`, `wbridge/options`,
`wbridge/backends`, `wbridge/models`, `wbridge/callers`, `wbridge/backend/models`, `wbridge/backend/model` (load or unload),
`wbridge/backend/modes`, `wbridge/backend/mode`, `wbridge/test`, `wbridge/key` (server/hub_api.py); the page asks a backend only for the controls its `controls` list names.

## Searching the model server's collections

A caller the owner allowed **Search** (Settings → Hub → Who can use it) reaches the model server's search through the hub,
in the server's own shapes: `GET /v1/vector_stores` (the collections), `POST /v1/search` and
`POST /v1/vector_stores/<collection>/search` (OpenAI's search results), and `POST /mcp` (its tools over MCP). The hub
adds its own search key (Settings → Hub → Model server, kept in this Mac's keychain); the caller sends only its own
token, and never sees that key. The key is kept for the server it was saved for (its certificate): a server trusted
later never gets it, until its own key is saved.

## Session grants: a plugin's actions from a program that keeps no token

A program that keeps nothing between its runs (Claude Code calling `curl` from its shell, a one-off script) doesn't
hold a long-lived token. (The settings page calls a session grant a **one-hour pass**.) It asks the owner for a **session grant** to one plugin, and the owner allows it in a dialog.
A long-lived caller can be given a plugin instead: the owner adds it with the service `plugin:<id>` (the settings
page's `hub/callers/add` with `services: ["plugin:<id>"]`); then its token is enough, and the owner's Allow is still
asked for each action that changes something. A job is its own caller's token's: no other caller can read it, nor another program giving the same name. A
long-lived caller the owner said No to three times in 10 minutes isn't asked again for 5 minutes (its actions that
change something are refused meanwhile). A grant ends
too when its plugin changes (a new approval is for new code, and a grant was for the old).

1. Ask, with no token, naming yourself, the plugin and a code of three short words you also show the owner where they
   are looking (Claude prints it in the chat):

   ```bash
   curl -s http://127.0.0.1:8686/v1/waudio/grants -H 'Content-Type: application/json' \
     -d '{"caller": "claude-code", "plugin": "examples.hello-hub", "code": "maple-tiger-seven"}'
   # {"ask": "…", "poll": "/v1/waudio/grants/…", "wait_s": 120}
   ```

   The owner sees "A program calling itself “claude-code” asks to use Hello, hub for 60 minutes. Code:
   maple-tiger-seven" and allows it only if the code matches. One ask is open at a time; a program asks at most 3 times
   in 10 minutes and all programs together 6, after a No it isn't asked again for 5 minutes, and after 2 No's (to any
   program) no ask is shown for 5 minutes: a program renaming itself gains nothing. The other side of these limits:
   any program on this Mac can use them up (6 asks, even for plugins that don't exist), and a real ask then waits. A name is the program's own claim:
   two programs that give the same name share its pauses and its day's cap.
2. Poll `GET` the `poll` path every few seconds: `{"state": "pending"}`, `"denied"`, or once
   `{"state": "allowed", "token": "wg_…", "expires_in": 3600, "idle_s": 600}` (the token is given this once).
3. Call the plugin's actions with it. An action answers `{ok, message}`; a job answers `{job}` at once, and
   `GET /v1/waudio/plugins/jobs/<job>` gives its progress and, once done, its answer:

   ```bash
   curl -s http://127.0.0.1:8686/v1/waudio/plugins/examples.hello-hub/actions/ask \
     -H "Authorization: Bearer $(cat "$TMPDIR/claude-waudio-grant")" -H 'Content-Type: application/json' -d '{"params": {}}'
   ```

   An action that changes something waits for the owner's Allow (up to 2 minutes) before it runs, unless the owner
   set it to always allowed: allow at least 4 minutes for its answer. A No is `403`; three of the owner's No's end the grant (a dialog that never got its turn isn't a No). Polling a
job doesn't count toward the day's cap. The
   dialog shows the params whole, so params longer than 300 characters are refused (`400`) rather than shown cut (an
action's body is at most 1 MB). A
   grant's calls count toward a day's cap of 1000 (`grant.<caller>`), and a grant can't read the hub's lists
   (`/v1/models`, status) either.

A grant reaches only that plugin's actions (not the LLM or any other service), lasts an hour at most, ends after 10
minutes unused, and ends at once when the owner revokes it (Settings → Hub → Who can use it, under One-hour passes), when the plugin is
turned off or forgotten, or when the hub restarts. The hub keeps only its hash, in memory. Keep the token in an
owner-only file of the session's own (`umask 077`), never in a repository, never printed: when it ends, ask again.

**What a grant protects, and what it doesn't.** With no grant open, no program can use a plugin through the hub. A
web page can never call the hub (its Origin is refused). A program running as the owner while a grant is open could
read the grant's file and use it until it ends; it could also, with Accessibility permission, click a dialog's Allow
itself: the code shows the owner which ask they are answering, not who clicks. A caller that hangs up while its
dialog is open doesn't close it: answer No to what you didn't expect.
