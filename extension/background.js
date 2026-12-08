// Rozan Bridge. Connects to the agent on this Mac through Chrome native messaging and runs
// a small, fixed set of commands. Nothing here talks to the internet.
'use strict';

const HOST = 'com.personal_agent.bridge';
let port = null;

function connect() {
  if (port) return;
  try {
    port = chrome.runtime.connectNative(HOST);
  } catch (e) {
    port = null;
    return;
  }
  port.onMessage.addListener(onMessage);
  // Reading lastError marks it handled; otherwise Chrome lists "Native host has exited" under Errors every time
  // Rozan is closed or restarts. The alarm below simply tries again later.
  port.onDisconnect.addListener(() => { void chrome.runtime.lastError; port = null; });
  identity().then((who) => port && port.postMessage(who)).catch(() => {});
}

// Each browser profile running this extension has its own instance id, so the agent can tell
// "work Chrome" from "personal Chrome" or Brave. Kept in this profile's extension storage.
async function identity() {
  let { instanceId } = await chrome.storage.local.get('instanceId');
  if (!instanceId) {
    instanceId = crypto.randomUUID();
    await chrome.storage.local.set({ instanceId });
  }
  const brands = (navigator.userAgentData && navigator.userAgentData.brands) || [];
  const known = ['Microsoft Edge', 'Brave', 'Opera', 'Vivaldi', 'Arc', 'Google Chrome', 'Chromium'];
  const brand = known.find((k) => brands.some((b) => b.brand === k)) || 'Chromium browser';
  let incognito = false;
  try { incognito = await chrome.extension.isAllowedIncognitoAccess(); } catch (e) { /* older API */ }
  return { hello: chrome.runtime.getManifest().version, instance: instanceId, browser: brand, incognito };
}

chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
chrome.alarms.create('reconnect', { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((a) => { if (a.name === 'reconnect') connect(); });
connect();

async function onMessage(msg) {
  if (msg && typeof msg.event === 'string' && typeof msg.id === 'undefined') return onAgentEvent(msg);
  if (!msg || typeof msg.id === 'undefined') return;
  const handler = HANDLERS[msg.cmd];
  try {
    if (!handler) throw new Error('unknown command ' + msg.cmd);
    const result = await handler(msg.args || {});
    port && port.postMessage({ id: msg.id, ok: true, result });
  } catch (e) {
    port && port.postMessage({ id: msg.id, ok: false, error: String((e && e.message) || e) });
  }
}

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tab) throw new Error('no active Chrome tab');
  return tab;
}

function waitLoaded(tabId, timeoutMs = 20000) {
  return new Promise((resolve) => {
    const done = () => { chrome.tabs.onUpdated.removeListener(listener); clearTimeout(t); resolve(); };
    const listener = (id, info) => { if (id === tabId && info.status === 'complete') done(); };
    const t = setTimeout(done, timeoutMs);
    chrome.tabs.onUpdated.addListener(listener);
  });
}

// ---- Rozan's tab group ----------------------------------------------------------------------------
// Tabs Rozan opens go into a "Rozan" tab group. Clicking and typing happen only in tabs of that group; the
// owner can hand Rozan a tab by dragging it into the group, and take it back by dragging it out.
const GROUP_TITLE = 'Rozan';
const GROUP_COLOR = 'orange';
const NOT_IN_GROUP = 'Rozan only clicks and types in tabs of its own "Rozan" tab group. Open the page through ' +
  'Rozan, or drag this tab into the Rozan group first.';

async function addToGroup(tab) {
  const [g] = await chrome.tabGroups.query({ title: GROUP_TITLE, windowId: tab.windowId });
  if (g) {
    await chrome.tabs.group({ tabIds: [tab.id], groupId: g.id });
    if (g.collapsed) await chrome.tabGroups.update(g.id, { collapsed: false });
    return g.id;
  }
  const id = await chrome.tabs.group({ tabIds: [tab.id], createProperties: { windowId: tab.windowId } });
  await chrome.tabGroups.update(id, { title: GROUP_TITLE, color: GROUP_COLOR, collapsed: false });
  return id;
}

async function inRozanGroup(tab) {
  if (!tab || typeof tab.groupId !== 'number' || tab.groupId < 0) return false;
  try { return (await chrome.tabGroups.get(tab.groupId)).title === GROUP_TITLE; } catch (e) { return false; }
}

async function rozanTabs() {
  const groups = await chrome.tabGroups.query({ title: GROUP_TITLE });
  const tabs = [];
  for (const g of groups) tabs.push(...(await chrome.tabs.query({ groupId: g.id })));
  return tabs;
}

// The tab Rozan may act in: the active tab, and only if it is in Rozan's group.
async function actTab() {
  const tab = await activeTab();
  if (!(await inRozanGroup(tab))) throw new Error(NOT_IN_GROUP);
  return tab;
}

// ---- run state and the Stop overlay -------------------------------------------------------------------
// The agent says when a run starts and ends. While one runs, Rozan's tabs show a Stop bar (and Esc stops).
async function running() {
  try { return !!(await chrome.storage.session.get('running')).running; } catch (e) { return false; }
}

// Calls a function of overlay.js in a tab. The overlay is cosmetic: a failure never blocks an action.
async function overlay(tabId, fn, args = []) {
  try {
    await chrome.scripting.executeScript({ target: { tabId }, files: ['overlay.js'] });
    const [r] = await chrome.scripting.executeScript({
      target: { tabId }, args: [fn, args],
      func: (f, a) => (window.__rozan && window.__rozan[f] ? window.__rozan[f](...a) : null),
    });
    return r ? r.result : null;
  } catch (e) {
    return null;
  }
}

// The overlay (Stop bar, Rozan's tab icon, cursor) is shown only on the tab Rozan is working in right now.
async function workTab() {
  try { return (await chrome.storage.session.get('workTab')).workTab || null; } catch (e) { return null; }
}
async function workOn(tab) {
  if (!tab || !(await running())) return;
  const prev = await workTab();
  if (prev && prev !== tab.id) await overlay(prev, 'hide');
  await chrome.storage.session.set({ workTab: tab.id });
  await overlay(tab.id, 'show');
}

async function onAgentEvent(msg) {
  if (msg.event === 'update') return selfUpdate(String(msg.version || ''));
  if (msg.event !== 'run') return;
  const on = !!msg.active;
  await chrome.storage.session.set({ running: on, workTab: null });
  if (!on) {
    for (const t of await rozanTabs()) await overlay(t.id, 'hide');
    await releaseAll();
  }
}

// Rozan ships a newer version of this extension: reload from disk to pick it up. Not mid-run, and only
// once per version, so a copy loaded from another folder cannot loop.
async function selfUpdate(version) {
  if (!version || version === chrome.runtime.getManifest().version || (await running())) return;
  const { reloadedFor } = await chrome.storage.local.get('reloadedFor');
  if (reloadedFor === version) return;
  await chrome.storage.local.set({ reloadedFor: version });
  chrome.runtime.reload();
}

// A page reload or navigation wipes the overlay; put it back while a run is going.
chrome.tabs.onUpdated.addListener(async (tabId, info, tab) => {
  if (info.status === 'complete' && (await running()) && tabId === (await workTab())) overlay(tabId, 'show');
});

// Stop / Esc in a Rozan tab. Accepted only from this extension's own overlay in a Rozan tab.
chrome.runtime.onMessage.addListener((m, sender) => {
  if (sender.id !== chrome.runtime.id || !sender.tab || !m || m.rozan !== 'stop') return;
  (async () => {
    if (!(await inRozanGroup(sender.tab)) || !(await running())) return;
    if (port) port.postMessage({ event: 'stop', how: m.how === 'esc' ? 'esc' : 'button' });
    for (const t of await rozanTabs()) overlay(t.id, 'hide');
    await releaseAll();
  })();
});

// ---- real input through the Chrome DevTools Protocol --------------------------------------------------
// Many sites (Gmail among them) ignore synthetic DOM events, so clicks and typing go through
// chrome.debugger as real mouse and keyboard input. Chrome shows its "started debugging this browser" bar
// while Rozan is attached; Rozan attaches only to tabs of its own group and detaches when the run ends.
// If attaching fails (DevTools already open on the tab, a page Chrome protects), it falls back to DOM events.
const attached = new Set();
chrome.debugger.onDetach.addListener((src) => { if (src.tabId) attached.delete(src.tabId); });

async function cdp(tabId, method, params = {}) {
  if (!attached.has(tabId)) {
    await chrome.debugger.attach({ tabId }, '1.3');
    attached.add(tabId);
  }
  return chrome.debugger.sendCommand({ tabId }, method, params);
}

async function realClick(tabId, x, y) {
  const at = { x, y };
  await cdp(tabId, 'Input.dispatchMouseEvent', { type: 'mouseMoved', ...at });
  await cdp(tabId, 'Input.dispatchMouseEvent', { type: 'mousePressed', ...at, button: 'left', buttons: 1, clickCount: 1 });
  await cdp(tabId, 'Input.dispatchMouseEvent', { type: 'mouseReleased', ...at, button: 'left', buttons: 0, clickCount: 1 });
}

async function realKey(tabId, key, code, keyCode, text) {
  const k = { key, code, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode };
  await cdp(tabId, 'Input.dispatchKeyEvent', { type: text ? 'keyDown' : 'rawKeyDown', ...k, ...(text ? { text, unmodifiedText: text } : {}) });
  await cdp(tabId, 'Input.dispatchKeyEvent', { type: 'keyUp', ...k });
}

async function releaseAll() {
  for (const tabId of Array.from(attached)) {
    attached.delete(tabId);
    try { await chrome.debugger.detach({ tabId }); } catch (e) { /* already gone */ }
  }
}

async function inPage(func, args = [], tab = null) {
  tab = tab || await activeTab();
  const [res] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func, args });
  if (res && res.result && res.result.__error) throw new Error(res.result.__error);
  return res ? res.result : null;
}

// ---- functions injected into the page (must be self-contained) ----------------------------------
function pageRead(maxChars) {
  return { title: document.title, url: location.href, text: (document.body ? document.body.innerText : '').slice(0, maxChars) };
}

// Scroll through the page's main scrolling area (the window, or the biggest scrolling panel, as in Gmail),
// so the owner sees it reviewed and lazily loaded rows appear; then back to the top. Capped at ~6 s.
async function pageScrollThrough() {
  const pause = (ms) => new Promise((ok) => setTimeout(ok, ms));
  const scrolls = (el) => { const st = getComputedStyle(el); return /(auto|scroll)/.test(st.overflowY) && el.scrollHeight > el.clientHeight + 40; };
  let box = document.scrollingElement;
  let best = box && box.scrollHeight > box.clientHeight + 40 ? box.clientHeight : 0;
  for (const el of document.querySelectorAll('div,main,section')) {
    if (el.clientHeight > best && el.clientHeight > 200 && scrolls(el)) { box = el; best = el.clientHeight; }
  }
  if (!box || !best) return { scrolled: 0 };
  let steps = 0;
  while (steps < 20 && box.scrollTop + box.clientHeight < box.scrollHeight - 4) {
    box.scrollBy({ top: Math.round(box.clientHeight * 0.8), behavior: 'smooth' });
    await pause(300);
    steps += 1;
  }
  await pause(200);
  box.scrollTo({ top: 0, behavior: 'smooth' });
  await pause(300);
  return { scrolled: steps };
}

// Gmail list view. `emails`: the owner's picks as "sender | subject | preview" labels (or bare subjects).
// what = 'plan'  -> which rows on this page they are ({count, all}); nothing is aimed
//        'row'   -> aim at the checkbox of the n-th picked row (n = 0 needs nothing selected yet)
//        'all'   -> aim at Gmail's select-all checkbox (only when every row on the page was picked)
//        'delete'-> aim at the toolbar Delete, only if exactly the picked rows are selected
// Gmail's rows are not buttons, so the generic resolver cannot reach them. Sets window.__rozanTarget.
function pageGmailPick(emails, what, n) {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const strip = (s) => norm(s).replace(/(\.\.\.|…)$/, '').trim();
  const visible = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  if (!/^https:\/\/mail\.google\.com\//.test(location.href)) return { __error: 'this tab is not Gmail' };
  const rows = Array.from(document.querySelectorAll('tr.zA')).filter(visible);
  const subj = (row) => { const b = row.querySelector('.bog'); return b ? b.innerText : ''; };
  const snip = (row) => { const b = row.querySelector('.y2'); return b ? b.innerText.replace(/^\s*-\s*/, '') : ''; };
  const from = (row) => { const b = row.querySelector('[email]'); return b ? (b.getAttribute('name') || '') + ' ' + b.getAttribute('email') : ''; };
  const when = (row) => { const b = row.querySelector('td.xW span, .xW span'); return b ? b.innerText : ''; };
  const hasWord = (text, word) => { const t = norm(text), w = norm(word);
    return !!w && new RegExp('(^|[^a-z0-9])' + w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '($|[^a-z0-9])').test(t); };
  const sameSubj = (s, want) => { const a = norm(s), w = strip(want); return !!w && (a === norm(want) || (w.length >= 8 && a.startsWith(w))); };
  const boxOf = (row) => row.querySelector('[role=checkbox]');
  const isChecked = (row) => { const b = boxOf(row); return !!b && b.getAttribute('aria-checked') === 'true'; };
  const wants = (emails || []).map((e) => {
    const p = String(e || '').split(' | ');
    return p.length >= 3 ? { sender: p[0], subject: p[1], preview: p.slice(2).join(' | ') } : { sender: '', subject: p.join(' | '), preview: '' };
  }).filter((w) => strip(w.subject));
  if (!wants.length) return { __error: 'no email given' };
  // Match each pick to one row: by subject, then preview, then sender to tell apart rows with the same subject.
  const used = new Set();
  const picked = [];
  for (const w of wants) {
    let c = rows.map((r, i) => i).filter((i) => !used.has(i) && sameSubj(subj(rows[i]), w.subject));
    if (!c.length) return { __error: 'no email with the subject "' + w.subject + '" is on this page' };
    const narrow = (test) => { const k = c.filter(test); if (k.length) c = k; };
    const pv = norm(w.preview).slice(0, 25);
    if (c.length > 1 && pv) narrow((i) => norm(snip(rows[i])).includes(pv));
    if (c.length > 1 && norm(w.sender) && w.sender !== '-') narrow((i) => norm(from(rows[i])).includes(norm(w.sender)));
    // Same subject and sender: the date Gmail shows on the row (e.g. "Dec 7") tells them apart.
    if (c.length > 1) narrow((i) => hasWord(w.preview + ' ' + w.subject, when(rows[i])));
    if (c.length > 1) {
      // Still several: fine only if the owner picked every email with this subject on the page.
      const asked = wants.filter((x) => sameSubj(x.subject, w.subject) || sameSubj(w.subject, x.subject)).length;
      const there = rows.filter((r) => sameSubj(subj(r), w.subject)).length;
      if (asked < there) return { __error: 'several emails are titled "' + w.subject + '"; could not tell which one was picked' };
    }
    used.add(c[0]);
    picked.push(c[0]);
  }
  const aim = (el, label) => {
    window.__rozanTarget = el;
    el.scrollIntoView({ block: 'nearest' });
    const r = el.getBoundingClientRect();
    return { label, rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)], page: location.href };
  };
  const all = picked.length > 1 && picked.length === rows.length;
  if (what === 'plan') return { count: picked.length, all, rows: rows.length };
  if (what === 'row' || what === 'all') {
    if (!n && rows.some(isChecked)) return { __error: rows.filter(isChecked).length + ' email(s) are already selected in Gmail; clear the selection first' };
    if (what === 'all') {
      if (!all) return { __error: 'not every email on this page was picked' };
      const tb = document.querySelector('[gh="mtb"]');
      const box = tb && Array.from(tb.querySelectorAll('[role=checkbox]')).find(visible);
      if (!box) return { __error: "Gmail's select-all checkbox is not visible" };
      return aim(box, 'all ' + rows.length + ' emails');
    }
    const row = rows[picked[n || 0]];
    if (!row) return { __error: 'no such pick' };
    const box = boxOf(row);
    if (!box) return { __error: 'that email row has no checkbox' };
    return aim(box, subj(row));
  }
  if (what === 'delete') {
    // Only ever delete exactly the emails that were picked.
    const checked = rows.map((r, i) => i).filter((i) => isChecked(rows[i]));
    const want = new Set(picked);
    if (checked.length !== want.size || checked.some((i) => !want.has(i))) {
      return { __error: 'expected exactly the ' + want.size + ' picked email(s) to be selected, found ' + checked.length + ' selected' };
    }
    const btn = Array.from(document.querySelectorAll('[role=button][aria-label="Delete"],[role=button][data-tooltip="Delete"]'))
      .filter((b) => visible(b) && !b.closest('tr.zA'))[0];
    if (!btn) return { __error: 'Gmail\'s Delete button is not visible' };
    return aim(btn, 'Delete');
  }
  return { __error: 'unknown step' };
}

// Find a visible control by its label: aria-label, tooltip, placeholder, title, or visible text.
// Keeps the match (in the extension's isolated world, out of the page's reach) so a later click/type acts
// on exactly what was checked.
function pageResolve(target, kind, index, ref, refName) {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const want = norm(target);
  const sel = kind === 'field'
    ? 'input:not([type=hidden]),textarea,[contenteditable=""],[contenteditable=true],[role=textbox],[role=combobox]'
    : 'a,button,input[type=submit],input[type=button],input[type=checkbox],[role=button],[role=link],[role=checkbox],[role=menuitem],[role=tab],[role=option],[aria-label],[data-tooltip]';
  const labelOf = (el) => {
    const lab = el.id ? document.querySelector('label[for="' + CSS.escape(el.id) + '"]') : null;
    return el.getAttribute('aria-label') || el.getAttribute('data-tooltip') || el.getAttribute('placeholder') ||
      (lab && lab.innerText) || el.getAttribute('title') || el.getAttribute('name') ||
      (kind === 'field' ? '' : el.innerText) || el.value || '';
  };
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
  };
  window.__rozanTarget = null;
  if (ref) {
    // An element from browser.snapshot, picked by the owner. It must still be there, visible, and still
    // carry the name it had when the owner picked it.
    const el = window.__rozanRefs && window.__rozanRefs.get(ref);
    if (!el || !el.isConnected || !visible(el)) return { __error: 'element ' + ref + ' is no longer on the page; take a new snapshot' };
    const now = window.__rozanNameOf(el);
    if (refName !== null && refName !== undefined && norm(now) !== norm(refName)) {
      return { __error: 'element ' + ref + ' changed since the snapshot; take a new snapshot' };
    }
    window.__rozanTarget = el;
    const r = el.getBoundingClientRect();
    return { ref, tag: el.tagName.toLowerCase(), role: el.getAttribute('role') || '', label: now.slice(0, 120),
      href: el.href || el.closest('a')?.href || '', matches: 1,
      rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)], page: location.href };
  }
  const all = Array.from(document.querySelectorAll(sel)).filter(visible);
  let matches = all.filter((el) => norm(labelOf(el)) === want);
  if (!matches.length) matches = all.filter((el) => norm(labelOf(el)).startsWith(want));
  // keep the innermost element when a container and its child share a label
  matches = matches.filter((el) => !matches.some((o) => o !== el && el.contains(o)));
  if (!matches.length) return { __error: 'no visible ' + (kind === 'field' ? 'field' : 'control') + ' labelled "' + target + '"' };
  if (matches.length > 1 && (index === null || index === undefined)) {
    return { __error: matches.length + ' controls are labelled "' + target + '"; the plan must say which one (index)' };
  }
  const el = matches[index || 0];
  if (!el) return { __error: 'index ' + index + ' is out of range (' + matches.length + ' matches)' };
  window.__rozanTarget = el;
  const r = el.getBoundingClientRect();
  return {
    tag: el.tagName.toLowerCase(), role: el.getAttribute('role') || '', label: labelOf(el).slice(0, 120),
    href: el.href || el.closest('a')?.href || '', matches: matches.length,
    rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
    page: location.href,
  };
}

// Lists visible controls by kind, using the same labels pageResolve matches on.
function pageControls(limit) {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
  };
  const labelOf = (el, field) => {
    const lab = el.id ? document.querySelector('label[for="' + CSS.escape(el.id) + '"]') : null;
    return norm(el.getAttribute('aria-label') || el.getAttribute('data-tooltip') || el.getAttribute('placeholder') ||
      (lab && lab.innerText) || el.getAttribute('title') || el.getAttribute('name') || (field ? '' : el.innerText) || el.value || '');
  };
  const kinds = {
    checkboxes: 'input[type=checkbox],[role=checkbox]',
    fields: 'input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button]),textarea,[contenteditable=""],[contenteditable=true],[role=textbox],[role=combobox]',
    buttons: 'button,input[type=submit],input[type=button],[role=button],[role=menuitem],[role=tab]',
    links: 'a[href],[role=link]',
  };
  const out = {};
  const seen = new Set();
  for (const [kind, sel] of Object.entries(kinds)) {
    const labels = [];
    for (const el of document.querySelectorAll(sel)) {
      if (seen.has(el) || !visible(el)) continue;
      seen.add(el);
      const l = labelOf(el, kind === 'fields').slice(0, 120);
      if (l && !labels.includes(l)) labels.push(l);
      if (labels.length >= limit) break;
    }
    out[kind] = labels;
  }
  out.url = location.href;
  return out;
}

// Scrolls the checked element into view and returns where Rozan would click it. Refuses when something
// else covers that point, so a page cannot slide another control under the cursor.
function pageAim(kind) {
  const el = window.__rozanTarget;
  if (!el) return { __error: 'the checked ' + kind + ' is gone; nothing done' };
  el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
  const rects = Array.from(el.getClientRects()).filter((r) => r.width > 0 && r.height > 0);
  const r = rects[0] || el.getBoundingClientRect();
  const x = Math.round(r.left + Math.min(r.width / 2, Math.max(4, r.width - 4)));
  const y = Math.round(r.top + r.height / 2);
  const within = (a, b) => { for (let n = b; n; n = n.parentNode || n.host) if (n === a) return true; return false; };
  let hit = document.elementFromPoint(x, y);
  while (hit && hit.shadowRoot) {
    const inner = hit.shadowRoot.elementFromPoint(x, y);
    if (!inner || inner === hit) break;
    hit = inner;
  }
  const ok = hit && (within(el, hit) || within(hit, el) && getComputedStyle(el).pointerEvents === 'none' ||
                     (hit.closest && hit.closest('label') && hit.closest('label').control === el));
  if (!ok) return { __error: 'the ' + kind + ' is covered by something else on the page; nothing done' };
  return { x, y, rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)] };
}

// Structured page read: the visible interactive elements, each with a ref ("e12") that stays with the element
// for the life of the page, so a later click acts on exactly the element the owner picked. Names are
// UNTRUSTED page text. The ref -> element map lives in the extension's isolated world, out of the page's
// reach; resolve also re-checks the element's name, and every click/type is still approved.
function pageSnapshot(limit) {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
  };
  const ROLE_OF = { A: 'link', BUTTON: 'button', SELECT: 'combobox', TEXTAREA: 'textbox', SUMMARY: 'button' };
  const roleOf = (el) => {
    const r = el.getAttribute('role');
    if (r) return r;
    if (el.tagName === 'INPUT') {
      const t = (el.type || 'text').toLowerCase();
      return { checkbox: 'checkbox', radio: 'radio', submit: 'button', button: 'button', reset: 'button',
               range: 'slider', search: 'searchbox' }[t] || 'textbox';
    }
    if (el.isContentEditable) return 'textbox';
    return ROLE_OF[el.tagName] || 'button';
  };
  const isField = (role) => ['textbox', 'searchbox', 'combobox'].includes(role);
  const nameOf = (el, field) => {
    const by = el.getAttribute('aria-labelledby');
    const lb = by ? by.split(/\s+/).map((id) => document.getElementById(id)?.innerText || '').join(' ') : '';
    const lab = el.id ? document.querySelector('label[for="' + CSS.escape(el.id) + '"]') : el.closest('label');
    return norm(el.getAttribute('aria-label') || lb || el.getAttribute('data-tooltip') || el.getAttribute('placeholder') ||
      (lab && lab.innerText) || el.getAttribute('title') || el.getAttribute('alt') || el.getAttribute('name') ||
      (field ? '' : el.innerText) || (el.type !== 'password' ? el.value : '') || '').slice(0, 120);
  };
  const sel = 'a[href],button,input:not([type=hidden]),textarea,select,summary,[contenteditable=""],[contenteditable=true],' +
    '[role=button],[role=link],[role=checkbox],[role=radio],[role=menuitem],[role=tab],[role=option],[role=switch],' +
    '[role=textbox],[role=combobox],[role=searchbox],[tabindex]:not([tabindex="-1"])';
  window.__rozanRefSeq = window.__rozanRefSeq || 0;
  window.__rozanRefs = window.__rozanRefs || new Map();       // ref -> element
  window.__rozanRefOf = window.__rozanRefOf || new WeakMap(); // element -> ref
  window.__rozanNameOf = (el) => nameOf(el, isField(roleOf(el)));
  for (const [k, v] of window.__rozanRefs) if (!v.isConnected) window.__rozanRefs.delete(k);
  const out = [];
  for (const el of document.querySelectorAll(sel)) {
    if (out.length >= limit) break;
    if (!visible(el)) continue;
    const role = roleOf(el);
    const name = nameOf(el, isField(role));
    if (!name && !isField(role)) continue;
    let ref = window.__rozanRefOf.get(el);
    if (!ref) { ref = 'e' + (++window.__rozanRefSeq); window.__rozanRefOf.set(el, ref); window.__rozanRefs.set(ref, el); }
    const r = el.getBoundingClientRect();
    const item = { ref, role, name };
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') item.disabled = true;
    const checked = el.type === 'checkbox' || el.type === 'radio' ? el.checked : el.getAttribute('aria-checked');
    if (checked !== null && checked !== undefined) item.checked = checked === true || checked === 'true';
    if (isField(role) && el.type !== 'password') item.value = norm(el.value || (el.isContentEditable ? el.innerText : '')).slice(0, 80);
    item.in_view = r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
    out.push(item);
  }
  return { url: location.href, title: document.title, elements: out };
}

function pageClick() {
  const el = window.__rozanTarget;
  if (!el) return { __error: 'the checked control is gone; nothing clicked' };
  window.__rozanTarget = null;
  el.scrollIntoView({ block: 'center' });
  el.click();
  return { clicked: true };
}

// Focuses the checked field and selects what is in it, so real typing replaces it.
function pageFocusSelect() {
  const el = window.__rozanTarget;
  if (!el) return { __error: 'the checked field is gone; nothing typed' };
  el.focus();
  if (typeof el.select === 'function' && /^(INPUT|TEXTAREA)$/.test(el.tagName)) el.select();
  else if (el.isContentEditable) {
    const range = document.createRange();
    range.selectNodeContents(el);
    const sel = getSelection(); sel.removeAllRanges(); sel.addRange(range);
  }
  const a = document.activeElement;
  return { focused: a === el || el.contains(a), empty: !(el.value || el.innerText || '').length };
}

function pageFieldValue() {
  const el = window.__rozanTarget;
  if (!el) return null;
  return el.isContentEditable ? el.innerText : el.value;
}

function pageType(text, submit) {
  const el = window.__rozanTarget;
  if (!el) return { __error: 'the checked field is gone; nothing typed' };
  window.__rozanTarget = null;
  el.focus();
  if (el.isContentEditable) {
    document.execCommand('selectAll', false);
    document.execCommand('insertText', false, text);
  } else {
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, text);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  }
  if (submit) {
    const opts = { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true };
    el.dispatchEvent(new KeyboardEvent('keydown', opts));
    el.dispatchEvent(new KeyboardEvent('keyup', opts));
    if (el.form && el.form.requestSubmit) el.form.requestSubmit();
  }
  return { typed: text.length, submitted: !!submit };
}

const short = (s) => { s = String(s || '').replace(/\s+/g, ' ').trim(); return s.length > 40 ? s.slice(0, 39) + '…' : s; };

// A read-type step in a Rozan tab during a run: show the scanning cursor while it happens (cosmetic only;
// outside Rozan's group nothing is drawn). The overlay is hidden again before the result is returned.
async function withStatus(text, fn) {
  const tab = await activeTab();
  const mine = (await running()) && (await inRozanGroup(tab));
  if (mine) { await workOn(tab); await overlay(tab.id, 'status', [text]); }
  try { return await fn(tab); } finally { if (mine) await overlay(tab.id, 'done'); }
}

// ---- commands ---------------------------------------------------------------------------------
const HANDLERS = {
  ping: async () => ({ pong: true, ...(await identity()) }),
  open: async ({ url }) => {
    if (!/^https?:\/\//i.test(url || '')) throw new Error('only http(s) URLs');
    // Reuse Rozan's own tab for the same site (e.g. Gmail) instead of opening a new tab every run.
    const host = new URL(url).host;
    const same = (await rozanTabs()).find((t) => { try { return new URL(t.url).host === host; } catch (e) { return false; } });
    let tab;
    if (same) {
      const onlyHash = (same.url || '').split('#')[0] === url.split('#')[0];
      tab = await chrome.tabs.update(same.id, { url, active: true });
      try { await chrome.windows.update(same.windowId, { focused: true }); } catch (e) { /* ignore */ }
      if (onlyHash) await new Promise((ok) => setTimeout(ok, 1200)); else await waitLoaded(tab.id);
    } else {
      tab = await chrome.tabs.create({ url, active: true });
      await waitLoaded(tab.id);
      try { await addToGroup(tab); } catch (e) { /* groups unsupported (e.g. some Chromium forks): still open */ }
    }
    await workOn(tab);
    const t = await chrome.tabs.get(tab.id);
    return { tabId: t.id, url: t.url, title: t.title, group: await inRozanGroup(t) };
  },
  tabs: async () => {
    const mine = new Set((await rozanTabs()).map((t) => t.id));
    return (await chrome.tabs.query({})).map((t) => ({ id: t.id, url: t.url, title: t.title, active: t.active,
      incognito: t.incognito, rozan: mine.has(t.id) }));
  },
  read: async ({ maxChars }) => withStatus('Reading page…', async (tab) => {
    if ((await running()) && (await inRozanGroup(tab))) {
      try { await inPage(pageScrollThrough, [], tab); } catch (e) { /* reading still works without it */ }
    }
    return inPage(pageRead, [maxChars || 30000], tab);
  }),
  controls: async ({ limit }) => withStatus('Looking at buttons and fields…',
    (tab) => inPage(pageControls, [Math.min(limit || 80, 150)], tab)),
  resolve: async ({ target, kind, index, ref, refName }) => {
    const tab = await actTab();
    return inPage(pageResolve, [String(target || ''), kind === 'field' ? 'field' : 'control', index ?? null,
      ref ? String(ref) : null, refName ?? null], tab);
  },
  gmailPick: async ({ emails, subject, what, n }) => {
    const tab = await actTab();
    const list = Array.isArray(emails) ? emails.map(String).slice(0, 100) : [String(subject || '')];
    const step = ['plan', 'row', 'all', 'delete'].includes(what) ? what : 'row';
    return inPage(pageGmailPick, [list, step, Number.isInteger(n) ? n : 0], tab);
  },
  snapshot: async ({ limit }) => withStatus('Looking at the page…',
    (tab) => inPage(pageSnapshot, [Math.max(1, Math.min(limit || 120, 300))], tab)),
  click: async ({ label }) => {
    const tab = await actTab();
    await workOn(tab);
    const aim = await inPage(pageAim, ['control'], tab);
    await overlay(tab.id, 'point', [aim.rect, aim.x, aim.y, 'Clicking ' + short(label)]);
    const at = await inPage(pageAim, ['control'], tab);          // again: the page may have moved meanwhile
    await overlay(tab.id, 'press');
    let method = 'cdp';
    try {
      await realClick(tab.id, at.x, at.y);
      await inPage(() => { window.__rozanTarget = null; }, [], tab);
    } catch (e) {
      method = 'dom';
      await inPage(pageClick, [], tab);
    }
    await overlay(tab.id, 'done');
    await new Promise((ok) => setTimeout(ok, 800));
    return { clicked: true, method };
  },
  type: async ({ text, submit, label }) => {
    const tab = await actTab();
    await workOn(tab);
    text = String(text || '');
    const aim = await inPage(pageAim, ['field'], tab);
    await overlay(tab.id, 'point', [aim.rect, aim.x, aim.y, 'Typing in ' + short(label)]);
    const at = await inPage(pageAim, ['field'], tab);
    let method = 'cdp';
    try {
      await realClick(tab.id, at.x, at.y);
      const f = await inPage(pageFocusSelect, [], tab);
      if (!f.focused) throw new Error('field did not take focus');
      if (text) await cdp(tab.id, 'Input.insertText', { text });
      else if (!f.empty) await realKey(tab.id, 'Backspace', 'Backspace', 8);
      const now = await inPage(pageFieldValue, [], tab);
      if (text && (now === null || !String(now).includes(text))) throw new Error('text did not arrive');
      if (submit) await realKey(tab.id, 'Enter', 'Enter', 13, '\r');
      await inPage(() => { window.__rozanTarget = null; }, [], tab);
    } catch (e) {
      if (!attached.has(tab.id) || String(e.message || e).includes('did not')) {
        method = 'dom';                                    // no debugger, or the field ignored real input
        await inPage(pageType, [text, !!submit], tab);
      } else throw e;
    }
    await overlay(tab.id, 'done');
    return { typed: text.length, submitted: !!submit, method };
  },
  screenshot: async () => {
    const tab = await activeTab();
    const mine = await inRozanGroup(tab);
    if (mine) await overlay(tab.id, 'conceal', [true]);      // the page, not Rozan's cursor and Stop bar
    try {
      return { dataUrl: await chrome.tabs.captureVisibleTab(tab.windowId, { format: 'png' }), url: tab.url, title: tab.title, rozan: mine };
    } finally {
      if (mine) await overlay(tab.id, 'conceal', [false]);
    }
  },
};
