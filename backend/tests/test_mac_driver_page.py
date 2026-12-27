#!/usr/bin/env python3
"""Settings → Model → LLM → This Mac and Settings → mac-driver in a headless Chrome: what each state draws and what a
click sends. A scratch app on a temporary config; the model folder's scan, the model and mac-driver are stand-ins whose
state this file changes when the page's driver (below) asks, with a STEP line.
MAC_DRIVER_SHOTS=<folder>: pictures of both pages, light and dark, are saved there too.
# needs: node, chrome, macos

  python3 backend/tests/test_mac_driver_page.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, os, shutil, subprocess, sys, tempfile, threading, types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from waudio import config

tmp = Path(tempfile.mkdtemp()) / "config.toml"
shutil.copy(config.EXAMPLE, tmp)
config.PATH = tmp
models_dir = Path(tempfile.mkdtemp())
config.set_value("llm", "models_dir", str(models_dir))
config.set_value("llm", "model", str(models_dir / "first"))
config.set_value("read", "models_dir", str(Path(tempfile.mkdtemp())))
from waudio import app as A  # noqa: E402  (after PATH is redirected)
A.osd.data_dir = (lambda d=Path(tempfile.mkdtemp()): d)
A.osd.log_dir = (lambda d=Path(tempfile.mkdtemp()): d)
A.osd.permissions = lambda: {"accessibility": True, "microphone": True}
A.osd.login_item = lambda enable=None: False


def model(name, size, why=""):
    return {"path": str(models_dir / name), "name": name, "size_gb": size, "model_type": "qwen4", "why": why}


FOUND = [model("first", 46.2), model("second", 20.0), model("cannot", 9.0, "It only writes text.")]
sys.modules["waudio.mac_driver.models"] = types.SimpleNamespace(scan=lambda root: list(FOUND))
DRIVER = {"running": False, "state": "off", "problem": "", "label": "", "show_only": True, "picture_allowed": None}
HERE = {"loaded": False, "loading": False, "problem": "", "engine": True, "model": "", "memory_gb": 46}
calls, asked_early = [], []

a = A.App()
a.start_keyboard = a.send_pill_style = a.refresh = lambda *x: None
a.browsers_snapshot = lambda: {"safari": None, "chromium": [], "assembled": None}
plain = a.snapshot
a.snapshot = lambda: {**plain(), "llm_here": dict(HERE),
                      "mac_driver": {**DRIVER, "label": A.describe(a.cfg["mac_driver"]["keys"], True)}}


def load():
    calls.append("load")
    HERE.update(loading=True, problem="")


def unload():
    calls.append("unload")
    HERE.update(loaded=False)


def toggle():
    calls.append("toggle")
    on = not DRIVER["running"]
    DRIVER.update(running=on, state="listening" if on else "off")


a.llm = types.SimpleNamespace(loaded=False, loading=False, load=load, unload=unload, snapshot=lambda: {})
a.driver = type("Driver", (), {"snapshot": lambda self: {}, "label": lambda self: "", "running": property(lambda self: DRIVER["running"]), "toggle": staticmethod(toggle),
                              "ask_picture": staticmethod(lambda: calls.append("ask"))})()
changed = {}  # [llm] once every advanced setting was changed
STEPS = {"loaded": lambda: HERE.update(loading=False, loaded=True, model=a.cfg["llm"]["model"]),
         "problem": lambda: HERE.update(problem="Not enough free memory."),
         "no-engine": lambda: HERE.update(problem="", engine=False),
         "stiff": lambda: (changed.update(a.cfg["llm"]), HERE.update(cannot_compress=True)),
         "by-hand": lambda: a.cfg["llm"].update(temperature=5),
         "no-models": lambda: (FOUND.clear(), HERE.update(engine=True)),
         "no-folder": lambda: models_dir.rename(models_dir.with_name(models_dir.name + "-moved")),
         "no-ask": lambda: (asked_early.append("ask" in calls), DRIVER.update(picture_allowed=False)),
         "allowed": lambda: DRIVER.update(picture_allowed=True),
         "trouble": lambda: (DRIVER.update(problem="It couldn't hear the microphone."), HERE.update(engine=False))}

PAGE = r"""
import { launch, sleep } from '%CHROME%';
const [url, shots] = process.argv.slice(2);
const c = await launch();
const out = {};
try {
  const s = await c.open(url.replace(/#.*$/, '') + '#model/llm');
  const js = (code) => c.evaluate(s, `(async () => { ${code} })()`);
  const need = async (code) => { const v = await c.until(() => js(code), 10000); if (!v) throw new Error('never: ' + code); return v; };
  const click = (el) => need(`const el = ${el}; if (!el || el.disabled) return false; el.click(); return true`);
  const step = (name) => console.log('STEP ' + name);
  const button = (text, within = 'document') => `[...${within}.querySelectorAll('button')].find(b => b.textContent === ${JSON.stringify(text)})`;
  const group = (title) => `[...document.querySelectorAll('.opt-group')].find(g => g.querySelector('.opt-group-h').textContent === ${JSON.stringify(title)})`;
  const field = (label) => `[...document.querySelectorAll('.field')].find(f => f.querySelector('.field-label')?.firstChild?.textContent === ${JSON.stringify(label)})`;
  const here = group('This Mac');
  const shows = (text, within = here) => need(`return ${within}?.textContent.includes(${JSON.stringify(text)})`);
  const cards = `[...${here}.querySelectorAll('.model')].map(m => [m.querySelector('.model-name').textContent, m.classList.contains('on'), m.classList.contains('unusable'), [...m.querySelectorAll('.tag')].map(t => t.textContent), m.querySelector('.model-note')?.textContent ?? ''])`;
  const card = (name) => `[...${here}.querySelectorAll('.model')].find(m => m.querySelector('.model-name').textContent === ${JSON.stringify(name)})`;
  const loadButton = `${here}?.querySelector('.model-load')`;
  const button_ = () => js(`const b = ${loadButton}; return [b.textContent, b.disabled]`);
  const picture = async (name) => {
    if (!shots) return;
    const fs = await import('node:fs');
    await c.send('Emulation.setDeviceMetricsOverride', { width: 900, height: 1500, deviceScaleFactor: 1, mobile: false }, s);
    for (const theme of ['light', 'dark']) {
      await js(`document.documentElement.dataset.theme = '${theme}'; document.getElementById('toast').className = 'toast'`);
      await sleep(350);
      const { data } = await c.send('Page.captureScreenshot', { format: 'png' }, s);
      fs.writeFileSync(`${shots}/${name}-${theme}.png`, Buffer.from(data, 'base64'));
    }
  };

  await need(`return !!${card('first')}`);
  out.order = await js(`return [...document.querySelectorAll('.pane .opt-group-h')].map(h => h.textContent)`);
  out.cards = await js(`return ${cards}`);
  await click(`${field("Hide models this Mac can't run")}.querySelector('.switch')`);
  await need(`return !!${card('cannot')}`);
  out.all = await js(`return ${cards}`);
  await js(`window.sent = []; const real = window.fetch; window.fetch = (u, o) => { if (o?.method === 'POST') window.sent.push(u); return real(u, o); }`);
  await click(card('cannot'));
  await sleep(300);
  out.greyed = await js(`return window.sent`);
  await click(card('second'));
  await need(`return ${card('second')}?.classList.contains('on')`);
  out.chosen = await js(`return ${cards}.filter(c => c[1]).map(c => c[0])`);
  out.before = await button_();
  await click(loadButton);
  await need(`return ${loadButton}?.textContent === 'Loading…'`);
  out.loading = await button_();
  step('loaded');
  await shows('Loaded. It takes about 46 GB of memory.');
  out.loaded = await button_();
  await picture('llm');
  await click(card('first'));
  await need(`const p = [...${here}.querySelectorAll('p')].find(p => p.textContent === 'The model you chose is used at the next load.'); return p && !p.hidden`);
  await need(`return ${card('first')}?.classList.contains('on')`);
  out.other = await js(`return ${cards}.map(c => [c[0], c[1], c[3].includes('loaded')])`);
  await click(`[...document.querySelectorAll('#nav .nav-item')].find(b => b.textContent.trim() === 'mac-driver')`);
  await shows('Used from the next load: another model is loaded now', group('Model'));
  await js(`location.hash = 'model/llm'`);
  await need(`return !!${card('second')}`);
  out.unloadOn = await js(`return [...${here}.querySelectorAll('.model-load')].map(b => [b.parentElement.querySelector('.model-name').textContent, b.textContent])`);
  await click(card('second'));
  await need(`const p = [...${here}.querySelectorAll('p')].find(p => p.textContent.includes('at the next load')); return p && p.hidden`);
  await click(loadButton);
  await shows('Not loaded.');
  step('problem');
  await shows('Not enough free memory.');
  step('no-engine');
  await shows("isn't copied into");
  out.noEngine = await button_();
  await need(`const sel = ${field('Unload when idle')}?.querySelector('select'); if (!sel) return false; sel.value = '60'; sel.dispatchEvent(new Event('change')); return true`);
  await need(`return ${field('Unload when idle')}?.querySelector('select').value === '60'`);
  await sleep(500);
  await click(`${field('Fast reading')}.querySelector('.switch')`);
  await need(`return ${field('Fast reading')}.querySelector('.switch').getAttribute('aria-checked') === 'false'`);
  out.folded = await js(`const d = document.querySelector('[data-fold="llm-here-advanced"]'); const was = d.open; d.open = true; return was`);
  await js(`window.saved = []; const real = window.fetch; window.fetch = async (u, o) => { const r = await real(u, o); if (String(u).includes('settings') && o?.method === 'POST') window.saved.push(JSON.parse(o.body)); return r; }`);
  out.usual = await js(`return [...document.querySelectorAll('[data-fold="llm-here-advanced"] .field')].map(f => [f.querySelector('.field-label').firstChild.textContent, f.querySelector('select')?.selectedOptions[0].textContent ?? f.querySelector('.range-val')?.textContent ?? f.querySelector('button').disabled])`);
  await picture('llm-advanced');
  out.offers = await js(`const m = await import('/js/panes/model/llm.js'); return m.ADVANCED`);
  const choose = async (label, value) => {
    await need(`const sel = ${field(label)}?.querySelector('select, input'); if (!sel) return false; sel.value = '${value}'; sel.dispatchEvent(new Event('change')); return true`);
    await need(`return ${field(label)}?.querySelector('select, input').value === '${value}'`);
  };
  for (const [label, value] of [['Thinking', 'high'], ['Temperature', '0.7'], ['Top-p', '0.9'], ['Top-k', '20'], ['Longest answer', '1000'], ['Conversation length', '16000'],
    ['Fast writing', '2'], ['Compress the conversation', '4'], ['Memory for text already read', '16'], ['Fast reading starts at', '256']]) await choose(label, value);
  await need(`return window.saved.length === 10`);
  await sleep(300);
  out.stillOpen = await js(`return document.querySelector('[data-fold="llm-here-advanced"]').open`);
  step('stiff');
  await shows("The loaded model can't do this", field('Compress the conversation'));
  await choose('Compress the conversation', '0');
  await need(`return !${field('Compress the conversation')}.textContent.includes("can't do this")`);
  await click(button('Back to the usual values'));
  await need(`return window.saved.length === 21 && ${button('Back to the usual values')}?.disabled`);
  out.back = await js(`return document.querySelector('[data-fold="llm-here-advanced"]').textContent.includes('They are all at their usual values')`);
  step('by-hand');  // a value the engine doesn't take: the page shows the usual one too, and can put it right
  await need(`return !${button('Back to the usual values')}.disabled`);
  out.byHand = await js(`return ${field('Temperature')}.querySelector('.range-val').textContent`);
  await click(button('Back to the usual values'));
  await need(`return window.saved.length === 22 && ${button('Back to the usual values')}?.disabled`);
  step('no-models');
  await sleep(1300);
  await click(button('Rescan', here));
  await shows("It isn't in this folder.");
  await shows('No language model found in this folder.');
  out.gone = await js(`return ${cards}`);
  step('no-folder');
  await sleep(300);
  await click(button('Rescan', here));
  await shows("This folder isn't there");

  await click(`[...document.querySelectorAll('#nav .nav-item')].find(b => b.textContent.trim() === 'mac-driver')`);
  out.nav = await js(`return [...document.querySelectorAll('#nav .nav-item')].map(b => b.textContent.trim()).slice(0, 5)`);
  const now = field('Now');
  await need(`return !!${now}`);
  out.off = await js(`return [${now}.querySelector('button').textContent, ${now}.querySelector('button').disabled, ${field('Show only')}.querySelector('.switch').getAttribute('aria-checked'), ${field('On')}.querySelector('.switch').getAttribute('aria-checked')]`);
  await click(`${field('On')}.querySelector('.switch')`);
  await click(`${now}?.querySelector('button')`);
  await shows('Listening', now);
  out.running = await js(`return ${now}.querySelector('button').textContent`);
  await click(`${now}?.querySelector('button')`);
  await shows('Stopped', now);
  await click(`${field('Show only')}.querySelector('.switch')`);
  const pictures = field('Look at pictures too');
  await shows('not known yet', pictures);
  step('no-ask');  // nothing asked so far; the page then hears that it isn't allowed
  await shows('not allowed', pictures);
  out.asksBefore = await js(`return !!${button('Allow…', pictures)}`);
  await click(button('Allow…', pictures));
  await sleep(300);
  step('allowed');
  await need(`return !${button('Allow…', pictures)}`);
  out.allowed = await js(`return ${pictures}.querySelector('.tag').textContent`);
  const add = async (label, text) => {
    await need(`const i = document.querySelector('input[aria-label="${label}"]'); if (!i) return false; i.value = ${JSON.stringify(text)}; return true`);
    await click(button('Add', field(label)));
  };
  const tags = (key) => `[...document.querySelectorAll('[data-list="${key}"] .tag')].map(t => t.firstChild.textContent)`;
  await add('More sites', 'https://Example.com/pay, shop.example');
  await need(`return ${tags('never_sites')}.length === 2`);
  out.sites = await js(`return ${tags('never_sites')}`);
  await click(`document.querySelector('button[aria-label="Remove example.com"]')`);
  await need(`return ${tags('never_sites')}.length === 1`);
  await add('More words', '付款，Pay now');
  await need(`return ${tags('ask_words')}.length === 2`);
  await add('More sites', 'com');
  out.refused = await need(`const t = document.getElementById('toast'); return t.classList.contains('err') ? t.textContent : null`);
  const press = async (code, mods) => {
    await click(button('Record new shortcut'));
    await need(`return !!document.querySelector('.shortcut-card.recording')`);
    await js(`window.dispatchEvent(new KeyboardEvent('keydown', { code: '${code}', ${mods} }))`);
    await need(`return !document.querySelector('.shortcut-card.recording')`);
  };
  await press('KeyG', 'ctrlKey: true, altKey: true');
  await need(`return document.querySelector('.shortcut-card .kbd-row').textContent === '⌃⌥G'`);
  await press('KeyD', 'altKey: true');
  out.clash = await need(`const t = document.getElementById('toast'); return t.textContent.includes('shortcut') && t.classList.contains('err') ? t.textContent : null`);
  out.ends = await js(`return ${group('How to stop it')}.textContent`);
  await picture('mac-driver');
  step('trouble');
  await shows("It couldn't hear the microphone.", now);
  await shows("isn't copied yet", group('Model'));
  await click(button('Choose a model'));
  await need(`return !!${here}`);
  out.link = await js(`return location.hash`);
} finally {
  await c.close();
}
console.log(JSON.stringify(out));
"""

page = Path(tempfile.mkdtemp()) / "page.mjs"
page.write_text(PAGE.replace("%CHROME%", (ROOT / "browser" / "tools" / "chrome.mjs").as_uri()))
shots = os.environ.get("MAC_DRIVER_SHOTS", "")
run = subprocess.Popen(["node", str(page), a.server.url(), shots], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
watchdog = threading.Timer(80, run.kill)
watchdog.start()
last = ""
try:
    for line in run.stdout:
        if line.startswith("STEP "):
            STEPS[line.split()[1]]()
        else:
            last = line
    run.wait(30)
    err = run.stderr.read()
finally:
    watchdog.cancel()
    if run.poll() is None:
        run.kill()
assert run.returncode == 0, err[-2000:]
seen = json.loads(last)

# This Mac: first on the page; a card per model that runs here, the chosen one marked, sizes
assert seen["order"][0] == "This Mac", seen["order"]
assert seen["cards"] == [["first", True, False, ["46.2 GB"], ""], ["second", False, False, ["20 GB"], ""]], seen["cards"]
assert seen["all"][2] == ["cannot", False, True, ["9 GB"], "It only writes text."], seen["all"]  # the switch off: greyed, why
assert seen["greyed"] == [], ("a greyed card sends nothing", seen["greyed"])
assert seen["other"] == [["first", True, False], ["second", False, True], ["cannot", False, False]], seen["other"]
assert seen["unloadOn"] == [["second", "Unload"]], seen["unloadOn"]
assert seen["chosen"] == ["second"] and a.cfg["llm"]["model"] == str(models_dir / "second"), seen["chosen"]
# load, loading, loaded, unload; a problem; the engine missing
assert seen["before"] == ["Load now", False] and seen["loading"] == ["Loading…", True] and seen["loaded"] == ["Unload", False], seen
assert seen["noEngine"] == ["Load now", True], seen["noEngine"]
assert a.cfg["llm"]["unload_after_minutes"] == 60 and a.cfg["llm"]["fast_reading"] is False, a.cfg["llm"]
# advanced: closed at first, the usual values shown, the page's choices are the ones that can be saved, each one saved
from waudio.mac_driver.options import OPTIONS  # noqa: E402
assert seen["folded"] is False and seen["stillOpen"] is True, seen
assert seen["usual"] == [["Thinking", "Low (usual)"], ["Temperature", "0.0"], ["Top-p", "1.00"], ["Top-k", "Off (usual)"],
                         ["Longest answer", "300 tokens (usual)"], ["Conversation length", "9,000 tokens (usual)"],
                         ["Fast writing", "Automatic (usual)"], ["Compress the conversation", "8-bit (usual)"],
                         ["Memory for text already read", "8 GB (usual)"], ["Fast reading starts at", "128 tokens (usual)"], ["All of these", True]], seen["usual"]
offers = {k: (v[0], (v[1]["min"], v[1]["max"]) if isinstance(v[1], dict) else [c[0] for c in v[1]])
          for k, v in seen["offers"].items()}
assert offers == OPTIONS, offers
want = {"thinking": "high", "temperature": 0.7, "top_p": 0.9, "top_k": 20, "answer_tokens": 1000, "context_tokens": 16000, "draft": "2",
        "compress_bits": 4, "cache_gb": 16, "fast_reading_from": 256}
assert {k: changed[k] for k in OPTIONS} == want, changed
assert seen["byHand"] == "0.0", seen["byHand"]
assert seen["back"] and {k: a.cfg["llm"][k] for k in OPTIONS} == {k: usual for k, (usual, _) in OPTIONS.items()}, a.cfg["llm"]
assert seen["gone"] == [[f"{models_dir.name}/second", True, False, [], "It isn't in this folder."]], seen["gone"]

# mac-driver: in the first group after Speech; off at first, Show only on
assert seen["nav"] == ["General", "Dictate", "Speech", "mac-driver", "LLM"], seen["nav"]
assert seen["off"] == ["Start now", True, "true", "false"], seen["off"]
assert seen["running"] == "Stop" and a.cfg["mac_driver"]["on"] is True and a.cfg["mac_driver"]["show_only"] is False, seen
# Screen Recording is asked for only by the owner's click
assert asked_early == [False] and seen["asksBefore"] and seen["allowed"] == "allowed", (asked_early, seen)
assert calls == ["load", "unload", "toggle", "toggle", "ask"], calls
assert seen["sites"] == ["example.com", "shop.example"] and a.cfg["mac_driver"]["never_sites"] == ["shop.example"], seen
assert a.cfg["mac_driver"]["ask_words"] == ["付款", "Pay now"] and "not a web site" in seen["refused"], seen
assert a.cfg["mac_driver"]["keys"] == "ctrl+alt+g" and seen["clash"] == "that is the dictation shortcut", seen
assert "⌃⌥G" in seen["ends"] and "Esc twice" in seen["ends"] and "stop listening" in seen["ends"], seen["ends"]
assert seen["link"] == "#model/llm", seen["link"]
a.server.stop()
print("mac-driver page checks: ok")
