# macOS app

| File | Does |
|---|---|
| [`Host.swift`](Host.swift) | the app itself: starts the backend as a child (so macOS gives the permissions to Waudio, not Python); **owns the permission checks and prompts** and reports them to the backend over stdin; opens the settings window (WKWebView) with a Dock icon while it is open; quits with the backend |
| [`MacDriver.swift`](MacDriver.swift) | mac-driver's eyes in the app: the front window's controls and picture, the ring that shows what would be used, the owner's own mouse ([mac-driver](../../backend/waudio/mac_driver/README.md)) |
| [`Info.plist`](Info.plist) | bundle info; `WAPython` is filled in at build time (`WASource`, the checkout it was built from, is information only) |
| `Info.plist` NSServices | "Read Aloud with Waudio" / "Stop Reading with Waudio" in the Services menu; Host.swift's ServiceProvider sends the text to the engine as `WAUDIO_READ ["…"]` |
| [`Helper-Info.plist`](Helper-Info.plist) | bundle info of the two helpers, `Contents/Helpers/Waudio Engine.app` (the backend) and `Waudio Models.app` (a model worker, one per loaded model, gone when it unloads): Python under Waudio's name and icon, so Activity Monitor shows them rather than "Python" |
| [`build_app.sh`](build_app.sh) | `swiftc` + hand-assembled `.app` + signature (Apple Development identity, else ad-hoc) → `~/Applications/Waudio.app` |
| [`copy_llm_engine.py`](copy_llm_engine.py) | `python3 packaging/macos/copy_llm_engine.py`: copies oMLX 0.8.7's engine (its Python, code and the libraries the engine imports, about 860 MB of APFS clones) out of the oMLX app into `~/Library/Application Support/Waudio/mac-driver/engine`, for mac-driver's language model; run once, and again when a newer Waudio asks for another oMLX version |

The other Mac-specific code is Python: [`backend/waudio/platforms/macos.py`](../../backend/waudio/platforms/macos.py)
(keys, paste, Caps Lock, permissions, folder picker, login item).

**The app carries its own code**: `build_app.sh` copies `VERSION`, `backend/waudio`, `frontend/`, `browser/`,
`config.example.toml` and the two Chrome helper files into `Contents/Resources/app/` (the repo's layout, no
`__pycache__`, tests or `tools/`). The host runs the engine from `Resources/app/backend`, so the installed app needs
no checkout (and no permission to read `~/Documents`). Its settings are `~/Library/Application Support/Waudio/config.toml`
(the host sets `WAUDIO_CONFIG`), apart from the checkout's `config.toml`. The first build of the default
`~/Applications/Waudio.app` copies the checkout's `config.toml` there when the app has none (never over an existing
one, never for another `OUT`, and it says so); with no checkout `config.toml` the app starts from
`config.example.toml` (the engine logs "settings: … made from config.example.toml"). Its bytecode goes to
`~/Library/Caches/Waudio/pycache`, never into the signed bundle. The host also handles SIGTERM, SIGINT and SIGHUP like
Quit. Quitting closes the engine's stdin first, so it runs its own quit (the engine quits by itself whenever the
app's pipe closes, run on its main thread); the host waits 4 s for it, then SIGTERM, then SIGKILL 5 s later.

**Rebuild** after changing **any code**, not only `Host.swift`: Python, frontend and `browser/` edits reach the
installed app only through a rebuild (menu bar → Restart restarts the same bundled code). Also after changing
`Info.plist`, the icon or the version, or moving Python.

**Signing:** `build_app.sh` signs with your *Apple Development* identity when the keychain has one
(override with `SIGN_ID=…`; `SIGN_ID=-` = ad-hoc). macOS then knows Waudio by that identity, so
the permissions survive rebuilds (for a stable identity only). With ad-hoc signing macOS ties them to the exact
build, and any code edit is a new build (the build prints a warning): after a rebuilt host it finds a stale record, silently refuses to ask again, and the app is missing from
the lists. Fix for a stale record: `tccutil reset Accessibility com.example.waudio` (and
`Microphone`), then open the app: it asks again by itself.

Logs: `~/Library/Logs/Waudio/waudio.log` (backend), `host.log` (everything the backend prints).
