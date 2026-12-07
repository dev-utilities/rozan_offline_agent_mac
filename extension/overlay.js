// Rozan overlay: injected by background.js into tabs of Rozan's own tab group while a run is going.
// Shows a Stop bar (also Esc), and an animated cursor that moves to each target before Rozan acts.
// Runs in the extension's isolated world; the page cannot call these functions. Everything lives in a
// closed shadow root, and the cursor layer ignores the mouse so it never blocks or hides what it points at.
'use strict';
(() => {
  if (window.__rozan) return;
  const host = document.createElement('rozan-overlay');
  host.style.cssText = 'all:initial;position:fixed;inset:0;z-index:2147483647;pointer-events:none;';
  const root = host.attachShadow({ mode: 'closed' });
  root.innerHTML = `
<style>
  :host { all: initial; }
  .bar { position: fixed; left: 50%; bottom: 18px; transform: translateX(-50%); display: none; align-items: center;
         gap: 10px; padding: 8px 10px 8px 14px; border-radius: 999px; background: #1f1e1d; color: #f5f4ef;
         font: 500 13px/1.2 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         box-shadow: 0 6px 24px rgba(0,0,0,.28); pointer-events: auto; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: #e8833a; animation: pulse 1.2s infinite; }
  @keyframes pulse { 50% { opacity: .35; } }
  button { all: unset; cursor: pointer; padding: 5px 12px; border-radius: 999px; background: #c2410c; color: #fff;
           font: 600 12px/1 -apple-system, BlinkMacSystemFont, sans-serif; }
  button:hover { background: #9a3412; }
  kbd { font: 11px ui-monospace, monospace; opacity: .7; }
  .edge { position: fixed; inset: 0; display: none; box-shadow: inset 0 0 0 3px rgba(232,131,58,.55); }
  .cursor { position: fixed; left: 0; top: 0; width: 22px; height: 22px; display: none;
            transition: transform .45s cubic-bezier(.3,.7,.2,1); will-change: transform; }
  .cursor svg { filter: drop-shadow(0 1px 2px rgba(0,0,0,.35)); }
  .ring { position: fixed; display: none; border: 2px solid #e8833a; border-radius: 6px;
          background: rgba(232,131,58,.12); transition: all .25s ease; }
  .label { position: fixed; display: none; max-width: 320px; padding: 4px 8px; border-radius: 6px; background: #e8833a;
           color: #fff; font: 600 12px/1.3 -apple-system, BlinkMacSystemFont, sans-serif; white-space: nowrap;
           overflow: hidden; text-overflow: ellipsis; }
  .scan { position: fixed; left: 0; right: 0; height: 90px; display: none; pointer-events: none;
          background: linear-gradient(180deg, rgba(232,131,58,0), rgba(232,131,58,.16), rgba(232,131,58,0));
          animation: scan 1.6s ease-in-out infinite; }
  @keyframes scan { 0% { top: 0; } 50% { top: calc(100% - 90px); } 100% { top: 0; } }
  .cursor.press svg { transform: scale(.85); transition: transform .1s; }
</style>
<div class="edge"></div>
<div class="ring"></div>
<div class="cursor"><svg width="22" height="22" viewBox="0 0 22 22"><path d="M3 2 L3 18 L7.5 13.8 L10.6 20.4 L13.4 19.1 L10.4 12.6 L16.6 12.4 Z"
  fill="#e8833a" stroke="#fff" stroke-width="1.5" stroke-linejoin="round"/></svg></div>
<div class="label"></div>
<div class="scan"></div>
<div class="bar"><span class="dot"></span><span>Rozan is working</span><kbd>Esc</kbd><button type="button">Stop</button></div>`;
  const $ = (s) => root.querySelector(s);
  const bar = $('.bar'), edge = $('.edge'), cursor = $('.cursor'), ring = $('.ring'), label = $('.label'), scan = $('.scan');
  let active = false;
  let pos = null;

  const attach = () => { if (!host.isConnected) (document.documentElement || document).appendChild(host); };
  const stop = (how) => {
    if (!active) return;
    chrome.runtime.sendMessage({ rozan: 'stop', how }).catch(() => {});
    api.hide();
  };
  // Only real input from the owner counts: a page cannot press Stop by dispatching fake events.
  $('button').addEventListener('click', (e) => { if (e.isTrusted) stop('button'); });
  window.addEventListener('keydown', (e) => {
    if (active && e.isTrusted && e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); stop('esc'); }
  }, true);

  const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));

  // While Rozan controls this tab, its favicon becomes Rozan's mark (an orange cursor), so the tab strip
  // shows which tab is being driven. Pages like Gmail change their own icon, so it is re-applied; the
  // page's own icons come back when the run ends.
  const MARK = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    + '<circle cx="16" cy="16" r="15" fill="#e8833a"/><path d="M11 7 L11 24 L15.2 20.2 L18 26 L20.6 24.8 L17.8 19 L23.4 18.8 Z"'
    + ' fill="#fff" stroke="#fff" stroke-width="1" stroke-linejoin="round"/></svg>');
  let markTimer = null;
  const ownIcon = () => document.querySelector('link[data-rozan-mark]');
  const applyMark = () => {
    const head = document.head || document.documentElement;
    if (!head) return;
    for (const l of document.querySelectorAll('link[rel~="icon"]:not([data-rozan-mark])')) {
      if (!l.dataset.rozanRel) { l.dataset.rozanRel = l.rel; l.rel = 'rozan-hidden-icon'; }
    }
    let m = ownIcon();
    if (!m) { m = document.createElement('link'); m.rel = 'icon'; m.dataset.rozanMark = '1'; m.href = MARK; }
    if (m !== head.lastElementChild) head.appendChild(m);
  };
  const mark = (on) => {
    clearInterval(markTimer); markTimer = null;
    if (on) { applyMark(); markTimer = setInterval(applyMark, 1500); return; }
    const m = ownIcon(); if (m) m.remove();
    for (const l of document.querySelectorAll('link[data-rozan-rel]')) { l.rel = l.dataset.rozanRel; delete l.dataset.rozanRel; }
  };
  const api = {
    show() { attach(); active = true; bar.style.display = 'flex'; edge.style.display = 'block'; mark(true); return true; },
    hide() {
      active = false;
      mark(false);
      for (const el of [bar, edge, cursor, ring, label, scan]) el.style.display = 'none';
      pos = null;
      return true;
    },
    // Move the cursor to (x, y) in viewport pixels, outline `rect` and say what is about to happen.
    async point(rect, x, y, text) {
      api.show();
      ring.style.display = 'block';
      Object.assign(ring.style, { left: rect[0] - 3 + 'px', top: rect[1] - 3 + 'px', width: rect[2] + 2 + 'px', height: rect[3] + 2 + 'px' });
      label.textContent = text;              // text, never HTML
      label.style.display = 'block';
      const ly = rect[1] > 36 ? rect[1] - 30 : rect[1] + rect[3] + 8;
      Object.assign(label.style, { left: Math.max(4, Math.min(rect[0], innerWidth - 330)) + 'px', top: ly + 'px' });
      if (!pos) {                             // first move of this page: start from the bottom centre
        pos = [innerWidth / 2, innerHeight - 70];
        cursor.style.transition = 'none';
        cursor.style.transform = `translate(${pos[0]}px, ${pos[1]}px)`;
        cursor.style.display = 'block';
        cursor.getBoundingClientRect();
        cursor.style.transition = '';
      }
      cursor.style.display = 'block';
      cursor.style.transform = `translate(${x - 3}px, ${y - 2}px)`;
      pos = [x, y];
      await sleep(550);
      return true;
    },
    // A step with no single target (reading the page, listing its controls): the cursor glides over the
    // page, a soft band scans it, and the label says what is happening.
    async status(text) {
      api.show();
      ring.style.display = 'none';
      label.textContent = text;              // text, never HTML
      Object.assign(label.style, { display: 'block', left: Math.max(4, innerWidth / 2 - 80) + 'px', top: '14px' });
      scan.style.display = 'block';
      const stops = [[innerWidth * 0.3, innerHeight * 0.3], [innerWidth * 0.65, innerHeight * 0.45], [innerWidth * 0.4, innerHeight * 0.6]];
      if (!pos) { pos = [innerWidth / 2, innerHeight - 70]; cursor.style.transition = 'none';
        cursor.style.transform = `translate(${pos[0]}px, ${pos[1]}px)`; cursor.getBoundingClientRect(); cursor.style.transition = ''; }
      cursor.style.display = 'block';
      for (const [x, y] of stops) { cursor.style.transform = `translate(${x}px, ${y}px)`; pos = [x, y]; await sleep(380); }
      return true;
    },
    async press() { cursor.classList.add('press'); await sleep(120); cursor.classList.remove('press'); return true; },
    done() { ring.style.display = 'none'; label.style.display = 'none'; scan.style.display = 'none'; return true; },
    // Hidden for a moment so a screenshot shows the page, not the overlay.
    async conceal(on) { host.style.visibility = on ? 'hidden' : 'visible'; if (on) await sleep(60); return true; },
  };
  window.__rozan = api;
})();
