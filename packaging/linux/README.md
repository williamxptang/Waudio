# Linux (not built yet)

The app shell for Linux goes here. Plan:

- Start `python -m waudio` from a `.desktop` file (Linux has no per-app permissions to inherit).
- Show the settings page: GTK WebKit window, or simply the default browser (the backend already does this when it runs without a host).
- Per-OS Python goes in `backend/waudio/platforms/linux.py`; its notes cover X11 vs Wayland.

## Model server (plan 6)

What the server promises its callers (paths, headers, states, the services planned next) is its contract, [`CONTRACT.md`](CONTRACT.md), version 1.0; a running server says what it offers at `GET /v1/contract`.

[`modelserver.example.toml`](modelserver.example.toml) is the model server's settings for `python -m waudio.modelserver`: the four
engines (the LLM in its lite mode, dictation on the CPU, read-aloud on the GPU, OCR in a model worker), their
measured memory and deadlines. Check a settings file with `python -m waudio.modelserver --config FILE check`.

Deploy to the server's Linux machine: `packaging/linux/deploy-linux.sh [COMMIT]` sends one
commit and [`install-release.sh`](install-release.sh), which checks the release before it replaces the running one,
keeps the previous for rollback, restarts the server and waits until every autostart engine is ready; if not, the
previous release comes back by itself. The server runs as the system service `waudio-server`
([`waudio-server.service.in`](waudio-server.service.in), filled in and installed by the installer when it
changed; `waudio-modelserver` before 0.6.70, which the installer takes out once the new one is in, puts back on a
rollback, and the new one never runs beside): started at boot, restarted after a crash, no swap, `MemoryMax=28G` for the
server and all its engines, a stop signalling the server only, which stops its engines itself. In `top`, `ps -e`, `pgrep`
and `ss -p` its front door shows as `waudio-server` and a model worker as `waudio-worker` (engines keep their own
names); `ps aux` and htop's full command lines still show the Python command that started it. Its front
door answers on `:8080` in **https only**, with its own certificate (`APP/tls/server.crt` and `server.key`, made by the
installer the first time and kept across releases; every install says its SHA-256 fingerprint). The hub on the Mac
trusts that one certificate (Settings → Hub → Model server → Test shows the fingerprint: compare it, then Trust) and checks
it on every connection before it sends anything; a new certificate must be trusted again. The engines listen on
127.0.0.1 only; a deploy is refused while a service
named in `DEPLOY_CONFLICTS` still runs (one that would hold the same port or GPU), and the service file keeps them
apart. Where it goes (`DEPLOY_HOST`, `DEPLOY_APP`, `DEPLOY_PYTHON`, `DEPLOY_WHEELS`, `DEPLOY_CONFLICTS`) is yours, never in
the code: the environment or `~/.config/waudio/deploy.env` (`KEY=value` lines, read, never run).
Every Trash step happens while the old server still runs; if anything fails after the stop, the previous code is
started again. Replaced code and what each deploy sent go to the Trash, never deleted; nothing is left in /tmp (often RAM) or in `incoming`. The settings are `APP/modelserver.toml` (made from the example the first time, never
overwritten; a deploy refuses settings without the front door and an engine with `role = "llm"`).
The server's packages are pinned in [`requirements-server.txt`](requirements-server.txt), each by its version and its
wheel's sha256 (`sha256sum <wheel>`, one line per package; keep one wheel per version in the wheels folder, or list
every acceptable wheel's hash on its line, as pip refuses any file whose hash isn't listed): when a release changes them,
the installer puts them into the server's venv from `DEPLOY_WHEELS` only (no internet), once the server
is stopped, and checks the release again with them; a failure, a release that isn't ready, or a rollback puts the
previous packages back before the previous code starts (`requirements.installed` is written only once a release with
those packages is ready). A rollback whose previous release refuses today's settings (a key only the new one knows)
puts back the settings it last ran with (`modelserver.toml.ok`; today's kept as `modelserver.toml.rejected.N`).
Whether a server runs is asked by [`server-held.py`](server-held.py), which reads the settings' lock and imports
nothing of the installed release (exit 0 held, 3 not, anything else: the check broke, which stops the deploy, never
passes for "no server"; after a stop it starts the unit again). A dropped connection lets the install finish there
by itself, and its files still go to the Trash.
