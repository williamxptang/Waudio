// A throwaway headless Chrome over the DevTools pipe, for the extension's tests (temporary profile;
// your own Chrome is not touched; close() asks it to quit and waits; outside a test run (backend/tests/run.py,
// testscratch) the profile then goes to the Trash; inside one, the run's own folder holds it).
// Shared by the drivers in this folder.
//   c.on(method, fn) hears a DevTools event; fn(params, sessionId).
//   const c = await launch(); const id = await c.load(EXT); const tab = await c.open(url); await c.evaluate(tab, 'expr'); await c.close();
import { spawn, spawnSync } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, renameSync, statSync, statfsSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { homedir, tmpdir } from 'node:os';

export const PROFILE_PREFIX = 'waudio-chrome-';
// The tests' Chrome: Chrome for Testing (puppeteer's cache, or agent-browser's), the newest; never the owner's own Chrome.
// $CHROME wins; none found: '' (launch() says so). As the test runner's test_chrome().
const CFT = 'Google Chrome for Testing';
const version = s => (s.match(/(\d+(?:\.\d+)+)/)?.[1] || '0').split('.').map(Number);
const newer = (a, b) => { const x = version(a), y = version(b); for (let i = 0; i < Math.max(x.length, y.length); i++) if ((x[i] || 0) !== (y[i] || 0)) return (y[i] || 0) - (x[i] || 0); return 0; };
const under = (dir, inside) => { try { return readdirSync(dir).sort(newer).map(d => join(dir, d, ...inside(d))); } catch { return []; } };
export const testChrome = (home = homedir()) => [
  ...under(join(home, '.cache', 'puppeteer', 'chrome'), d => d.startsWith('linux') ? ['chrome-linux64', 'chrome']
    : [d.startsWith('mac_arm') ? 'chrome-mac-arm64' : 'chrome-mac-x64', `${CFT}.app`, 'Contents', 'MacOS', CFT]),
  ...under(join(home, '.agent-browser', 'browsers'), () => [`${CFT}.app`, 'Contents', 'MacOS', CFT]),
].find(p => existsSync(p)) || '';
export const CHROME = process.env.CHROME || testChrome();
export const sleep = ms => new Promise(r => setTimeout(r, ms));

// Inside a test run (TEST_SCRATCH_RUN), one settled profile per run: its first Chrome starts once with nothing, quits,
// and every Chrome after starts from an APFS clone of it (cp -c: its files' blocks are shared until Chrome changes them),
// not a new profile it fills from nothing (~100 MB written each time). Outside a run, or if cloning fails: a new one.
// what a throwaway test Chrome has no use for, and writes to disk for on every start (measured: a cloned profile with
// these ~10 MB written per launch; a new profile without them ~100 MB): component updates, background downloads and
// pings, optimization hints, a large disk cache
const QUIET_DISK = ['--disable-component-update', '--disable-background-networking', '--no-pings',
  '--disable-features=OptimizationHints', '--disk-cache-size=4194304'];
// Chrome keeps only the last of a switch given twice: every --disable-features joined into one
const flags = (all) => {
  const off = all.filter(a => a.startsWith('--disable-features=')).flatMap(a => a.slice('--disable-features='.length).split(','));
  return [...all.filter(a => !a.startsWith('--disable-features=')), ...(off.length ? [`--disable-features=${[...new Set(off)].join(',')}`] : [])];
};
const TEMPLATE = process.env.TEST_SCRATCH_RUN ? join(process.env.TEST_SCRATCH_RUN, 'chrome-template') : null;

const templateBytes = (dir) => Number(spawnSync('du', ['-sk', dir]).stdout.toString().split('\t')[0]) * 1024;

// a copy or a failed clone (each a profile Chrome then fills from a copy, or from nothing): said, and kept in the run's
// folder for its runner to report (backend/tests/run.py)
const note = (what) => {
  console.error(`chrome.mjs: ${what}`);
  if (process.env.TEST_SCRATCH_RUN) appendFileSync(join(process.env.TEST_SCRATCH_RUN, 'chrome-copies'), `${what}\n`);
};
const alive = (pid) => { try { process.kill(pid, 0); return true; } catch (e) { return e.code === 'EPERM'; } };

async function settledTemplate() {
  if (!TEMPLATE) return null;
  const making = `${TEMPLATE}.making`;  // whoever makes it, by its pid: one maker; a maker that died is taken over
  for (const end = Date.now() + 60000; ; await sleep(200)) {
    if (existsSync(join(TEMPLATE, 'Default'))) return TEMPLATE;
    try { writeFileSync(making, String(process.pid), { flag: 'wx' }); break; } catch { /* someone else's */ }
    try {
      const pid = Number(readFileSync(making, 'utf8').trim() || 0);
      const old = Date.now() - statSync(making).mtimeMs > 5000;
      if ((pid && (pid === process.pid || !alive(pid))) || (!pid && old)) {  // its maker died (or was this process's, and threw)
        renameSync(making, `${making}.gone-${Date.now()}`);
      }
    } catch { /* taken over by another meanwhile: look again */ }
    if (Date.now() > end) return null;
  }
  const c = await launch([], { template: false });  // (it opens about:blank by itself)
  await sleep(2500);  // its first start's own work (databases, preferences) done once, here
  await c.close();
  try {
    renameSync(c.profile, TEMPLATE);
    renameSync(making, join(TEMPLATE, 'made-by'));  // (kept, never deleted: the run's own record)
  } catch { /* a maker that was taken for dead finished first: its template stands */ }
  return existsSync(join(TEMPLATE, 'Default')) ? TEMPLATE : null;
}

// args: more Chrome flags; env: its environment (the native messaging helper it starts inherits it);
// before(profile): runs before Chrome starts, e.g. to put a NativeMessagingHosts registration in the profile
export async function launch(args = [], { env = process.env, before, template = true } = {}) {
  if (!CHROME) throw new Error(`no ${CFT} found (puppeteer's cache or agent-browser's; or set CHROME): the tests never use your own Chrome`);
  const settled = template ? await settledTemplate() : null;
  let profile = mkdtempSync(join(tmpdir(), PROFILE_PREFIX));
  if (settled) {
    const free = () => { const s = statfsSync(profile); return s.bavail * s.bsize; };
    const freeBefore = free();
    if (spawnSync('cp', ['-c', '-R', `${settled}/.`, profile]).status !== 0) {
      note(`${settled} couldn't be cloned: a new profile instead`);
      profile = mkdtempSync(join(tmpdir(), PROFILE_PREFIX));  // (the half copy stays in the run's folder)
    } else {  // cp -c copies in full, silently, where it can't clone: a clone takes (next to) no room, a copy its size
      const took = freeBefore - free();
      if (took > Math.max(templateBytes(settled) / 2, 4e6)) note(`${settled} was copied, not cloned (${Math.round(took / 1e6)} MB written)`);
    }
  }
  // downloads (a saved recording) stay inside the profile (the run's, or the Trash after) — never in your Downloads
  const downloads = join(profile, 'Downloads');
  mkdirSync(join(profile, 'Default'), { recursive: true });
  mkdirSync(downloads, { recursive: true });  // (a cloned profile has it already)
  writeFileSync(join(profile, 'Default', 'Preferences'), JSON.stringify({ download: { default_directory: downloads, prompt_for_download: false } }));
  if (before) before(profile);
  // --mute-audio: test pages (video, news, the breakage check's real sites) never play through the speakers
  // --use-mock-keychain, --password-store=basic: never the owner's login keychain (Chrome asks for "Chromium Safe
  // Storage" with a password dialog otherwise); on every launch, whatever the caller passes
  const chrome = spawn(CHROME, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--mute-audio', `--user-data-dir=${profile}`, '--remote-debugging-pipe',
    '--enable-unsafe-extension-debugging', '--no-first-run', '--no-default-browser-check', ...flags([...QUIET_DISK, ...args]), 'about:blank'],
  { stdio: ['ignore', 'ignore', 'pipe', 'pipe', 'pipe'], env });
  const toChrome = chrome.stdio[3], fromChrome = chrome.stdio[4];
  let seq = 0, buf = '', loads = 0;
  const pending = new Map(), listeners = [];  // listeners: [method, fn(params, sessionId)] for events (no id)
  fromChrome.on('data', d => {
    buf += d;
    let i;
    while ((i = buf.indexOf('\0')) >= 0) {
      const m = JSON.parse(buf.slice(0, i));
      buf = buf.slice(i + 1);
      if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
      else if (m.method) for (const [method, fn] of listeners) if (method === m.method) fn(m.params, m.sessionId);
    }
  });
  const send = (method, params = {}, sessionId) => new Promise((res, rej) => {
    const id = ++seq;
    pending.set(id, m => (m.error ? rej(new Error(`${method}: ${m.error.message}`)) : res(m.result)));
    toChrome.write(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }) + '\0');
  });
  const evaluate = async (session, expression) => {
    const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true }, session);
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result.value;
  };
  return {
    send, evaluate, profile, downloads,
    on(method, fn) { listeners.push([method, fn]); },  // c.on('Runtime.exceptionThrown', (params, sessionId) => …)
    // a copy in this profile, not the folder itself: Chrome writes its indexed rules (_metadata) into the folder it
    // loads, and tests loading one folder at once trip over each other's half-written copy
    // permissions: added to the copy's manifest for the test's own use (e.g. 'tabs', so the test's
    // driver can find a tab by its address), never to the extension itself
    async load(path, { permissions = [] } = {}) {
      const copy = join(profile, `extension-${++loads}`);
      const r = spawnSync('rsync', ['-a', '--exclude=_metadata', '--exclude=test-out', `${path.replace(/\/$/, '')}/`, copy]);
      if (r.status !== 0) throw new Error(`could not copy the extension: ${r.stderr}`);
      if (permissions.length) {
        const m = JSON.parse(readFileSync(join(copy, 'manifest.json'), 'utf8'));
        m.permissions = [...new Set([...(m.permissions || []), ...permissions])];
        writeFileSync(join(copy, 'manifest.json'), JSON.stringify(m, null, 2));
      }
      return (await send('Extensions.loadUnpacked', { path: copy })).id;
    },
    async open(url) {
      const { targetId } = await send('Target.createTarget', { url });
      const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
      const loaded = `location.href !== 'about:blank' && document.readyState === 'complete'`;  // not the blank page a tab starts on
      for (let i = 0; i < 60; i++) { if (await evaluate(sessionId, loaded).catch(() => false)) break; await sleep(250); }
      return sessionId;
    },
    // the extension's service worker: a DevTools session in it, once its scripts can use chrome.* (on a slow
    // machine the worker is listed before its context is ready, and an early evaluate finds no chrome)
    async worker(id, ms = 20000) {
      const t = await this.until(async () => (await send('Target.getTargets')).targetInfos.find(x => x.type === 'service_worker' && x.url.includes(id)), ms);
      if (!t) throw new Error('the extension\'s service worker never started');
      const session = (await send('Target.attachToTarget', { targetId: t.targetId, flatten: true })).sessionId;
      if (!(await this.until(() => evaluate(session, "typeof chrome !== 'undefined' && !!chrome.runtime?.id"), ms))) throw new Error('the extension\'s worker never got chrome.runtime');
      return session;
    },
    async until(fn, ms, step = 200) { const end = Date.now() + ms; while (Date.now() < end) { const v = await fn().catch(() => null); if (v) return v; await sleep(step); } return null; },
    async close() {
      const quit = new Promise(r => (chrome.exitCode !== null || chrome.signalCode ? r() : chrome.once('exit', r)));
      // told to close over DevTools first: a Chrome stopped by a signal leaves a copy of its app behind
      // (com.google.Chrome.code_sign_clone, kept until the Mac restarts); a signal only if it won't
      // (each wait a timer that never keeps node running: a Chrome that quits at once leaves the 5 s timer behind,
      // and a held one kept every script that closes its Chrome alive 5 s more)
      const atMost = (ms) => new Promise(r => setTimeout(r, ms).unref());
      send('Browser.close').catch(() => {});
      await Promise.race([quit, atMost(5000)]);
      if (chrome.exitCode === null && !chrome.signalCode) {
        chrome.kill();
        await Promise.race([quit, atMost(5000)]);
      }
      // Chrome's helpers (and the native messaging host) can outlive it for a moment and still write into the
      // profile, bringing it back after the Trash: wait for every process that names the profile, stop any left
      const helpers = () => spawnSync('pgrep', ['-f', profile.replace(/[.^$*+?()[\]{}|\\]/g, '\\$&')]).stdout.toString()
        .split('\n').filter(Boolean).map(Number).filter(pid => pid !== process.pid);
      for (const end = Date.now() + 5000; helpers().length && Date.now() < end;) await sleep(50);
      for (const pid of helpers()) try { process.kill(pid, 'SIGKILL'); } catch { /* gone already */ }
      if (!process.env.TEST_SCRATCH_RUN) spawnSync('trash', [profile]);  // outside a test run: to the Trash, never deleted outright
    },
  };
}
