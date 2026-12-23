// Data the page state doesn't carry (the model server's engines, the call log, a plugin's page): fetched now, then again every
// few seconds while `el` is on screen; stops by itself once the pane is redrawn, or when fill returns false (a job
// that has ended). fill(data) updates el in place; a failure shows its message through fail(message) and is tried again.
export function live(el, fetch, fill, fail, every = 3000) {
  let timer, busy = false;
  const once = async () => {
    if (!el.isConnected && timer) return clearInterval(timer);
    if (busy || document.hidden) return;  // never two at once (a slow the model server), and nothing while the window is hidden
    busy = true;
    try {
      const data = await fetch();
      if (el.isConnected && fill(data) === false) clearInterval(timer);
    } catch (e) { if (el.isConnected) fail?.(e.message); }
    busy = false;
  };
  queueMicrotask(once);
  timer = setInterval(once, every);
  return el;
}

// A read that may also be asked for outside the poll (after a save): an answer older than one already shown is dropped.
export function newest(ask, fill, fail) {
  let asked = 0, shown = 0;
  const show = (n, how, what) => { if (n > shown) { shown = n; how(what); } };
  return () => {
    const n = ++asked;
    return ask().then((data) => show(n, fill, data), (e) => show(n, fail, e.message)).catch((e) => fail(e.message));
  };
}
