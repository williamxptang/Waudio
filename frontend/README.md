# Frontend — index

The settings window: one plain web page, no build step, no framework. The backend serves it to
this machine only (`backend/waudio/server/server.py`); each platform's shell shows it in a
window (Mac: `packaging/macos/Host.swift`), or it opens in a browser during development.
Look and feel: cream + steel-blue palette,
terracotta for the main action, Inter / JetBrains Mono / Instrument Serif.

| Path | Does |
|---|---|
| [`index.html`](index.html) | the shell: nav column, status box, main area |
| **css/** | |
| [`css/fonts.css`](css/fonts.css) | `@font-face` for the bundled fonts |
| [`css/tokens.css`](css/tokens.css) | colours, fonts, radii; light and dark |
| [`css/base.css`](css/base.css) | components: `.btn`, `.seg-pill`, `.tag`, `.switch`, fields, `.kbd`, `.opt-group`, `.field`, toast |
| [`css/settings.css`](css/settings.css) | window layout (nav + panes) and pane-specific bits |
| [`css/cards.css`](css/cards.css) | Speech's voice, persona and mood cards: tag tones (`--tag-*`), filter chips, raised cards (`--shadow-card`), the small age switch |
| [`css/hub.css`](css/hub.css) | the hub's pages: the route line (a service's backends as stations in the order calls go), state lines, fact tables, a token shown once, answers, the attention list, plugin progress |
| **js/** | |
| [`js/main.js`](js/main.js) | starts the page: nav, theme, polling status, re-rendering panes |
| [`js/api.js`](js/api.js) | every call to the backend API (one function per endpoint) |
| [`js/ui.js`](js/ui.js) | `h()` element builder, `group()` / `field()` rows, `fold()` (a group that opens), `toast()`, nav icons |
| [`js/hub.js`](js/hub.js) | the hub's words: backends named as the owner knows them (This Mac, the model server by the owner's name, Wbridge), their health in one word, the model server's engine states in a sentence |
| [`js/live.js`](js/live.js) | `live()`: data the page state doesn't carry (the model server, the call log, a plugin's page, a job) fetched while its element is on screen |
| [`js/components/route.js`](js/components/route.js) | `routeLine()`: the route line |
| [`js/panes/hub.js`](js/panes/hub.js) | System → Hub, in three tabs (`#hub/overview`, `#hub/server`, `#hub/access`; `#hub` alone: Overview), one file each in `js/panes/hub/` |
| [`js/panes/hub/overview.js`](js/panes/hub/overview.js) | the hub on or off, what needs you (or why it is off), the model server and who is allowed in a line each, the port |
| [`js/panes/hub/server.js`](js/panes/hub/server.js) | the model server's home and away addresses, connection tests and certificate trust, its name, the search key; folded: what happens when something fails or is busy |
| [`js/panes/hub/access.js`](js/panes/hub/access.js) | the token rule, who is allowed (daily cap and GPU priority under Limits), a new program (its token shown once), one-hour passes |
| [`js/panes/plugins.js`](js/panes/plugins.js) | System → Plugins: folders, quiet hours, each plugin's approval, off / on, forget, the microphone-alone answer, settings, page, actions (a yes asked here), jobs with progress and Cancel, problems, devices in use |
| [`js/components/controls.js`](js/components/controls.js) | `toggle`, `segmented`, `select` |
| [`js/components/tags.js`](js/components/tags.js) | `tag` and `chip` (Tag / Chip as plain DOM), `miniSeg`, a voice's tags (sex, race, accent, age, D·), `agesLabel` ("Adults only", on a mood's ages) |
| [`js/components/shortcut-recorder.js`](js/components/shortcut-recorder.js) | records a shortcut from key presses → backend format (`alt+d`, `double:alt_r`, `caps_lock`) |
| [`js/components/confirm.js`](js/components/confirm.js) | the double confirmation before deleting (Remove…? → Permanently delete…?) |
| [`js/panes/index.js`](js/panes/index.js) | the panes grouped and ordered by function (General incl. Sounds · Dictate · Speech · mac-driver · LLM · History · System: Model, Hub, Plugins, Troubleshoot, Shortcuts, Permissions · Developer) and the pane contract |
| `js/panes/general.js` · `shortcut.js` · `dictate.js` · `model.js` · `speech.js` · `permissions.js` | one file per settings page |
| [`js/panes/mac-driver.js`](js/panes/mac-driver.js) | mac-driver: on / off, its shortcut, Start / Stop, Show only, pictures and Screen Recording, its model, what it never touches and asks first (with your own apps, sites, words), how to stop it |
| [`js/panes/model/`](js/panes/model/) | the Model pane's pages, one per kind of model (`asr.js`, `tts.js`, `ocr.js`: Performance Low / Standard / High / Custom, the models it uses shown selected; `llm.js`: This Mac (the models folder, a card per language model, load / unload, idle unload, fast reading, and its Advanced settings, folded, with a button back to the usual values), then the model server's own LLM: Lite / Fast as cards, keep or unload, keep the GPU free, empty when idle, switched at the top of the pane and named in the URL (`#model/tts`); `model.js` lists them in `PAGES`; `common.js` holds the shared "Hide models this Mac can't run" switch and "Where it runs" (Local or the model server, its model as the server names it, and what happens when the model server fails, with the route line); `choices.js` draws the model server's models as cards from its API (a choice works by keyboard too) and each voice model's ⚙︎ beside its card: its sampling, kept on this Mac in `[hub] model_options`, or reset |
| [`js/panes/llm.js`](js/panes/llm.js), [`js/panes/llm/`](js/panes/llm/) | the LLM section: Wbridge's front end in one row of tabs (`#llm/overview`, `#llm/models`, `#llm/programs`, `#llm/services`, `#llm/settings`; `#llm` alone: Overview): `overview.js` (state and its one button, services with a test each, today's calls), `ask.js` (a question), `models.js`, `programs.js`, `services.js` (facts, list, load / unload, modes), `settings.js` (the options in three groups), `key.js` (Wbridge's key), `facts.js` (what Wbridge says of a service), `edit.js` (the row editor) |
| [`js/panes/history.js`](js/panes/history.js), [`js/panes/history/calls.js`](js/panes/history/calls.js) | History in two tabs (`#history/dictations`, `#history/calls`): every dictation; today's calls through the hub and the newest |
| [`js/panes/developer/`](js/panes/developer/) | the Developer section's pages (shown only in developer mode), switched at the top (`#developer/log`): `general.js` (what is running, each model's memory, keyboard hook test, the model server's engines and memory, the hub's callers), `asr.js` (model test with its speed), `tts.js` (a timed test sentence), `ocr.js` (run the OCR harness, its output and summary), `log.js` (live log tail: Both / Backend / App output, level filter, search, copy, Finder); `developer.js` lists them in `PAGES` |
| [`tools/speech-cards.mjs`](tools/speech-cards.mjs) | drives Settings → Speech in a headless Chrome for `backend/tests/test_speech_cards.py` |
| [`tools/hub-pages.mjs`](tools/hub-pages.mjs) | drives the hub's pages (Model → ASR / LLM, the LLM section, History → Calls, Hub, Plugins) in a headless Chrome for `backend/tests/test_hub_pages.py` and the `test_hub_*page*.py` checks |
| **fonts/** | Inter, JetBrains Mono, Instrument Serif (woff2, SIL Open Font License: fonts/OFL.txt) |

## Adding a pane

Create `js/panes/<name>.js` exporting `id`, `title`, `iconName`, `slice(state)` and
`render(state, { save, rerender })`, then add it to the right group in `js/panes/index.js`.
