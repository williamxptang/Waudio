#!/usr/bin/env python3
"""Settings → General in a headless Chrome: the memory for models at the top (its slider, what that makes in GB, what is
in use and free), saved by moving it, and loading at start. A scratch app on a temporary config, with stand-in numbers.
# needs: node, chrome, macos

  python3 backend/tests/test_budget_page.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, shutil, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from waudio import config

tmp = Path(tempfile.mkdtemp()) / "config.toml"
shutil.copy(config.EXAMPLE, tmp)
config.PATH = tmp
from waudio import app as A, budget  # noqa: E402  (after PATH is redirected)
A.osd.data_dir = (lambda d=Path(tempfile.mkdtemp()): d)
A.osd.log_dir = (lambda d=Path(tempfile.mkdtemp()): d)
A.osd.permissions = lambda: {"accessibility": True, "microphone": True}
A.osd.login_item = lambda enable=None: False

a = A.App()
a.start_keyboard = a.send_pill_style = a.refresh = lambda *x: None
a.browsers_snapshot = lambda: {"safari": None, "chromium": [], "assembled": None}
free = lambda: 22 if a.cfg["engine"]["script"] == "s2hk" else 40  # (a setting the page's General doesn't draw)
a.budget._total, a.budget._free_gb = lambda: 128 * budget.GIB, lambda: free() * budget.GIB / 1e9
budget.STALE_S = 0  # no waiting for the page's figure to age

PAGE = r"""
import { launch, sleep } from '%CHROME%';
const c = await launch();
const out = {};
try {
  const s = await c.open(process.argv[2].replace(/#.*$/, '') + '#general');
  const js = (code) => c.evaluate(s, `(async () => { ${code} })()`);
  const need = async (code) => { const v = await c.until(() => js(code), 10000); if (!v) throw new Error('never: ' + code); return v; };
  const field = (label) => `[...document.querySelectorAll('.field')].find(f => f.querySelector('.field-label')?.firstChild?.textContent === ${JSON.stringify(label)})`;
  const memory = field('Memory for models');
  await need(`return !!${memory}`);
  out.first = await js(`return document.querySelector('.pane .field-label').firstChild.textContent`);
  out.shown = await js(`const f = ${memory}, r = f.querySelector('input'); return [r.min, r.max, r.step, r.value, f.querySelector('.range-val').textContent, f.querySelector('.memory-now').textContent]`);
  await js(`const r = ${memory}.querySelector('input'); r.value = '45'; r.dispatchEvent(new Event('input')); r.dispatchEvent(new Event('change'))`);
  await need(`return document.getElementById('toast').textContent === 'Saved'`);
  out.saved = await js(`return [${memory}.querySelector('input').value, ${memory}.querySelector('.range-val').textContent]`);
  const start = `${field('Load dictation and voice at start')}.querySelector('.switch')`;
  await js(`document.querySelector('.memory-now').dataset.mark = 'same'; const { api } = await import('/js/api.js'); await api.set('engine', 'script', 's2hk')`);
  await need(`return document.querySelector('.memory-now').textContent.includes('22 GB')`);
  out.live = await js(`return document.querySelector('.memory-now').dataset.mark ?? 'drawn again'`);
  out.start = await js(`return ${start}.getAttribute('aria-checked')`);
  await js(`${start}.click()`);
  await sleep(500);
} finally {
  await c.close();
}
console.log(JSON.stringify(out));
"""

page = Path(tempfile.mkdtemp()) / "page.mjs"
page.write_text(PAGE.replace("%CHROME%", (ROOT / "browser" / "tools" / "chrome.mjs").as_uri()))
run = subprocess.run(["node", str(page), a.server.url()], capture_output=True, text=True, timeout=60)
assert run.returncode == 0, run.stderr[-2000:]
seen = json.loads(run.stdout.strip().splitlines()[-1])
assert seen["first"] == "Memory for models", seen["first"]
assert seen["shown"] == ["10", "75", "5", "60", "60 % · 77 GB", "In use: 0 GB · Free on this Mac: 40 GB"], seen["shown"]
assert seen["saved"] == ["45", "45 % · 58 GB"] and a.cfg["memory"]["limit_percent"] == 45, (seen["saved"], a.cfg["memory"])
assert seen["live"] == "same", "the free memory moved: the line changes, the pane isn't drawn again"
assert seen["start"] == "true" and a.cfg["memory"]["load_at_start"] is False, (seen["start"], a.cfg["memory"])
assert "limit_percent = 45" in tmp.read_text() and "load_at_start = false" in tmp.read_text()
a.server.stop()
print("general page checks: ok")
