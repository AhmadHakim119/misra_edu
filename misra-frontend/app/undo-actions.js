/* Undo window for hard-to-reverse actions. Nothing is sent to the server until the window closes,
   so "Undo" is a real undo (no request was made), not a second request that may fail. */
(function (root) {
  'use strict';
  const pending = new Map();
  let region = null, counter = 0;

  function host() {
    if (region && region.isConnected) return region;
    region = document.createElement('div');
    region.id = 'undo-region';
    region.className = 'undo-region';
    region.setAttribute('role', 'status');
    region.setAttribute('aria-live', 'polite');
    document.body.append(region);
    return region;
  }

  /* defer({key, message, run, delayMs, onSettled}) -> {commit, undo}
     key: one pending action per key (a second click on the same control is ignored).
     run: async function sent when the window closes or the person chooses "Do it now". */
  function defer({key, message, run, delayMs = 8000, onUndo, onSettled}) {
    const id = key || `undo-${++counter}`;
    if (pending.has(id)) return pending.get(id).handle;
    const toast = document.createElement('div');
    toast.className = 'undo-toast';
    toast.innerHTML = '<span class="undo-message"></span><span class="undo-actions"><button type="button" data-undo>Undo</button><button type="button" data-now>Do it now</button></span><span class="undo-bar" aria-hidden="true"></span>';
    toast.querySelector('.undo-message').textContent = message;
    toast.style.setProperty('--undo-ms', `${delayMs}ms`);
    host().append(toast);
    let settled = false, timer = setTimeout(() => commit(), delayMs);
    const finish = () => { settled = true; clearTimeout(timer); pending.delete(id); toast.remove(); onSettled?.(); };
    async function commit() {
      if (settled) return;
      finish();
      await run();
    }
    function undo() {
      if (settled) return;
      finish();
      onUndo?.();
    }
    toast.querySelector('[data-undo]').addEventListener('click', undo);
    toast.querySelector('[data-now]').addEventListener('click', commit);
    toast.addEventListener('keydown', event => { if (event.key === 'Escape') undo(); });
    const handle = {commit, undo};
    pending.set(id, {handle});
    toast.querySelector('[data-undo]').focus({preventScroll: true});
    return handle;
  }

  const hasPending = () => pending.size > 0;
  const has = key => pending.has(key);
  root.MisraUndo = {defer, hasPending, has};
  if (typeof module !== 'undefined') module.exports = root.MisraUndo;
})(typeof window !== 'undefined' ? window : globalThis);
