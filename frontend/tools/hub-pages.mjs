#!/usr/bin/env node
// Drives the hub's settings pages in a throwaway headless Chrome and prints what it saw, as JSON, for
// backend/tests/test_hub_page*.py (through hub_pages_kit.py). One page per run:
//   node frontend/tools/hub-pages.mjs <settings URL> route | llm | hub | plugins | model-options | held-redraw | voice-buttons | …
import { launch, sleep } from '../../browser/tools/chrome.mjs';

const [url, what, ...more] = process.argv.slice(2);  // more: what a check gives its scenario (trust: the address)
const c = await launch();
const out = {};
const stations = `return [...document.querySelectorAll('.route')][0] ? [...[...document.querySelectorAll('.route')][0].querySelectorAll('.route-stop')].map(s => [s.querySelector('.route-name').textContent, s.querySelector('.route-word').textContent]) : []`;
try {
  const wbTabs = ['llm-odd', 'llm-net', 'llm-kept', 'llm-redraw', 'llm-controls', 'llm-early', 'llm-stopped', 'llm-hub-off', 'llm-asleep', 'wbridge', 'wbridge-nodoor', 'wbridge-stopping', 'wbridge-always', 'wbridge-options', 'wbridge-typing', 'wbridge-tests', 'wbridge-extras', 'wbridge-down', 'wbridge-tabs', 'wbridge-controls', 'wbridge-hostile', 'wbridge-controls-list'];
  const page = { route: '#model/asr', llm: '#llm', 'llm-server': '#model/llm/server', hub: '#hub', 'hub-tabs': '#hub', 'hub-server': '#hub/server', 'hub-access': '#hub/access', 'hub-off': '#hub', 'hub-passes': '#hub/access', 'hub-settings': '#hub', 'hub-key': '#hub/server', 'hub-lost': '#hub/server', 'hub-token-off': '#hub/access', 'hub-links': '#hub/access', typed: '#hub/access', retest: '#hub/server', offtext: '#hub', typedtest: '#hub/server', 'hub-fails': '#hub/server', plugins: '#plugins', folders: '#plugins', partonly: '#plugins', mayuse: '#plugins', 'model-options': '#model/tts', 'voice-buttons': '#model/tts', 'held-redraw': '#model/tts', trust: '#hub/server', gpu: '#model/llm', 'caller-class': '#hub/access', hosts: '#plugins', 'llm-settings': '#llm/settings', 'llm-refused': '#llm/settings/advanced', 'history-tabs': '#history', 'history-calls': '#history/calls', 'history-off': '#history/calls', ...Object.fromEntries(wbTabs.map((k) => [k, '#llm'])) }[what];
  const s = await c.open(url.replace(/#.*$/, '') + page);
  const js = (code) => c.evaluate(s, `(async () => { ${code} })()`);
  // an element's text, read once it is there: one step (a redraw between a wait and a read can't take it away)
  // a step on elements the page may be redrawing: tried again until they are all there (it throws before its click)
  // a wait that ran out says what it waited for (until gives null: the next line would fail on null)
  const need = async (what, waiting) => { const v = await waiting; if (!v) throw new Error(`never appeared: ${what}`); return v; };
  const act = (code, ms = 10000) => c.until(() => js(`try { ${code}; return true } catch (e) { return null }`), ms);
  const read = (expr, ms = 10000) => c.until(() => js(`try { return (${expr}).textContent || null } catch (e) { return null }`), ms);
  const click = (code) => js(`const el = ${code}; if (!el) throw new Error('not found: ' + ${JSON.stringify(code)}); el.click()`);
  const button = (text, within = 'document') => `[...${within}.querySelectorAll('button')].find(b => b.textContent.trim() === ${JSON.stringify(text)} || b.getAttribute('aria-label') === ${JSON.stringify(text)})`;
  const field = (label) => `[...document.querySelectorAll('.field')].find(f => f.querySelector('.field-label')?.firstChild?.textContent === ${JSON.stringify(label)})`;
  // the model server's name as the pages write it (its own, once it has said it: js/hub.js)
  const SERVER = await need('the page', c.until(() => js(`return document.querySelector('.pane') ? (await import('/js/hub.js')).BACKEND.server : null`), 10000));
  if (what === 'route') {
    await c.until(() => js(`return document.querySelectorAll('.route-stop').length > 0`), 10000);
    // the model server's model for dictation, as its API names it: a card with its state
    const serverCard = `${field(`Model on ${SERVER}`)}?.querySelector('.model')`;
    await c.until(() => js(`return !!${serverCard}`), 10000);
    out.before = await js(stations);
    out.onModelServer = await c.until(() => js(`const m = ${serverCard}; return m ? [m.getAttribute('aria-label'), [...m.querySelectorAll('.tag')].map(t => t.textContent)] : null`), 10000);
    // its cards under its label, full width: the label is never squeezed beside them
    out.underLabel = await js(`const f = ${field(`Model on ${SERVER}`)}, l = f.querySelector('.field-label').getBoundingClientRect(), m = ${serverCard}.getBoundingClientRect(); return [m.top >= l.bottom, Math.round(l.width) >= Math.round(f.getBoundingClientRect().width) - 8]`);
    await click(button('Show an error', field(`If ${SERVER} fails`)));
    await c.until(() => js(`return [...document.querySelectorAll('.route-stop')].length === 1`), 5000);
    out.errorOnly = await js(stations);
    await click(button(SERVER, field('Run on')));  // already chosen: nothing saved, the route stays
    await sleep(1200);
    out.reclicked = await js(stations);
    await click(button('Local', field('Run on')));
    await c.until(() => js(`return [...document.querySelectorAll('.route')][0]?.querySelector('.route-name')?.textContent === 'Local'`), 5000);
    out.mac = await js(stations);
  }
  if (what === 'retest') {  // a test answer is about the address it tested: a new address saved meanwhile hides it
    await c.until(() => js(`return !!${button('Test the home address')}`), 10000);
    await click(button('Test the home address'));
    const said = `[...document.querySelectorAll('.state-line')].some(l => / answered in \\d+ ms/.test(l.textContent))`;
    await c.until(() => js(`return ${said}`), 10000);
    out.shown = true;
    console.log('READY');  // the check saves another address now
    await c.until(() => js(`return document.querySelector('input[aria-label="The model server\\'s address"]')?.value.startsWith('http://localhost')`), 20000);
    await sleep(500);  // the page as it is with the new address
    out.after = await js(`return ${said}`);
  }
  if (what === 'offtext') {  // the hub switched off by the owner: the page says how to switch it on
    const note = `[...document.querySelectorAll('.opt-note')].find(n => n.textContent.includes('read-aloud run on this Mac'))`;
    await c.until(() => js(`return !!${note}`), 10000);
    out.note = await read(`${note}`);
  }
  if (what === 'typedtest') {  // an address typed, not saved, and tested: its answer stays through a redraw
    const box = `document.querySelector('input[aria-label="The model server\\'s address"]')`;
    await c.until(() => js(`return !!${box}`), 10000);
    await js(`${box}.value = ${box}.value.replace('127.0.0.1', 'localhost'); ${box}.dataset.claudeMark = '1'`);
    await click(button('Test the home address'));
    const said = `[...document.querySelectorAll('.state-line')].some(l => / answered in \\d+ ms/.test(l.textContent))`;
    await c.until(() => js(`return ${said}`), 10000);
    console.log('READY');  // the check makes the page redraw now
    await c.until(() => js(`return !${box}?.dataset.claudeMark`), 20000);
    await sleep(300);
    out.box = await js(`return ${box}.value`);
    out.after = await js(`return ${said}`);
  }
  if (what === 'mayuse') {  // owner.json damaged: every plugin off, this one never approved
    await c.until(() => js(`return !!${field('May use')}`), 10000);
    out.mayUse = await read(`${field('May use')}`);
  }
  if (what === 'typed') {  // the owner types a caller's name; a problem appears meanwhile and the page redraws
    const name = `document.querySelector('input[aria-label="The program\\'s name"]')`;
    await c.until(() => js(`return !!${name}`), 10000);
    await js(`${name}.value = 'half-typed'; ${name}.dataset.claudeMark = '1'`);
    console.log('READY');  // the check makes the page redraw now
    await c.until(() => js(`return !${name}?.dataset.claudeMark`), 20000);  // a new field: the page was redrawn
    out.redrawn = true;
    await c.until(() => js(`return !!${name}`), 10000);
    out.typed = await js(`return ${name}.value`);
  }
  if (what === 'llm') {  // the LLM section: Overview (Wbridge, its services, today, a question), the tab, typed text and folds through a redraw
    const tabs = `[...document.querySelectorAll('.llm-tabs [data-tab]')]`;
    const open = async (k) => { await click(`${tabs}.find(b => b.dataset.tab === ${JSON.stringify(k)})`); await need(`the ${k} tab`, c.until(() => js(`return document.querySelector('.llm-tabs [data-tab="${k}"]')?.getAttribute('aria-selected') === 'true'`), 5000)); };
    const panel = (k) => `document.querySelector('[data-tab-panel="${k}"]')`;
    const fold = (k) => `document.querySelector('[data-fold="${k}"]')`;
    await need('Wbridge running', c.until(() => js(`return ${panel('overview')}?.textContent.includes('Running.')`), 15000));
    await need('the services', c.until(() => js(`return !!document.querySelector('[data-service]')`), 10000));
    out.nav = await js(`return [...document.querySelectorAll('#nav .nav-item')].filter(b => !b.hidden).map(b => b.textContent.trim())`);
    out.navOn = await js(`return document.querySelector('#nav .nav-item.on').textContent.trim()`);
    out.header = await js(`return [document.querySelector('.pane h1').textContent, document.querySelector('.pane .opt-note').textContent]`);
    out.tabs = await js(`return ${tabs}.map(b => [b.dataset.tab, b.textContent, b.getAttribute('aria-selected')])`);
    out.line = await js(`const l = ${panel('overview')}.querySelector('[data-line="wbridge"] .state-line'); return [l.textContent, l.className]`);
    out.keyNote = await js(`return ${panel('overview')}.textContent.includes('only needed when')`);
    out.services = await js(`return [...document.querySelectorAll('[data-service]')].map(f => f.querySelector('.state-line').textContent)`);
    out.folds = await js(`return [...${panel('overview')}.querySelectorAll('details')].map(d => [d.dataset.fold, d.open])`);
    await open('services');
    out.hash = await js(`return location.hash`);
    out.shownPanels = await js(`return [...document.querySelectorAll('[data-tab-panel]')].filter(p => !p.hidden).map(p => p.dataset.tabPanel)`);
    out.facts = await js(`return [...${panel('services')}.querySelectorAll('[data-fact]')].map(f => f.textContent)`);
    await open('overview');
    await js(`${fold('llm-ask')}.querySelector('summary').click(); ${fold('llm-today')}.querySelector('summary').click()`);
    await js(`for (const [sel, v] of [['textarea', 'Typed, not asked yet'], ['input[aria-label="The model to ask"]', 'fast']]) { const e = document.querySelector(sel); e.value = v; e.dispatchEvent(new Event('input', { bubbles: true })); }`);
    await open('models');
    await need('the models', c.until(() => js(`return !!document.querySelector('[data-editor="models"] .wb-row')`), 10000));
    await js(`const i = document.querySelector('[data-editor="models"] .wb-row:last-child [data-key="help"]'); i.value = 'typed help'; i.dispatchEvent(new Event('input', { bubbles: true }))`);
    await js(`document.activeElement.blur()`);
    console.log('READY');  // the check saves Wbridge's key: what shows it is drawn anew
    await need('the key known', c.until(() => js(`return !document.querySelector('[data-tab-panel="overview"]').textContent.includes('only needed when')`), 20000));
    out.keptTab = await js(`return [...document.querySelectorAll('.llm-tabs [aria-selected="true"]')].map(b => b.dataset.tab)`);
    out.keptHelp = await c.until(() => js(`return document.querySelector('[data-editor="models"] .wb-row:last-child [data-key="help"]')?.value || null`), 10000);
    await open('overview');
    out.keptTyping = await js(`return [document.querySelector('textarea').value, document.querySelector('input[aria-label="The model to ask"]').value]`);
    out.keptFolds = await c.until(() => js(`return ${fold('llm-today')} ? [${fold('llm-ask')}.open, ${fold('llm-today')}.open] : null`), 10000);
    out.keyNoteGone = await c.until(() => js(`const t = ${panel('overview')}.textContent; return t.includes('Running.') ? !t.includes('only needed when') : null`), 10000);
    await js(`const q = document.querySelector('textarea'); q.value = 'Say ready.'`);
    await click(button('Ask'));
    await need('an answer', c.until(() => js(`return !!document.querySelector('.answer')`), 15000));
    out.answer = await js(`return [document.querySelector('.answer').textContent, document.querySelector('.answer-meta').textContent]`);
    // links: a tab's own, an unknown one, and the old places'
    const at = async (hash, want) => {
      await js(`location.hash = '#general'`); await sleep(100); await js(`location.hash = ${JSON.stringify(hash)}`);
      await need(`${hash}`, c.until(() => js(`return ${want}`), 5000));
      return js(`const s = document.querySelector('.llm-tabs [aria-selected="true"]'); return [location.hash, s?.dataset.tab ?? null, document.querySelector('.pane h1').firstChild.textContent, !!document.querySelector('.llm-tabs')]`);
    };
    out.links = {};
    for (const h of ['#llm/settings', '#llm/programs', '#llm', '#llm/nothing']) out.links[h] = await at(h, `!!document.querySelector('.llm-tabs [aria-selected="true"]')`);
    for (const h of ['#model/llm/wbridge', '#model/llm/overview']) out.links[h] = await at(h, `!!document.querySelector('.llm-tabs')`);
    for (const h of ['#model/llm/server', '#model/llm']) out.links[h] = await at(h, `[...document.querySelectorAll('.pane .opt-group-h')].some(g => g.textContent.endsWith("'s LLM"))`);
    // Model → LLM: the model server's own, no inner tabs, and a way to the LLM section
    out.modelTabs = await js(`return document.querySelectorAll('.pane [role="tab"], .pane .llm-tabs').length`);
    out.modelNote = await js(`return [...document.querySelectorAll('.pane .opt-note')].map(n => n.textContent).find(t => t.includes('go through Wbridge')) ?? null`);
    await click(button('Open LLM'));
    await need('the LLM section', c.until(() => js(`return !!document.querySelector('.llm-tabs')`), 5000));
    out.opened = await js(`return location.hash`);
  }
  const panelOf = (k) => `document.querySelector('[data-tab-panel="${k}"]')`;
  const tabTo = (k) => click(`document.querySelector('.llm-tabs [data-tab="${k}"]')`);
  const lineOf = `${panelOf('overview')}?.querySelector('[data-line="wbridge"] .state-line')`;
  const main_ = `document.querySelector('button[aria-label="Wbridge"]')`;
  if (what === 'llm-stopped') {  // Wbridge stopped: Overview says so with Start, the other tabs say why they are empty, the key stays
    await need('the state', c.until(() => js(`return ${lineOf}?.textContent.startsWith('Stopped')`), 15000));
    out.line = await js(`return [${lineOf}.textContent, ${lineOf}.className]`);
    out.button = await js(`return ${main_}.textContent`);
    out.lists = await js(`return document.querySelectorAll('[data-service]').length`);
    out.ask = await js(`return !!document.querySelector('[data-fold="llm-ask"] textarea')`);
    out.tabs = {};
    for (const k of ['models', 'programs', 'services', 'settings']) {
      await tabTo(k);
      out.tabs[k] = await js(`const p = ${panelOf(k)}; return [p.hidden, [...p.querySelectorAll('.state-line.warn')].map(l => l.textContent), !!${button('Open Overview', `p`)}, p.querySelectorAll('.wb-row, [data-setting]').length]`);
    }
    out.key = await js(`const i = ${panelOf('settings')}.querySelector('input[aria-label="Wbridge key"]'); return [!!i, i?.closest('details')?.dataset.fold ?? null]`);
    await click(button('Open Overview', panelOf('settings')));
    out.back = await js(`return [location.hash, ${panelOf('overview')}.hidden]`);
  }
  if (what === 'llm-hub-off') {  // the hub off: Wbridge's own control still works; the question and the key say the hub is off
    await need('the services', c.until(() => js(`return !!document.querySelector('[data-service]')`), 15000));
    out.line = await js(`return ${lineOf}.textContent`);
    out.button = await js(`return ${main_}.textContent`);
    await js(`document.querySelector('[data-fold="llm-ask"] summary').click()`);
    out.ask = await js(`const f = document.querySelector('[data-fold="llm-ask"]'); return [f.textContent, !!f.querySelector('textarea')]`);
    await tabTo('settings');
    await need('the options', c.until(() => js(`return !!document.querySelector('[data-setting]')`), 10000));
    out.key = await js(`const i = ${panelOf('settings')}.querySelector('input[aria-label="Wbridge key"]'); return i.closest('.field').querySelector('.field-desc').textContent`);
    out.models = await c.until(() => js(`return document.querySelectorAll('[data-editor="models"] .wb-row').length || null`), 10000);
    await js(`location.hash = '#model/llm'`);
    out.model = await c.until(() => js(`const g = [...document.querySelectorAll('.pane .opt-group')].find(g => g.querySelector('.opt-group-h').textContent.startsWith('This Mac') === false); return g && document.querySelector('.pane h1').textContent.startsWith('Model') ? g.textContent : null`), 10000);
  }
  if (what === 'llm-asleep') {  // a 503 is amber only from a service Wbridge marks as one that is asleep or loading
    const rows = () => js(`return Object.fromEntries([...document.querySelectorAll('[data-service]')].map(f => [f.dataset.service, [f.querySelector('.state-line').textContent, f.querySelector('.state-line').className.replace('state-line', '').trim()]]))`);
    await need('the services', c.until(() => js(`return !!document.querySelector('[data-service="gpubox"]')`), 15000));
    out.rows = await rows();
    out.facts = await js(`return Object.fromEntries([...document.querySelectorAll('[data-fact]')].map(f => [f.dataset.fact, f.className.replace('state-line', '').trim()]))`);
    console.log('READY');  // the marked service answers 500 now
    await need('a 500', c.until(() => js(`return document.querySelector('[data-service="gpubox"]').textContent.includes('500')`), 15000));
    out.failed = await rows();
  }
  if (what === 'llm-settings') {  // the options in three groups, each once; a folded group says what is in it that needs a look
    await need('the options', c.until(() => js(`return !!document.querySelector('[data-setting="FUTURE_OPT"]')`), 15000));
    const fold = (k) => `document.querySelector('[data-fold="${k}"]')`;
    const note = (k) => js(`return ${fold(k)}.querySelector('summary .fold-note').textContent`);
    out.all = await js(`return [...document.querySelectorAll('[data-setting]')].map(e => e.dataset.setting)`);
    out.general = await js(`return [...document.querySelectorAll('[data-tab-panel="settings"] section.opt-group [data-setting]')].map(e => e.dataset.setting)`);
    out.defaults = await js(`return [...${fold('llm-defaults')}.querySelectorAll('[data-setting]')].map(e => e.dataset.setting)`);
    out.advanced = await js(`return [...${fold('llm-advanced')}.querySelectorAll('[data-setting]')].map(e => e.dataset.setting)`);
    out.titles = await js(`return [...document.querySelectorAll('[data-tab-panel="settings"] .opt-group-h')].map(g => g.firstChild.textContent)`);
    out.keyLast = await js(`return ${fold('llm-advanced')}.lastElementChild.querySelector('input[aria-label="Wbridge key"]') !== null`);
    out.closed = await js(`return [...document.querySelectorAll('[data-tab-panel="settings"] details')].map(d => d.open)`);
    out.waiting = [await note('llm-defaults'), await note('llm-advanced')];  // pending restart, folds closed
    const change = (k, v) => js(`const s = document.querySelector('[data-setting="${k}"]').querySelector('input, select'); s.value = ${JSON.stringify(v)}; s.dispatchEvent(new Event('input', { bubbles: true })); s.dispatchEvent(new Event('change', { bubbles: true }))`);
    // typed and not saved yet
    await js(`const s = document.querySelector('[data-setting="DEEPSEEK_URL"] input'); s.value = 'https://typed.example'; s.dispatchEvent(new Event('input', { bubbles: true }))`);
    out.unsaved = await note('llm-advanced');
    await js(`const s = document.querySelector('[data-setting="DEEPSEEK_URL"] input'); s.value = s.defaultValue; s.dispatchEvent(new Event('input', { bubbles: true }))`);
    out.typedBack = await note('llm-advanced');
    // a refused save, its fold closed
    await change('engine_watch', 'on');
    out.refused = await c.until(() => js(`const t = ${fold('llm-advanced')}.querySelector('summary .fold-note').textContent; return t.includes("wasn't saved") ? t : null`), 10000);
    // a fold stays open through a redraw
    await js(`${fold('llm-advanced')}.querySelector('summary').click()`);
    await js(`document.activeElement.blur()`);
    console.log('READY');  // the key is saved: its line follows
    await need('the key line', c.until(() => js(`return ${panelOf('settings')}.textContent.includes("Saved in this Mac's keychain")`), 20000));
    await need('the options again', c.until(() => js(`return !!document.querySelector('[data-setting="FUTURE_OPT"]')`), 15000));
    out.open = await js(`return [${fold('llm-advanced')}.open, ${fold('llm-defaults')}.open, location.hash, ${panelOf('settings')}.hidden]`);
  }
  if (what.startsWith('history-')) {  // History's two tabs: the calls are asked for only while theirs is open
    const asked = () => js(`return performance.getEntriesByType('resource').filter(e => e.name.includes('/api/hub/calls')).length`);
    const polls = () => js(`return performance.getEntriesByType('resource').filter(e => e.name.includes('/api/state')).length`);
    const tab = (k) => click(`document.querySelector('.llm-tabs [data-tab="${k}"]')`);
    const passed = async (n) => { const from = await polls(); await need(`${n} polls`, c.until(async () => (await polls()) >= from + n, 20000)); };
    const selected = () => js(`return [location.hash, document.querySelector('.llm-tabs [aria-selected="true"]').dataset.tab, [...document.querySelectorAll('.llm-tabs [data-tab]')].map(b => b.textContent)]`);
    const read = () => need('the calls', c.until(() => js(`return !!document.querySelector('.pane .empty') && !document.querySelector('.pane').textContent.includes('Looking')`), 15000));
    if (what === 'history-off') {
      await need('the line', c.until(() => js(`return !!document.querySelector('.pane .state-line')`), 10000));
      out.said = await js(`return document.querySelector('.pane .state-line').textContent`);
      await passed(2);
      out.asked = await asked();
    }
    if (what === 'history-tabs') {
      await need('a dictation', c.until(() => js(`return !!document.querySelector('.hist-item')`), 10000));
      await passed(1);
      out.first = await selected();
      out.askedOnDictations = await asked();
      await js(`const s = document.querySelector('input[type="search"]'); s.value = 'alpha'; s.dispatchEvent(new Event('input', { bubbles: true }))`);
      await need('the search', c.until(() => js(`return document.querySelectorAll('.hist-item').length === 1`), 10000));
      await js(`document.querySelector('input[type="search"]').dataset.claudeMark = '1'`);
      console.log('READY');  // another dictation arrives: Dictations redraws
      await need('a redraw', c.until(() => js(`return !document.querySelector('input[type="search"]')?.dataset.claudeMark`), 20000));
      await need('the list', c.until(() => js(`return !!document.querySelector('.hist-item')`), 10000));
      out.search = await js(`return [document.querySelector('input[type="search"]').value, document.querySelectorAll('.hist-item').length]`);
      await tab('calls');
      await read();
      out.calls = await selected();
      out.never = await js(`return document.querySelector('.pane').textContent.includes('What was said, read or asked is never kept.')`);
      out.askedOnCalls = await asked();
      await tab('dictations');
      await need('the dictations', c.until(() => js(`return !!document.querySelector('.hist-item')`), 10000));
      const was = await asked();
      await passed(6);  // (longer than the calls' own 5 s)
      out.askedAfterLeaving = (await asked()) - was;
      out.back = await selected();
    }
    if (what === 'history-calls') {
      await read();
      out.askedOnCalls = await asked();
      await js(`document.querySelector('.pane .empty').dataset.claudeMark = '1'`);
      console.log('READY');  // a dictation arrives while Calls is open: nothing of it is redrawn
      await passed(2);
      await need('another read', c.until(async () => (await asked()) > out.askedOnCalls, 15000));
      out.still = await js(`return !!document.querySelector('.pane .empty[data-claude-mark]')`);
      console.log('READY');  // a call is made
      out.table = await c.until(() => js(`const t = document.querySelectorAll('.pane table.facts'); return t.length === 2 ? t[1].textContent : null`), 20000);
    }
  }
  if (what.startsWith('llm-')) {
    const key = async (name, code, text) => { for (const type of ['keyDown', 'keyUp']) await c.send('Input.dispatchKeyEvent', { type, key: name, code: name, windowsVirtualKeyCode: code, ...(text && type === 'keyDown' ? { text } : {}) }, s); };
    const enter = () => key('Enter', 13, '\r');
    const fill = (sel, v) => js(`const e = document.querySelector(${JSON.stringify(sel)}); e.value = ${JSON.stringify(v)}; e.dispatchEvent(new Event('input', { bubbles: true })); e.dispatchEvent(new Event('change', { bubbles: true }))`);
    const type = (sel, v) => js(`const e = document.querySelector(${JSON.stringify(sel)}); e.value = ${JSON.stringify(v)}; e.dispatchEvent(new Event('input', { bubbles: true }))`);
    const value = (sel) => js(`return document.querySelector(${JSON.stringify(sel)})?.value ?? null`);
    const has = (what_, expr, ms = 20000) => need(what_, c.until(() => js(`return ${expr}`), ms));
    const reads = () => js(`return performance.getEntriesByType('resource').filter(e => e.name.endsWith('/api/wbridge')).length`);
    const readAgain = async (n = 2) => { const from = await reads(); await need('reads', c.until(async () => (await reads()) >= from + n, 20000)); };
    const overview = `document.querySelector('[data-tab-panel="overview"]')`;
    const said = `${overview}?.querySelector('[data-line="wbridge"]').textContent`;
    const count = (name) => js(`return performance.getEntriesByType('resource').filter(e => e.name.endsWith(${JSON.stringify(name)})).length`);
    if (what === 'llm-odd' || what === 'llm-net') {  // what Wbridge sends may be odd or not arrive: the state line and the button stay
      await has('the services', `!!document.querySelector('[data-service]') && !!document.querySelector('[data-editor="services"]')`);
      // the page's own reads of Wbridge, changed or held on their way in
      await js(`const real = window.fetch; const net = window.__net = { reads: 0 };
        window.fetch = async (u, o) => {
          if (u !== '/api/wbridge') return real(u, o);
          if (net.hang) return new Promise((_, no) => o?.signal?.addEventListener('abort', () => no(o.signal.reason)));
          if (net.drop) throw new TypeError('gone');
          const r = await real(u, o), j = await r.json(); net.twist?.(j); net.reads++;
          if (net.holdNext) { net.holdNext = false; await new Promise(go => { net.release = go; }); }
          return new Response(JSON.stringify(j));
        }`);
      const whole = () => js(`const p = (k) => document.querySelector('[data-tab-panel="' + k + '"]');
        return { button: document.querySelector('button[aria-label="Wbridge"]')?.textContent ?? null, line: ${said},
          services: p('overview').querySelectorAll('[data-service]').length, editors: [...document.querySelectorAll('[data-editor]')].map(e => e.dataset.editor),
          problems: Object.fromEntries(['models', 'programs', 'services', 'settings'].map(k => [k, [...p(k).querySelectorAll('.state-line.warn, .state-line.err:not([hidden])')].map(l => l.textContent)])) }`);
      if (what === 'llm-odd') {
      const twisted = async (code) => { await js(`window.__net.twist = (j) => { ${code} }`); const from = await js(`return window.__net.reads`); await has('a twisted read', `window.__net.reads > ${from}`); return whole(); };
      out.nulls = await twisted(`j.backends.backends.unshift(null); j.status.backends.broken = null`);
      out.notAList = await twisted(`j.backends = { backends: {} }; j.models = { models: [] }; j.callers = 'x'; j.options = { options: 3 }`);
      out.thrown = await twisted(`j.status.version = { toString: null }`);
      }
      if (what === 'llm-net') {
      // one read fails: what is typed stays, the tabs stay, Overview says so
      await type('[data-editor="models"] .wb-row:last-child [data-key="help"]', 'kept through a failed read');
      await js(`window.__net.drop = true`);
      await has('the failure said', `${said}.includes('gone')`);
      out.failed = await whole();
      out.failedTyped = await value('[data-editor="models"] .wb-row:last-child [data-key="help"]');
      await js(`window.__net.drop = false`);
      await has('read again', `!${said}.includes('gone')`);
      out.after = await value('[data-editor="models"] .wb-row:last-child [data-key="help"]');
      // a read that never answers is given up on, and the poll goes on
      await js(`(await import('/js/api.js')).limits.read = 1500; window.__net.hang = true`);
      await has('given up', `${said}.includes('No answer in time')`);
      await js(`window.__net.hang = false; window.__net.twist = (j) => { j.status.version = '9.9.9'; }`);
      out.resumed = !!(await has('the poll going on', `${said}.includes('9.9.9')`));
      // an older answer, arriving after a newer one, is dropped
      await js(`(await import('/js/api.js')).limits.read = 120000; window.__net.twist = (j) => { j.status.version = '1.0.0'; }; window.__net.holdNext = true`);
      await has('a read held', `!!window.__net.release`);
      await js(`window.__net.twist = (j) => { j.status.version = '2.0.0'; }`);
      await js(`document.querySelector('[data-service] button').click()`);  // a test: the page reads again while the poll's is held
      await has('the newer one', `${said}.includes('2.0.0')`);
      await js(`window.__old = false; new MutationObserver(() => { if (${said}.includes('1.0.0')) window.__old = true; }).observe(${overview}, { childList: true, subtree: true, characterData: true }); window.__net.release()`);
      await readAgain(2);
      out.older = await js(`return window.__old`);
      }
    }
    if (what === 'llm-kept') {  // Settings: a refused save stays; a bad number removes nothing; one save per change; a secret is a password box
      await has('the options', `!!document.querySelector('[data-setting="SOME_API_KEY"]')`);
      const box = (k) => `[data-setting="${k}"] input`;
      await click(`document.querySelector('.llm-tabs [data-tab="settings"]')`);  // shown: a key is typed into one
      const err = (k) => js(`const e = document.querySelector('[data-setting="${k}"] .state-line.err'); return e.hidden ? null : e.textContent`);
      out.ordinary = await js(`const i = document.querySelector('${box('MAX_TOKENS')}'); return [i.type, i.value]`);
      out.secret = await js(`const i = document.querySelector('${box('SOME_API_KEY')}'); return [i.type, i.placeholder, i.autocomplete, document.body.textContent.includes('sk-do-not-show')]`);
      await fill(box('MAIN_EFFORT'), 'extreme');
      await has('the refusal', `!document.querySelector('[data-setting="MAIN_EFFORT"] .state-line.err').hidden`);
      // another is saved (twice the same change: sent once)
      await js(`const e = document.querySelector('${box('DEEPSEEK_URL')}'); e.value = 'https://saved.example'; for (let i = 0; i < 2; i++) e.dispatchEvent(new Event('change', { bubbles: true }))`);
      await has('it saved', `document.querySelector('${box('DEEPSEEK_URL')}').defaultValue === 'https://saved.example'`);
      out.kept = [await value(box('MAIN_EFFORT')), await err('MAIN_EFFORT')];
      console.log('READY');  // another option changes in Wbridge
      await has('the change', `document.querySelector('${box('RETRY_LIMIT')}').value === '9'`);
      out.keptStill = [await value(box('MAIN_EFFORT')), await err('MAIN_EFFORT')];
      // a number box holding what isn't a number
      await js(`const e = document.querySelector('${box('WBRIDGE_GENERIC_MAX')}'); e.focus(); e.select()`);
      await c.send('Input.insertText', { text: '1e999' }, s);
      await key('Tab', 9);
      await has('the words', `!document.querySelector('[data-setting="WBRIDGE_GENERIC_MAX"] .state-line.err').hidden`, 5000);
      out.bad = await err('WBRIDGE_GENERIC_MAX');
      await fill(box('MAIN_EFFORT'), 'high');  // typed back to the saved one: its words go
      await has('them gone', `document.querySelector('[data-setting="MAIN_EFFORT"] .state-line.err').hidden`);
    }
    if (what === 'llm-redraw') {  // the editors: a refused save stays; an answer or the hub changing redraws only what shows it
      await has('the editors', `!!document.querySelector('[data-editor="choices:app1"]') && !!document.querySelector('[data-editor="models"]')`);
      out.note = await js(`return document.querySelector('[data-editor="choices:app1"] .wb-row .opt-note').textContent`);
      const row = '[data-editor="models"] .wb-row:last-child';
      await click(button('Add model'));
      await type(`${row} [data-key="name"]`, 'opus'); await type(`${row} [data-key="tries"]`, 'lab:lab-1');
      await click(`(() => { const b = ${button('Save models')}; b.click(); return b; })()`);  // twice at once: sent once
      await has('the refusal', `[...document.querySelectorAll('[data-editor="models"] .state-line.err')].some(e => !e.hidden)`);
      const models = () => js(`const e = document.querySelector('[data-editor="models"]'); return [e.querySelector('.wb-row:last-child [data-key="name"]').value, [...e.querySelectorAll('.state-line.err')].filter(x => !x.hidden).length]`);
      console.log('READY');  // the models change in Wbridge
      await readAgain(3);
      out.refused = await models();
      // unsaved: a select; then a question is answered and the hub goes off
      await js(`const e = document.querySelector('[data-editor="choices:app1"] select[data-key="length"]'); e.value = 'long'; e.dispatchEvent(new Event('change', { bubbles: true }))`);
      await type('[data-editor="models"] .wb-row:last-child [data-key="label"]', 'typed label');
      await js(`document.querySelector('[data-fold="llm-ask"] summary').click()`);
      await type('textarea[aria-label="A short question"]', 'Say ready.');
      await click(button('Ask', `document.querySelector('[data-fold="llm-ask"]')`));
      await has('the answer', `!!document.querySelector('[data-fold="llm-ask"] .answer')`);
      const unsaved = () => js(`const m = document.querySelector('[data-editor="models"] .wb-row:last-child'); return [m.querySelector('[data-key="name"]').value, m.querySelector('[data-key="label"]').value,
        document.querySelector('[data-editor="choices:app1"] select[data-key="length"]').value, [...document.querySelectorAll('input, textarea')].filter(i => i.value === 'typed label').length]`);
      out.afterAnswer = await unsaved();
      console.log('READY');  // the hub is switched off
      await has('the hub off', `document.querySelector('[data-fold="llm-ask"]').textContent.includes('The hub is off')`);
      out.afterHub = await unsaved();
      out.keyLine = await js(`return document.querySelector('input[aria-label="Wbridge key"]').closest('.field').querySelector('.field-desc').textContent`);
      console.log('READY');  // App One's label changes in Wbridge, under the unsaved choices
      await readAgain(3);
      await click(button('Save App One choices'));
      await has('the save', `document.getElementById('toast').textContent.includes('Choices saved')`);
    }
    if (what === 'llm-controls') {  // the menu, the focus, old test results, one Start
      const main_ = `document.querySelector('button[aria-label="Wbridge"]')`;
      const caret = `document.querySelector('button[aria-label="More Wbridge actions"]')`;
      const menu = () => js(`return [!document.querySelector('.wb-menu').hidden, ${caret}.getAttribute('aria-expanded'), document.activeElement === ${caret}]`);
      await has('running', `!!${caret} && !!document.querySelector('[data-service]')`);
      await click(caret);
      out.opened = await menu();
      console.log('READY');  // calls start running: the button's part has something new
      await has('the calls', `${said}.includes('Calls running now: 2')`);
      out.stillOpen = await menu();
      await key('Escape', 27);
      out.escaped = await menu();
      const test = `document.querySelector('[data-service] button')`;
      await js(`${test}.focus()`);
      out.testLabel = await js(`return ${test}.getAttribute('aria-label')`);
      await enter();
      await has('the result', `document.querySelector('[data-service]').querySelectorAll('.state-line').length === 2`);
      await has('the focus back', `document.activeElement?.getAttribute('aria-label') === ${JSON.stringify(out.testLabel)}`, 8000);
      console.log('READY');  // Wbridge stops
      await has('stopped', `${said}.startsWith('Stopped')`);
      const starts = await count('/api/wbridge/start');
      await js(`const b = ${main_}; b.focus(); b.click(); b.click()`);
      await has('running again', `${said}.startsWith('Running')`);
      out.starts = (await count('/api/wbridge/start')) - starts;
      await has('the button has it back', `document.activeElement === ${main_}`, 8000);
      out.oldResults = await js(`return [...document.querySelectorAll('[data-service]')].map(r => r.querySelectorAll('.state-line').length)`);
      await js(`document.querySelector('.nav [data-pane="history"], a[href="#history"]')?.blur(); location.hash = '#history'`);
      await has('history', `!!document.querySelector('.llm-tabs [data-tab="calls"]')`);
      await js(`document.querySelector('.llm-tabs [data-tab="calls"]').focus()`);
      await enter();
      await has('the calls tab', `location.hash === '#history/calls'`);
      out.historyFocus = await js(`return document.activeElement?.dataset.tab ?? document.activeElement?.tagName`);
    }
    if (what === 'llm-refused') {  // where the refused key's problem leads
      await has('the key', `!!document.querySelector('[data-fold="llm-advanced"] input[aria-label="Wbridge key"]')`);
      out.open = await js(`return [location.hash, document.querySelector('[data-fold="llm-advanced"]').open, document.querySelector('[data-tab-panel="settings"]').hidden]`);
    }
    if (what === 'llm-early') {  // a link clicked before the page's first answer
      const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
      const { sessionId: t } = await c.send('Target.attachToTarget', { targetId, flatten: true });
      const errors = [], held = [];
      c.on('Runtime.exceptionThrown', (p, sid) => { if (sid === t) errors.push(p.exceptionDetails.exception?.description?.split('\n')[0]); });
      c.on('Fetch.requestPaused', (p, sid) => { if (sid === t) held.push(p.requestId); });
      await c.send('Runtime.enable', {}, t);
      await c.send('Fetch.enable', { patterns: [{ urlPattern: '*/api/state' }] }, t);
      await c.send('Page.navigate', { url: url.replace(/#.*$/, '') }, t);
      await need('the first read held', c.until(async () => held.length, 10000));
      await c.evaluate(t, `location.hash = '#llm'; new Promise(r => setTimeout(r, 0))`);
      await c.send('Fetch.disable', {}, t);
      await need('the pane', c.until(() => c.evaluate(t, `!!document.querySelector('.llm-tabs')`), 10000));
      out.errors = errors;
    }
  }
  if (what === 'llm-server') {  // Model → LLM: Lite / Fast (Fast asked first, a cancel keeps Lite, then changed when idle), its state in words
    await c.until(() => js(`return [...document.querySelectorAll('.state-line')].some(l => l.textContent.startsWith('The LLM'))`), 10000);
    out.now = await read(`[...document.querySelectorAll('.state-line')].find(l => l.textContent.startsWith('The LLM'))`);
    const cards = `[...${field('Model')}.querySelectorAll('.model')]`;
    const card = (end) => `${cards}.find(c => c.getAttribute('aria-label').endsWith(${JSON.stringify(end)}))`;
    out.modes = await c.until(() => js(`const cs = ${cards}; return cs.length ? cs.map(c => c.getAttribute('aria-label')) : null`), 10000);
    out.underLabel = await js(`const f = ${field('Model')}, l = f.querySelector('.field-label').getBoundingClientRect(), m = ${cards}[0].getBoundingClientRect(); return [m.top >= l.bottom, Math.round(l.width) >= Math.round(f.getBoundingClientRect().width) - 8]`);
    // each choice card: in the tab order, says if it is chosen; no button inside a card that is itself a button; no ⚙︎ (its options are Wbridge's)
    out.keyed = await js(`const cs = [...document.querySelectorAll('.model[role="button"]')]; return cs.map(c => c.tabIndex === 0 && c.hasAttribute('aria-pressed'))`);
    out.gears = await js(`return document.querySelectorAll('.gear').length`);
    out.gearsInButtons = await js(`return [...document.querySelectorAll('button')].filter(b => b.parentElement.closest('[role="button"]')).length`);
    if (!(await act(`${card('Fast')}.click()`))) throw new Error('no Fast card');
    await c.until(() => js(`return !!document.querySelector('.ask')`), 5000);
    await click(button('Cancel', `document.querySelector('.ask')`));  // cancelled: Lite stays the one in use
    await sleep(500);
    out.afterCancel = await js(`return ${cards}.filter(c => c.classList.contains('on')).map(c => c.getAttribute('aria-label'))`);
    await act(`const c = ${card('Fast')}; c.focus(); c.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))`);  // Enter chooses, as a click does
    await c.until(() => js(`return !!document.querySelector('.ask')`), 5000);
    out.asked = await read(`document.querySelector('.ask-title')`);
    await click(`document.querySelector('.ask .btn.primary')`);
    await c.until(() => js(`return /Changes to Fast/.test(${field('Model')}?.querySelector('.field-desc')?.textContent || '') || ${card('Fast')}?.classList.contains('on')`), 15000);
    out.after = await read(`${field('Model')}`);
  }
  if (what === 'hub-fails') {  // the Model server tab's "When something fails or is busy": what it says, and a choice saved
    const group = `document.querySelector('[data-fold="hub-fails"]')`;
    await need('the group', c.until(() => js(`return !!${group}`), 10000));
    out.heads = await js(`return [...document.querySelectorAll('.opt-group-h')].map(g => g.textContent)`);
    out.labels = await js(`return [...${group}.querySelectorAll('.field-label')].map(l => l.firstChild.textContent)`);
    out.tryNext = await read(`${field('Try the next one')}.querySelector('.field-desc')`);
    await act(`const s = ${field('Rest a failed backend for')}.querySelector('select'); s.value = '60'; s.dispatchEvent(new Event('change'))`);
    await sleep(800);
    out.rest = await js(`return ${field('Rest a failed backend for')}.querySelector('select').value`);
  }
  if (what === 'model-options') {  // a voice model's ⚙︎ on the model server: options set, kept, shown again, reset
    const gearOf = `${field(`Model on ${SERVER}`)}?.querySelector('.model-row .gear')`;
    await c.until(() => js(`return !!${gearOf}`), 15000);
    out.gearText = await js(`return ${gearOf}.textContent`);
    out.underLabel = await js(`const f = ${field(`Model on ${SERVER}`)}, l = f.querySelector('.field-label').getBoundingClientRect(), m = f.querySelector('.model').getBoundingClientRect(); return [m.top >= l.bottom, Math.round(l.width) >= Math.round(f.getBoundingClientRect().width) - 8]`);
    if (!(await act(`${gearOf}.click()`))) throw new Error('no ⚙︎');
    const panel = `document.querySelector('.model-options:not([hidden])')`;
    await c.until(() => js(`return !!${panel}`), 5000);
    out.labels = await js(`return [...${panel}.querySelectorAll('.model-option-label')].map(l => l.textContent)`);  // a voice's sampling: no effort, no thinking
    await act(`const t = [...${panel}.querySelectorAll('input')].find(i => i.getAttribute('aria-label').startsWith('Temperature')); t.value = '0.4'; t.dispatchEvent(new Event('input'))`);
    if (!(await act(`${button('Keep', panel)}.click()`))) throw new Error('no Keep');
    await c.until(() => js(`return !document.querySelector('.model-options:not([hidden])')`), 10000);  // the page redrew
    if (!(await act(`${gearOf}.click()`))) throw new Error('no ⚙︎ again');
    out.shownAgain = await c.until(() => js(`const p = ${panel}; return p ? [...p.querySelectorAll('input')].find(i => i.getAttribute('aria-label').startsWith('Temperature')).value : null`), 5000);
    if (!(await act(`${button("Reset to the model's own", panel)}.click()`))) throw new Error('no Reset');
    await sleep(800);
    out.gearsInButtons = await js(`return [...document.querySelectorAll('button')].filter(b => b.parentElement.closest('[role="button"]')).length`);  // no button of any kind inside a card that is one
  }
  if (what === 'held-redraw') {  // a voice model's ⚙︎ on the model server, open: the page holds back its redraws until it closes
    const openPanel = `document.querySelector('.model-options:not([hidden])')`;
    const gear = `${field(`Model on ${SERVER}`)}?.querySelector('.model-row .gear')`;
    await c.until(() => js(`return !!${gear}`), 15000);
    const api = `(await import('/js/api.js')).api`;
    // the page's own polls' answers, kept as they arrive (the section asks /api/server every 3 s, never two at once; the
    // window /api/state every 1 s): a wait for two answers that carry the change (for the section, the first one drawn
    // or held back by the time the second arrives), never a fixed sleep; only answers that carry it count
    await js(`window.claudeAnswers = { server: [], state: [] }; const f = window.fetch; window.fetch = async (u, o) => { const r = await f(u, o); const k = String(u).split('?')[0].split('/').pop(); if (k in window.claudeAnswers && !(o && o.method && o.method !== 'GET')) r.clone().json().then(d => window.claudeAnswers[k].push(d), () => {}); return r; }`);
    const twoAnswers = async (kind, carries, what) => {
      if (!(await c.until(() => js(`return window.claudeAnswers.${kind}.filter(d => ${carries}).length >= 2`), 20000))) throw new Error(`no ${kind} answer with ${what}`);
    };
    const temperature = `[...${openPanel}.querySelectorAll('input')].find(i => i.getAttribute('aria-label').startsWith('Temperature'))`;
    const found = await js(`return (await ${api}.server()).modes?.llm?.mode`);
    if (!(await act(`${gear}.click()`))) throw new Error('no ⚙︎ on the voice model');
    await c.until(() => js(`return !!${openPanel}`), 5000);
    await act(`const t = ${temperature}; t.value = '0.7'; t.dispatchEvent(new Event('input'))`);
    // the section's redraw: the model server's state changes (its LLM goes to Fast: the modes the section draws from) while the ⚙︎ is open
    await act(`const m = ${field(`Model on ${SERVER}`)}.querySelector('.model'); m.dataset.claudeMark = '1'`);
    await js(`await ${api}.serverMode('fast', 'llm')`);
    await twoAnswers('server', `d.modes?.llm?.mode === 'fast' && !d.modes.llm.next`, 'the server in Fast');
    out.keptOpen = await js(`const p = ${openPanel}; return p ? ${temperature}.value : null`);
    out.markKept = await js(`return !!${field(`Model on ${SERVER}`)}.querySelector('.model[data-claude-mark]')`);  // not redrawn under it
    await act(`${gear}.click()`);  // closed: the held redraw happens at the section's next poll
    out.sectionRedrew = await c.until(() => js(`return ${field(`Model on ${SERVER}`)}?.querySelector('.model[data-claude-mark]') ? null : true`), 10000);
    // the window's redraw: a hub setting in the page's slice changes while the ⚙︎ is open
    if (!(await act(`${gear}.click()`))) throw new Error('no ⚙︎ on the voice model again');
    await c.until(() => js(`return !!${openPanel}`), 5000);
    await act(`const t = ${temperature}; t.value = '0.8'; t.dispatchEvent(new Event('input')); document.querySelector('.model-with-options').dataset.claudeMark = '1'`);
    const was = await js(`return (await ${api}.hub()).settings.fallback`);
    await js(`await ${api}.set('hub', 'fallback', ${JSON.stringify(!was)})`);
    await twoAnswers('state', `d.hub?.settings?.fallback === ${JSON.stringify(!was)}`, 'the new fallback');
    out.keptOpenWindow = await js(`const p = ${openPanel}; return p ? ${temperature}.value : null`);
    await act(`${gear}.click()`);  // closed: the window redraws at its next poll
    out.windowRedrew = await c.until(() => js(`return document.querySelector('.model-with-options[data-claude-mark]') ? null : true`), 10000);
    await js(`await ${api}.set('hub', 'fallback', ${JSON.stringify(was)})`);  // (the check's own finally puts it back too)
    await js(`await ${api}.serverMode(${JSON.stringify(found)}, 'llm')`);  // the mode it was found in
    out.modeBack = await c.until(() => js(`return (async () => { const m = (await ${api}.server()).modes?.llm; return m?.mode === ${JSON.stringify(found)} && !m.next; })()`), 20000);
  }
  if (what === 'voice-buttons') {  // the voice model page: the card in use has its Load / Unload and its ⚙︎ beside it
    // its "Voice model" group's cards; one read (the page may redraw between two): the card in use, what sits beside it
    // (the row's own children), and any button inside a card that is itself a button
    const voice = `[...document.querySelectorAll('.opt-group')].find(g => g.querySelector('.opt-group-h')?.textContent === 'Voice model')`;
    const seen = await c.until(() => js(`const v = ${voice}, on = v?.querySelector('.model.on'); if (!on) return null; const r = on.closest('.model-row');
      return { card: on.title, beside: r ? [r.querySelectorAll(':scope > .model-load').length, r.querySelectorAll(':scope > .gear').length] : null,
        inCards: [...v.querySelectorAll('button')].filter(b => b.parentElement.closest('[role="button"]')).length }`), 15000);
    Object.assign(out, seen || { card: null });
  }
  if (what === 'gpu') {  // the model server's GPU: emptied at once when idle, kept free until let go, then let go
    const idle = `${field('Empty the GPU when idle')}?.querySelector('select')`;
    await c.until(() => js(`return !!${idle}`), 10000);
    await act(`const s = ${idle}; s.value = '0'; s.dispatchEvent(new Event('change'))`);
    out.idleSaid = await c.until(() => js(`const d = ${field('Empty the GPU when idle')}?.querySelector('.field-desc')?.textContent || ''; return d.startsWith('After each call') ? d : null`), 10000);
    if (!(await act(`${button('Until I let go', field('Keep the GPU free'))}.click()`))) throw new Error('no Until I let go');
    out.reservedSaid = await c.until(() => js(`return ${button('Let it go', field('Keep the GPU free'))} ? ${field('GPU')}.querySelector('.field-desc').textContent : null`), 10000);
    out.llmSaid = await c.until(() => js(`const l = [...document.querySelectorAll('.state-line')].find(l => l.textContent.startsWith('The LLM')); return l && /kept free/.test(l.textContent) ? l.textContent : null`), 15000);
    if (!(await act(`${button('Let it go', field('Keep the GPU free'))}.click()`))) throw new Error('no Let it go');
    out.letGo = await c.until(() => js(`return ${button('Until I let go', field('Keep the GPU free'))} ? true : null`), 10000);
  }
  if (what === 'caller-class') {  // a caller's GPU priority, chosen in its Limits
    const pick = `document.querySelector('select[aria-label="class-check\\'s GPU priority"]')`;
    await c.until(() => js(`return !!${button('Limits for class-check')}`), 10000);
    await sleep(500);  // the new answer drawn over the last
    await act(`${button('Limits for class-check')}.click()`);
    await c.until(() => js(`return !!${pick}`), 10000);
    out.before = await js(`return ${pick}.value`);
    await act(`const s = ${pick}; s.value = 'background'; s.dispatchEvent(new Event('change'))`);
    await sleep(800);
  }
  if (what === 'trust') {  // a model server not trusted yet: tested, its fingerprint shown; a refused trust, then trusted
    const box = `document.querySelector('input[aria-label="The model server\\'s address"]')`;
    await c.until(() => js(`return !!${box}`), 10000);
    await act(`const i = ${box}; i.value = ${JSON.stringify(more[0])}; i.dispatchEvent(new Event('input'))`);
    if (!(await act(`${button('Test the home address')}.click()`))) throw new Error('no Test');
    out.fingerprint = await read(`document.querySelector('code.fingerprint')`, 15000);
    // the network, stood in for this one call: the hub refuses the trust (its certificate changed meanwhile)
    await js(`window.realFetch = window.fetch; window.fetch = (u, o) => String(u).includes('server-trust') ? Promise.resolve(new Response(JSON.stringify({ error: "That isn't the certificate you were shown" }), { status: 400, headers: { 'Content-Type': 'application/json' } })) : window.realFetch(u, o)`);
    if (!(await act(`${button('Trust this server')}.click()`))) throw new Error('no Trust');
    out.refused = await c.until(() => js(`const t = document.querySelector('.toast.show'); return t && t.textContent.includes("isn't the certificate") ? t.textContent : null`), 10000);
    out.enabledAfter = await c.until(() => js(`const b = ${button('Trust this server')}; return b && !b.disabled ? true : null`), 5000);
    await js(`window.fetch = window.realFetch`);
    if (!(await act(`${button('Trust this server')}.click()`))) throw new Error('no Trust again');
    out.trusted = await c.until(() => js(`const d = ${field('Home address')}?.querySelector('[data-trusted]')?.textContent; return d && d.includes('Trusted:') ? d : null`), 15000);
  }
  // the Hub page's three tabs (panes/hub/)
  const tabOf = `[...document.querySelectorAll('[aria-label="Hub sections"] [data-tab]')]`;
  const openTab = async (k) => { await click(`${tabOf}.find(b => b.dataset.tab === ${JSON.stringify(k)})`); };
  const shownTab = () => js(`return [${tabOf}.filter(b => b.getAttribute('aria-selected') === 'true').map(b => b.dataset.tab), [...document.querySelectorAll('[data-panel]')].filter(p => !p.hidden).map(p => p.dataset.panel)]`);
  const ready = () => need('the hub page', c.until(() => js(`return !!document.querySelector('[aria-label="Hub sections"]')`), 10000));
  const rows = () => js(`return [...document.querySelectorAll('.facts tr:not(.limits) td:first-child')].map(td => td.textContent)`);
  // an element by its aria-label (a label may hold an apostrophe: the whole selector is quoted as one)
  const bySel = (sel) => `document.querySelector(${JSON.stringify(sel)})`;
  const must = async (code) => { if (!(await act(code))) throw new Error(`failed: ${code}`); };
  const setSelect = (label, value) => must(`const s = ${bySel(`select[aria-label="${label}"]`)} || ${field(label)}.querySelector('select'); s.value = ${JSON.stringify(value)}; s.dispatchEvent(new Event('change'))`);
  const type = (label, value) => must(`const i = ${bySel(`input[aria-label="${label}"]`)}; i.value = ${JSON.stringify(value)}; i.dispatchEvent(new Event('input', { bubbles: true }))`);
  // an action that saves: over when the page says so, drawn again with the answer by then (never a fixed pause, and
  // not any redraw: the page's own refresh, every second, redraws it too, with the old value)
  const saved = async (act) => {
    await js(`document.getElementById('toast').textContent = ''`);
    await act();
    await need('the page saying it saved', c.until(() => js(`return document.getElementById('toast').textContent === 'Saved'`), 15000));
  };
  const redrawn = async (act) => {  // an action that says nothing when done: over when the page is drawn again
    await js(`document.querySelector('[aria-label="Hub sections"]').dataset.before = '1'`);
    await act();
    await need('the page drawn again', c.until(() => js(`const t = document.querySelector('[aria-label="Hub sections"]'); return !!t && !t.dataset.before`), 15000));
  };
  const press = async (text, within) => { if (!(await act(`${button(text, within)}.click()`))) throw new Error(`no button ${text}`); };
  const confirm = async (yes) => { await need('the question', c.until(() => js(`return !!document.querySelector('.ask')`), 5000)); const said = await js(`return [document.querySelector('.ask-title').textContent, document.querySelector('.ask-text').textContent]`); await click(button(yes, `document.querySelector('.ask')`)); return said; };
  if (what === 'hub') {
    await ready();
    await openTab('server');
    await press('Test the home address');
    await c.until(() => js(`return [...document.querySelectorAll('.state-line')].some(l => / answered in \\d+ ms/.test(l.textContent))`), 10000);
    out.test = await read(`[...document.querySelectorAll('.state-line')].find(l => / answered in \\d+ ms/.test(l.textContent))`);
    await openTab('access');
    await press('None needed', field('Programs on this Mac'));
    out.asked = await confirm('Cancel');
    await sleep(700);
    out.tokensAfterCancel = await read(`${field('Programs on this Mac')}.querySelector('.seg-pill-btn.on')`);
    await type("The program's name", 'pages-check');
    await press('Allow');
    await need('the token', c.until(() => js(`return !!document.querySelector('.once code')`), 10000));
    out.nameAfterAdd = await js(`return document.querySelector('input[aria-label="The program\\'s name"]').value`);
    out.token = await read(`document.querySelector('.once code')`);
    out.tokenSeen = await js(`const o = document.querySelector('.once'); return [!o.closest('details'), o.getBoundingClientRect().height > 0, !!o.querySelector('button'), o.parentElement.textContent.includes("isn't shown again")]`);
    out.callers = await need('the new program listed', c.until(async () => { const r = await rows(); return r.includes('pages-check') ? r : null; }, 10000));
    await openTab('server'); await openTab('access'); await sleep(300);  // another tab, and back: the token is gone
    out.tokenOtherTab = await js(`return !!document.querySelector('.once') || document.body.textContent.includes(${JSON.stringify(out.token)})`);
    await type("The program's name", 'pages-two');
    await press('Allow');
    await need('the second token', c.until(() => js(`return !!document.querySelector('.once code')`), 10000));
    await js(`location.hash = '#general'`); await sleep(700);  // away, and back: the token is gone
    await js(`location.hash = '#hub/access'`); await sleep(700);
    await c.until(() => js(`return document.querySelectorAll('.facts td').length > 0`), 10000);
    out.tokenAgain = await js(`return !!document.querySelector('.once')`);
  }
  if (what === 'hub-links') {  // #hub/<tab>: deep links; bare or unknown opens Overview, a visit elsewhere too
    await ready();
    out.start = await shownTab();
    const go = async (hash) => { await js(`location.hash = ${JSON.stringify(hash)}`); await sleep(500); return shownTab(); };
    out.server = await go('#hub/server');
    out.unknown = await go('#hub/nothing');
    await openTab('access');
    out.bare = await go('#hub');
    await openTab('overview');
    out.clickedHash = await js(`return location.hash`);
    await openTab('access');
    await go('#general');
    out.back = await go('#hub');
  }
  if (what === 'hub-tabs') {  // what is on each tab; typed text and what the owner opened stay through a tab switch and a redraw
    await ready();
    out.tabs = await js(`return ${tabOf}.map(b => [b.dataset.tab, b.textContent])`);
    out.tablist = await js(`const t = document.querySelector('[aria-label="Hub sections"]'); return [t.getAttribute('role'), t.getAttribute('aria-label')]`);
    out.lines = await c.until(() => js(`const l = document.querySelector('[data-line="allowed"]'); return l && !l.textContent.includes('looking') ? [...document.querySelectorAll('[data-panel="overview"] .state-line')].map(l => l.textContent) : null`), 10000);
    const headsOf = (k) => js(`return [...document.querySelectorAll('[data-panel="${k}"] .opt-group-h')].map(g => g.textContent)`);
    await need('the passes', c.until(() => js(`return !!document.querySelector('[data-panel="access"] .facts')`), 10000));
    out.heads = {}; for (const k of ['overview', 'server', 'access']) out.heads[k] = await headsOf(k);
    out.folded = await js(`return [...document.querySelectorAll('details')].map(d => [d.querySelector('summary').textContent, d.open])`);
    await press('Open Model server');
    out.openedServer = await shownTab();
    out.serverName = await c.until(() => js(`const n = document.querySelector('.server-name').textContent; return n !== 'Model server' ? n : null`), 5000);
    await openTab('overview');
    await press('Open Who can use it');
    out.openedAccess = await shownTab();
    await openTab('server');
    await type("The model server's away address", 'https://half.typed');
    await openTab('access');
    await openTab('server');
    out.keptOnSwitch = await js(`return document.querySelector('input[aria-label="The model server\\'s away address"]').value`);
    for (const f of ['hub-port', 'hub-fails', 'hub-allow']) await js(`document.querySelector('[data-fold="${f}"] summary').click()`);
    await press('Replace the search key');
    await openTab('access');
    await press('Limits for tabs-check');
    await type("The program's name", 'half-typed');
    await js(`const b = [...document.querySelectorAll('.checks label')].find(l => l.textContent === 'Speak on this Mac').querySelector('input'); b.click()`);
    await js(`document.querySelector('[aria-label="Hub sections"]').dataset.claudeMark = '1'; document.activeElement?.blur()`);
    console.log('READY');  // the check makes the page redraw now
    await need('a redraw', c.until(() => js(`return !document.querySelector('[aria-label="Hub sections"]')?.dataset.claudeMark`), 20000));
    await need('the callers again', c.until(() => js(`return !!document.querySelector('[data-limits="tabs-check"]')`), 10000));
    await sleep(500);
    out.kept = {
      tab: await shownTab(),
      name: await js(`return document.querySelector('input[aria-label="The program\\'s name"]').value`),
      away: await js(`return document.querySelector('input[aria-label="The model server\\'s away address"]').value`),
      folds: await js(`return [...document.querySelectorAll('details')].map(d => d.open)`),
      limits: await js(`return [...document.querySelectorAll('[data-limits]')].filter(r => !r.hidden).map(r => r.dataset.limits)`),
      searchBox: await js(`return document.querySelector('input[aria-label="Search key"]').parentElement.hidden === false`),
      speak: await js(`return [...document.querySelectorAll('.checks label')].find(l => l.textContent === 'Speak on this Mac').querySelector('input').checked`),
      // the classes' explanation: once
      explained: await js(`return [...document.querySelectorAll('[data-panel="access"] .opt-note')].filter(n => n.offsetParent && n.textContent.startsWith('GPU priority:')).length`),
    };
    await press('Limits for tabs-two');  // one open at a time
    out.otherLimits = await js(`return [...document.querySelectorAll('[data-limits]')].filter(r => !r.hidden).map(r => r.dataset.limits)`);
    out.limitsOfPlugin = await js(`return !!document.querySelector('[data-limits="examples.hello-hub"] button')`);
  }
  if (what === 'hub-settings') {  // every setting, from its control (the check reads what was saved after each)
    await ready();
    await type("The hub's port", more[0]); await saved(() => press('Save the port'));
    await openTab('server');
    await type("The model server's away address", 'https://100.64.0.9:8080'); await saved(() => press('Save the away address'));
    await saved(() => act(`${field('Try the next one')}.querySelector('.switch').click()`));
    await saved(() => setSelect('How many more to try', '0'));
    await saved(() => setSelect('Rest a failed backend for', '120'));
    await saved(() => setSelect('Give up on a silent backend after', '300'));
    await saved(() => setSelect('Wait for a busy server', '30'));
    await type("The model server's address", more[1]); await saved(() => press('Save the home address'));
    await openTab('access');
    await press('None needed', field('Programs on this Mac')); await saved(async () => { out.asked = await confirm('Allow without a token'); });
    // (a refresh asked for before the save may still draw the old rule once: the next one puts it right)
    const ruleSaid = `${field('Programs on this Mac')}.querySelector('.field-desc')`;
    await c.until(() => js(`return ${ruleSaid}.textContent.includes('without a token')`), 5000);
    out.local = await read(ruleSaid);
    await saved(() => press('Each needs a token'));
    await need('the callers', c.until(() => js(`return !!${button('Limits for tabs-check')}`), 10000));
    await press('Limits for tabs-check');
    await setSelect("tabs-check's daily cap", '500'); await setSelect("tabs-check's GPU priority", 'live'); await sleep(1000);
    await press('Limits for tabs-two'); await press('Remove tabs-two');
    await redrawn(async () => { out.removeAsked = await confirm('Remove program'); });
    await openTab('overview');
    await saved(() => act(`${field('The hub')}.querySelector('.switch').click()`));
    // (a refresh asked for before the save may draw the old state once: wait for the page that knows the hub is off)
    await need('the hub off', c.until(() => js(`return document.querySelector('[data-panel="overview"]').textContent.includes('The hub is switched off')`), 15000));
    out.offTabs = await js(`return [...document.querySelectorAll('[data-panel]')].map(p => ({ overview: 'The hub', server: 'Wait for a busy server', access: 'Open Overview' })[p.dataset.panel]).map((w, i) => document.querySelectorAll('[data-panel]')[i].textContent.includes(w))`);
    await saved(() => act(`${field('The hub')}.querySelector('.switch').click()`));
  }
  if (what === 'hub-key') {  // the search key: added, then tested, replaced, removed
    await ready();
    out.before = await read(`${field('Search key (optional)')}.querySelector('.field-desc')`);
    out.boxAtFirst = await js(`return !!document.querySelector('input[aria-label="Search key"]').offsetParent`);
    await press('Add the search key');
    await type('Search key', 'sk-first'); await press('Save the search key');
    await need('saved', c.until(() => js(`return !!${button('Replace the search key')}`), 10000));
    console.log('SAVED1');
    out.saved = await read(`${field('Search key (optional)')}.querySelector('.field-label')`);
    out.boxAfterSave = await js(`return !!document.querySelector('input[aria-label="Search key"]').offsetParent`);
    await press('Test the search key');
    out.tested = await need('a test answer', c.until(() => js(`const l = ${field('Search key (optional)')}.querySelector('[aria-live] .state-line'); return l ? l.textContent : null`), 15000));
    await press('Replace the search key');
    out.boxOnReplace = await js(`return !!document.querySelector('input[aria-label="Search key"]').offsetParent`);
    await type('Search key', 'sk-second'); await press('Save the search key'); await sleep(1500);
    console.log('READY');
    await sleep(500);
    await press('Remove the search key');
    out.removeAsked = await confirm('Remove key');
    await need('removed', c.until(() => js(`return !!${button('Add the search key')}`), 10000));
  }
  if (what === 'hub-lost') {  // what only GET hub knows can't be read: said so, never "Not saved" or "nobody"
    await ready();
    out.first = await js(`return ${field('Search key (optional)')}.textContent`);  // the answer is still on its way
    out.key = await need('the reason', c.until(() => js(`const l = ${field('Search key (optional)')}?.querySelector('.state-line.err'); return l ? ${field('Search key (optional)')}.textContent : null`), 10000));
    await openTab('access');
    out.allowed = await js(`return document.querySelector('[data-panel="access"]').textContent`);
  }
  if (what === 'hub-token-off') {  // a token on show when the hub goes off: not there again when it is back
    await ready();
    await js(`document.querySelector('[data-fold="hub-allow"] summary').click()`);
    await type("The program's name", 'off-check');
    await press('Allow');
    await need('the token', c.until(() => js(`return !!document.querySelector('.once code')`), 10000));
    await js(`document.activeElement?.blur()`);
    console.log('READY');  // the check switches the hub off, then on
    await need('the hub off', c.until(() => js(`return document.querySelector('[data-panel="access"]').textContent.includes('The hub is off')`), 20000));
    console.log('READY');
    await need('the hub on', c.until(() => js(`return document.querySelectorAll('[data-panel="access"] .facts td').length > 0`), 20000));
    out.token = await js(`return !!document.querySelector('.once')`);
  }
  if (what === 'hub-passes') {
    await ready();
    const group = `[...document.querySelectorAll('[data-panel="access"] .opt-group')].find(g => g.querySelector('.opt-group-h')?.textContent === 'One-hour passes')`;
    await need('a pass', c.until(() => js(`return !!${group}?.querySelector('.facts')`), 10000));
    out.row = await js(`return [...${group}.querySelectorAll('.facts td')].map(t => t.textContent)`);
    out.note = await js(`return ${group}.querySelector('.opt-note').textContent`);
    await press('End', group);
    out.after = await need('none left', c.until(() => js(`const g = ${group}; return g && !g.querySelector('.facts') ? g.textContent : null`), 10000));
  }
  if (what === 'hub-off') {  // switched off (more[1] "broken": a mistake in [hub]): why, and what can be put right
    await ready();
    out.why = await read(`document.querySelector('[data-panel="overview"] .state-line.err')`);
    out.tabs = await js(`return [...document.querySelectorAll('[data-panel]')].map(p => ({ overview: 'The hub', server: 'Wait for a busy server', access: 'Open Overview' })[p.dataset.panel]).map((w, i) => document.querySelectorAll('[data-panel]')[i].textContent.includes(w))`);
    const inSight = (sel) => js(`return !!${sel}?.checkVisibility()`);
    out.inSight = [await inSight(bySel('input[aria-label="The hub\'s port"]'))];
    if (more[1] !== 'broken') { await type("The hub's port", more[0]); await saved(() => press('Save the port')); }
    await openTab('server');
    out.inSight.push(await inSight(`${field('Wait for a busy server')}?.querySelector('select')`));
    await saved(() => setSelect('Wait for a busy server', '120'));  // (broken by its wait: this puts it right)
    await openTab('overview');
    if (more[1] !== 'broken') await must(`${field('The hub')}.querySelector('.switch').click()`);
    out.on = await need('the hub on', c.until(() => js(`return document.querySelector('[data-line="server"]') ? true : null`), 15000));
  }
  if (what === 'partonly') {  // a plugin that is only a part, approved: one plain line, no problem, nothing to Check
    const g = `[...document.querySelectorAll('.opt-group')].find(g => g.querySelector('.opt-group-h')?.textContent === 'Part only')`;
    await c.until(() => js(`return !!${g}?.querySelector('.plugin-h .tag') && !${g}.querySelector('.empty')`), 10000);
    await sleep(1500);  // a status asked of it would have answered (or failed) by now
    out.state = await read(`${g}.querySelector('.plugin-h .tag')`);
    out.where = await js(`return ${field('Where it runs')}?.querySelector('.field-ctl')?.textContent ?? null`);
    out.errors = await js(`return [...${g}.querySelectorAll('.state-line.err')].map(e => e.textContent)`);
    out.check = await js(`return !!${button('Check', g)}`);
  }
  if (what === 'folders') {  // the folder list: picked in the system's window (the check stands one in), never typed
    const rows = () => js(`return [...document.querySelectorAll('.folder-list .folder-row')].map(r => [r.querySelector('.code').textContent, !!${button('Remove', 'r')}])`);
    await c.until(async () => (await rows()).length > 0, 10000);
    out.before = await rows();
    out.typed = await js(`return !!document.querySelector('input[aria-label="Plugin folders"]')`);
    await click(button('Add folder…'));
    await c.until(async () => (await rows()).length > out.before.length, 10000);
    out.added = await rows();
    await click(`[...document.querySelectorAll('.folder-list .folder-row')].at(-1).querySelector('button:last-child')`);
    await c.until(async () => (await rows()).length === out.before.length, 10000);
    out.removed = await rows();
    await click(button('Add folder…'));  // a long one: its whole path shows, wrapped, and its buttons stay in the row
    await c.until(async () => (await rows()).length > out.before.length, 10000);
    // in a narrow window (its group 420 px wide): every path whole, every button inside the group, at full size
    // (a style rule, not one element's style: a redraw in between keeps it; the group found again after it)
    // (a redraw empties the list until its folders are read again: measured only with all of them there)
    await js(`const s = document.createElement('style'); s.textContent = '.opt-group:has(.folder-list) { width: 420px !important }'; document.head.append(s)`);
    out.fits = await c.until(() => js(`await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); if (document.querySelectorAll('.folder-list .folder-row').length <= ${out.before.length}) return null; const g = document.querySelector('.folder-list').closest('.opt-group'); const box = g.getBoundingClientRect(); return [...document.querySelectorAll('.folder-list .folder-row')].map(r => { const code = r.querySelector('.code'); return code.scrollWidth <= code.clientWidth + 1 && [...r.querySelectorAll('button')].every(b => b.getBoundingClientRect().right <= box.right + 1 && b.getBoundingClientRect().width >= b.scrollWidth) })`), 10000);
  }
  if (what === 'hosts') {  // a "hosts" setting (Part only's sites): its summary, its window, saved only by Save
    const edit = `document.querySelector('button[aria-label="Part only: edit Sites it may use"]')`;
    const summary = `${edit}.parentElement.querySelector('.hosts-summary')`;
    const win = `document.querySelector('.hosts-ask')`;
    await c.until(() => js(`return !!${edit}`), 10000);
    out.before = await read(summary);
    await click(edit);
    await c.until(() => js(`return !!${win}`), 5000);
    out.choices = await js(`return [...${win}.querySelectorAll('.seg-pill-btn')].map(b => b.textContent)`);
    await click(button('Only these sites', win));
    const add = `${win}.querySelector('input[aria-label="Sites to add"]')`;
    await js(`${add}.value = 'wikipedia.org; reddit.com; https://News.Example.com/a, com'; ${add}.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}))`);
    out.listed = await js(`return [...${win}.querySelectorAll('.hosts-list li span')].map(e => e.textContent)`);
    out.refused = await js(`return ${win}.querySelector('.hosts-bad').textContent`);
    out.leftInBox = await js(`return ${add}.value`);
    await click(button('Remove reddit.com', win));
    out.afterRemove = await js(`return [...${win}.querySelectorAll('.hosts-list li span')].map(e => e.textContent)`);
    out.windowFits = await js(`const r = ${win}.getBoundingClientRect(); return r.right <= innerWidth && r.bottom <= innerHeight && r.left >= 0`);
    await click(button('Save', win));  // "com" still in the box: refused, so the window stays to say so
    await sleep(300);
    out.stayedForRefused = await js(`return !!${win} && /com/.test(${win}.querySelector('.hosts-bad').textContent)`);
    // a press in the box let go over the backdrop (a drag that selects text): no click on the backdrop, no close
    await js(`${add}.dispatchEvent(new MouseEvent('mousedown', {bubbles: true})); document.querySelector('.ask-overlay').dispatchEvent(new MouseEvent('click', {bubbles: true}))`);
    await sleep(200);
    out.stayedAfterDrag = await js(`return !!${win}`);
    await js(`${add}.value = ''`);
    await click(button('Save', win));
    await c.until(() => js(`return !${win} && /^2 sites/.test(${summary}?.textContent || '')`), 10000);
    out.saved = await read(summary);
    console.log('READY');  // the check reads the saved value now
    await sleep(800);
    await click(edit);
    await c.until(() => js(`return !!${win}`), 5000);
    out.reopened = await js(`return [...${win}.querySelectorAll('.hosts-list li span')].map(e => e.textContent)`);
    await click(button('All sites', win));
    out.allNote = await js(`return [...${win}.querySelectorAll('.ask-text')].find(p => !p.hidden)?.textContent || ''`);
    await click(button('Save', win));
    await c.until(() => js(`return !${win} && /^All sites/.test(${summary}?.textContent || '')`), 10000);
    out.all = await read(summary);
    await click(edit);
    await c.until(() => js(`return !!${win}`), 5000);
    await click(button('None', win));
    await js(`document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))`);
    await c.until(() => js(`return !${win}`), 5000);
    await sleep(500);
    out.afterEscape = await read(summary);
  }
  if (what === 'plugins') {
    await c.until(() => js(`return !!${button('Approve')}`), 10000);
    out.before = await read(`document.querySelector('.plugin-h .tag')`);
    out.adds = await js(`return [...document.querySelectorAll('.field')].find(f => f.querySelector('.field-label')?.firstChild?.textContent.startsWith('Adds to '))?.querySelector('.field-ctl')?.textContent ?? null`);
    out.addsLayout = await js(`const f = [...document.querySelectorAll('.field')].find(f => f.querySelector('.field-label')?.firstChild?.textContent.startsWith('Adds to ')); const l = f.querySelector('.field-label'), c = f.querySelector('.adds'); return { label: Math.round(l.getBoundingClientRect().width), field: Math.round(f.getBoundingClientRect().width), overflows: c.scrollWidth > f.clientWidth || f.scrollWidth > f.clientWidth }`);
    out.runsAsYou = await js(`return [...document.querySelectorAll('.state-line')].some(l => l.textContent.startsWith('It runs as you'))`);
    await click(button('Approve'));
    await c.until(() => js(`return document.querySelector('.plugin-h .tag')?.textContent === 'Ready'`), 10000);
    await c.until(() => js(`return !!${button('Ask the LLM to say hello')}`), 10000);
    const now = `[...document.querySelectorAll('.field')].find(f => f.querySelector('.field-label')?.firstChild?.textContent === 'Now')`;
    await c.until(() => js(`return !!${now}?.querySelector('.now-status .state-line, .now-status .facts, .now-status td')`), 15000);
    await click(button('Check', now));
    await c.until(() => js(`return ${now}.querySelector('.now-check').children.length > 0`), 15000);
    // the page redrawn (away, and back): Check's answer still in the status lines' place
    await js(`location.hash = '#general'`); await sleep(700);
    await js(`location.hash = '#plugins'`);
    await c.until(() => js(`return !!${now}?.querySelector('.now-check')?.children.length`), 10000).catch(() => {});
    out.nowShown = await js(`return [...${now}.querySelectorAll('.now-status, .now-check')].filter(e => !e.hidden && e.offsetParent !== null && e.children.length).map(e => e.className)`);
    await click(button('Ask the LLM to say hello'));
    await c.until(() => js(`return !!${field('Ask the LLM to say hello')}?.querySelector('.state-line')`), 15000);
    out.answer = await read(`${field('Ask the LLM to say hello')}.querySelector('.state-line')`);
    await click(button("Save today's greeting"));
    await c.until(() => js(`return !!document.querySelector('.ask')`), 5000);
    out.asked = await read(`document.querySelector('.ask-title')`);
    await click(button('Cancel', `document.querySelector('.ask')`));
    await sleep(500);
    out.savedWithoutYes = await js(`return !!${field("Save today's greeting")}.querySelector('.state-line')`);
    // the page redrawn while the plugin is asked: its answer shows in the new page, and stays through another redraw
    // (its answers stood in and held back here, so each redraw surely lands between the click and the answer)
    const late = async (path, click, box, stand) => js(`
      const real = window.fetch; let go; const held = new Promise(r => { go = r; });
      const answer = (o) => new Response(JSON.stringify(o), { status: 200, headers: { 'Content-Type': 'application/json' } });
      window.fetch = async (url, o) => { const f = ${JSON.stringify(stand)}[String(url).replace(/^.*api.|[?].*$/g, '')]; if (!f) return real(url, o); if (String(url).includes('${path}')) await held; return answer(f); };
      const at = () => { try { return ${click}; } catch { return null; } };  // (its row gone for a moment in a redraw)
      const text = () => ${box}?.textContent ?? '';
      const until = async (f) => { for (let i = 0; i < 60; i++) { if (f()) return true; await new Promise(r => setTimeout(r, 50)); } return false; };
      const redraw = async () => { const was = at(); window.dispatchEvent(new HashChangeEvent('hashchange')); return await until(() => at() && at() !== was && !was.isConnected); };
      try { at().click(); const one = await redraw(); go(); const came = await until(() => text().includes('LATE')); const two = await redraw(); return [one, came, two, await until(() => text().includes('LATE'))]; }
      finally { window.fetch = real; }`);
    const row = (label) => [button(label), `${field(label)}?.querySelector('.state-line')`];
    out.late = {
      check: await late('plugins/check', button('Check', now), `${now}?.querySelector('.now-check')`, { 'plugins/check': { ok: true, rows: [{ label: 'State', value: 'LATE', tone: 'ok' }] } }),
      action: await late('plugins/run', ...row('Read the sample page'), { 'plugins/run': { ok: true, message: 'LATE' } }),
      job: await late('plugins/run', ...row('Read aloud, then write down what was said'), { 'plugins/run': { job: 'stood-in' }, 'plugins/job': { done: true, progress: 1, result: { ok: true, message: 'LATE' } } }),
    };
  }
  if (what.startsWith('wbridge')) {  // Settings → LLM (a stand-in Wbridge: backend/tests/wbridge_kit.py)
    const main = `document.querySelector('button[aria-label="Wbridge"]')`;
    const caret = `document.querySelector('button[aria-label="More Wbridge actions"]')`;
    const mainText = `${main}?.textContent.trim()`;
    const setting = (k) => `document.querySelector('[data-setting="${k}"]')`;
    const wb = `document.querySelector('.wb')`;
    const menu = async () => { await click(caret); return js(`return [...document.querySelectorAll('.wb-menu button')].map(b => b.textContent.trim())`); };
    if (what === 'wbridge') {
      await need('the Wbridge button', c.until(() => js(`return !!${main}`), 15000));
      out.stopped = await js(`return [${mainText}, ${main}.disabled, !!${caret}]`);  // Stopped: Start, no menu
      await click(main);
      await c.until(() => js(`return ${mainText} === 'Starting…'`), 10000);
      out.starting = await js(`return [${mainText}, ${main}.disabled, !!${caret}]`);
      await c.until(() => js(`return ${mainText} === 'Restart'`), 30000);
      await c.until(() => js(`return ${wb}.textContent.includes('running since')`), 10000);
      out.running = await js(`return [${mainText}, ${main}.disabled, !!${caret}]`);
      out.status = await read(wb);
      out.amber = await js(`return [...${wb}.querySelectorAll('.state-line.warn')].map(l => l.textContent)`);
      out.main = await js(`return ${setting('MAIN_MODEL')}.querySelector('input').value`);
      // each option as drawn: its label (the first words of its line), its help, and its control; and the order of them all
      const drawn = (k) => js(`const s = ${setting(k)}; if (!s) return null; const ctl = s.querySelector('input, select'); return [s.querySelector('.field-label').firstChild.textContent, s.querySelector('.field-desc').textContent, ctl.tagName.toLowerCase() + (ctl.type ? ':' + ctl.type : ''), ctl.getAttribute('aria-label')]`);
      out.withMeta = [await drawn('MAIN_MODEL'), await drawn('GPU_URL'), await drawn('RETRY_LIMIT')];  // label, help and kind sent
      out.withoutMeta = [await drawn('AUX_EFFORT'), await drawn('WBRIDGE_GENERIC_MAX'), await drawn('cache_split'), await drawn('DEEPSEEK_URL')];  // none: the NAME, no help, the kind of the value
      out.order = await js(`return [...${wb}.querySelectorAll('[data-setting]')].map(e => e.dataset.setting)`);
      out.menu = await menu();
      await click(caret);  // closed again
      console.log('READY');  // two calls in flight now
      await c.until(() => js(`return ${wb}.textContent.includes('Calls running now: 2')`), 15000);
      out.menuAgain = await menu();
      await click(`[...document.querySelectorAll('.wb-menu button')].find(b => b.textContent === 'Stop now')`);
      await c.until(() => js(`return !!document.querySelector('.ask')`), 5000);
      out.stopNow = await js(`return [document.querySelector('.ask-title').textContent, document.querySelector('.ask-text').textContent]`);
      await click(button('Cancel', `document.querySelector('.ask')`));
      await click(main);  // Restart asks too
      await c.until(() => js(`return !!document.querySelector('.ask')`), 5000);
      out.restartAsks = await js(`return [document.querySelector('.ask-title').textContent, document.querySelector('.ask-text').textContent]`);
      await click(button('Cancel', `document.querySelector('.ask')`));
      await sleep(600);
      out.afterCancel = await js(`return ${mainText}`);
      console.log('READY');  // nothing was started or stopped by the questions answered Cancel
    }
    if (what === 'wbridge-extras') {  // what Wbridge reports that the page has never heard of, drawn whole and as text (strings are hostile on purpose)
      await need('the Restart button', c.until(() => js(`return ${mainText} === 'Restart'`), 20000));
      await need('the settings', c.until(() => js(`return !!${setting('NULL_NUM')}`), 15000));
      await need('the counts', c.until(() => js(`return ${wb}.textContent.includes('by_client') || ${wb}.textContent.includes('Bee:')`), 15000));
      const opt = (k) => js(`const s = [...document.querySelectorAll('[data-setting]')].find(e => e.dataset.setting === ${JSON.stringify(k)}); if (!s) return null; const ctl = s.querySelector('input, select'); return [s.querySelector('.field-label').firstChild.textContent, ctl ? ctl.tagName.toLowerCase() + ':' + ctl.type + ':' + ctl.value + ':' + ctl.getAttribute('aria-label') : 'none', s.querySelector('.field-desc').textContent, !!s.querySelector('b, img, i, [onerror]')]`);
      out.opts = {};
      for (const k of ['HOST"<i>1</i>', 'JSON_OPT', 'NULL_NUM', 'NULL_NONE', 'KIND_BOOLEAN', 'KIND_INT', 'KIND_FLOAT', 'STR_TRUE']) out.opts[k] = await opt(k);
      out.jsonText = await js(`const s = [...document.querySelectorAll('[data-setting]')].find(e => e.dataset.setting === 'JSON_OPT'); return s.textContent`);
      out.lines = await js(`return [...${wb}.querySelectorAll('[data-fact]')].map(l => [l.textContent, l.className.replace('state-line', '').trim()])`);
      out.rows = await js(`return [...${wb}.querySelectorAll('[data-service]')].map(f => [f.querySelector('.state-line').textContent, f.querySelector('.state-line').className.replace('state-line', '').trim(), f.textContent.includes('real call')])`);
      out.hostile = await js(`return [${wb}.querySelectorAll('img, [onerror]').length, document.querySelectorAll('[onerror]').length, window.__pwn ?? null, ${wb}.querySelectorAll('u, s').length]`);
      out.text = await read(wb);
      // a number kind named by an alias is saved as a number
      await js(`const i = [...document.querySelectorAll('[data-setting]')].find(e => e.dataset.setting === 'KIND_INT').querySelector('input'); i.value = '7'; i.dispatchEvent(new Event('input', { bubbles: true })); i.dispatchEvent(new Event('change', { bubbles: true }))`);
      await sleep(1200);
    }
    if (what === 'wbridge-options') {  // refused values and a three-way setting, with Wbridge running
      await need('the Restart button', c.until(() => js(`return ${mainText} === 'Restart'`), 20000));
      await need('the settings', c.until(() => js(`return !!${setting('MAIN_MODEL')}`), 15000));
      // a refused option shows Wbridge's words on that setting, and stays while the page refreshes
      await js(`const i = ${setting('MAIN_EFFORT')}.querySelector('input'); i.value = 'extreme'; i.dispatchEvent(new Event('input', { bubbles: true })); i.dispatchEvent(new Event('change', { bubbles: true }))`);
      out.refused = await c.until(() => js(`return ${setting('MAIN_EFFORT')}.querySelector('.state-line.err:not([hidden])')?.textContent || null`), 10000);
      await sleep(2600);  // the page refreshed meanwhile: the word, and what was typed, are still there
      out.kept = await js(`return [${setting('MAIN_EFFORT')}.querySelector('.state-line.err:not([hidden])')?.textContent, ${setting('MAIN_EFFORT')}.querySelector('input').value]`);
      // a three-way setting Wbridge refuses goes back, with its words
      const pick = (k, v) => js(`const s = ${setting(k)}.querySelector('select'); s.value = ${JSON.stringify(v)}; s.dispatchEvent(new Event('change', { bubbles: true }))`);
      const chosen = (k) => js(`return ${setting(k)}.querySelector('select').value`);
      out.choices = await js(`return [...${setting('cache_split')}.querySelectorAll('option')].map(o => o.textContent)`);
      await pick('engine_watch', 'on');
      out.toggleRefused = await c.until(() => js(`const m = ${setting('engine_watch')}.querySelector('.state-line.err:not([hidden])')?.textContent; return m ? [m, ${setting('engine_watch')}.querySelector('select').value] : null`), 10000);
      // Off is saved; "the file beside Wbridge's code" sends null and the saved value goes
      await pick('cache_split', 'off');
      out.cacheOff = await c.until(async () => { await sleep(300); return (await chosen('cache_split')) === 'off' && (await js(`return !!document.querySelector('[data-setting]')`)) ? 'off' : null; }, 10000);
      out.cacheOffSaved = await js(`return [...${wb}.querySelectorAll('[data-setting="cache_split"] .state-line')].length`);
      await sleep(2500);
      await pick('cache_split', 'file');
      await sleep(3000);
      out.cacheFile = await chosen('cache_split');
    }
    if (what === 'wbridge-typing') {  // typing kept while another setting changes; the backends saved back
      await need('the Restart button', c.until(() => js(`return ${mainText} === 'Restart'`), 20000));
      await need('the settings', c.until(() => js(`return !!${setting('MAIN_MODEL')}`), 15000));
      // what is being typed (not saved) stays while another setting changes under the page; typed back, it no longer counts
      await js(`const i = ${setting('MAIN_MODEL')}.querySelector('input'); i.value = 'sonnet'; i.dispatchEvent(new Event('input', { bubbles: true }))`);
      console.log('READY');  // Wbridge's GPU box address changes now
      await sleep(3200);
      out.frozen = await js(`return [${setting('MAIN_MODEL')}.querySelector('input').value, ${setting('GPU_URL')}.querySelector('input').value]`);
      // another field saved meanwhile: the typing in this one stays
      await js(`const i = ${setting('AUX_MODEL')}.querySelector('input'); i.value = 'aux-x'; i.dispatchEvent(new Event('input', { bubbles: true })); i.dispatchEvent(new Event('change', { bubbles: true }))`);
      await sleep(3200);
      out.otherSaved = await js(`return ${setting('MAIN_MODEL')}.querySelector('input').value`);
      await js(`const i = ${setting('MAIN_MODEL')}.querySelector('input'); i.value = 'opus'; i.dispatchEvent(new Event('input', { bubbles: true }))`);  // typed back
      out.thawed = await c.until(() => js(`const v = ${setting('GPU_URL')}.querySelector('input').value; return v.includes('changed') ? v : null`), 10000);
      await js(`const i = ${setting('MAIN_MODEL')}.querySelector('input'); i.value = 'sonnet'; i.dispatchEvent(new Event('input', { bubbles: true })); i.dispatchEvent(new Event('change', { bubbles: true }))`);
      out.waits = await c.until(() => js(`const t = ${setting('MAIN_MODEL')}?.textContent || ''; return t.includes('Applies after Restart') ? t : null`), 10000);
      out.liveOne = await js(`return ${setting('cache_split')}.textContent.includes('Applies after Restart')`);
      // what Wbridge says is built in is shown, and not editable; a route.json backend without its key says where the key goes
      out.facts = await js(`return [...document.querySelectorAll('[data-fact]')].map(r => [r.dataset.fact, r.textContent])`);
      out.builtIn = await js(`return [...document.querySelectorAll('.wb-row.builtin')].map(r => r.textContent)`);
      out.keyNote = await js(`return [...document.querySelectorAll('.wb-row .opt-note')].map(r => r.textContent).filter(t => t.includes('No key yet'))`);
      out.fileErrors = await js(`return [...${wb}.querySelectorAll('.state-line.err:not([hidden])')].map(l => l.textContent).filter(t => t.includes('is not a JSON object'))`);
      out.levels = await js(`return Object.fromEntries([...${wb}.querySelectorAll('.state-line')].filter(l => /^(gpubox|Claude|deepseek|spare|odd):/.test(l.textContent)).map(l => [l.textContent.split(':')[0], l.className.replace('state-line', '').trim()]))`);
      out.notWaiting = await js(`return ${setting('MAIN_EFFORT')}.textContent.includes('Applies after Restart')`);  // read at start, but nothing waiting
      // an emptied box removes the saved value (null)
      await js(`const i = ${setting('AUX_MODEL')}.querySelector('input'); i.value = ''; i.dispatchEvent(new Event('input', { bubbles: true })); i.dispatchEvent(new Event('change', { bubbles: true }))`);
      await sleep(1500);
      // saving the backends sends back what the page doesn't edit (a pin, wake_503)
      await click(button('Services'));  // (its tab)
      await click(button('Save services'));
      await sleep(1500);
      // a refusal that names backends[1] goes on row 1, though another row carries the same name
      const brow = (i) => `${field('Services')}.querySelectorAll('.route-edit .wb-row')[${i}]`;
      const type = (i, key, v) => js(`const x = ${brow(i)}.querySelector('[data-key="${key}"]'); x.value = ${JSON.stringify(v)}; x.dispatchEvent(new Event('input', { bubbles: true })); x.dispatchEvent(new Event('change', { bubbles: true }))`);
      await type(1, 'name', 'lab'); await type(1, 'key_env', 'BAD');
      await click(button('Save services'));
      out.badRow = await c.until(() => js(`const rows = [...${field('Services')}.querySelectorAll('.route-edit .wb-row')]; const i = rows.findIndex(r => r.querySelector('.state-line.err:not([hidden])')); return i < 0 ? null : [i, rows[i].querySelector('.state-line.err:not([hidden])').textContent]`), 10000);
      await type(1, 'name', 'lab2'); await type(1, 'key_env', '');
      // the address of a pinned backend changes: the pin stays, with a note and a button to clear it
      out.pinHidden = await js(`return ${brow(1)}.querySelector('.opt-note[hidden]') !== null`);
      await type(1, 'url', 'https://new.example/v1');
      out.pinShown = await js(`return ${brow(1)}.textContent.includes('The old certificate pin stays') && ${brow(1)}.querySelector('.opt-note:not([hidden])') !== null`);
      await click(button('Save services'));
      await sleep(1500);
      console.log('READY');  // the saved list is looked at now
      await sleep(600);
      await type(1, 'url', 'https://newer.example/v1');
      await click(button('Clear pin', brow(1)));
      out.pinGone = await js(`return ${brow(1)}.querySelector('.opt-note:not([hidden])') === null`);
      await click(button('Save services'));
      await sleep(1500);
    }
    if (what === 'wbridge-tests') {  // a test per backend, a refused model, and Stop when idle
      await need('the Restart button', c.until(() => js(`return ${mainText} === 'Restart'`), 20000));
      await need('the settings', c.until(() => js(`return !!${setting('MAIN_MODEL')}`), 15000));
      // a test per backend: Claude's says it spends a real call
      out.claudeNote = await js(`return ${wb}.textContent.includes('A test spends one small real call.')`);
      await click(button('Test gpubox'));
      out.testing = await js(`return ${button('Test gpubox')}.disabled`);
      await sleep(2800);  // the page was redrawn meanwhile (Wbridge's numbers changed): the button is still off while the test runs
      out.testingAfterRedraw = await js(`return ${button('Test gpubox')}.disabled`);
      out.testGpubox = await c.until(() => js(`return ${wb}.textContent.includes('Failed: asleep (0.12 s)') ? 'Failed: asleep (0.12 s)' : null`), 10000);
      await click(button('Test gpubox'));  // the same answer again: the button is usable again all the same
      await sleep(1200);
      out.testAgain = await c.until(() => js(`return !${button('Test gpubox')}.disabled`), 10000);
      await click(button('Test lab'));  // a route.json backend has its test too
      out.testLab = await c.until(() => js(`return ${wb}.textContent.includes('Answered in 0.12 s') ? 'ok' : null`), 10000);
      await click(button('Test Claude'));
      out.testClaude = await c.until(() => js(`return ${wb}.textContent.includes('Answered in 0.12 s') ? 'Answered in 0.12 s' : null`), 10000);
      // a model name Wbridge refuses shows its reason on that row
      await click(button('Models'));  // (its tab)
      await click(button('Add model'));
      await js(`const rows = [...document.querySelectorAll('[data-editor="models"] .wb-row')]; const r = rows[rows.length - 1]; r.querySelector('[data-key="name"]').value = 'opus'; r.querySelector('[data-key="tries"]').value = 'claude:opus, deepseek:deepseek-chat'`);
      await click(button('Save models'));
      out.modelRefused = await c.until(() => js(`const rows = [...document.querySelectorAll('[data-editor="models"] .wb-row')]; const r = rows[rows.length - 1]; return r?.querySelector('.state-line.err:not([hidden])')?.textContent || null`), 10000);
      await js(`location.hash = '#general'`); await sleep(300); await js(`location.hash = '#llm'`);  // (the page drawn anew: typed values gone)
      await c.until(() => js(`return ${mainText} === 'Restart'`), 15000);
      await c.until(() => js(`return !!${setting('MAIN_MODEL')}`), 10000);
      await js(`const i = ${setting('MAIN_MODEL')}.querySelector('input'); i.value = 'typed-not-saved'; i.dispatchEvent(new Event('input', { bubbles: true }))`);
      await menu();
      await click(`[...document.querySelectorAll('.wb-menu button')].find(b => b.textContent === 'Stop when idle')`);
      await c.until(() => js(`return ${mainText} === 'Start'`), 20000);
      out.formsGone = await c.until(() => js(`return !document.querySelector('[data-setting]') && !document.querySelector('.wb-row') ? true : null`), 10000);
      out.afterStop = await js(`return [${mainText}, ${main}.disabled, !!${caret}]`);
    }
    if (what.startsWith('wbridge-') && ['wbridge-tabs', 'wbridge-controls', 'wbridge-hostile', 'wbridge-controls-list'].includes(what)) {  // the Models, Programs and Services tabs (plan: Wbridge 0.1.73's control door)
      await need('the Restart button', c.until(() => js(`return ${mainText} === 'Restart'`), 20000));
      await need('the tabs', c.until(() => js(`return !!document.querySelector('.llm-tabs [data-tab="services"]')`), 15000));
      const tab = (k) => click(`document.querySelector('.llm-tabs [data-tab="${k}"]')`);
      const shown = `[...document.querySelectorAll('[data-tab-panel]')].filter(p => !p.hidden).map(p => p.dataset.tabPanel)`;
      const edit = (ed, row, key, v) => js(`const r = [...document.querySelectorAll('[data-editor="${ed}"] .wb-row')].find(r => r.querySelector('[data-key="name"]').value === ${JSON.stringify(row)}); const x = r.querySelector('[data-key="${key}"]'); x.value = ${JSON.stringify(v)}; x.dispatchEvent(new Event('input', { bubbles: true })); x.dispatchEvent(new Event('change', { bubbles: true }))`);
      const said = (ed) => `[...document.querySelectorAll('[data-editor="${ed}"] .state-line.err:not([hidden])')].map(l => l.textContent)`;
      if (what === 'wbridge-tabs') {
        out.labels = await js(`return [...document.querySelectorAll('.llm-tabs [data-tab]')].map(b => b.textContent)`);
        out.tablistLabel = await js(`return document.querySelector('.pane [role="tablist"]').getAttribute('aria-label')`);
        out.start = await js(`return ${shown}`);
        out.statusHasState = await js(`return document.querySelector('[data-tab-panel="overview"]').textContent.includes('running since')`);
        await tab('models');
        out.models = await js(`return ${shown}`);
        out.modelRows = await js(`return [...document.querySelectorAll('[data-editor="models"] .wb-row')].map(r => [r.querySelector('[data-key="name"]').value, r.querySelector('[data-key="name"]').readOnly, !!r.querySelector('button[aria-label^="Remove"]'), r.querySelector('.opt-note')?.textContent])`);
        out.aliases = await js(`return [...document.querySelectorAll('[data-aliases] .opt-note')].map(n => n.textContent)`);
        await tab('programs');
        out.programs = await js(`return ${shown}`);
        out.callerHead = await js(`return [...document.querySelectorAll('[data-caller]')].map(c => [c.dataset.caller, c.querySelector('.field-label').firstChild.textContent, c.querySelector('.field-desc').textContent, !!c.querySelector('[data-editor]'), c.textContent.includes('No choices')])`);
        out.choiceRows = await js(`return [...document.querySelectorAll('[data-editor^="choices"] .wb-row')].map(r => [r.querySelector('[data-key="name"]').value, r.querySelector('[data-key="length"]').value, r.querySelector('[data-key="gm"]').value, !!r.querySelector('button[aria-label^="Remove"]')])`);
        // a choice saved: the GET's own body goes back, with this caller's choices replaced
        out.lengthOptions = await js(`return [...document.querySelector('[data-editor^="choices"] [data-key="length"]').options].map(o => o.value)`);
        await edit('choices:app1', 'main', 'length', 'long');
        await click(button('Save choices'));
        await c.until(() => js(`const r = [...document.querySelectorAll('[data-editor^="choices"] .wb-row')].find(r => r.querySelector('[data-key="name"]').value === 'main'); return r?.querySelector('.opt-note')?.textContent.startsWith('route.json') ? true : null`), 10000);  // (Wbridge keeps it as route.json's now)
        console.log('READY');  // what was saved is looked at now
        await sleep(300);
        // a choice Wbridge refuses: its words next to that choice
        await edit('choices:app1', 'main', 'gm', 'nope');
        await click(button('Save choices'));
        out.choiceRefused = await c.until(() => js(`const rows = [...document.querySelectorAll('[data-editor^="choices"] .wb-row')]; const r = rows.find(r => r.querySelector('.state-line.err:not([hidden])')); return r ? [r.querySelector('[data-key="name"]').value, r.querySelector('.state-line.err:not([hidden])').textContent] : null`), 10000);
        // a model replaced (a built-in): saved with its source, not removed
        await tab('models');
        await edit('models', 'local', 'tries', 'claude:replacement');
        await click(button('Save models'));
        await c.until(() => js(`return [...document.querySelectorAll('[data-editor="models"] .wb-row')].some(r => r.querySelector('[data-key="name"]').value === 'local' && r.querySelector('.opt-note')?.textContent.startsWith('route.json')) ? true : null`), 10000);
        out.replaced = await js(`return [...document.querySelectorAll('[data-editor="models"] .wb-row')].filter(r => r.querySelector('[data-key="name"]').value === 'local').map(r => [r.querySelector('[data-key="tries"]').value, r.querySelector('.opt-note').textContent, !!r.querySelector('button[aria-label^="Remove"]')])`);
        // a model removed that a choice needs: refused, with the choice and the model named, next to the models
        await tab('models');
        await click(button('Remove model labonly'));
        await click(button('Save models'));
        out.modelRefused = await c.until(() => js(`return ${said('models')}.join('|') || null`), 10000);
        out.modelRefusedOnRows = await js(`return [...document.querySelectorAll('[data-editor="models"] .wb-row .state-line.err:not([hidden])')].map(l => l.textContent)`);
        await sleep(2600);  // the page refreshed meanwhile: the words are still there
        out.modelRefusedStays = await js(`return ${said('models')}.join('|')`);
        // a backend removed that a model needs
        await tab('services');
        await click(button('Remove service lab'));
        await click(button('Save services'));
        out.backendRefused = await c.until(() => js(`return ${said('services')}.join('|') || null`), 10000);
      }
      if (what === 'wbridge-controls') {
        await tab('services');
        await need('the models control', c.until(() => js(`return document.querySelector('[data-control="models"] [data-model]') ? true : null`), 15000));
        const cards = `[...document.querySelectorAll('[data-control]')].map(c => [c.dataset.control, c.dataset.backend])`;
        out.cards = await js(`return ${cards}`);
        const row = (id) => `document.querySelector('[data-model-row="${id}"]')`;
        const rowOf = (id) => js(`const r = ${row(id)}; const b = r.querySelector('button'); return [b.textContent, b.disabled, b.getAttribute('aria-label'), r.querySelector('.field-desc').textContent, r.querySelector('.state-line.err')?.textContent || null]`);
        out.small = await rowOf('m-small');
        out.big = await rowOf('m-big');
        await need('the mode control', c.until(() => js(`return document.querySelector('[data-control="mode"] [data-mode]') ? true : null`), 15000));
        out.modeFacts = await js(`return document.querySelector('[data-mode-facts]').textContent`);
        out.modes = await js(`return [...document.querySelectorAll('[data-mode]')].map(r => [r.dataset.mode, r.querySelector('.field-desc').textContent, r.querySelector('.opt-note').textContent, r.querySelector('button').textContent, r.querySelector('button').disabled])`);
        out.modeCallsBefore = 'asked after';  // (nothing was sent by looking: the check reads the stand-in)
        console.log('READY');  // the stand-in's calls so far are looked at
        await sleep(300);
        // Load: in flight, the button is off and says so, and stays off across a redraw. What the button shows 60 ms after the
        // POST came back is kept (the page must not fall back to the list it had before the action)
        await js(`const f = window.fetch; window.fetch = async (...a) => { const r = await f(...a); if (String(a[1]?.body).includes('"action"')) setTimeout(() => { const b = document.querySelector('[data-model-row="m-big"] button'); window.__afterPost = [b.textContent, b.disabled]; }, 60); return r; }`);
        await click(button('Load Big'));
        out.inFlight = await js(`const b = ${row('m-big')}.querySelector('button'); return [b.textContent, b.disabled]`);
        await sleep(2800);  // (a refresh came meanwhile)
        out.inFlightAfterRefresh = await js(`const b = ${row('m-big')}.querySelector('button'); return [b.textContent, b.disabled]`);
        out.loaded = await c.until(() => js(`const b = ${row('m-big')}.querySelector('button'); return b.textContent === 'Unload' ? [b.textContent, b.disabled, ${row('m-big')}.querySelector('.field-desc').textContent] : null`), 15000);
        out.afterPost = await c.until(() => js(`return window.__afterPost || null`), 5000);
        // a 409 (another action on that model is running): Wbridge's own words, plainly
        console.log('READY');  // the stand-in marks m-small as busy now
        await sleep(400);
        await click(button('Unload Small'));
        out.conflict = await c.until(() => js(`return ${row('m-small')}.querySelector('.state-line.err')?.textContent || null`), 10000);
        out.conflictButton = await js(`const b = ${row('m-small')}.querySelector('button'); return [b.textContent, b.disabled]`);
        // a mode: a click sends that mode and nothing else
        await click(button('Switch to Deep'));
        out.switched = await c.until(() => js(`return document.querySelector('[data-mode-facts]').textContent.includes('Next: Deep') ? document.querySelector('[data-mode-facts]').textContent : null`), 10000);
        console.log('READY');  // the stand-in's mode calls are looked at; it refuses the next switch
        await sleep(300);
        await click(button('Switch to FAST'));
        out.modeRefused = await c.until(() => js(`return document.querySelector('[data-mode-refused]')?.textContent || null`), 10000);
        // the words of an action that has ended are gone when a read shows another state: the other unload of m-small ends, the mode moves on
        console.log('READY');
        await sleep(300);
        out.conflictGone = await c.until(() => js(`return ${row('m-small')}.querySelector('.state-line.err') ? null : true`), 10000);
        out.modeRefusedGone = await c.until(() => js(`return document.querySelector('[data-mode-refused]') ? null : true`), 10000);
        // a read that fails: the buttons go off and the list says it may be out of date
        console.log('READY');
        await sleep(300);
        const buttons = `[...document.querySelectorAll('[data-control] .wb-row button')].map(b => b.disabled)`;
        out.stale = await c.until(() => js(`const b = ${buttons}; return document.querySelector('[data-control="models"] [data-stale]') && document.querySelector('[data-control="mode"] [data-stale-note]') && b.length ? b : null`), 15000);
        out.staleNotes = await js(`return document.querySelectorAll('[data-stale-note]').length`);
        console.log('READY');  // reads work again
        await sleep(300);
        out.fresh = await c.until(() => js(`const b = ${buttons}; return !document.querySelector('[data-stale-note]') ? [b, ${row('m-big')}.querySelector('button').textContent] : null`), 15000);
      }
      if (what === 'wbridge-controls-list') {  // which control a backend gets comes from its `controls` list, never its name
        await tab('services');
        await need('the controls', c.until(() => js(`return document.querySelector('[data-control="models"] [data-model]') && document.querySelector('[data-control="mode"] [data-mode]') ? true : null`), 15000));
        out.cards = await js(`return [...document.querySelectorAll('[data-control]')].map(c => [c.dataset.control, c.dataset.backend])`);
        out.loadButtons = await js(`return [...document.querySelectorAll('button[data-model]')].map(b => b.closest('[data-control]').dataset.backend + ':' + b.dataset.model)`);
        out.switchButtons = await js(`return [...document.querySelectorAll('[data-mode] button')].map(b => b.closest('[data-control]').dataset.backend + ':' + b.getAttribute('aria-label'))`);
        out.alphaButtons = await js(`return document.querySelectorAll('[data-backend="alpha"] button').length`);
      }
      if (what === 'wbridge-hostile') {
        await tab('models');
        await sleep(500);
        out.modelsText = await js(`return document.querySelector('[data-tab-panel="models"]').textContent`);
        out.modelInputs = await js(`return [...document.querySelectorAll('[data-editor="models"] [data-key="label"], [data-editor="models"] [data-key="help"]')].map(i => i.value)`);
        await tab('programs');
        out.callersText = await js(`return document.querySelector('[data-tab-panel="programs"]').textContent`);
        out.callerInputs = await js(`return [...document.querySelectorAll('[data-editor^="choices"] [data-key="label"]')].map(i => i.value)`);
        await tab('services');
        await need('the controls', c.until(() => js(`return document.querySelector('[data-control="models"] [data-model]') && document.querySelector('[data-control="mode"] [data-mode]') ? true : null`), 15000));
        await sleep(1200);
        out.backendsText = await js(`return document.querySelector('[data-tab-panel="services"]').textContent`);
        out.hostile = await js(`return [document.querySelectorAll('.wb img, .wb [onerror], .wb b, .wb i, .wb u').length, window.__pwn ?? null, document.querySelectorAll('[onerror]').length]`);
        out.cardNames = await js(`return [...document.querySelectorAll('[data-control]')].map(c => [c.dataset.control, c.dataset.backend.length, c.textContent.includes('<img')])`);
      }
    }
    if (what === 'wbridge-stopping') {  // a stop when idle is under way (a hung call): Stop now is still there
      await c.until(() => js(`return ${mainText} === 'Stopping…'`), 15000);
      out.button = await js(`return [${mainText}, ${main}.disabled, !!${caret}]`);
      out.menu = await menu();
      await click(`[...document.querySelectorAll('.wb-menu button')].find(b => b.textContent === 'Stop now')`);
      await c.until(() => js(`return !!document.querySelector('.ask')`), 5000);
      out.ask = await js(`return [document.querySelector('.ask-title').textContent, document.querySelector('.ask-text').textContent]`);
      await click(button('Stop now', `document.querySelector('.ask')`));
      await c.until(() => js(`return ${mainText} === 'Start'`), 20000);
    }
    if (what === 'wbridge-nodoor') {  // an older Wbridge answers 404 to /admin: one plain line, no button
      const over = `document.querySelector('[data-tab-panel="overview"]')`;
      await c.until(() => js(`return ${over}?.textContent.includes('no control door yet')`), 15000);
      out.line = await read(over);
      out.button = await js(`return !!${main}`);
      out.overview = await js(`const l = ${over}.querySelector('.state-line'); return [l.textContent, l.className]`);
      out.tabs = {};
      for (const k of ['models', 'programs', 'services', 'settings']) {
        await click(`document.querySelector('.llm-tabs [data-tab="${k}"]')`);
        const p = `document.querySelector('[data-tab-panel="${k}"]')`;
        out.tabs[k] = await js(`return [...${p}.querySelectorAll('.state-line.warn')].map(l => l.textContent)`);
      }
      await click(button('Open Overview', `document.querySelector('[data-tab-panel="settings"]')`));
      out.back = await js(`return [location.hash, ${over}.hidden]`);
    }
    if (what === 'wbridge-down') {  // should be running, doesn't answer, and no control door: Restart (just a start) and Stop now
      await c.until(() => js(`return ${mainText} === 'Restart'`), 15000);
      out.menu = await menu();
      await click(`[...document.querySelectorAll('.wb-menu button')].find(b => b.textContent === 'Stop now')`);
      await c.until(() => js(`return !!document.querySelector('.ask')`), 5000);
      out.stopNow = await js(`return [document.querySelector('.ask-title').textContent, document.querySelector('.ask-text').textContent]`);
      await click(button('Cancel', `document.querySelector('.ask')`));
      await click(main);
      await c.until(() => js(`return !!document.querySelector('.ask')`), 5000);
      out.restart = await js(`return [document.querySelector('.ask-title').textContent, document.querySelector('.ask-text').textContent]`);
      await click(button('Cancel', `document.querySelector('.ask')`));
    }
    if (what === 'wbridge-always') {  // every LLM call goes to Wbridge: no switch for it; the page says when its calls would fail
      await c.until(() => js(`return !!${main}`), 15000);
      out.heads = await js(`return [...document.querySelectorAll('.opt-group-h')].map(g => g.textContent)`);
      out.switch = await js(`return !!${field("Send programs' LLM calls through Wbridge")}`);
      out.warn = await c.until(() => js(`const t = [...document.querySelectorAll('[data-line="wbridge"] .state-line')].map(l => l.textContent); return t.some(x => x.includes('calls fail')) ? t : null`), 15000);
      out.keyField = await read(`[...document.querySelectorAll('.wb .field-label, .field-label')].find(l => l.textContent.startsWith('Wbridge key') && l.textContent.includes('Not saved'))`);
    }
  }
} finally {
  await c.close();
}
console.log(JSON.stringify(out));
