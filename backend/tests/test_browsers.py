#!/usr/bin/env python3
"""Settings → Permissions → Browsers (backend/waudio/browsers.py), each check in its own made-up home
folder: which Chromium browsers are listed, whether the helper is registered and the extension loaded
and on, and from the folder to load (read from each profile's preferences, odd files included), the helper registered in every
browser used on this Mac (keeping the extensions already allowed anywhere), and Set up (open the
browser's extensions page, show and copy the folder) — with the commands recorded, not run.

  python3 backend/tests/test_browsers.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, os, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from waudio import browsers
SCRATCH_EXTENSION = os.environ.get(browsers.EXTENSION_DIR)  # as scratch.py set it, before fresh() makes up a Mac

OURS = browsers.extension_id()
OTHER = "abcdefghijklmnopabcdefghijklmnop"  # another extension of yours, allowed beside ours


def fresh():
    """A made-up Mac: Chrome installed with ours on in a second profile; Opera installed with ours
    loaded but switched off; Edge used once, no longer installed; Brave never here."""
    home = Path(tempfile.mkdtemp())
    os.environ["HOME"] = str(home)
    browsers.app_dirs = lambda: [home / "Applications"]  # this made-up Mac's apps only, never the real /Applications
    support = home / "Library" / "Application Support"
    os.environ[browsers.EXTENSION_DIR] = str(support / browsers.NAME / "extension")  # (this made-up Mac's own)
    (home / "Applications" / "Google Chrome.app").mkdir(parents=True)
    (home / "Applications" / "Opera.app").mkdir(parents=True)
    (support / "Google/Chrome/Default").mkdir(parents=True)
    profile(support / "Google/Chrome/Profile 2", "Secure Preferences", {"location": 4, "disable_reasons": []})
    profile(support / "com.operasoftware.Opera/Default", "Preferences", {"location": 4, "disable_reasons": [1]})
    (support / "Microsoft Edge").mkdir(parents=True)
    return home, support


def profile(folder, prefs, entry):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / prefs).write_text(json.dumps({"extensions": {"settings": {OURS: entry, "other": {}}}}))


def listed():
    return {b["key"]: b for b in browsers.status()}


def allowed(support, folder):
    return json.loads((support / folder / "NativeMessagingHosts" / f"{browsers.HOST}.json").read_text())["allowed_origins"]


def browsers_are_listed_with_what_they_have():
    fresh()
    s = listed()
    assert set(s) == {"chrome", "opera", "edge"}, s  # Brave: neither installed nor used
    assert s["chrome"] == {"key": "chrome", "name": "Google Chrome", "installed": True, "helper": False, "extension": "on"}, s["chrome"]
    assert s["opera"]["installed"] and s["opera"]["extension"] == "off"
    assert not s["edge"]["installed"] and s["edge"]["extension"] is None


def an_extension_loaded_from_another_folder_says_so():
    """Loaded unpacked from a folder other than the one to load (the assembled copy, with the plugins' parts, once
    there is one): "elsewhere", so Settings asks for Set up again; from the right folder: "on"."""
    home, support = fresh()
    chrome = support / "Google/Chrome/Profile 2"
    profile(chrome, "Secure Preferences", {"location": 4, "disable_reasons": [], "path": str(browsers.core_dir())})
    assert listed()["chrome"]["extension"] == "on"  # no assembled copy yet: core's own folder is the one
    built = browsers.assembled_dir()
    built.mkdir(parents=True)
    (built / "manifest.json").write_text("{}")
    assert listed()["chrome"]["extension"] == "elsewhere", listed()["chrome"]  # the copy with the parts is the one now
    profile(chrome, "Secure Preferences", {"location": 4, "disable_reasons": [], "path": str(built)})
    assert listed()["chrome"]["extension"] == "on"
    profile(chrome, "Secure Preferences", {"location": 4, "disable_reasons": [1], "path": str(browsers.core_dir())})
    assert listed()["chrome"]["extension"] == "off"  # switched off, wherever it is from


def a_browser_whose_files_are_closed_is_listed_all_the_same():
    """macOS may keep a browser's folder from this app (another app's data): that browser is listed as installed,
    its extension "unknown" (Settings says it can't tell), and the other browsers are read as before."""
    _, support = fresh()
    chrome = support / "Google/Chrome"
    chrome.chmod(0o000)  # closed, as macOS closes it to an app not allowed other apps' data
    try:
        s = listed()
    finally:
        chrome.chmod(0o755)
    assert s["chrome"]["installed"] and s["chrome"]["extension"] == "unknown", s.get("chrome")
    assert s["opera"]["extension"] == "off" and not s["edge"]["installed"], s  # the others: as before
    prefs = support / "Google/Chrome/Profile 2/Secure Preferences"
    prefs.chmod(0o000)  # the folder open, its preferences closed
    try:
        assert listed()["chrome"]["extension"] == "unknown"
    finally:
        prefs.chmod(0o644)
    opera = support / "com.operasoftware.Opera"  # one profile says off, another can't be read: it can't tell
    (opera / "Profile 1").mkdir(exist_ok=True)
    closed = opera / "Profile 1" / "Preferences"
    closed.write_text("{}")
    closed.chmod(0o000)
    try:
        assert listed()["opera"]["extension"] == "unknown", listed()["opera"]
    finally:
        closed.chmod(0o644)


def a_profile_at_the_top_of_the_folder_counts():
    """Older Opera keeps its preferences in its folder itself, not in Default/."""
    _, support = fresh()
    (support / "com.operasoftware.Opera/Default/Preferences").unlink()
    profile(support / "com.operasoftware.Opera", "Preferences", {"location": 4, "disable_reasons": []})
    assert listed()["opera"]["extension"] == "on"


def odd_preference_files_never_break_the_list():
    _, support = fresh()
    (support / "Google/Chrome/Default/Preferences").write_text("[1, 2]")
    (support / "Google/Chrome/Default/Secure Preferences").write_text('{"extensions": []}')
    (support / "com.operasoftware.Opera/Default/Secure Preferences").write_text('{"extensions": {"settings": {"%s": "on"}}}' % OURS)
    s = listed()
    assert s["chrome"]["extension"] == "on" and s["opera"]["extension"] == "off", s  # the good profiles still read


def a_running_copy_is_known_by_its_link_not_its_files():
    """A browser whose files are closed (or say otherwise) is "on" once its link runs this assembly, its helper plainly
    working; a link running another copy is "elsewhere"; a link from no known browser changes nothing."""
    chrome = {"key": "chrome", "name": "Google Chrome", "installed": True, "helper": False, "extension": "unknown"}
    opera = {"key": "opera", "name": "Opera", "installed": True, "helper": True, "extension": "off"}
    link = lambda app, assembly: {"app": app, "assembly": assembly, "parts": []}  # noqa: E731
    cases = [  # (links, this assembly's stamp, Chrome's extension and helper, Opera's extension)
        ([], "s1", ("unknown", False), "off"),
        ([link("Google Chrome.app", "s1")], "s1", ("on", True), "off"),
        ([link("Google Chrome.app", "old")], "s1", ("elsewhere", True), "off"),
        ([link("Google Chrome.app", None)], None, ("elsewhere", True), "off"),  # nothing assembled: never "on"
        ([link("Opera.app", "s1")], "s1", ("unknown", False), "on"),
        ([link(None, "s1"), link("Safari.app", "s1")], "s1", ("unknown", False), "off"),
        ([link("Google Chrome.app", "old"), link("Google Chrome.app", "s1")], "s1", ("on", True), "off"),
    ]
    assert cases
    for links, stamp, (ext, helper), opera_ext in cases:
        given = [dict(chrome), dict(opera)]
        out = {r["key"]: r for r in browsers.with_links(given, links, stamp)}
        assert (out["chrome"]["extension"], out["chrome"]["helper"]) == (ext, helper), (links, stamp, out)
        assert out["opera"]["extension"] == opera_ext, (links, stamp, out)
        assert given == [chrome, opera]  # (the rows it was given are left as they were: the app keeps them a while)


def a_links_browser_is_the_app_that_started_its_helper():
    """The far end of the link's socket is the helper's process; the app that started it (its parent, by ps) is the
    browser ("…/X.app/…"); a helper started by no app, or one ps can't tell, has none."""
    import socket, subprocess
    from types import SimpleNamespace
    from waudio.browser_os import browser_of, peer_pid
    sock_dir = Path(tempfile.mkdtemp(dir="/tmp"))  # (a socket's path: short)
    path = str(sock_dir / "s")
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(path)
    srv.listen(1)
    helper = subprocess.Popen([sys.executable, "-c", f"import socket, time; s = socket.socket(socket.AF_UNIX); "
                                                     f"s.connect({path!r}); time.sleep(20)"])
    try:
        srv.settimeout(20)
        conn, _ = srv.accept()
        assert peer_pid(conn) == helper.pid, (peer_pid(conn), helper.pid)
        conn.close()
    finally:
        helper.kill()
        helper.wait(5)
        srv.close()
        os.unlink(path)

    def ps(answers):  # ps as recorded: pid -> (its parent, its program)
        def run(cmd, **k):
            what, pid = cmd[2].rstrip("="), int(cmd[4])
            if pid not in answers:
                return SimpleNamespace(stdout="")
            return SimpleNamespace(stdout=str(answers[pid][0 if what == "ppid" else 1]) + "\n")
        return run
    cases = [  # (what ps says, the browser)
        ({50: (40, "/x/nm"), 40: (1, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")}, "Google Chrome.app"),
        ({50: (40, "/x/nm"), 40: (1, "/Applications/Opera.app/Contents/MacOS/Opera")}, "Opera.app"),
        ({50: (40, "/x/nm"), 40: (1, "/bin/zsh")}, None),
        ({50: (40, "/x/nm")}, None),  # its parent already gone
        ({}, None),  # it already gone
    ]
    assert cases
    for answers, want in cases:
        assert browser_of(50, run=ps(answers)) == want, (answers, browser_of(50, run=ps(answers)))


def the_helper_is_registered_in_every_browser_used_here():
    home, support = fresh()
    assert browsers.register([OTHER]) == [OURS, OTHER]
    s = listed()
    assert all(s[k]["helper"] for k in ("chrome", "opera", "edge")), s
    assert not (support / "BraveSoftware").exists()  # a browser never used gets nothing
    assert allowed(support, "com.operasoftware.Opera") == [f"chrome-extension://{OURS}/", f"chrome-extension://{OTHER}/"]
    reg = json.loads((support / "Google/Chrome/NativeMessagingHosts" / f"{browsers.HOST}.json").read_text())
    assert Path(reg["path"]).is_file() and os.access(reg["path"], os.X_OK)
    before = {f: f.read_text() for f in support.rglob(f"{browsers.HOST}.json")}
    try:
        browsers.register(["not-an-id"]); assert False
    except ValueError:
        pass
    assert {f: f.read_text() for f in support.rglob(f"{browsers.HOST}.json")} == before  # nothing half written


def set_up_opens_the_page_shows_the_folder_and_keeps_what_was_allowed():
    home, support = fresh()
    browsers.register([OTHER])
    ran = []
    out = browsers.set_up("opera", run=lambda cmd, **kw: ran.append((cmd, kw.get("input"))))
    folder = str(browsers.extension_dir())
    assert out == {"folder": folder, "unregistered": [], "shortcut": str(home / f"{browsers.NAME} for Chrome")}
    assert ran == [(["open", "-a", str(home / "Applications" / "Opera.app"), "chrome://extensions"], None),
                   (["open", "-R", folder + "/manifest.json"], None), (["pbcopy"], folder.encode())], ran
    assert f"chrome-extension://{OTHER}/" in allowed(support, "Google/Chrome")  # the other extension is still allowed
    for bad in ("brave", "netscape"):
        try:
            browsers.set_up(bad, run=lambda *a, **k: None); assert False, bad
        except ValueError:
            pass


def set_up_keeps_an_id_allowed_in_another_browser_only():
    """Only Opera's registration allows the other extension (Chrome's is gone): Set up still keeps it everywhere."""
    _, support = fresh()
    hosts = support / "com.operasoftware.Opera/NativeMessagingHosts"
    hosts.mkdir(parents=True)
    (hosts / f"{browsers.HOST}.json").write_text(json.dumps({"allowed_origins": [f"chrome-extension://{OTHER}/", "not an origin"]}))
    browsers.set_up("chrome", run=lambda *a, **k: None)
    for folder in ("Google/Chrome", "com.operasoftware.Opera", "Microsoft Edge"):
        assert allowed(support, folder) == [f"chrome-extension://{OURS}/", f"chrome-extension://{OTHER}/"], folder


def set_up_still_shows_the_folder_when_a_browsers_files_are_closed():
    """Chrome's folder closed to the app (macOS keeps other apps' data): Set up still opens the page and shows the folder
    to load, registers the helper where it can, and says which browser it couldn't register in."""
    _, support = fresh()
    chrome = support / "Google/Chrome"
    chrome.chmod(0o000)
    ran = []
    try:
        out = browsers.set_up("chrome", run=lambda cmd, **kw: ran.append(cmd))
    finally:
        chrome.chmod(0o755)
    assert out["folder"] == str(browsers.extension_dir()) and out["unregistered"] == ["Google Chrome"], out
    assert [c[:2] for c in ran] == [["open", "-a"], ["open", "-R"], ["pbcopy"]], ran
    assert allowed(support, "com.operasoftware.Opera") == [f"chrome-extension://{OURS}/"]  # the others: registered


def the_folder_is_the_apps_copy_when_there_is_one():
    home, _ = fresh()
    app = home / f"{browsers.NAME}.app"
    (app / "Contents/Resources/browser").mkdir(parents=True)
    os.environ["WAUDIO_APP"] = str(app)
    try:
        assert browsers.extension_dir() == ROOT / "browser"  # not a copy yet (no manifest)
        (app / "Contents/Resources/browser/manifest.json").write_text("{}")
        assert browsers.extension_dir() == app / "Contents/Resources/browser"
    finally:
        del os.environ["WAUDIO_APP"]


def set_up_leaves_a_plain_shortcut_to_the_folder_and_never_takes_anothers_place():
    """The folder to load is under the hidden ~/Library: Set up leaves <home>/<NAME> for Chrome, a link to it (pointed
    at it again when it moved). The owner's own file or folder of that name stays as it is (no shortcut then);
    uninstall takes only the link away."""
    def made(home):
        return None
    def ours_elsewhere(home):  # a copy of the extension that moved
        old = home / "an-old-copy"
        old.mkdir()
        (old / "manifest.json").write_text((ROOT / "browser" / "manifest.json").read_text())
        (old / "mine.txt").write_text("the owner's")
        os.symlink(old, home / f"{browsers.NAME} for Chrome")
    def owners_folder(home):
        (home / f"{browsers.NAME} for Chrome").mkdir()
        (home / f"{browsers.NAME} for Chrome" / "mine.txt").write_text("the owner's")
    def owners_link(home):  # the owner's own link of that name, to something else
        (home / "dev").mkdir()
        (home / "dev" / "mine.txt").write_text("the owner's")
        os.symlink(home / "dev", home / f"{browsers.NAME} for Chrome")
    def nowhere(home):  # a link to nothing: can't be told ours
        os.symlink(home / "gone", home / f"{browsers.NAME} for Chrome")
    # (what is there first, a shortcut made?)
    cases = [(made, True), (ours_elsewhere, True), (owners_folder, False), (owners_link, False), (nowhere, False)]
    assert cases
    for before, makes in cases:
        home, _ = fresh()
        before(home)
        out = browsers.set_up("chrome", run=lambda *a, **k: None)
        link = home / f"{browsers.NAME} for Chrome"
        if makes:
            assert out["shortcut"] == str(link) and link.is_symlink(), (before.__name__, out)
            assert link.resolve() == browsers.extension_dir().resolve() and (link / "manifest.json").is_file()
            assert [p.name for p in home.iterdir() if p.name.startswith(".")] == []  # nothing left aside
            if before is ours_elsewhere:
                assert (home / "an-old-copy" / "mine.txt").is_file()  # the link moved; the folder it led to stays
            browsers.unregister()
            assert not link.is_symlink() and not link.exists()  # to the Trash
        else:
            was = os.readlink(link) if link.is_symlink() else None
            assert out["shortcut"] is None, out
            browsers.unregister()
            assert (os.readlink(link) if link.is_symlink() else None) == was  # its link (if it is one) as it was
            if before is not nowhere:
                assert (link / "mine.txt").read_text() == "the owner's"


def uninstall_takes_every_registration_away():
    _, support = fresh()
    browsers.register()
    gone = browsers.unregister()
    assert gone and all("Brave" not in g for g in gone)  # only what was there
    assert not any(b["helper"] for b in browsers.status())
    assert not (support / browsers.NAME / "chrome" / "waudio_native.py").exists()


def a_check_assembles_into_its_own_folder_never_the_owners():
    """Every check runs with scratch.py's EXTENSION_DIR set: the assembled extension (and its replaced copies, beside
    it) go to the check's own folder, under this run's, never the owner's under Application Support; unset (the app),
    the folder is under Application Support as always."""
    import testscratch
    assert scratch.EXTENSION_ENV == browsers.EXTENSION_DIR, (scratch.EXTENSION_ENV, browsers.EXTENSION_DIR)
    assert SCRATCH_EXTENSION, f"scratch.py set no {browsers.EXTENSION_DIR}"
    run = Path(os.environ["TEST_SCRATCH_RUN"]).resolve()
    assert run.is_relative_to((testscratch.ROOT / scratch.PROJECT).resolve()), run
    assert Path(SCRATCH_EXTENSION).resolve().is_relative_to(run), (SCRATCH_EXTENSION, run)
    home, _ = fresh()
    os.environ[browsers.EXTENSION_DIR] = SCRATCH_EXTENSION
    assert browsers.assembled_dir() == Path(SCRATCH_EXTENSION)
    os.environ.pop(browsers.EXTENSION_DIR)
    try:
        assert browsers.assembled_dir() == home / "Library" / "Application Support" / browsers.NAME / "extension"
    finally:
        os.environ[browsers.EXTENSION_DIR] = SCRATCH_EXTENSION


browsers_are_listed_with_what_they_have()
an_extension_loaded_from_another_folder_says_so()
a_browser_whose_files_are_closed_is_listed_all_the_same()
a_profile_at_the_top_of_the_folder_counts()
odd_preference_files_never_break_the_list()
a_running_copy_is_known_by_its_link_not_its_files()
a_links_browser_is_the_app_that_started_its_helper()
the_helper_is_registered_in_every_browser_used_here()
set_up_opens_the_page_shows_the_folder_and_keeps_what_was_allowed()
set_up_keeps_an_id_allowed_in_another_browser_only()
set_up_still_shows_the_folder_when_a_browsers_files_are_closed()
the_folder_is_the_apps_copy_when_there_is_one()
set_up_leaves_a_plain_shortcut_to_the_folder_and_never_takes_anothers_place()
uninstall_takes_every_registration_away()
a_check_assembles_into_its_own_folder_never_the_owners()
print("browsers checks: ok")
