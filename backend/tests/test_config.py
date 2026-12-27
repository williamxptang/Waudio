#!/usr/bin/env python3
"""config.toml upgrades on load: a setting replaced by a newer one keeps your choice, once, with the
rest of the file (comments, other values) as it was.

  python3 backend/tests/test_config.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import importlib, os, shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waudio import config

OLD_PILL = """# mine
[pill]
enabled = true                         # the floating pill
size = "large"
follow_pointer = {}                 # true: just under the mouse pointer
"""


def old_config(follow):
    path = Path(tempfile.mkdtemp()) / "config.toml"
    path.write_text(OLD_PILL.format(follow))
    return path


def follow_pointer_becomes_a_position():
    """On: under the pointer. Off: above the text. The old line goes; the new spot comes in."""
    for follow, where in (("true", "pointer"), ("false", "text")):
        path = old_config(follow)
        c = config.load(path)
        text = path.read_text()
        assert c["pill"]["position"] == where and "follow_pointer" not in c["pill"], (follow, c["pill"])
        assert "follow_pointer" not in text and text.count("position =") == 1, text
        assert c["pill"]["scale"] == 1.25 and "# mine" in text and "# the floating pill" in text
        assert len(c["pill"]["spot"]) == 2  # the newer key, from config.example.toml


def the_idle_timers_of_an_older_version_are_left_and_ignored():
    """[engine] load_at_start = false and both unload timers: the file still loads, [memory] comes in with its own
    usual values (load at start on: it starts fresh), and a choice can be saved there."""
    path = Path(tempfile.mkdtemp()) / "config.toml"
    path.write_text('[engine]\nload_at_start = false\nunload_after_minutes = 15\n[read]\nunload_after_minutes = 5\n')
    c = config.load(path)
    assert c["memory"] == {"limit_percent": 60, "load_at_start": True}, c.get("memory")
    assert c["engine"]["unload_after_minutes"] == 15 and "load_at_start = false" in path.read_text()  # yours, unread
    config.set_value("memory", "limit_percent", 45, path)
    assert config.load(path)["memory"]["limit_percent"] == 45


def the_old_pill_sizes_become_its_scale():
    """Small, Medium and Large (before 0.4.125) become the size slider's 80 %, 100 % and 125 %; anything
    else written by hand, 100 %. The old line goes."""
    cases = config.PILL_SCALES | {"huge": 1.0}
    assert cases
    for name, scale in cases.items():
        path = Path(tempfile.mkdtemp()) / "config.toml"
        path.write_text(f'[pill]\nsize = "{name}"\n')
        c = config.load(path)
        assert c["pill"]["scale"] == scale and "size" not in c["pill"] and "size =" not in path.read_text(), (name, c["pill"])
    assert config.PILL_SCALES["small"] < config.PILL_SCALES["medium"] < config.PILL_SCALES["large"]


def only_true_means_on():
    """follow_pointer = "false" (a string, written by hand) is not on."""
    path = Path(tempfile.mkdtemp()) / "config.toml"
    path.write_text('[pill]\nfollow_pointer = "false"\n')
    assert config.load(path)["pill"]["position"] == "text"


def a_list_over_several_lines_is_not_a_section():
    """A line of a list that starts with "[" stays a value, and the old key after it is found."""
    path = Path(tempfile.mkdtemp()) / "config.toml"
    path.write_text('[pill]\nwords = [\n["a", "b"],\n]\nfollow_pointer = true\n')
    c = config.load(path)
    assert c["pill"]["position"] == "pointer" and c["pill"]["words"] == [["a", "b"]], c["pill"]


def a_chosen_position_is_never_changed():
    path = old_config("true")
    config.load(path)
    config.set_value("pill", "position", "fixed", path)
    before = path.read_text()
    assert config.load(path)["pill"]["position"] == "fixed" and path.read_text() == before


def the_old_hub_settings_become_todays_once():
    """[hub] before 0.6.56: the old server key becomes server_url and the old backend name "server" in every route (a
    list over several lines too); deepseek_url just goes (the hub's own LLM providers are retired: no provider is made
    from it); the result is valid hub settings (the retired llm, llm_profiles and providers are read and ignored), and a
    second load changes nothing."""
    from waudio.hub.settings import parse
    old = config.OLD_SERVER
    path = Path(tempfile.mkdtemp()) / "config.toml"
    path.write_text(f"""[hub]
asr = ["{old}", "mac"]           # dictation
tts = ["mac"]
llm = ["{old}:qwen4", "deepseek:deepseek-chat"]
llm_profiles = {{ fast = [
  "{old}:qwen4",
] }}
{old}_url = "http://10.0.0.5:8080" # the server
deepseek_url = "https://api.deepseek.com/v1"
""")
    hub = config.load(path)["hub"]
    text = path.read_text()
    assert hub["asr"] == ["server", "mac"] and hub["llm_profiles"] == {"fast": ["server:qwen4"]}, hub
    assert hub["llm"] == ["server:qwen4", "deepseek:deepseek-chat"], hub
    assert hub["server_url"] == "https://10.0.0.5:8080" and "providers" not in hub, hub
    assert old not in text and "deepseek_url" not in text and "# dictation" in text, text
    assert parse(hub).asr == ["server", "mac"]  # valid as today's hub reads it
    config.load(path)
    assert path.read_text() == text, "once"


def an_old_hub_with_the_retired_llm_settings_still_loads_and_nothing_is_made_of_them():
    """A config.toml from before the LLM went to Wbridge alone: its llm, llm_profiles, providers, llm_via,
    claude_binary and mac_llm_url load as they are (nothing is upgraded into providers any more), the hub reads and ignores
    them, and the example's own keys are added around them."""
    from waudio.hub.settings import parse
    cases = [
        '[hub]\nasr = ["mac"]   # mine\nllm = ["claude:claude-sonnet-5-5", "mac:qwen"]\nllm_profiles = { big = ["claude:claude-opus-5-5"] }\n'
        'claude_binary = "/opt/bin/claude"\nmac_llm_url = "http://127.0.0.1:8080/v1"\n',
        '[hub]\nllm_via = "wbridge"\nproviders = { ds = { url = "https://x.example/v1", models = ["m"] } }\n',
        '[hub.llm_profiles]\nfast = ["claude:y"]\n',
        '[hub]\non = true\nllm = ["claude:z"]\nproviders = {}\n',
    ]
    for old in cases:
        path = Path(tempfile.mkdtemp()) / "config.toml"
        path.write_text(old)
        hub = config.load(path)["hub"]
        text = path.read_text()
        import tomllib
        had = tomllib.loads(old).get("hub", {})
        for key in ("claude_binary", "mac_llm_url", "llm_via", "llm", "providers"):
            assert (key in had) == (key in hub), (key, old, hub)  # exactly as the owner had it: nothing added, nothing made
        assert ("# mine" in text) == ("# mine" in old), text
        s = parse(hub)
        assert s.route("llm") == [("wbridge", None)], (old, s.route("llm"))
        config.load(path)
        assert path.read_text() == text, ("once", old)
    fresh = Path(tempfile.mkdtemp()) / "config.toml"
    hub = config.load(fresh)["hub"]  # a first start: the example's [hub] is the file's, with none of the retired settings
    assert not ({"llm", "llm_profiles", "providers", "llm_via"} & set(hub)), hub


def retired_llm_settings_of_any_shape_never_stop_a_start():
    """The retired keys are read by nothing, so whatever the owner (or an old tool) left in them, config.load works: a list where
    a table was, a string, numbers, a table of lists; an old route name beside them is still renamed."""
    import tomllib
    OLD_SERVER = config.OLD_SERVER
    shapes = ['llm_profiles = [1]', 'llm_profiles = "x"', 'llm_profiles = 5', 'llm_profiles = { a = 3, b = "x", c = [1, [2]] }',
              'llm = 5', 'llm = [1, [2], "x"]', 'llm = { a = 1 }', 'providers = [1]', 'providers = "x"', 'llm_via = 3',
              'llm_via = ["a"]']
    for shape in shapes:
        path = Path(tempfile.mkdtemp()) / "config.toml"
        path.write_text(f'[hub]\nasr = ["{OLD_SERVER}", "mac"]\n{shape}\n')
        hub = config.load(path)["hub"]
        assert hub["asr"] == ["server", "mac"], (shape, hub["asr"])  # the real route still upgraded
        key = shape.split(" = ")[0]
        assert tomllib.loads(f"[x]\n{shape}")["x"][key] == tomllib.loads(path.read_text())["hub"][key], shape  # left as it was


def the_model_servers_address_becomes_https_once():
    """[hub] before 0.6.70: the model server speaks https only now, so an http:// address to another machine says
    https:// (same host and port, the owner's comment kept); one on this Mac stays as it is; the hub takes the result
    (its certificate is trusted later, on the Hub page)."""
    from waudio.hub.settings import parse
    cases = [  # (server_url before, after)
        ("http://192.0.2.10:8080", "https://192.0.2.10:8080"),
        ("http://box.example:8080/", "https://box.example:8080/"),
        ("HTTP://192.0.2.10:8080", "https://192.0.2.10:8080"),  # a scheme in capitals is still http
        ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
        ("https://192.0.2.10:8080", "https://192.0.2.10:8080"),
    ]
    assert cases
    for before, after in cases:
        path = Path(tempfile.mkdtemp()) / "config.toml"
        path.write_text(f'[hub]\nserver_url = "{before}"   # mine\n')
        hub = config.load(path)["hub"]
        text = path.read_text()
        assert hub["server_url"] == after and "# mine" in text and hub["server_cert_sha256"] == "", (before, hub)
        parse(hub)
        config.load(path)
        assert path.read_text() == text, ("once", before)


def a_section_from_a_newer_version_is_added():
    """A config.toml from before [ocr] (0.3.56) gets the section, as config.example.toml has it."""
    import re, tomllib
    example = config.EXAMPLE.read_text()
    old = re.sub(r"^\[ocr\]\n(?:(?!\[).*\n?)*", "", example, flags=re.M)
    assert "[ocr]" in example and "[ocr]" not in old
    path = Path(tempfile.mkdtemp()) / "config.toml"
    mine = re.sub(r'^voice = "[^"]*"', 'voice = "mine"', old, count=1, flags=re.M)  # whatever voice the example names
    assert mine != old, "no voice line in the example"
    path.write_text(mine)
    c = config.load(path)
    assert c["ocr"] == tomllib.loads(example)["ocr"] and c["read"]["voice"] == "mine", c.get("ocr")


def with_config_env(value, check):
    """Run check(config module) on a fresh import of waudio.config with WAUDIO_CONFIG as given (None: unset)."""
    saved = os.environ.get("WAUDIO_CONFIG")
    try:
        if value is None:
            os.environ.pop("WAUDIO_CONFIG", None)
        else:
            os.environ["WAUDIO_CONFIG"] = value
        check(importlib.reload(config))
    finally:
        if saved is None:
            os.environ.pop("WAUDIO_CONFIG", None)
        else:
            os.environ["WAUDIO_CONFIG"] = saved
        importlib.reload(config)


def waudio_config_names_the_file_to_read_and_to_save():
    """The app's own file: read from it, saved to it (set_value), made from the example when it isn't there yet
    (its folder too); the repo's config.toml is never touched."""
    folder = Path(tempfile.mkdtemp()) / "Application Support" / "Name"  # not made yet
    mine = folder / "config.toml"

    def check(c):
        assert c.PATH == mine, c.PATH
        loaded = c.load()  # no file yet: as with no config.toml today, a copy of the example
        assert mine.is_file() and loaded["pill"]["scale"] == 1.0, loaded.get("pill")
        c.set_value("pill", "scale", 1.25)  # no path given: the one WAUDIO_CONFIG names
        assert c.load()["pill"]["scale"] == 1.25 and "scale = 1.25" in mine.read_text()
        assert c.load(None)["pill"]["scale"] == 1.25
    repo_file = config.ROOT / "config.toml"
    before = repo_file.read_bytes() if repo_file.exists() else None
    with_config_env(str(mine), check)
    assert (repo_file.read_bytes() if repo_file.exists() else None) == before, "the repo's config.toml was touched"


def without_it_the_repo_file_is_used_as_before():
    def check(c):
        assert c.PATH == Path(c.__file__).resolve().parents[2] / "config.toml", c.PATH
        assert c.EXAMPLE == c.PATH.with_name("config.example.toml")
    with_config_env(None, check)
    with_config_env("", check)  # set but empty: as unset


def waudio_config_edge_values():
    """Whitespace is unset; a relative path is made absolute at import (a later chdir doesn't move it); a folder means
    its config.toml; a file made from the example says so in the log (one line, with the path)."""
    work = Path(tempfile.mkdtemp()).resolve()
    (work / "folder").mkdir()
    saved_cwd = os.getcwd()

    def expect(value, want):
        got = []
        with_config_env(value, lambda c: got.append(c.PATH))
        assert got == [want], (value, got, want)
    try:
        os.chdir(work)
        expect("rel.toml", work / "rel.toml")
        os.chdir(saved_cwd)  # a relative path fixed at import: the import is what counts
    finally:
        os.chdir(saved_cwd)
    expect("   ", config.ROOT / "config.toml")  # whitespace only: unset
    expect(f"  {work / 'folder'}  ", work / "folder" / "config.toml")  # stripped; a folder: its config.toml
    import logging
    lines = []
    h = logging.Handler(); h.emit = lambda r: lines.append(r.getMessage())
    logging.getLogger("waudio").addHandler(h); logging.getLogger("waudio").setLevel(logging.INFO)
    try:
        def made(c):
            c.load()
            c.load()  # the file is there now: no second line
        with_config_env(str(work / "folder"), made)
    finally:
        logging.getLogger("waudio").removeHandler(h)
    said = [l for l in lines if l.startswith("settings:")]
    assert len(said) == 1 and str(work / "folder" / "config.toml") in said[0] and "config.example.toml" in said[0], lines


follow_pointer_becomes_a_position()
the_idle_timers_of_an_older_version_are_left_and_ignored()
only_true_means_on()
the_old_pill_sizes_become_its_scale()
a_list_over_several_lines_is_not_a_section()
a_chosen_position_is_never_changed()
a_section_from_a_newer_version_is_added()
the_old_hub_settings_become_todays_once()
an_old_hub_with_the_retired_llm_settings_still_loads_and_nothing_is_made_of_them()
retired_llm_settings_of_any_shape_never_stop_a_start()
the_model_servers_address_becomes_https_once()
waudio_config_names_the_file_to_read_and_to_save()
without_it_the_repo_file_is_used_as_before()
waudio_config_edge_values()
print("config checks: ok")
