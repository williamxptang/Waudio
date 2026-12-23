#!/bin/bash
# Installs one release of the model server on its machine (the model server staging), with rollback. Run by deploy-linux.sh over
# ssh; tested on its own by backend/tests/test_install_release.py.
#
#   install-release.sh --tar FILE --app DIR --python PY --config FILE [--start CMD --stop CMD --wait CMD [--unit FILE]]
#                      [--wheels DIR] [--leftover FILE]...
#
#   1. unpacks the release into DIR/code.new and checks it there (it imports, its settings are valid; with
#      --need-front, the settings have a front door and an engine with role "llm") — a release that fails is refused
#      and the running one is untouched (exit 3);
#   1b. with --wheels: when the release's packaging/linux/requirements-server.txt differs from the one last ready
#      (DIR/requirements.installed), its packages go into PY's venv from the wheels only (PIP, default "PY -m pip";
#      no index, no internet) once the server is stopped (never under a running server), and the release is checked
#      again with them; a failure there, a release that isn't ready, or a rollback puts the previous packages back
#      (from DIR/requirements.installed) before the previous code starts; the file is written only once a release with
#      these packages is ready;
#   2. clears the way while the server still runs: the release before the previous one (DIR/code.prev) and an old
#      failed one (DIR/code.bad) go to the Trash; if that fails, the install stops with the server untouched (exit 5);
#   3. with --start/--stop/--wait: stops the running server; if it won't stop, nothing is swapped (exit 6; STOP
#      itself must not half-stop it: deploy-linux.sh's refuses before stopping anything when it can't stop it all);
#   4. with --unit (a service template, waudio-server.service.in) and --start: before the stop, checks sudo works
#      without a password, fills in this machine's user, DIR and PY (systemd's % escaped; a quote, backslash, $ or line break refused: exit 3) and, when
#      it differs from the one in UNIT_DIR (default /etc/systemd/system) or isn't enabled, checks it (systemd-analyze verify, where
#      there is one; a failure refuses the release, exit 3); after the stop, keeps the old one as
#      DIR/waudio-server.service.prev, installs the new one, reloads systemd and enables it (started at boot); SUDO
#      (default "sudo -n") runs those steps; any later failure puts the previous service file back (or, with none
#      before, disables the new one); a failure to install stops here (exit 5, the previous code started again);
#      the service's name before 0.6.70 (waudio-modelserver.service), if it is there, is disabled and kept as
#      DIR/waudio-modelserver.service.retired: a failure puts it back (enabled), a release that is ready sends it to
#      the Trash;
#   4b. makes the server's own certificate the first time (DIR of CONFIG/tls/server.crt and server.key, the key
#      readable by this user only; openssl, a self-signed EC P-256 one for 10 years) and keeps it across releases: its
#      SHA-256 fingerprint is said on every install, for the owner to compare when the hub asks to trust it;
#   5. swaps it in: DIR/code -> DIR/code.prev, DIR/code.new -> DIR/code; if a move fails (exit 5), the previous code is
#      put back where it was and, with --start, the server is started from it again;
#   6. with --start/--stop/--wait: starts the server from the new code and waits until it is ready (WAIT may use
#      $RELEASE_STARTED_AT, the moment just before the start, to ignore an older server); if it doesn't start or isn't
#      ready, the failed server is stopped (if it won't stop, nothing more is touched), the new code goes to
#      DIR/code.bad, the previous comes back and the server starts from it again (exit 4).
# After a release is ready, the settings it ran with are kept as CONFIG.ok: a rollback whose previous release refuses
# today's settings (a key only the new release knows) puts those back first (today's kept as CONFIG.rejected.N).
# --leftover: the deploy's own files for this run (the installer, the service template): to the Trash when the run
# ends, with the tar, also when the deploy's connection dropped and the install went on by itself.
# Every move and every Trash step must succeed and find its target free: a release is never unpacked over leftovers or
# moved inside another. Nothing is deleted outright: what is replaced goes to the Trash (TRASH, default `gio trash`,
# else `trash`), and so does the release tar when the run ends, whatever the outcome.
# One install at a time (flock, where the machine has it). Every step is written to DIR/deploy.log first, then shown:
# if the deploy's ssh connection drops, the install goes on to its end (a hangup or a closed output is ignored) and the
# log still has every step.
set -u
trap '' HUP PIPE
TAR= APP= PY= CONFIG= START= STOP= WAIT= UNIT= NEED_FRONT= WHEELS= CONFLICTS= LEFTOVER=()
UNIT_DIR=${UNIT_DIR:-/etc/systemd/system} SUDO=${SUDO-sudo -n} SERVICE=waudio-server.service
OLD_SERVICE=waudio-modelserver.service  # the service's name before 0.6.70
while [ $# -gt 0 ]; do
  case "$1" in
    --tar) TAR=$2; shift 2;; --app) APP=$2; shift 2;; --python) PY=$2; shift 2;; --config) CONFIG=$2; shift 2;;
    --start) START=$2; shift 2;; --stop) STOP=$2; shift 2;; --wait) WAIT=$2; shift 2;; --unit) UNIT=$2; shift 2;; --wheels) WHEELS=$2; shift 2;; --conflicts) CONFLICTS=$2; shift 2;; --leftover) LEFTOVER+=("$2"); shift 2;;
    --need-front) NEED_FRONT=--need-front; shift;;
    *) echo "install-release: unknown option $1" >&2; exit 2;;
  esac
done
if [ -z "${TRASH:-}" ]; then
  if command -v gio >/dev/null; then TRASH="gio trash"; elif command -v trash >/dev/null; then TRASH="trash";
  else echo "install-release: no Trash command (gio or trash); nothing is deleted outright" >&2; exit 2; fi
fi
# the release tar and this run's own files go to the Trash however this run ends
trap 'for f in "$TAR" ${LEFTOVER[@]+"${LEFTOVER[@]}"}; do [ -n "$f" ] && [ -e "$f" ] && $TRASH "$f"; done' EXIT
[ -n "$TAR" ] && [ -n "$APP" ] && [ -n "$PY" ] && [ -n "$CONFIG" ] || { echo "install-release: --tar, --app, --python and --config are needed" >&2; exit 2; }
if [ -n "$START$STOP$WAIT" ] && { [ -z "$START" ] || [ -z "$STOP" ] || [ -z "$WAIT" ]; }; then
  echo "install-release: --start, --stop and --wait come together" >&2; exit 2
fi
mkdir -p "$APP"
LOG="$APP/deploy.log"
say() {
  local line; line="$(date '+%Y-%m-%d %H:%M:%S') $*"
  echo "$line" >>"$LOG"
  (echo "$line") 2>/dev/null || true  # in a subshell: a write that fails (output gone) leaves nothing buffered here
}
to_trash() {  # $1 to the Trash, or stop here
  [ -e "$1" ] || return 0
  $TRASH "$1" >>"$LOG" 2>&1 && [ ! -e "$1" ] || { say "can't move $1 to the Trash: stopping here"; exit 5; }
}
STOPPED=0  # 1 once this run stopped the server: from then on, a failure starts it again from what is in DIR/code
ROLLING_BACK=0  # 1 once the failed release was stopped for the rollback: a failure then says the server is stopped
UNIT_CHANGED=0  # 1 once this run installed a new service file: a failure puts the previous one back
UNIT_NEW=0 MADE_DIR=""  # a changed service file, filled in and checked in MADE_DIR before the stop
OLD_RETIRED=0  # 1 once this run took the old name's service out: a failure puts it back
OLD_WAS_ENABLED=0  # 1: the old name was enabled before this run (a rollback enables it again, only then)
soft_trash() {  # after the stop: a Trash that fails is said, never the end of the install
  [ -n "$1" ] && [ -e "$1" ] || return 0
  $TRASH "$1" >>"$LOG" 2>&1 && [ ! -e "$1" ] || say "left $1 behind (the Trash didn't take it)"
}
unit_back() {  # the service files as they were before this run (or, with none before, the new one disabled)
  old_back
  [ "$UNIT_CHANGED" = 1 ] || return 0
  if [ -f "$APP/$SERVICE.prev" ]; then
    $SUDO install -m 0644 "$APP/$SERVICE.prev" "$UNIT_DIR/$SERVICE" >>"$LOG" 2>&1 \
      && $SUDO systemctl daemon-reload >>"$LOG" 2>&1 && say "the previous service file is back" \
      || say "can't put the previous service file back: needs a look"
  else  # none before: disabled and moved out of systemd's folder (kept beside the releases for a look, never deleted)
    $SUDO systemctl disable -q "$SERVICE" >>"$LOG" 2>&1
    local n=1; while [ -e "$APP/$SERVICE.failed.$n" ]; do n=$((n + 1)); done  # an earlier one is never overwritten
    $SUDO mv "$UNIT_DIR/$SERVICE" "$APP/$SERVICE.failed.$n" >>"$LOG" 2>&1 && $SUDO systemctl daemon-reload >>"$LOG" 2>&1 \
      && say "the new service is removed again (there was none before; kept as $APP/$SERVICE.failed.$n)" \
      || say "the new service is disabled again, but its file is still in $UNIT_DIR: needs a look"
  fi
  UNIT_CHANGED=0
}
old_back() {  # the old name's service, taken out by this run, back in systemd's folder (enabled if it was)
  [ "$OLD_RETIRED" = 1 ] || return 0
  $SUDO mv "$APP/$OLD_SERVICE.retired" "$UNIT_DIR/$OLD_SERVICE" >>"$LOG" 2>&1 && $SUDO systemctl daemon-reload >>"$LOG" 2>&1 \
    && { [ "$OLD_WAS_ENABLED" = 0 ] || $SUDO systemctl enable -q "$OLD_SERVICE" >>"$LOG" 2>&1; } \
    && say "the service's old name ($OLD_SERVICE) is back" \
    || say "can't put the old service $OLD_SERVICE back: needs a look"
  OLD_RETIRED=0
}
packages() {  # $1: a requirements file -> installed into PY's venv from the wheels only
  ${PIP:-"$PY" -m pip} install --no-index --find-links "$WHEELS" -r "$1" >>"$LOG" 2>&1
}
PACKAGES_CHANGED=0  # 1 once this run changed the venv's packages: a failure puts the previous ones back
packages_back() {
  [ "$PACKAGES_CHANGED" = 1 ] || return 0
  local before="$APP/requirements.installed"
  [ -f "$before" ] || before="$APP/requirements.before"  # none recorded: the venv's own list from before this run
  if [ -f "$before" ] && packages "$before"; then
    say "the previous packages are back"
  else
    say "can't put the previous packages back: needs a look"
  fi
  PACKAGES_CHANGED=0
}
bail() {  # stop here (exit 5); if the server was stopped, put the previous code back and start it again
  say "$1: stopping here"
  unit_back
  packages_back
  soft_trash "$APP/requirements.new"
  soft_trash "$MADE_DIR"
  soft_trash "$APP/code.new"  # a release that never went in
  if [ "$STOPPED" = 1 ]; then
    [ -d "$APP/code" ] || [ ! -d "$APP/code.prev" ] || mv "$APP/code.prev" "$APP/code" >>"$LOG" 2>&1
    if [ -d "$APP/code" ] && [ -n "$START" ]; then
      say "starting the server again from $(version "$APP/code")"
      if up; then say "ready on $(version "$APP/code")"; else say "it isn't ready either: needs a look"; fi
    else
      say "the server is stopped: needs a look"
    fi
  elif [ "$ROLLING_BACK" = 1 ]; then
    say "the server is stopped (the failed release was stopped for the rollback): needs a look"
  fi
  exit 5
}
move() {  # $1 -> $2, only into a free place, or stop here
  [ ! -e "$2" ] || bail "$2 is in the way"
  mv "$1" "$2" >>"$LOG" 2>&1 || bail "can't move $1 to $2"
}
up() {  # start the server from DIR/code and wait until it is ready
  RELEASE_STARTED_AT=$("$PY" -c 'import time; print(f"{time.time():.3f}")'); export RELEASE_STARTED_AT  # not whole
  # seconds: a server that died in the same second as this start never passes for the new one
  eval "$START" >>"$LOG" 2>&1 || { say "the server didn't start"; return 1; }
  eval "$WAIT" >>"$LOG" 2>&1
}
if command -v flock >/dev/null; then
  exec 9>>"$APP/deploy.lock"
  flock -n 9 || { say "another install is running: not started"; exit 7; }
fi
version() { head -1 "$1/VERSION" 2>/dev/null; }

say "release $(basename "$TAR"): unpacking"
to_trash "$APP/code.new"
mkdir -p "$APP/code.new" && tar -xf "$TAR" -C "$APP/code.new" || { say "refused: can't unpack $TAR"; to_trash "$APP/code.new"; exit 3; }
check() {  # the code in $1 imports every part and reads the settings
  (cd "$1/backend" && "$PY" -c "import waudio.modelserver.config, waudio.modelserver.ledger, waudio.modelserver.engine, waudio.modelserver.supervisor, waudio.modelserver.front, waudio.modelserver.__main__, waudio.modelserver.worker.client, waudio.modelserver.worker.__main__, waudio.modelserver.ocr.page" \
     && "$PY" -m waudio.modelserver --config "$CONFIG" check $NEED_FRONT) >>"$LOG" 2>&1
}
REQ="$APP/code.new/packaging/linux/requirements-server.txt"
NEW_PACKAGES=0  # 1: the release's packages differ from the ones last ready; they go in after the stop
if [ -n "$WHEELS" ] && [ -f "$REQ" ] && ! cmp -s "$REQ" "$APP/requirements.installed"; then
  NEW_PACKAGES=1
  cp "$REQ" "$APP/requirements.new" || { say "refused: can't keep its package list"; to_trash "$APP/code.new"; exit 3; }
  if [ ! -f "$APP/requirements.installed" ]; then  # none recorded yet (a first install of this kind): the venv's
    LEFTOVER+=("$APP/requirements.before")  # needed during this run only: to the Trash when it ends
    ${PIP:-"$PY" -m pip} freeze >"$APP/requirements.before" 2>>"$LOG" \
      || say "can't write down today's packages: a failure won't be able to put them back"  # own list, to go back to
  fi
fi
check_settings() {  # the settings alone, with the code in $1 (its config module needs no package): a release whose
  # packages aren't in yet is still refused for its settings while the server runs
  (cd "$1/backend" && "$PY" -c 'import sys; from waudio.modelserver import config; c = config.load(sys.argv[1]); sys.exit(2 if sys.argv[2:] and not (c.listen and c.role("llm")) else 0)' "$CONFIG" $NEED_FRONT) >>"$LOG" 2>&1
}
if check "$APP/code.new"; then
  :
elif [ "$NEW_PACKAGES" = 1 ] && check_settings "$APP/code.new"; then  # it may need its own packages: checked again
  say "it doesn't import with today's packages: it is checked again with its own once they are in"
else
  say "refused: the release doesn't import or its settings are wrong (see above); the running one is untouched"
  to_trash "$APP/code.new"; soft_trash "$APP/requirements.new"
  exit 3
fi
# every Trash step happens here, while the server still runs: a failure leaves it running, untouched
if [ -d "$APP/code" ]; then to_trash "$APP/code.prev"; fi
to_trash "$APP/code.bad"
# a value as a sed replacement, after systemd's own escaping (% doubled; a quote, backslash, $ or line break refused)
esc() { printf '%s' "$1" | sed -e 's/%/%%/g' -e 's/[\\&|]/\\&/g'; }
refuse() { say "refused: $1; the running one is untouched"; soft_trash "$MADE_DIR"; soft_trash "$APP/requirements.new"; to_trash "$APP/code.new"; exit 3; }
TLS_DIR="$(dirname "$CONFIG")/tls"  # the server's own certificate (its settings' default tls_cert and tls_key)
if [ ! -f "$TLS_DIR/server.crt" ] && [ ! -f "$TLS_DIR/server.key" ]; then  # the first time only: kept across releases
  command -v openssl >/dev/null || refuse "openssl isn't here, so the server's certificate can't be made"
  for f in "$TLS_DIR/server.key.new" "$TLS_DIR/server.crt.new"; do [ ! -e "$f" ] || to_trash "$f"; done
  if (umask 077 && mkdir -p "$TLS_DIR" && openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 \
        -subj "/CN=waudio-server" -keyout "$TLS_DIR/server.key.new" -out "$TLS_DIR/server.crt.new") >>"$LOG" 2>&1 \
     && mv "$TLS_DIR/server.key.new" "$TLS_DIR/server.key" && mv "$TLS_DIR/server.crt.new" "$TLS_DIR/server.crt"; then
    say "made the server's certificate ($TLS_DIR)"
  else
    refuse "can't make the server's certificate in $TLS_DIR (see above)"
  fi
elif [ ! -f "$TLS_DIR/server.crt" ] || [ ! -f "$TLS_DIR/server.key" ]; then
  refuse "$TLS_DIR has only half of the server's certificate (server.crt and server.key go together): put it back or move both away"
fi
# the certificate the settings name (tls_cert, tls_key), loaded as the new release's front door will load it, while the
# server still runs: a key that doesn't match, or can't be read, is refused here, never found after the stop
FP=$(cd "$APP/code.new/backend" && "$PY" -c 'import sys
from waudio.modelserver import config, tls  # (the standard library only: its packages may not be in yet)
cfg = config.load(sys.argv[1])
if tls.tls_context(cfg) is not None:
    print(tls.fingerprint(cfg.tls_cert))' "$CONFIG" 2>>"$LOG") \
  || refuse "the server's certificate (as its settings name it) can't be used: see $LOG"
[ -z "$FP" ] || say "the server's certificate: SHA-256 $FP (the hub on your Mac asks you to trust this one)"
if [ -n "$UNIT" ] && [ -n "$START" ]; then  # the service, filled in and checked while the server still runs
  case "$APP$PY$(id -un)$(id -gn)" in *'"'*|*\\*|*'$'*|*$'\n'*) refuse "a path with a quote, backslash, \$ or line break can't go in a service file";; esac
  MADE_DIR="$APP/.unit.$$"
  mkdir -p "$MADE_DIR" || refuse "can't make $MADE_DIR"
  CONFLICTS_LINE=  # the services that must never run beside this one (the owner's DEPLOY_CONFLICTS): none, no line
  set -f  # the names are split on spaces, never matched against files
  for c in $CONFLICTS; do
    case "$c" in *[!A-Za-z0-9@._-]*) refuse "$c isn't a service name (--conflicts)";; esac
    CONFLICTS_LINE="${CONFLICTS_LINE:-Conflicts=}${CONFLICTS_LINE:+ }${c%.service}.service"
  done
  set +f
  if [ -n "$CONFLICTS_LINE" ]; then FILL_CONFLICTS="s|^@CONFLICTS@\$|$CONFLICTS_LINE|"; else FILL_CONFLICTS="/^@CONFLICTS@\$/d"; fi
  sed -e "s|@USER@|$(esc "$(id -un)")|g" -e "s|@GROUP@|$(esc "$(id -gn)")|g" -e "s|@APP@|$(esc "$APP")|g" -e "s|@PY@|$(esc "$PY")|g" \
    -e "$FILL_CONFLICTS" "$UNIT" >"$MADE_DIR/$SERVICE" || refuse "can't fill in the service template $UNIT"
  $SUDO true >>"$LOG" 2>&1 || refuse "sudo doesn't work here without a password (the service steps need it)"
  if ! cmp -s "$MADE_DIR/$SERVICE" "$UNIT_DIR/$SERVICE" || ! systemctl is-enabled -q "$SERVICE" 2>/dev/null; then
    if command -v systemd-analyze >/dev/null && ! systemd-analyze verify "$MADE_DIR/$SERVICE" >>"$LOG" 2>&1; then
      refuse "the service file doesn't pass systemd-analyze verify (see above)"
    fi
    to_trash "$APP/$SERVICE.prev"
    UNIT_NEW=1
  fi
fi
if [ "$NEW_PACKAGES" = 1 ]; then
  say "the release's packages changed: they go in from $WHEELS once the server is stopped"
fi
if [ -n "$STOP" ]; then
  say "stopping the running server"
  if ! eval "$STOP" >>"$LOG" 2>&1; then
    say "the running server won't stop: nothing swapped"
    to_trash "$APP/code.new"; soft_trash "$APP/requirements.new"
    exit 6
  fi
  STOPPED=1
fi
if [ "$NEW_PACKAGES" = 1 ]; then  # the server is stopped: nothing runs on the venv while its packages change
  PACKAGES_CHANGED=1
  packages "$APP/requirements.new" || bail "its packages can't be installed from $WHEELS (see above)"
  check "$APP/code.new" || bail "the release doesn't import with its packages, or its settings are wrong (see above)"
fi
if [ "$UNIT_NEW" = 1 ]; then  # the checked service file goes in now that the server is stopped
  [ ! -f "$UNIT_DIR/$SERVICE" ] || cp "$UNIT_DIR/$SERVICE" "$APP/$SERVICE.prev" || bail "can't keep the previous service file"
  UNIT_CHANGED=1
  if $SUDO install -m 0644 "$MADE_DIR/$SERVICE" "$UNIT_DIR/$SERVICE" >>"$LOG" 2>&1 && $SUDO systemctl daemon-reload >>"$LOG" 2>&1 \
     && $SUDO systemctl enable -q "$SERVICE" >>"$LOG" 2>&1; then
    say "installed the service $UNIT_DIR/$SERVICE (started at boot)"
  else
    bail "can't install the service $UNIT_DIR/$SERVICE"
  fi
elif [ -n "$MADE_DIR" ]; then
  say "the service is unchanged"
fi
if [ -n "$MADE_DIR" ] && [ -f "$UNIT_DIR/$OLD_SERVICE" ]; then  # the old name goes out of systemd's way (kept until ready)
  [ ! -e "$APP/$OLD_SERVICE.retired" ] || $TRASH "$APP/$OLD_SERVICE.retired" >>"$LOG" 2>&1 || bail "can't clear $APP/$OLD_SERVICE.retired"
  OLD_WAS_ENABLED=0; ! $SUDO systemctl is-enabled -q "$OLD_SERVICE" >/dev/null 2>&1 || OLD_WAS_ENABLED=1
  $SUDO systemctl disable -q "$OLD_SERVICE" >>"$LOG" 2>&1
  if $SUDO mv "$UNIT_DIR/$OLD_SERVICE" "$APP/$OLD_SERVICE.retired" >>"$LOG" 2>&1; then
    OLD_RETIRED=1
    $SUDO systemctl daemon-reload >>"$LOG" 2>&1
    say "the service's old name ($OLD_SERVICE) is taken out: it is $SERVICE now"
  else  # still in systemd's folder: as it was, enabled again if it was
    [ "$OLD_WAS_ENABLED" = 0 ] || $SUDO systemctl enable -q "$OLD_SERVICE" >>"$LOG" 2>&1 \
      || say "can't enable the old service $OLD_SERVICE again: needs a look"
    bail "can't take the old service $OLD_SERVICE out"
  fi
fi
soft_trash "$MADE_DIR"
[ -d "$APP/code" ] && move "$APP/code" "$APP/code.prev"
move "$APP/code.new" "$APP/code"
say "installed $(version "$APP/code")"
if [ -z "$START" ]; then  # nothing started here: what is installed is what the next start runs
  if [ "$NEW_PACKAGES" = 1 ]; then mv "$APP/requirements.new" "$APP/requirements.installed"; fi
  exit 0
fi

keep_settings() {  # the settings a ready release runs with, for a rollback to it
  cp "$CONFIG" "$CONFIG.ok.new" 2>>"$LOG" && mv "$CONFIG.ok.new" "$CONFIG.ok" 2>>"$LOG" || say "can't keep the settings as $CONFIG.ok"
}
say "starting the server"
if up; then
  say "ready on $(version "$APP/code")"
  keep_settings
  if [ "$OLD_RETIRED" = 1 ]; then soft_trash "$APP/$OLD_SERVICE.retired"; OLD_RETIRED=0; fi
  if [ "$NEW_PACKAGES" = 1 ]; then mv "$APP/requirements.new" "$APP/requirements.installed"; fi
  exit 0
fi
say "not ready: rolling back"
if ! eval "$STOP" >>"$LOG" 2>&1; then
  say "the failed server won't stop: nothing more touched, needs a look"
  exit 4
fi
STOPPED=0 ROLLING_BACK=1  # from here a failed move leaves the server stopped and says so (DIR/code is the failed one)
unit_back  # the previous code runs under the previous service file
packages_back  # and on its packages
soft_trash "$APP/requirements.new"
move "$APP/code" "$APP/code.bad"
if [ -d "$APP/code.prev" ]; then
  move "$APP/code.prev" "$APP/code"
  if ! check "$APP/code" && [ -f "$CONFIG.ok" ]; then  # today's settings have a key the previous release doesn't know
    n=1; while [ -e "$CONFIG.rejected.$n" ]; do n=$((n + 1)); done
    if cp "$CONFIG" "$CONFIG.rejected.$n" && cp "$CONFIG.ok" "$CONFIG.new" && mv "$CONFIG.new" "$CONFIG"; then
      say "the previous release refuses today's settings: the ones it ran with are back (today's kept as $CONFIG.rejected.$n)"
    fi
  fi
  if up; then say "rolled back to $(version "$APP/code"); ready"; keep_settings
  else say "rolled back to $(version "$APP/code"), but it isn't ready either: needs a look"; fi
else
  say "no previous release to go back to: the server is stopped"
fi
exit 4
