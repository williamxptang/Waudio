// Read aloud in a site's choices (popup → Read aloud: voice, persona, mood, speed): what reader/reader.js (a page's
// paragraphs) and background.js (a picture's or a PDF's text) both send to the app, so each is read the same way.
// A choice the app refuses all the same is dropped and the text sent again: a voice or persona gone from the app
// means the app's own voice (the mood and speed kept); a mood gone or not for the voice's age, or a pace refused,
// means without it. Before sending: a mood the app no longer lists, or gives only to voices of other ages (its
// mood_ages), isn't sent, nor a pace to an app that doesn't take one (the popup shows "No mood" / no Speed menu then too).
// Loaded as a content script before reader.js, and by background.js; it sets globalThis.WaSpeak.
(() => {
  if (globalThis.WaSpeak) return;
  const MAX_PARTS = 2000, MAX_CHARS = 200000;  // what the app takes in one reading (docs/API.md)

  const pause = text => (/[.!?:;。！？：；]$/.test(text) ? text : text + (/[㐀-鿿]/.test(text) ? '。' : '.'));
  // blocks ({kind: 'heading' | 'para', text}) -> the app's parts in this choice: "" voice = the app's own, persona ""
  // = the voice's own and "-" = none, mood "" = none, pace null = Normal
  function toParts(list, s) {
    return list.map(b => {
      const p = { text: b.kind === 'heading' ? pause(b.text) : b.text };  // a heading ends in a pause
      if (s.voice) p.voice = s.voice;
      if (s.persona === '-') p.persona = '';
      else if (s.persona) p.persona = s.persona;
      if (s.mood) p.mood = s.mood;
      if (s.pace) p.pace = s.pace;
      return p;
    });
  }

  // as many blocks as one reading takes (the rest is left, and the caller says so)
  function fit(list) {
    let chars = 0, n = 0;
    while (n < list.length && n < MAX_PARTS && chars + list[n].text.length + 1 <= MAX_CHARS) chars += list[n++].text.length + 1;
    return list.slice(0, n);
  }

  // whether the app gives this mood to the voice's age: its mood_ages (none: every age, an app from before ages); the
  // voice's age from the app's tags ("" = the app's own voice; no age: the app's default_age, "Adult" before it said)
  async function moodSuits(wa, takes, choice) {
    const ages = takes?.mood_ages?.[choice.mood];
    if (!Array.isArray(ages)) return true;
    const v = await wa({ cmd: 'voices' });
    const age = v?.tags?.[choice.voice || v?.voice || '']?.age || takes.default_age || 'Adult';
    return ages.includes(age);
  }

  // send blocks to be read in site choice s; wa(req) asks the app, notice(text) tells the reader what was dropped.
  // -> the app's answer to the reading ({ok, id} or {ok: false, error}; null: no answer)
  async function send(list, s, wa, notice) {
    const takes = await wa({ cmd: 'personas' });
    let choice = { ...s };
    if (!(takes?.ok && (takes.moods || []).includes(choice.mood))) choice.mood = '';
    if (choice.mood && !(await moodSuits(wa, takes, choice))) choice.mood = '';
    if (!(takes?.ok && takes.pace === true)) choice.pace = null;
    let r = await wa({ cmd: 'read', parts: toParts(list, choice) });
    for (let tries = 0; tries < 3 && r && !r.ok; tries++) {
      const why = r.error || '';
      if (/no such (voice|persona)/.test(why) && (choice.voice || choice.persona)) {  // the mood and speed are kept
        choice = { ...choice, voice: '', persona: '' }; notice(`${why}: reading with the app's own voice`);
      }
      else if (/no such mood|mood not for this age/.test(why) && choice.mood) { choice = { ...choice, mood: '' }; notice(`${why}: reading without a mood`); }
      else if (/bad pace/.test(why) && choice.pace) { choice = { ...choice, pace: null }; notice(`${why}: reading at Normal speed`); }
      else break;
      r = await wa({ cmd: 'read', parts: toParts(list, choice) });
    }
    return r;
  }

  // text read from a picture or a PDF -> paragraphs: blank lines part them; a paragraph's line breaks are joined (with a
  // space, none between two CJK characters); a hyphen that broke a word at a line's end goes
  const CJK = /[㐀-鿿぀-ヿ가-힯]/;
  function paragraphs(text) {
    return String(text || '').split(/\n[ \t]*\n/).map(p => p.split(/\n/).map(l => l.trim()).filter(Boolean)
      .reduce((a, l) => (!a ? l : /\w-$/.test(a) && /^[a-z]/.test(l) ? a.slice(0, -1) + l
        : CJK.test(a.slice(-1)) && CJK.test(l[0]) ? a + l : a + ' ' + l), ''))
      .filter(Boolean).map(t => ({ kind: 'para', text: t }));
  }

  globalThis.WaSpeak = { MAX_PARTS, MAX_CHARS, toParts, fit, send, paragraphs };
})();
