#!/bin/bash
# Deploys one commit of the model server to its Linux machine (DEPLOY_HOST, below).
#
#   packaging/linux/deploy-linux.sh [COMMIT] [--no-restart]
#
# Sends `git archive COMMIT` (VERSION, the server's own code in backend/waudio, packaging/linux) and that commit's install-release.sh to that machine,
# checks the archive arrived whole (sha256), and runs the installer: the release is checked before it replaces the
# running one, the previous one is kept for rollback, and (unless --no-restart) the server is stopped, started from the
# new code and waited for; if it isn't ready, the previous release comes back by itself. --no-restart is refused while
# the server runs (the running process would load new code into old).
# Files go to APP/incoming, never /tmp (often RAM), named for this run (a second deploy never overwrites a running one's
# installer or archive), and go to the Trash when the run ends. Every remote command is quoted (printf %q); ssh gives up
# on a dead connection.
#
# Where it goes is the owner's, never in the code: DEPLOY_HOST (an ssh host), DEPLOY_APP (the app's folder, default
# /opt/waudio), DEPLOY_PYTHON (its venv's python, default APP/venv/bin/python), DEPLOY_WHEELS (the packages' wheels,
# default APP/wheels) and DEPLOY_CONFLICTS (services that must not run while the server does, e.g. an older LLM unit
# holding its port and GPU), each from the environment or from DEPLOY_ENV_FILE (default ~/.config/waudio/deploy.env,
# KEY=value lines; nothing in it runs).
# Settings on the server: APP/modelserver.toml (made from packaging/linux/modelserver.example.toml the first time).
# The server runs as the system service waudio-server (waudio-modelserver before 0.6.70; owner 2026-12-09/11): the
# commit's service template, filled in and installed by the installer when it changed, enabled at boot, restarted after
# a crash, MemoryMax=28G. Its processes show as waudio-server (the front door) and waudio-worker (a model worker).
# Its front door speaks https with its own certificate (made by the installer the first time; the install says its
# fingerprint, which the hub on the Mac asks the owner to trust once).
set -euo pipefail
ENV_FILE=${DEPLOY_ENV_FILE:-$HOME/.config/waudio/deploy.env}
if [ -f "$ENV_FILE" ]; then  # KEY=value, read (never run); the environment wins over the file
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|'#'*) continue;; DEPLOY_HOST=*|DEPLOY_APP=*|DEPLOY_PYTHON=*|DEPLOY_WHEELS=*|DEPLOY_CONFLICTS=*) ;;
      *) echo "$ENV_FILE: can't read line: $line (KEY=value, keys DEPLOY_HOST, _APP, _PYTHON, _WHEELS, _CONFLICTS)" >&2; exit 2;; esac
    key=${line%%=*} value=${line#*=}
    value=${value%\"}; value=${value#\"}
    [ -n "${!key+set}" ] || printf -v "$key" '%s' "$value"
  done < "$ENV_FILE"
fi
[ -n "${DEPLOY_HOST:-}" ] || { echo "no DEPLOY_HOST: set it (the server's ssh host) in $ENV_FILE or the environment" >&2; exit 2; }
HOST=$DEPLOY_HOST
APP=${DEPLOY_APP:-/opt/waudio}
PY=${DEPLOY_PYTHON:-$APP/venv/bin/python}
CONFLICTS=${DEPLOY_CONFLICTS:-}
COMMIT=HEAD RESTART=1
for a in "$@"; do case "$a" in --no-restart) RESTART=0;; -*) echo "unknown option $a" >&2; exit 2;; *) COMMIT=$a;; esac; done
ROOT=$(git rev-parse --show-toplevel)
SHA=$(git -C "$ROOT" rev-parse --short "$COMMIT")
VER=$(git -C "$ROOT" show "$COMMIT:VERSION")
VER=${VER%%$'\n'*}  # its first line (no `| head`: with pipefail, head closing the pipe early fails the script)
[[ "$VER" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "VERSION's first line isn't a version: $VER" >&2; exit 2; }
# the service's name in that commit: waudio-server, or waudio-modelserver before 0.6.70 (a rollback to an older release
# installs its own); stop and start know both, so whichever runs is stopped and the commit's own starts first
if git -C "$ROOT" cat-file -e "$COMMIT:packaging/linux/waudio-server.service.in" 2>/dev/null; then
  UNIT=waudio-server OTHER_UNIT=waudio-modelserver
else
  UNIT=waudio-modelserver OTHER_UNIT=waudio-server
fi
ACTIVE="{ systemctl is-active -q $UNIT || systemctl is-active -q $OTHER_UNIT; }"
q() { printf '%q' "$1"; }
remote() { ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 "$HOST" "$1"; }
remote_n() { ssh -n -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 "$HOST" "$1"; }  # no input
# the server's own code only: what waudio.modelserver and its model worker import, nothing of this Mac's app or hub
# (Wbridge and its key stay on the Mac: test_deploy_linux checks both sides)
SERVER_CODE=""  # (those the commit has: an older release has no procname.py)
for p in backend/waudio/__init__.py backend/waudio/budget.py backend/waudio/priority.py backend/waudio/procname.py backend/waudio/modelserver backend/waudio/worker backend/waudio/engine; do
  if git -C "$ROOT" cat-file -e "$COMMIT:$p" 2>/dev/null; then SERVER_CODE="$SERVER_CODE $p"; fi
done
archive() { git -C "$ROOT" archive --format=tar "$COMMIT" VERSION $SERVER_CODE packaging/linux; }
RUN=$(date +%Y%m%d-%H%M%S)-$$
IN=$APP/incoming
TAR=$IN/$UNIT-$VER-$SHA-$RUN.tar
INSTALLER=$IN/install-release-$RUN.sh
TEMPLATE=$IN/$UNIT-$RUN.service.in
CONFIG=$APP/modelserver.toml
remote_trash() {  # what this run sent, to the model server's Trash (TRASH there, else gio trash), if it is still there
  remote_n "for f in $(q "$TAR") $(q "$INSTALLER") $(q "$TEMPLATE"); do [ ! -e \"\$f\" ] || \${TRASH:-gio trash} \"\$f\"; done" || true
}

echo "deploying $VER ($SHA) to $HOST:$APP"
# whether a server holds the settings' lock, asked on the model server by packaging/linux/server-held.py (this commit's): 0 yes,
# 3 no, anything else the check itself broke, never read as "no server". It imports nothing of the installed release,
# so it answers the same whichever release runs there (a release's own status command may say "not running" otherwise)
PROBE=$IN/server-held-$RUN.py
if [ "$RESTART" = 0 ]; then  # running = the unit is up, or any server (one started by hand too) holds the lock
  rc=0; git -C "$ROOT" show "$COMMIT:packaging/linux/server-held.py" \
    | remote "$ACTIVE && exit 0; $(q "$PY") - $(q "$APP/modelserver.toml")" || rc=$?
  [ "$rc" != 255 ] || { echo "can't reach $HOST" >&2; exit 255; }
  [ "$rc" != 0 ] || { echo "the server is running: deploy with a restart (no --no-restart), or stop it first" >&2; exit 2; }
  [ "$rc" = 3 ] || { echo "can't tell whether the server is running (its check broke): nothing was sent" >&2; exit 4; }
fi
set -f  # the names are split on spaces, never matched against files
for c in $CONFLICTS; do  # a service that must not run beside the server (it would hold its port or its GPU)
  [ "$RESTART" = 1 ] || break
  rc=0; remote_n "systemctl is-active -q $(q "$c") || systemctl is-enabled -q $(q "$c") 2>/dev/null" || rc=$?
  [ "$rc" != 255 ] || { echo "can't reach $HOST" >&2; exit 255; }
  [ "$rc" != 0 ] || { echo "$c still runs or starts at boot (DEPLOY_CONFLICTS: it would hold the server's port or GPU): stop and disable it first" >&2; exit 2; }
done
set +f
want=$(archive | shasum -a 256 | cut -d' ' -f1)
trap remote_trash EXIT
archive | remote "mkdir -p $(q "$IN") && cat > $(q "$TAR")"
got=$(remote_n "sha256sum $(q "$TAR")" | cut -d' ' -f1)
[ "$want" = "$got" ] || { echo "the release arrived damaged (sha256 $got, sent $want)" >&2; exit 3; }
git -C "$ROOT" show "$COMMIT:packaging/linux/install-release.sh" | remote "cat > $(q "$INSTALLER") && chmod +x $(q "$INSTALLER")"
git -C "$ROOT" show "$COMMIT:packaging/linux/$UNIT.service.in" | remote "cat > $(q "$TEMPLATE")"
git -C "$ROOT" show "$COMMIT:packaging/linux/server-held.py" | remote "cat > $(q "$PROBE")"
# the settings, the first time: written whole or not at all
remote_n "[ -f $(q "$CONFIG") ] || { tar -xOf $(q "$TAR") packaging/linux/modelserver.example.toml > $(q "$CONFIG.new") && mv $(q "$CONFIG.new") $(q "$CONFIG") && echo $(q "made $CONFIG from the example"); } || { [ ! -e $(q "$CONFIG.new") ] || \${TRASH:-gio trash} $(q "$CONFIG.new"); echo $(q "can't make $CONFIG") >&2; exit 1; }"
WHEELS=${DEPLOY_WHEELS:-$APP/wheels}
ARGS="--tar $(q "$TAR") --app $(q "$APP") --python $(q "$PY") --config $(q "$CONFIG") --wheels $(q "$WHEELS") --leftover $(q "$INSTALLER") --leftover $(q "$TEMPLATE") --leftover $(q "$PROBE")"
if grep -q -e '--conflicts)' <(git -C "$ROOT" show "$COMMIT:packaging/linux/install-release.sh"); then  # an older
  ARGS="$ARGS --conflicts $(q "$CONFLICTS")"  # release's installer has none (read whole: no pipe closed early)
fi
# the settings already on the model server are kept (never overwritten): a deploy that runs the server needs them to have the
# front door and an engine with role "llm", or the release is refused with the reason (the example has both)
if [ "$RESTART" = 1 ]; then
  # evaluated on the model server by the installer ($RELEASE_STARTED_AT is left for that shell); the service's limits
  # (KillMode=mixed, TimeoutStopSec, MemoryMax=28G, no swap) are in its service template; the commit's own name
  # starts, or (a rollback that put the other name's service back) the other one
  START="sudo -n systemctl start $UNIT 2>/dev/null || sudo -n systemctl start $OTHER_UNIT"
  # stopped = the unit is down and no server holds the settings' lock. A server started by hand (the lock held while
  # the unit is down) can't be stopped from here: then nothing is stopped at all, and the install says so
  # held: the probe's answer (0 held, 3 not, else broke). A check that broke before the stop stops the install with
  # the server untouched; one that breaks after the unit stopped starts the unit again (never left down)
  HELD_FN="held() { $(q "$PY") $(q "$PROBE") $(q "$CONFIG"); }"
  STOP="$HELD_FN; h=0; held || h=\$?; if [ \$h != 0 ] && [ \$h != 3 ]; then echo \"can't tell whether a model server runs: nothing stopped\" >&2; false; elif $ACTIVE || [ \$h = 3 ]; then for u in $UNIT $OTHER_UNIT; do sudo -n systemctl stop \$u 2>/dev/null; sudo -n systemctl reset-failed \$u 2>/dev/null; done; h=0; held || h=\$?; if [ \$h != 0 ] && [ \$h != 3 ]; then echo \"can't tell whether it stopped: the unit is started again\" >&2; $START; false; else ! $ACTIVE && [ \$h = 3 ]; fi; else echo 'a server not started by this deploy holds the settings: stop it by hand' >&2; false; fi"
  WAIT="( cd $(q "$APP/code/backend") && $(q "$PY") -m waudio.modelserver --config $(q "$CONFIG") wait --since \$RELEASE_STARTED_AT )"
  INSTALL="$(q "$INSTALLER") $ARGS --start $(q "$START") --stop $(q "$STOP") --wait $(q "$WAIT") --unit $(q "$TEMPLATE") --need-front"
else
  INSTALL="$(q "$INSTALLER") $ARGS"
fi
rc=0; remote_n "$INSTALL" || rc=$?
# (without --restart the installer installs no service file, so the names stay as they were)
if [ "$rc" = 0 ] && [ "$RESTART" = 1 ] && [ "$UNIT" = waudio-modelserver ]; then  # an older release, ready under the old
  # name: its installer doesn't know the new one, so the new name is turned off here (else at boot it starts the old code)
  # (only while it is on: a machine that never had the new name has nothing to turn off, and disable would fail there)
  remote "! systemctl is-enabled -q $OTHER_UNIT 2>/dev/null || sudo -n systemctl disable -q $OTHER_UNIT 2>/dev/null" \
    || echo "couldn't turn $OTHER_UNIT off on $HOST: run 'sudo systemctl disable $OTHER_UNIT' there" >&2
fi
if [ "$rc" = 255 ]; then  # the connection, not the installer: it goes on by itself on the model server, so its files stay
  trap - EXIT
  echo "lost the connection to $HOST during the install: it goes on there by itself (see $APP/deploy.log), and its files go to the Trash when it ends" >&2
fi
exit "$rc"
