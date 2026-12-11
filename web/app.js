'use strict';

const $ = (sel) => document.querySelector(sel);
const list = $('#list');
const GROUPS = [['needs', 'Needs you'], ['working', 'Working'], ['done', 'Finished'], ['idle', 'Idle']];
const groupOf = (r) => (r.state === 'needs_you' || r.asks ? 'needs' : r.state);

// Line icons (24×24, drawn with the current text colour) for the "needs you" badges.
const ICONS = {
  Permission: [['path', { d: 'M12 3l7 3v5c0 4.6-3 8.3-7 10-4-1.7-7-5.4-7-10V6l7-3z' }], ['path', { d: 'M9 12l2.2 2.2L15.5 10' }]],
  Question: [['path', { d: 'M5 4.5h14a1.5 1.5 0 0 1 1.5 1.5v9.5a1.5 1.5 0 0 1-1.5 1.5h-8l-4.5 3.5V17H5a1.5 1.5 0 0 1-1.5-1.5V6A1.5 1.5 0 0 1 5 4.5z' }],
    ['path', { d: 'M9.9 8.6a2.2 2.2 0 1 1 3 2.1c-.6.3-.9.7-.9 1.3v.3' }], ['circle', { cx: '12', cy: '14.6', r: '.9', fill: 'currentColor', stroke: 'none' }]],
  'Plan approval': [['rect', { x: '5.5', y: '4.5', width: '13', height: '16', rx: '2' }], ['path', { d: 'M9 3.5h6v3H9z' }],
    ['path', { d: 'M9 11h6M9 14.5h6M9 18h3.5' }]],
  'Input needed': [['path', { d: 'M4 20h4L18.5 9.5l-4-4L4 16v4z' }], ['path', { d: 'M13 7l4 4' }]],
  Waiting: [['path', { d: 'M6 16.5V11a6 6 0 1 1 12 0v5.5l1.5 1.5h-15L6 16.5z' }], ['path', { d: 'M10 20.5a2 2 0 0 0 4 0' }]],
  Files: [['path', { d: 'M7 3.5h7l4.5 4.5v12a.5.5 0 0 1-.5.5H7a.5.5 0 0 1-.5-.5V4a.5.5 0 0 1 .5-.5z' }], ['path', { d: 'M14 3.5V8h4.5' }],
    ['path', { d: 'M9.5 12.5h5M9.5 16h5' }]],
  Agents: [['circle', { cx: '12', cy: '5.5', r: '2.3' }], ['circle', { cx: '5.5', cy: '18.5', r: '2.3' }], ['circle', { cx: '18.5', cy: '18.5', r: '2.3' }],
    ['path', { d: 'M12 7.8v3.7M12 11.5l-5 5M12 11.5l5 5' }]],
  Contents: [['path', { d: 'M9 6.5h11M9 12h11M9 17.5h11' }], ['circle', { cx: '4.5', cy: '6.5', r: '.9', fill: 'currentColor' }],
    ['circle', { cx: '4.5', cy: '12', r: '.9', fill: 'currentColor' }], ['circle', { cx: '4.5', cy: '17.5', r: '.9', fill: 'currentColor' }]],
};

function icon(name, size) {
  const NS = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(NS, 'svg');
  for (const [k, v] of Object.entries({ viewBox: '0 0 24 24', width: size || '16', height: size || '16', fill: 'none', stroke: 'currentColor',
    'stroke-width': '2', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' })) svg.setAttribute(k, v);
  for (const [tag, attrs] of ICONS[name] || ICONS.Waiting) {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    svg.append(e);
  }
  return svg;
}

// The badge in a card's corner: red for a blocked prompt, amber for a question asked at the end of a turn.
function flag(r) {
  const asks = r.state !== 'needs_you';
  const b = el('span', 'flag ' + (asks ? 'flag-ask' : 'flag-need'));
  b.title = asks ? 'Asked you a question' : 'Needs your decision';
  b.append(icon(asks ? 'Question' : r.kind));
  return b;
}
const LABEL = { needs_you: 'Needs you', working: 'Working', done: 'Finished', idle: 'Idle' };
let state = null;
let lastOk = 0;
let timer = null;
let loadedVersion = null;  // app version this page was loaded with
let updateReady = false;   // the Mac now serves a newer version of the app

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function ago(sec) {
  sec = Math.max(0, Math.round(sec));
  if (sec < 45) return 'now';
  const m = Math.round(sec / 60);
  if (m < 60) return m + 'm';
  const h = Math.floor(sec / 3600);
  if (h < 48) return h + 'h';
  return Math.floor(h / 24) + 'd';
}

function clock(ts) {
  const d = new Date(ts);
  if (isNaN(d)) return '';
  const opts = { hour: 'numeric', minute: '2-digit' };
  if (d.toDateString() !== new Date().toDateString()) Object.assign(opts, { month: 'short', day: 'numeric' });
  return d.toLocaleString([], opts);
}

async function getJSON(url) {
  const r = await fetch(url, { cache: 'no-store' });
  if (!r.ok) throw new Error('HTTP ' + r.status);
  return r.json();
}

function tok(n) {
  if (n < 1000) return String(n);
  if (n < 1e6) return (n < 1e4 ? (n / 1e3).toFixed(1) : Math.round(n / 1e3)) + 'k';
  return parseFloat((n / 1e6).toFixed(2)) + 'M';
}

const level = (pct) => (pct >= 90 ? 'full' : pct >= 75 ? 'warn' : '');

// Compact line on a session card: "Opus 5.5 · max effort · 54% context".
function specs(st) {
  const d = el('div', 'specs');
  const parts = [st.model];
  if (st.effort) parts.push(st.effort + ' effort');
  if (st.fast) parts.push('fast');
  d.append(parts.join(' · ') + ' · ', el('span', level(st.ctx_pct), st.ctx_pct + '% context'));
  return d;
}

// Footer under a conversation: model, effort, context bar, output tokens.
function statsBlock(st) {
  const box = el('div', 'stats');
  const chips = el('div', 'chips');
  chips.append(el('span', 'chip', st.model));
  if (st.effort) chips.append(el('span', 'chip', st.effort + ' effort'));
  if (st.fast) chips.append(el('span', 'chip', 'fast mode'));
  const ctx = el('div', 'stats-row');
  const bar = el('span', 'bar');
  const fill = el('span', 'bar-fill ' + level(st.ctx_pct));
  fill.style.width = Math.min(100, st.ctx_pct) + '%';
  bar.append(fill);
  ctx.append(el('span', 'stats-k', 'Context'), bar, el('span', 'stats-v', st.ctx_pct + '% · ' + tok(st.ctx) + ' of ' + tok(st.ctx_max)));
  const out = el('div', 'stats-row');
  out.append(el('span', 'stats-k', 'Output'), el('span', 'stats-v wide', tok(st.out) + ' tokens in ' + st.replies + ' replies'));
  box.append(chips, ctx, out);
  return box;
}

// ---- Working indicator, in the style of Claude Code's spinner ----

const VERBS = ['Clauding', 'Flibbertigibbeting', 'Cogitating', 'Pondering', 'Noodling', 'Percolating',
  'Ruminating', 'Brewing', 'Simmering', 'Musing', 'Conjuring', 'Crafting', 'Mulling', 'Synthesizing',
  'Tinkering', 'Whirring', 'Churning', 'Crunching', 'Hatching', 'Marinating', 'Moseying', 'Puttering',
  'Schlepping', 'Vibing', 'Wrangling', 'Deliberating', 'Ideating', 'Concocting', 'Finagling',
  'Reticulating', 'Spelunking', 'Honking', 'Shimmying', 'Zigzagging', 'Bamboozling', 'Discombobulating'];
const GLYPHS = ['·', '✢', '✳', '✶', '✻', '✽', '✻', '✶', '✳', '✢'];
const stillMotion = matchMedia('(prefers-reduced-motion: reduce)');
let skew = 0;  // phone clock minus Mac clock, in seconds

function verbFor(r) {  // one verb per turn, like the Mac
  let h = 0;
  for (const ch of (r.hid || r.id || '') + ':' + Math.floor(r.since)) h = (h * 31 + ch.charCodeAt(0)) | 0;
  return VERBS[Math.abs(h) % VERBS.length];
}

function elapsed(sec) {
  sec = Math.max(0, Math.floor(sec));
  if (sec < 60) return sec + 's';
  if (sec < 3600) return Math.floor(sec / 60) + 'm ' + (sec % 60) + 's';
  return Math.floor(sec / 3600) + 'h ' + Math.floor((sec % 3600) / 60) + 'm';
}

// "✻ Clauding… (2m 14s · ↓ 3.1k tokens)"; the star turns and the time counts up on their own.
function spinner(r, cls) {
  const s = el('div', 'spinner ' + (cls || ''));
  const t = el('span', 'spin-meta');
  const time = el('span', 'elapsed', elapsed(Date.now() / 1000 - skew - r.since));
  time.dataset.since = String(r.since);
  t.append(' (', time, r.turn_tokens ? ' · ↓ ' + tok(r.turn_tokens) + ' tokens' : '', ')');
  s.append(el('span', 'glyph', '✻'), el('span', 'verb', verbFor(r) + '…'), t);
  return s;
}

function updateElapsed() {
  const now = Date.now() / 1000 - skew;
  for (const e of document.querySelectorAll('.elapsed')) e.textContent = elapsed(now - Number(e.dataset.since));
}

let frame = 0;
setInterval(() => {
  if (document.visibilityState !== 'visible') return;
  frame = (frame + 1) % GLYPHS.length;
  for (const g of document.querySelectorAll('.glyph')) g.textContent = stillMotion.matches ? '✻' : GLYPHS[frame];
  if (frame % 8 === 0) updateElapsed();
}, 120);

function options(r) {
  const opts = el('div', 'opts');
  for (const o of r.options) opts.append(el('span', 'opt', o));
  return opts;
}

// ---- Session list ----

function card(r, now) {
  const flagged = groupOf(r) === 'needs';
  const a = el('article', 'card s-' + r.state + (flagged ? ' flagged' + (r.asks ? ' asks' : '') : ''));
  if (flagged) a.append(flag(r));
  const head = el('div', 'head');
  head.append(el('span', 'dot'), el('span', 'name', r.name), el('span', 'age', ago(now - r.since)), el('span', 'chev', '›'));
  a.append(head);
  const answerable = Boolean(r.hold && canAnswer());
  if (r.state === 'needs_you') {
    a.append(el('div', 'status', 'Needs your decision · ' + (r.kind || 'waiting') + (answerable ? ' · tap to answer' : '')));
  }
  if (r.asks) a.append(el('div', 'status ask-status', 'Asked you a question' + (r.wake && canAnswer() ? ' · tap to reply' : '')));
  if (r.state === 'working') a.append(spinner(r, 'status'));
  const nq = (r.queued || []).length;
  if (nq) a.append(el('div', 'queued-note', nq === 1 ? '1 message from your phone queued' : nq + ' messages from your phone queued'));
  if (r.agents) {
    const n = el('div', 'agents-note');
    n.append(icon('Agents', '13'), agentsLine(r.agents));
    a.append(n);
  }
  if (r.detail) a.append(el('div', 'detail', r.detail));
  if (r.doing) a.append(el('div', 'doing', '› ' + r.doing));
  if (r.options && r.options.length) a.append(options(r));
  if (r.stats) a.append(specs(r.stats));
  a.append(el('div', 'meta', [r.cwd, r.where].filter(Boolean).join(' · ')));
  a.addEventListener('click', () => { if (r.hid) location.hash = '#/s/' + encodeURIComponent(r.hid); });
  return a;
}

// "5:50 AM" today, "Tue 4:00 PM" this week, "Dec 1, 4:00 PM" later.
function when(epoch) {
  const d = new Date(epoch * 1000);
  const days = (d - new Date()) / 864e5;
  if (d.toDateString() === new Date().toDateString()) return d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  const opts = days < 6 ? { weekday: 'short', hour: 'numeric', minute: '2-digit' } : { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' };
  return d.toLocaleString([], opts);
}

// Plan limits card: current session (5-hour) and weekly limits, as /usage shows them.
function planCard(plan, now) {
  const box = el('section', 'plan');
  const head = el('div', 'plan-head');
  head.append(el('h2', null, 'Plan usage'));
  if (state.plan_refreshing) head.append(el('span', 'plan-updating', 'Updating…'));
  box.append(head);
  for (const r of plan) {
    const row = el('div', 'plan-row' + (r.active ? '' : ' inactive'));
    const top = el('div', 'plan-top');
    top.append(el('span', null, r.label), el('span', 'plan-pct ' + (r.reset_passed ? '' : level(r.pct)), r.reset_passed ? '—' : r.pct + '%'));
    const bar = el('div', 'bar');
    const fill = el('span', 'bar-fill ' + level(r.pct));
    fill.style.width = (r.reset_passed ? 0 : Math.min(100, r.pct)) + '%';
    bar.append(fill);
    const age = ago(now - r.as_of);
    const sub = r.reset_passed
      ? 'New window since ' + when(r.resets_at) + ' · no reading yet'
      : (r.resets_at ? 'Resets ' + when(r.resets_at) + ' · ' : '') + 'updated ' + (age === 'now' ? 'just now' : age + ' ago');
    row.append(top, bar, el('div', 'plan-sub', sub));
    box.append(row);
  }
  return box;
}

function renderList() {
  if (!state) return;
  list.replaceChildren();
  if (!state.sessions.length) list.append(el('p', 'empty', 'No Claude sessions are running on your Mac.'));
  for (const [key, title] of GROUPS) {
    // Blocked prompts first, then sessions that ended on a question.
    const rows = state.sessions.filter((r) => groupOf(r) === key).sort((x, y) => Boolean(x.asks) - Boolean(y.asks));
    if (rows.length) {
      const sec = el('section', 'group' + (key === 'needs' ? ' group-needs' : ''));
      sec.append(el('h2', null, title + ' · ' + rows.length));
      for (const r of rows) sec.append(card(r, state.now));
      list.append(sec);
    }
    // Plan usage sits right after anything that needs you.
    if (key === 'needs' && state.plan && state.plan.length) list.append(planCard(state.plan, state.now));
  }
  const needCount = state.sessions.filter((r) => groupOf(r) === 'needs').length;
  try {
    if (navigator.setAppBadge) needCount ? navigator.setAppBadge(needCount) : navigator.clearAppBadge();
  } catch (_) { /* badges are optional */ }
}

function updateConn() {
  const c = $('#conn');
  const t = $('#conn-text');
  if (!lastOk) { c.className = 'conn'; t.textContent = 'Connecting…'; return; }
  const age = (Date.now() - lastOk) / 1000;
  c.className = 'conn ' + (age < 15 ? 'ok' : 'stale');
  t.textContent = age < 15 ? 'Live from your Mac' : 'Last update ' + ago(age) + ' ago';
}

async function refresh() {
  try {
    state = await getJSON('/api/state' + (myPasskey() ? '?key=' + encodeURIComponent(myPasskey()) : ''));
    // This iPhone's passkey was removed on the Mac (./ctl.sh unpair): show Set up again.
    if (state.control && state.control.mine === false) setMyPasskey('');
    lastOk = Date.now();
    skew = Date.now() / 1000 - state.now;
    if (loadedVersion === null) loadedVersion = state.version;
    else if (state.version && state.version !== loadedVersion) updateReady = true;
    $('#offline').hidden = true;
    renderList();
    if (conv.id) convHeader();
    if (view === 'file') updateFab();
    renderControl();
    const cur = conv.id && rowFor(conv.id);
    if (state.sessions.some((r) => r.hold) || (cur && (cur.state === 'working' || cur.wake))) prefetchChallenge();
    updateElapsed();
  } catch (_) {
    $('#offline').hidden = false;
  }
  updateConn();
}

// ---- Minimal Markdown: builds DOM nodes, never parses HTML ----

const BLOCK_START = /^\s*(```|~~~|\||#{1,6}\s|>|([-*+]|\d+[.)])\s)/;

// Files the phone can open (the kinds files.py on the Mac shows). A bare word in a message counts as
// a file only with a document extension or a folder in front ("README.md", "web/app.js", not "Node.js").
const FILE_EXT = 'md|markdown|mdown|mkdn?|pdf|png|jpe?g|gif|webp|svg|avif|heic|tiff?|csv|tsv|html?|docx?|rtf|odt|' +
  'xlsx?|pptx?|numbers|pages|txt|log|out|json|jsonl|ya?ml|toml|ini|cfg|conf|xml|py|ipynb|js|mjs|cjs|tsx?|jsx|css|' +
  'scss|sh|bash|zsh|r|jl|c|h|cc|cpp|hpp|cu|java|kt|swift|go|rs|rb|php|pl|lua|sql|tex|bib|sty|cls|diff|patch|rst|org';
const DOC_EXT = 'md|markdown|pdf|png|jpe?g|gif|webp|svg|csv|tsv|html?|docx?|xlsx?|pptx?|rtf|ipynb|tex|txt|log';
const FILE_RE = new RegExp('\\.(?:' + FILE_EXT + ')$', 'i');
const INLINE_RE = new RegExp('(`[^`\\n]+`)|(\\*\\*[^*\\n]+\\*\\*)|(\\[[^\\]\\n]+\\]\\([^)\\s]+\\))|((?<![\\w./~%@:-])(?:' +
  '(?:~|\\.{1,2})?\\/?(?:[\\w.@+-]+\\/)+[\\w@+-][\\w.@+-]*\\.(?:' + FILE_EXT + ')|' +
  '[\\w@+-][\\w.@+-]*\\.(?:' + DOC_EXT + '))(?![\\w/]))', 'gi');
const linkCtx = { sid: null };  // the session whose files the links in messages open

const safeDecode = (s) => { try { return decodeURIComponent(s); } catch (_) { return s; } };

// "docs/a.md#intro" or "server.py:120" -> {path, anchor}; null unless it names a file the phone can open.
function filePathOf(s) {
  if (!s || s.length > 1024 || /^[a-z][a-z0-9+.-]*:/i.test(s)) return null;
  const i = s.indexOf('#');
  const path = safeDecode(i < 0 ? s : s.slice(0, i)).trim().replace(/:\d+(?:[-:]\d+)?$/, '');
  return path && FILE_RE.test(path) ? { path, anchor: i < 0 ? '' : safeDecode(s.slice(i + 1)) } : null;
}

function fileHref(sid, path, anchor) {
  return '#/s/' + encodeURIComponent(sid) + '/f/' + encodeURIComponent(path) + (anchor ? '#' + encodeURIComponent(anchor) : '');
}

function fileLink(target, content) {
  const f = filePathOf(target);
  if (!f || !linkCtx.sid) return null;
  const a = el('a', 'link file-link');
  a.href = fileHref(linkCtx.sid, f.path, f.anchor);
  a.append(content);
  return a;
}

function inline(parent, text) {
  const re = new RegExp(INLINE_RE);
  let last = 0;
  let m;
  while ((m = re.exec(text))) {
    if (m.index > last) parent.append(text.slice(last, m.index));
    if (m[1]) {
      const code = m[1].slice(1, -1);
      parent.append(fileLink(code, el('code', null, code)) || el('code', null, code));
    } else if (m[2]) parent.append(el('strong', null, m[2].slice(2, -2)));
    else if (m[3]) {
      const label = m[3].slice(1, m[3].indexOf(']('));
      const target = m[3].slice(m[3].indexOf('](') + 2, -1);
      let node = fileLink(target, label);
      if (!node && /^https?:\/\//i.test(target)) {
        node = el('a', 'link', label);
        Object.assign(node, { href: target, target: '_blank', rel: 'noopener noreferrer' });
      }
      parent.append(node || el('span', 'link', label));
    } else parent.append(fileLink(m[4], m[4]) || m[4]);
    last = re.lastIndex;
  }
  if (last < text.length) parent.append(text.slice(last));
}

function table(rows) {
  const wrap = el('div', 'md-table');
  const t = el('table');
  const hasHeader = rows.length > 1 && /^\s*\|?\s*:?-{2,}/.test(rows[1]);
  rows.forEach((row, i) => {
    if (hasHeader && i === 1) return;
    const tr = el('tr');
    for (const c of row.trim().replace(/^\|/, '').replace(/\|$/, '').split('|')) {
      const cell = el(hasHeader && i === 0 ? 'th' : 'td');
      const box = el('div', 'cell');  // caps a cell's width so long text wraps inside a wide cell
      inline(box, c.trim());
      cell.append(box);
      tr.append(cell);
    }
    t.append(tr);
  });
  wrap.append(t);
  return wrap;
}

function md(text) {
  const frag = document.createDocumentFragment();
  const lines = text.replace(/\r/g, '').split('\n');
  for (let i = 0; i < lines.length;) {
    const line = lines[i];
    const fence = line.match(/^\s*(```|~~~)/);
    if (fence) {
      const buf = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith(fence[1]); i++) buf.push(lines[i]);
      i++;
      frag.append(el('pre', 'md-code', buf.join('\n')));
      continue;
    }
    if (/^\s*\|/.test(line)) {
      const buf = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) buf.push(lines[i++]);
      frag.append(table(buf));
      continue;
    }
    if (!line.trim()) { i++; continue; }
    const h = line.match(/^#{1,6}\s+(.*)/);
    if (h) { const e = el('div', 'md-h'); inline(e, h[1]); frag.append(e); i++; continue; }
    const q = line.match(/^>\s?(.*)/);
    if (q) { const e = el('div', 'md-quote'); inline(e, q[1]); frag.append(e); i++; continue; }
    const li = line.match(/^(\s*)([-*+]|\d+[.)])\s+(.*)/);
    if (li) {
      const e = el('div', 'md-li');
      e.style.marginLeft = Math.min(li[1].length, 8) * 7 + 'px';
      const body = el('span');
      inline(body, li[3]);
      e.append(el('span', 'md-bullet', /\d/.test(li[2]) ? li[2] : '•'), body);
      frag.append(e);
      i++;
      continue;
    }
    const buf = [line];
    for (i++; i < lines.length && lines[i].trim() && !BLOCK_START.test(lines[i]); i++) buf.push(lines[i]);
    const p = el('p', 'md-p');
    inline(p, buf.join('\n'));
    frag.append(p);
  }
  return frag;
}

// ---- Conversation view ----

const conv = { id: null, items: [], cursor: null, more: false, end: null, busy: false, openTools: new Set() };

function rowFor(id) {
  return state && state.sessions.find((r) => r.hid === id || r.id === id);
}

function convHeader() {
  const r = rowFor(conv.id);
  $('#conv-name').textContent = r ? r.name : 'Session';
  const sub = $('#conv-sub');
  const asks = r && r.state !== 'needs_you' && r.asks;
  sub.className = 'conv-sub' + (r ? ' s-' + (asks ? 'asks' : r.state) : '');
  sub.textContent = !r ? 'Not running'
    : (r.state === 'needs_you' ? 'Needs you · ' + (r.kind || 'waiting')
      : (asks ? 'Asked you a question' : LABEL[r.state]) + ' · ' + ago(state.now - r.since))
      + (r.cwd ? ' · ' + r.cwd : '');
  $('#conv-working').replaceChildren(...(r && r.state === 'working' ? [spinner(r, 'working-row')] : []));
  const ag = r && r.agents;
  const n = ag ? (ag.agents || 0) + (ag.tasks || 0) : 0;
  $('#agents-badge').hidden = !n;
  $('#agents-badge').textContent = n ? String(n) : '';
  renderAgentBar(r);
  renderQueue(r);
  renderPending(r);
  renderCompose(r);
  $('#conv-stats').replaceChildren(...(r && r.stats ? [statsBlock(r.stats)] : []));
}

// The decision card under the conversation: read-only, or a form when this iPhone can answer.
function renderPending(r) {
  const pend = $('#conv-pending');
  const answer = Boolean(r && r.hold && canAnswer());
  const key = r && r.state === 'needs_you'
    ? [r.kind, r.detail, (r.options || []).join(','), r.hold ? r.hold.id : '', answer, Boolean(myPasskey())].join('|') : '';
  if (pend.dataset.key === key) return;  // keep what you picked or typed while the page refreshes
  pend.dataset.key = key;
  pend.replaceChildren();
  if (!key) return;
  const c = el('div', 'pending');
  const st = el('div', 'status');
  const ic = el('span', 'pending-icon');
  ic.append(icon(r.kind));
  st.append(ic, 'Needs your decision · ' + (r.kind || 'waiting'));
  c.append(st);
  if (answer) {
    c.append(answerForm(r));
  } else {
    if (r.detail) c.append(el('div', 'detail', r.detail));
    if (r.options && r.options.length) c.append(options(r));
    c.append(el('div', 'hint', r.hold && !myPasskey()
      ? 'Answer it on your Mac, or set up this iPhone to answer (at the bottom of the Sessions screen).'
      : 'This one can only be answered on the Mac.'));
  }
  pend.append(c);
}

// Your messages that Claude hasn't read yet, under the spinner like the Mac's queue.
function renderQueue(r) {
  const box = $('#conv-queue');
  const items = (r && r.queued) || [];
  const key = items.map((q) => q.id).join(',') + '|' + (r ? r.state : '') + '|' + canAnswer();
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.replaceChildren();
  const when = !r ? '' : r.state === 'working' ? 'Claude reads it when it finishes what it\'s doing'
    : r.state === 'needs_you' ? 'Claude reads it once its request is answered and it finishes' : 'On its way to Claude';
  for (const q of items) {
    const w = el('div', 'queued');
    w.append(el('div', 'u-msg', q.text));
    const meta = el('div', 'u-time', 'Queued · ' + when);
    if (canAnswer()) {
      const status = el('span', 'act-status');
      const cancel = el('button', 'link', 'Cancel');
      cancel.type = 'button';
      cancel.addEventListener('click', () => runAct([cancel], status, { action: 'unqueue', session: r.hid, item: q.id }));
      meta.append(' · ', cancel, status);
    }
    w.append(meta);
    box.append(w);
  }
}

// Message box: starts a finished or idle session again, or (working) waits under the spinner until
// Claude finishes what it's doing, with Stop beside it.
function renderCompose(r) {
  const box = $('#conv-compose');
  const rest = r && (r.state === 'done' || r.state === 'idle');
  const mode = !r || !canAnswer() ? '' : r.state === 'working' ? 'working' : rest ? (r.wake ? 'wake' : 'nowake') : '';
  const key = mode && mode + '|' + r.hid + '|' + Boolean(r.asks);
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.replaceChildren();
  if (!mode) return;
  if (mode === 'nowake') {
    // Started before messages from the phone were possible, or nothing has finished in it since.
    box.append(el('div', 'compose-hint', 'This session can take messages from your phone once it finishes its next reply on the Mac.'));
    return;
  }
  const c = el('div', 'compose-box');
  if (mode === 'wake') c.append(el('div', 'compose-head', r.asks ? 'Claude asked you something. Reply to keep it going:' : 'Send Claude a message to keep it going:'));
  const ta = el('textarea', 'compose');
  ta.rows = 2;
  ta.placeholder = mode === 'wake' ? 'Message Claude…' : 'Message Claude (it reads it when it finishes what it\'s doing)…';
  ta.value = drafts[r.hid] || '';
  ta.addEventListener('input', () => { drafts[r.hid] = ta.value; });
  const status = el('div', 'act-status');
  const buttons = [];
  const row = el('div', 'ans-actions');
  if (mode === 'working') {
    row.append(actButton('Stop', 'danger', buttons, () => runAct(buttons, status, { action: 'stop', session: r.hid })));
  }
  row.append(actButton('Send', 'go', buttons, () => {
    const text = ta.value.trim();
    if (!text) { ta.focus(); return; }
    runAct(buttons, status, { action: 'send', session: r.hid, text }, () => { ta.value = ''; delete drafts[r.hid]; });
  }));
  c.append(ta, row, status);
  box.append(c);
}

// One tool call; the file it worked on opens in the viewer, an agent it started opens its conversation.
function toolLine(t) {
  const d = el('div', 'tool', '› ');
  const i = t.text.indexOf(': ');
  const link = i > 0 && linkCtx.sid && (t.file ? fileLink(t.file, t.file) : null);
  if (link) d.append(t.text.slice(0, i + 2), link);
  else if (i > 0 && linkCtx.sid && t.agent) {
    const a = el('a', 'link', t.text.slice(i + 2));
    a.href = '#/s/' + encodeURIComponent(linkCtx.sid) + '/a/' + encodeURIComponent(t.agent);
    d.append(t.text.slice(0, i + 2), a);
  } else d.append(t.text);
  return d;
}

function toolGroup(group, openTools) {
  openTools = openTools || conv.openTools;
  const g = el('div', 'tools');
  const key = group[0].ts + '|' + group[0].text;
  const paint = () => {
    g.replaceChildren();
    const open = group.length <= 3 || openTools.has(key);
    for (const t of open ? group : group.slice(0, 2)) g.append(toolLine(t));
    if (group.length <= 3) return;
    const b = el('button', null, open ? 'Show less' : '+ ' + (group.length - 2) + ' more tool calls');
    b.type = 'button';
    b.addEventListener('click', () => {
      if (open) openTools.delete(key); else openTools.add(key);
      paint();
      // After collapsing a long list, bring its top back into view so you keep your place.
      const top = g.getBoundingClientRect().top;
      if (open && top < 70) scrollBy(0, top - 70);
    });
    g.append(b);
  };
  paint();
  return g;
}

function userMsg(it) {
  const w = el('div', 'u-wrap');
  const b = el('div', 'u-msg');
  if (it.images) b.append(el('div', 'u-img', it.images === 1 ? 'Image' : it.images + ' images'));
  if (it.text) b.append(it.text);
  w.append(b);
  const meta = [it.via === 'phone' ? 'From your phone' : '', it.ts ? clock(it.ts) : ''].filter(Boolean).join(' · ');
  if (meta) w.append(el('div', 'u-time', meta));
  return w;
}

function aiMsg(it) {
  const d = el('div', 'a-msg');
  d.append(md(it.text));
  return d;
}

const nearBottom = () => innerHeight + scrollY >= document.documentElement.scrollHeight - 150;

// What an agent was asked to do (its "user" messages come from the main session): folded when long.
function instructions(it) {
  const d = el('details', 'instr');
  if (it.text.length < 400) d.open = true;
  d.append(el('summary', null, 'Instructions from the main session'));
  const b = el('div', 'instr-body');
  b.append(md(it.text));
  d.append(b);
  return d;
}

function renderItems(box, items, openTools, agentMode) {
  box.replaceChildren();
  if (!items.length) box.append(el('p', 'empty', 'No messages yet.'));
  for (let i = 0; i < items.length;) {
    const it = items[i];
    if (it.role === 'tool') {
      const group = [];
      while (i < items.length && items[i].role === 'tool') group.push(items[i++]);
      box.append(toolGroup(group, openTools));
      continue;
    }
    box.append(it.role === 'user' ? (agentMode ? instructions(it) : userMsg(it))
      : it.role === 'note' ? el('div', 'note', it.text) : aiMsg(it));
    i++;
  }
}

function renderConv(stickToBottom) {
  linkCtx.sid = conv.id;
  renderItems($('#conv'), conv.items, conv.openTools, false);
  $('#earlier').hidden = !conv.more;
  convHeader();
  if (!stickToBottom) return;
  if (view === 'conv') scrollTo(0, document.documentElement.scrollHeight);
  else scrolls.conv = 'bottom';  // loaded while another screen shows: open at the end later
}

const historyURL = (extra) => '/api/history?id=' + encodeURIComponent(conv.id) + (extra || '');

async function loadLatest() {
  const id = conv.id;
  conv.busy = true;
  try {
    const j = await getJSON(historyURL());
    if (id !== conv.id) return;
    Object.assign(conv, { items: j.items, cursor: j.cursor, more: j.more, end: j.end });
    renderConv(true);
  } catch (e) {
    const msg = /404/.test(e.message) ? 'No messages yet.' : 'Could not load this conversation (' + e.message + ').';
    if (id === conv.id) $('#conv').replaceChildren(el('p', 'empty', msg));
  } finally {
    if (id === conv.id) conv.busy = false;
  }
}

async function loadEarlier() {
  if (conv.busy || !conv.more) return;
  const id = conv.id;
  conv.busy = true;
  $('#earlier').textContent = 'Loading…';
  try {
    const j = await getJSON(historyURL('&before=' + conv.cursor));
    if (id !== conv.id) return;
    const h0 = document.documentElement.scrollHeight;
    const y0 = scrollY;
    Object.assign(conv, { items: j.items.concat(conv.items), cursor: j.cursor, more: j.more });
    renderConv(false);
    scrollTo(0, y0 + document.documentElement.scrollHeight - h0);
  } catch (_) { /* try again on the next tap */ }
  finally {
    if (id === conv.id) {
      $('#earlier').textContent = 'Load earlier messages';
      conv.busy = false;
    }
  }
}

async function pollConv() {
  if (!conv.id || conv.end == null || conv.busy) return;
  const id = conv.id;
  try {
    const j = await getJSON(historyURL('&since=' + conv.end));
    if (id !== conv.id) return;
    if (j.reset) return loadLatest();
    conv.end = j.end;
    if (j.items.length) {
      const stick = view === 'conv' ? nearBottom() : scrolls.conv === 'bottom';
      conv.items = conv.items.concat(j.items);
      renderConv(stick);
    }
  } catch (_) { /* the banner already says when the Mac is unreachable */ }
}

// Screens: #/s/<id> a conversation, #/s/<id>/f/<path>[#anchor] a file, #/s/<id>/a/<agent> an agent.
const VIEWS = { list: '#view-list', conv: '#view-conv', file: '#view-file', agent: '#view-agent' };
let view = 'list';
const scrolls = { list: 0, conv: 'bottom' };
const fileScroll = {};  // file -> where you were in it
const nav = [];         // screens visited in this app session, so Back can return to the last one

function parseHash() {
  const h = location.hash;
  let m = h.match(/^#\/s\/([^/#]+)\/f\/([^#]*)(?:#(.*))?$/);
  if (m) return { view: 'file', id: safeDecode(m[1]), path: safeDecode(m[2]), anchor: m[3] ? safeDecode(m[3]) : '' };
  m = h.match(/^#\/s\/([^/#]+)\/a\/([^/#]+)$/);
  if (m) return { view: 'agent', id: safeDecode(m[1]), agent: safeDecode(m[2]) };
  m = h.match(/^#\/s\/([^/#]+)\/?$/);
  return m ? { view: 'conv', id: safeDecode(m[1]) } : { view: 'list' };
}

function startConv(id) {
  Object.assign(conv, { id, items: [], cursor: null, more: false, end: null, busy: false });
  conv.openTools.clear();
  scrolls.conv = 'bottom';
  $('#conv').replaceChildren(el('p', 'empty', 'Loading…'));
  $('#earlier').hidden = true;
  $('#earlier').textContent = 'Load earlier messages'; // even if you left the last one mid-load
  convHeader();
  loadLatest();
}

function route() {
  const h = location.hash;
  if (nav.length > 1 && nav[nav.length - 2] === h) nav.pop(); else if (nav[nav.length - 1] !== h) nav.push(h);
  const r = parseHash();
  // remember where you were on the screen you're leaving
  if (view === 'list') scrolls.list = scrollY;
  else if (view === 'conv') scrolls.conv = nearBottom() ? 'bottom' : scrollY;
  else if (view === 'file' && fileState.key) fileScroll[fileState.key] = scrollY;
  closeSheet();
  closeOverlay();
  for (const [k, sel] of Object.entries(VIEWS)) $(sel).hidden = k !== r.view;
  view = r.view;
  $('#file-quote').hidden = true;
  updateFab();
  if (r.view === 'list') {
    conv.id = null;
    renderList();
    scrollTo(0, scrolls.list);
    return;
  }
  const fresh = conv.id !== r.id;
  if (fresh) startConv(r.id);  // also behind a file or an agent, so Back lands in its conversation
  if (r.view === 'conv') {
    linkCtx.sid = conv.id;
    if (!fresh) {
      convHeader();
      scrollTo(0, scrolls.conv === 'bottom' ? document.documentElement.scrollHeight : scrolls.conv);
    }
  } else if (r.view === 'file') openFile(r.id, r.path, r.anchor);
  else openAgent(r.id, r.agent);
}

// Back to the screen you came from (or the conversation, when the app opened right on this one).
function goBack(fallback) {
  if (nav.length > 1) history.back(); else location.hash = fallback;
}

$('#back').addEventListener('click', () => { location.hash = ''; });
$('#file-back').addEventListener('click', () => goBack('#/s/' + encodeURIComponent(fileState.sid || '')));
$('#agent-back').addEventListener('click', () => goBack('#/s/' + encodeURIComponent(agentState.sid || '')));
$('#conv-files').append(icon('Files', '18'));
$('#conv-agents').prepend(icon('Agents', '18'));
$('#file-toc').append(icon('Contents', '18'));
$('#conv-files').addEventListener('click', () => { if (conv.id) openFiles(conv.id); });
$('#conv-agents').addEventListener('click', () => { if (conv.id) openAgents(conv.id); });
$('#earlier').addEventListener('click', loadEarlier);
// Scrolling up to the top loads the earlier part of the conversation by itself.
new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) loadEarlier(); },
  { rootMargin: '600px 0px 0px 0px' }).observe($('#earlier'));
window.addEventListener('hashchange', route);

// ---- Answering from the phone (passkey + Face ID) ----
// Set up once with a code from the Mac (./ctl.sh pair). Every action is confirmed with Face ID.
// Requests wait here and on the Mac at once; the first answer counts (the other side's goes away).

const drafts = {};  // session id -> unsent text
const auth = { ch: null, at: 0, busy: false };  // a challenge fetched ahead, so Face ID opens right on the tap
const toB64u = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const fromB64u = (s) => b64u(s).buffer;
const withBuffers = (list) => (list || []).map((d) => ({ ...d, id: fromB64u(d.id) }));

function myPasskey() {
  try { return localStorage.getItem('cw-passkey') || ''; } catch (_) { return ''; }
}

function setMyPasskey(id) {
  try { if (id) localStorage.setItem('cw-passkey', id); else localStorage.removeItem('cw-passkey'); } catch (_) { /* not saved */ }
}

const canAnswer = () => Boolean(myPasskey() && state && state.control && state.control.ready);

function credJSON(c) {
  const out = { id: c.id, rawId: toB64u(c.rawId), type: c.type, response: {}, clientExtensionResults: {} };
  for (const k of ['clientDataJSON', 'attestationObject', 'authenticatorData', 'signature', 'userHandle']) {
    if (c.response[k]) out.response[k] = toB64u(c.response[k]);
  }
  if (c.authenticatorAttachment) out.authenticatorAttachment = c.authenticatorAttachment;
  return out;
}

async function prefetchChallenge() {
  if (!canAnswer() || auth.busy || (auth.ch && Date.now() - auth.at < 90000)) return;
  auth.busy = true;
  try { auth.ch = await postJSON('/api/control/challenge', {}); auth.at = Date.now(); } catch (_) { auth.ch = null; }
  auth.busy = false;
}

// Confirm with Face ID, then ask the Mac to do it. Runs straight from a tap so Face ID can open.
async function act(body) {
  let ch = auth.ch && Date.now() - auth.at < 100000 ? auth.ch : null;
  auth.ch = null;
  if (!ch) ch = await postJSON('/api/control/challenge', {});
  const o = ch.options;
  const cred = await navigator.credentials.get({ publicKey: { ...o, challenge: fromB64u(o.challenge), allowCredentials: withBuffers(o.allowCredentials) } });
  try {
    return await postJSON('/api/control/act', { ...body, challenge: ch.id, credential: credJSON(cred) });
  } finally {
    prefetchChallenge();
  }
}

function failText(e) {
  if (e && e.name === 'NotAllowedError') return 'Face ID was cancelled or timed out.';
  if (e && e.name === 'InvalidStateError') return 'This iPhone already has a Claude Watch passkey.';
  return (e && e.message) || 'Something went wrong.';
}

function actButton(label, cls, buttons, onClick) {
  const b = el('button', 'btn ' + (cls || ''), label);
  b.type = 'button';
  b.addEventListener('click', onClick);
  buttons.push(b);
  return b;
}

async function runAct(buttons, status, body, onOk) {
  for (const b of buttons) b.disabled = true;
  status.className = 'act-status';
  status.textContent = 'Confirm with Face ID…';
  try {
    const j = await act(body);
    status.className = 'act-status ok';
    status.textContent = '✓ ' + j.message;
    toast('✓ ' + j.message);
    if (onOk) onOk();
    setTimeout(tick, 300);
  } catch (e) {
    status.className = 'act-status err';
    status.textContent = failText(e);
    if (/isn't set up on the Mac/.test(e.message || '')) { setMyPasskey(''); renderControl(); }
  }
  for (const b of buttons) b.disabled = false;
}

function toast(text) {
  const t = $('#toast');
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, 3500);
}

// A link that opens a note box with its own send button ("Deny with a note…").
function noteToggle(linkText, placeholder, sendLabel, buttons, onSend) {
  const wrap = el('div', 'note-toggle');
  const link = el('button', 'link', linkText);
  link.type = 'button';
  link.addEventListener('click', () => {
    const ta = el('textarea', 'compose');
    ta.rows = 3;
    ta.placeholder = placeholder;
    const send = actButton(sendLabel, 'danger', buttons, () => { if (ta.value.trim()) onSend(ta.value.trim()); else ta.focus(); });
    wrap.replaceChildren(ta, send);
    ta.focus();
  });
  wrap.append(link);
  return wrap;
}

function answerForm(r) {
  const h = r.hold;
  const box = el('div', 'answer');
  const status = el('div', 'act-status');
  const buttons = [];
  const go = (body) => runAct(buttons, status, body);
  const row = el('div', 'ans-actions');
  if (h.kind === 'permission') {
    box.append(el('div', 'ans-title', h.tool || 'Tool'));
    if (h.note) box.append(el('div', 'ans-note', h.note));
    box.append(el('pre', 'code-box', h.code || ''));
    row.append(actButton('Deny', 'danger', buttons, () => go({ action: 'deny', hold: h.id })),
      actButton('Allow', 'go', buttons, () => go({ action: 'allow', hold: h.id })));
    box.append(row, noteToggle('Deny with a note…', 'Tell Claude what to do instead', 'Deny and send note', buttons,
      (text) => go({ action: 'deny', hold: h.id, text })));
  } else if (h.kind === 'plan') {
    const plan = el('div', 'plan-box');
    plan.append(md(h.plan || ''));
    box.append(plan);
    row.append(actButton('Approve plan', 'go', buttons, () => go({ action: 'allow', hold: h.id })));
    box.append(row, noteToggle('Keep planning, with a note…', 'What should Claude change?', 'Send and keep planning', buttons,
      (text) => go({ action: 'deny', hold: h.id, text })));
  } else {
    const picks = {};
    const send = actButton('Send answer', 'go', buttons, () => go({ action: 'answer', hold: h.id, answers: picks }));
    const ready = () => { send.disabled = !h.questions.every((q) => String(picks[q.question] || '').trim()); };
    for (const q of h.questions) {
      const qb = el('div', 'q-block');
      if (q.header) qb.append(el('div', 'q-head', q.header + (q.multiSelect ? ' · pick any' : '')));
      qb.append(el('div', 'q-text', q.question));
      const opts = el('div', 'q-opts');
      const chosen = new Set();
      const other = el('input', 'q-other');
      other.type = 'text';
      other.placeholder = 'Other…';
      const update = () => {
        const typed = other.value.trim();
        picks[q.question] = q.multiSelect ? [...chosen, ...(typed ? [typed] : [])] : typed || [...chosen][0] || '';
        for (const b of opts.children) b.setAttribute('aria-pressed', String(chosen.has(b.dataset.label)));
        ready();
      };
      for (const o of q.options) {
        const b = el('button', 'q-opt', o.label);
        b.type = 'button';
        b.dataset.label = o.label;
        b.addEventListener('click', () => {
          if (!q.multiSelect) { chosen.clear(); other.value = ''; }
          if (chosen.has(o.label) && q.multiSelect) chosen.delete(o.label); else chosen.add(o.label);
          update();
        });
        opts.append(b);
      }
      other.addEventListener('input', () => { if (!q.multiSelect && other.value.trim()) chosen.clear(); update(); });
      qb.append(opts);
      for (const o of q.options.filter((x) => x.description)) {
        const d = el('div', 'q-desc');
        d.append(el('b', null, o.label + ': '), o.description);
        qb.append(d);
      }
      qb.append(other);
      box.append(qb);
    }
    row.append(send);
    box.append(row);
    ready();
  }
  const stop = el('button', 'link stop-link', 'Stop the session instead');
  stop.type = 'button';
  stop.addEventListener('click', () => go({ action: 'stop', session: r.hid }));
  buttons.push(stop);
  box.append(status, stop);
  return box;
}

// Settings card: set up this iPhone (code from the Mac, then Face ID), or show that it's on.
const setup = { step: 0, token: null, options: null, error: '' };

function renderControl() {
  const box = $('#control-box');
  if (!state || !state.control) return;
  const c = state.control;
  const mine = Boolean(myPasskey()) && c.paired > 0;
  const key = mine ? ['on', c.enabled].join('|') : ['setup', c.enabled, setup.step, setup.error].join('|');
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.replaceChildren(el('h2', null, 'Answer from this iPhone'));
  if (c.enabled === false) {
    box.append(el('p', null, 'Turned off on the Mac. To turn it back on, run ./ctl.sh control on there.'));
    return;
  }
  if (mine) {
    box.append(el('p', 'on', '✓ On. Approve, answer, message and stop sessions from here, with Face ID.'),
      el('p', null, 'Requests show here and on the Mac at the same time, locked or not. Answer wherever you are: the first answer counts.'));
    const status = el('p', 'act-status');
    const rm = el('button', 'link', 'Remove this iPhone');
    rm.type = 'button';
    rm.addEventListener('click', () => runAct([rm], status, { action: 'forget' }, () => { setMyPasskey(''); renderControl(); }));
    box.append(rm, status);
    return;
  }
  if (setup.step === 0) {
    box.append(el('p', null, 'Approve requests, answer Claude\'s questions, message and stop sessions from this iPhone, with Face ID. Requests show here and on the Mac at the same time; the first answer counts.'));
    const b = el('button', 'btn', 'Set up');
    b.type = 'button';
    b.addEventListener('click', () => { Object.assign(setup, { step: 1, error: '' }); renderControl(); });
    box.append(b);
  } else if (setup.step === 1) {
    box.append(el('p', null, 'On the Mac, in the claude-watch folder, run ./ctl.sh pair and type the 6-digit code here:'));
    const input = el('input', 'pair-code');
    Object.assign(input, { type: 'text', inputMode: 'numeric', autocomplete: 'one-time-code', maxLength: 6, placeholder: '000000' });
    const next = el('button', 'btn go', 'Next');
    next.type = 'button';
    next.addEventListener('click', async () => {
      next.disabled = true;
      try {
        const j = await postJSON('/api/control/setup/begin', { code: input.value.trim() });
        Object.assign(setup, { step: 2, token: j.token, options: j.options, error: '' });
      } catch (e) {
        setup.error = failText(e);
      }
      box.dataset.key = '';
      renderControl();
    });
    const row = el('div', 'ans-actions');
    row.append(input, next);
    const cancel = el('button', 'link', 'Cancel');
    cancel.type = 'button';
    cancel.addEventListener('click', () => { Object.assign(setup, { step: 0, error: '' }); renderControl(); });
    box.append(row, cancel);
  } else {
    box.append(el('p', null, 'Last step: confirm with Face ID. This makes a passkey for Claude Watch on this iPhone.'));
    const b = el('button', 'btn go', 'Use Face ID');
    b.type = 'button';
    b.addEventListener('click', async () => {
      b.disabled = true;
      try {
        const o = setup.options;
        const cred = await navigator.credentials.create({ publicKey: { ...o, challenge: fromB64u(o.challenge),
          user: { ...o.user, id: fromB64u(o.user.id) }, excludeCredentials: withBuffers(o.excludeCredentials) } });
        const j = await postJSON('/api/control/setup/finish', { token: setup.token, credential: credJSON(cred),
          name: /iPad/.test(navigator.userAgent) ? 'iPad' : /iPhone/.test(navigator.userAgent) ? 'iPhone' : 'Phone' });
        setMyPasskey(j.id);
        Object.assign(setup, { step: 0, token: null, options: null, error: '' });
        toast('✓ This iPhone can answer now');
        await refresh();
      } catch (e) {
        Object.assign(setup, { step: e && e.name === 'NotAllowedError' ? 2 : 1, error: failText(e) });
      }
      box.dataset.key = '';
      renderControl();
    });
    box.append(b);
  }
  if (setup.error) box.append(el('p', 'err', setup.error));
}

// A tap on a notification opens that session.
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.addEventListener('message', (e) => {
    const u = e.data && e.data.open;
    if (typeof u === 'string' && u.startsWith('/#/s/')) location.hash = u.slice(1);
  });
}

// ---- Pop-up sheet (files, agents, feedback, contents) ----

const sheet = { kind: null };

function openSheet(title, kind, paint) {
  $('#sheet-title').textContent = title;
  sheet.kind = kind;
  $('#sheet').hidden = false;
  document.body.classList.add('sheet-open');
  fitSheet();
  paint($('#sheet-body'));
  $('#sheet-body').scrollTop = 0;
}

function closeSheet() {
  if ($('#sheet').hidden) return;
  $('#sheet').hidden = true;
  document.body.classList.remove('sheet-open');
  sheet.kind = null;
  $('#sheet-body').replaceChildren();
}

// Keep the sheet above the keyboard while you type in it.
function fitSheet() {
  const vv = window.visualViewport;
  const p = $('#sheet-panel');
  if (!vv || $('#sheet').hidden) return;
  p.style.bottom = Math.max(0, innerHeight - vv.height - vv.offsetTop) + 'px';
  p.style.maxHeight = Math.round(vv.height * 0.9) + 'px';
}
if (window.visualViewport) {
  visualViewport.addEventListener('resize', fitSheet);
  visualViewport.addEventListener('scroll', fitSheet);
}
$('#sheet-close').addEventListener('click', closeSheet);
$('#sheet-backdrop').addEventListener('click', closeSheet);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeSheet(); });

async function getJSONOrError(url) {
  const r = await fetch(url, { cache: 'no-store' });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || 'HTTP ' + r.status);
  return j;
}

function size(n) {
  if (n < 1024) return n + ' B';
  if (n < 1048576) return Math.round(n / 1024) + ' KB';
  return (n / 1048576).toFixed(1) + ' MB';
}

const agoText = (epoch) => { const a = ago(Date.now() / 1000 - skew - epoch); return a === 'now' ? 'just now' : a + ' ago'; };
const KIND_LABEL = { md: 'Markdown', pdf: 'PDF', image: 'Image', csv: 'Table', html: 'Web page', doc: 'Document',
  office: 'Office file', text: 'Text' };
const DOC_KINDS = new Set(['md', 'pdf', 'image', 'csv', 'html', 'doc', 'office']);

function kindTag(f) {
  const ext = (f.name.match(/\.([^.]+)$/) || ['', f.kind])[1].toUpperCase().slice(0, 4);
  return el('span', 'kind-tag k-' + f.kind, f.kind === 'md' ? 'MD' : ext);
}

// ---- Files sheet: what the conversation used or mentioned, and recent documents in its folder ----

const filesState = { all: false };

async function openFiles(sid) {
  openSheet('Files', 'files', (body) => body.replaceChildren(el('p', 'sheet-empty', 'Loading…')));
  try {
    const d = await getJSONOrError('/api/files?id=' + encodeURIComponent(sid));
    if (sheet.kind === 'files') renderFiles(d, sid);
  } catch (e) {
    if (sheet.kind === 'files') $('#sheet-body').replaceChildren(el('p', 'sheet-empty', 'Could not load the files: ' + e.message));
  }
}

function fileRow(f, sid, how) {
  const a = el('a', 'file-row');
  a.href = fileHref(sid, f.path);
  const text = el('div', 'file-row-text');
  text.append(el('div', 'file-row-name', f.name), el('div', 'file-row-dir', f.dir));
  const meta = [how && f.how ? f.how + ' ' + agoText(f.at) : 'Changed ' + agoText(f.mtime), size(f.size)];
  text.append(el('div', 'file-row-meta', meta.join(' · ')));
  a.append(kindTag(f), text);
  return a;
}

function renderFiles(d, sid) {
  const body = $('#sheet-body');
  body.replaceChildren();
  // First the documents Claude wrote, edited or pointed you to; code, and files it only read, on request.
  const main = (f) => DOC_KINDS.has(f.kind) && f.how !== 'Read';
  const conv = filesState.all ? d.conversation : d.conversation.filter(main);
  const hidden = d.conversation.length - d.conversation.filter(main).length;
  const seen = new Set(d.conversation.map((f) => f.path));
  const folder = d.folder.filter((f) => !seen.has(f.path));
  if (d.conversation.length) {
    body.append(el('h3', 'sheet-sec', 'From this conversation'));
    for (const f of conv) body.append(fileRow(f, sid, true));
    if (!conv.length) body.append(el('p', 'sheet-note', 'No documents written or pointed to yet.'));
    if (hidden) {
      const b = el('button', 'link more-link', filesState.all ? 'Show only documents Claude wrote or pointed to'
        : 'Show ' + hidden + ' more (code, and files Claude only read)');
      b.type = 'button';
      b.addEventListener('click', () => { filesState.all = !filesState.all; renderFiles(d, sid); });
      body.append(b);
    }
  }
  if (folder.length) {
    body.append(el('h3', 'sheet-sec', 'Recently changed in ' + d.root.split('/').pop()));
    for (const f of folder) body.append(fileRow(f, sid, false));
  }
  if (!d.conversation.length && !folder.length) body.append(el('p', 'sheet-empty', 'No files in this conversation or its folder yet.'));
}

// ---- File viewer ----

const fileState = { sid: null, path: '', anchor: '', key: '', data: null, busy: false, wrap: true, sel: '', headings: [] };

async function openFile(sid, path, anchor) {
  const key = sid + '|' + path;
  const same = fileState.key === key && fileState.data;
  Object.assign(fileState, { sid, path, anchor, key });
  if (!same) {
    fileState.data = null;
    $('#file-name').textContent = path.split('/').pop();
    $('#file-sub').textContent = '';
    $('#file-meta').replaceChildren();
    $('#file-body').replaceChildren(el('p', 'empty', 'Loading…'));
    $('#file-toc').hidden = true;
    scrollTo(0, 0);
  }
  updateFab();
  try {
    const d = await getJSONOrError('/api/file?id=' + encodeURIComponent(sid) + '&path=' + encodeURIComponent(path));
    if (fileState.key !== key) return;
    fileState.data = d;
    renderFile();
    if (anchor) requestAnimationFrame(() => scrollToId('md-' + MD.slug(anchor)));
    else scrollTo(0, fileScroll[key] || 0);
  } catch (e) {
    if (fileState.key !== key) return;
    fileState.data = null;
    $('#file-body').replaceChildren(el('p', 'empty', e.message));
  }
}

function scrollToId(id) {
  const e = document.getElementById(id);
  if (!e) return;
  const head = $('#view-file .conv-top').getBoundingClientRect().height;
  scrollTo(0, e.getBoundingClientRect().top + scrollY - head - 10);
}

// How links and pictures inside a Markdown file behave in the viewer.
function mdContext(d) {
  const dir = d.path.slice(0, d.path.lastIndexOf('/') + 1);
  const join = (rel) => (rel.startsWith('/') || rel.startsWith('~') ? rel : dir + rel);
  return {
    wiki: true,
    link(dest) {
      if (dest.startsWith('#')) return { anchor: 'md-' + MD.slug(safeDecode(dest.slice(1))) };
      if (/^(https?:|mailto:)/i.test(dest)) return { href: dest, external: true };
      if (/^[a-z][a-z0-9+.-]*:/i.test(dest)) return null;
      const i = dest.indexOf('#');
      const target = join(safeDecode(i < 0 ? dest : dest.slice(0, i)));
      if (FILE_RE.test(target)) return { href: fileHref(fileState.sid, target, i < 0 ? '' : safeDecode(dest.slice(i + 1))) };
      return { note: 'Claude Watch can\'t open this kind of file.' };
    },
    image(src) {
      if (/^data:image\//i.test(src)) return src;
      if (/^[a-z][a-z0-9+.-]*:/i.test(src)) return null;  // from the web: not loaded
      return '/api/raw?id=' + encodeURIComponent(fileState.sid) + '&path=' + encodeURIComponent(join(safeDecode(src.split('#')[0])));
    },
  };
}

function pdfPages(d) {
  const box = el('div', 'pdf-pages');
  if (!d.pages) box.append(el('p', 'empty', 'This PDF has no pages.'));
  for (let i = 0; i < d.pages; i++) {
    const [pw, ph] = (d.sizes && d.sizes[i]) || [612, 792];
    const w = Math.min(3200, Math.max(1200, Math.round(pw * 2)));  // sharp when you zoom in; posters get more
    const fig = el('figure', 'pdf-page');
    const img = el('img');
    Object.assign(img, { loading: 'lazy', decoding: 'async', alt: 'Page ' + (i + 1) });
    img.style.aspectRatio = pw + ' / ' + ph;
    img.src = '/api/pdf?id=' + encodeURIComponent(fileState.sid) + '&path=' + encodeURIComponent(d.path) +
      '&page=' + i + '&w=' + w + '&v=' + encodeURIComponent(d.v);
    fig.append(img, el('figcaption', null, 'Page ' + (i + 1) + ' of ' + d.pages));
    box.append(fig);
  }
  return box;
}

function textView(text, cls) {
  const pre = el('pre', 'file-text' + (fileState.wrap ? '' : ' nowrap') + (cls ? ' ' + cls : ''), text);
  return pre;
}

function fileContent(d) {
  fileState.headings = [];
  if (d.kind === 'md') {
    const art = el('article', 'md-doc');
    const res = MD.render(d.text, mdContext(d));
    art.append(res.node);
    fileState.headings = res.headings;
    return art;
  }
  if (d.kind === 'csv') {
    const wrap = el('div', 'md-doc');
    wrap.append(MD.csv(d.text, /\.tsv$/i.test(d.path) ? '\t' : ','));
    return wrap;
  }
  if (d.kind === 'pdf') return pdfPages(d);
  if (d.kind === 'image') {
    const img = el('img', 'img-view');
    Object.assign(img, { src: d.raw, alt: d.name, decoding: 'async' });
    return img;
  }
  if (d.kind === 'office') {
    const c = el('div', 'open-card');
    const b = el('button', 'btn go', 'View');
    b.type = 'button';
    b.addEventListener('click', () => openOverlay(d));
    c.append(el('p', null, 'Your iPhone draws this kind of file itself. Tap Done to come back here. If it shows nothing, use Share… (above) to open it in another app.'), b);
    return c;
  }
  const box = el('div');
  if (d.kind === 'doc') box.append(el('p', 'file-note', 'Text only: the Mac turned this document into plain text, without its formatting.'));
  if (d.kind === 'html') box.append(el('p', 'file-note', 'The page\'s source. "Show as a page" (above) shows it as a page, without running its scripts.'));
  box.append(textView(d.text, d.kind === 'doc' ? 'prose' : ''));
  return box;
}

function renderFile() {
  const d = fileState.data;
  $('#file-name').textContent = d.name;
  $('#file-sub').textContent = d.dir;
  const meta = $('#file-meta');
  meta.replaceChildren(el('span', null, [KIND_LABEL[d.kind] || 'File', d.kind === 'pdf' ? d.pages + (d.pages === 1 ? ' page' : ' pages') : '',
    size(d.size), 'changed ' + agoText(d.mtime)].filter(Boolean).join(' · ')));
  // Never open the file itself in the app's window: a Home Screen app has no Back button there.
  if (d.kind === 'html') {
    const b = el('button', 'link', 'Show as a page');
    b.type = 'button';
    b.addEventListener('click', () => openOverlay(d));
    meta.append(' · ', b);
  }
  if (['pdf', 'image', 'office', 'doc'].includes(d.kind) && navigator.canShare) {
    const b = el('button', 'link', 'Share…');
    b.type = 'button';
    b.addEventListener('click', () => shareFile(d, b));
    meta.append(' · ', b);
  }
  if (d.kind === 'text' || d.kind === 'html') {
    const w = el('button', 'link', fileState.wrap ? 'Don\'t wrap lines' : 'Wrap lines');
    w.type = 'button';
    w.addEventListener('click', () => { fileState.wrap = !fileState.wrap; renderFile(); });
    meta.append(' · ', w);
  }
  $('#file-body').replaceChildren(fileContent(d));
  $('#file-toc').hidden = fileState.headings.length < 3;
  updateFab();
}

// A web page or an Office file, drawn by the iPhone inside the app, under a bar with Done.
function openOverlay(d) {
  const f = $('#overlay-frame');
  if (d.kind === 'html') f.setAttribute('sandbox', ''); else f.removeAttribute('sandbox');  // a page: no scripts
  f.src = d.raw;
  $('#overlay-title').textContent = d.name;
  $('#overlay').hidden = false;
  document.body.classList.add('overlay-open');
}

function closeOverlay() {
  if ($('#overlay').hidden) return;
  $('#overlay').hidden = true;
  $('#overlay-frame').src = 'about:blank';
  document.body.classList.remove('overlay-open');
}
$('#overlay-done').addEventListener('click', closeOverlay);

// Share…: the iPhone's share sheet, to open the file in another app (Files, Books, Numbers, …) or
// save it. That app then shows "◀ Claude Watch" at the top left to come back.
const shared = {};  // file version -> File, fetched on the first tap
async function shareFile(d, btn) {
  const key = d.path + '|' + d.v;
  if (!shared[key]) {
    if (d.size > 50 * 1048576) { toast('Too large to share from here.'); return; }
    btn.textContent = 'Preparing…';
    try {
      const blob = await (await fetch(d.raw, { cache: 'no-store' })).blob();
      shared[key] = new File([blob], d.name, { type: blob.type || 'application/octet-stream' });
    } catch (e) {
      btn.textContent = 'Share…';
      toast('Could not fetch the file: ' + e.message);
      return;
    }
  }
  const file = shared[key];
  btn.textContent = 'Share…';
  if (!navigator.canShare({ files: [file] })) { toast('This iPhone can\'t share this kind of file.'); return; }
  try {
    await navigator.share({ files: [file], title: d.name });
  } catch (e) {
    // iOS allows the share sheet only right after a tap; fetching may take longer. The file is ready now.
    if (e && e.name === 'NotAllowedError') toast('Ready: tap Share… again');
  }
}

async function pollFile() {
  const s = fileState;
  if (!s.data || s.busy) return;
  const key = s.key;
  s.busy = true;
  try {
    const d = await getJSON('/api/file?id=' + encodeURIComponent(s.sid) + '&path=' + encodeURIComponent(s.path) + '&v=' + encodeURIComponent(s.data.v));
    if (!d.unchanged && fileState.key === key && view === 'file') {
      const y = scrollY;
      fileState.data = d;
      renderFile();
      scrollTo(0, y);
      toast('Updated on the Mac');
    }
  } catch (_) { /* the banner says when the Mac is unreachable */ }
  s.busy = false;
}

// Taps inside a document: jump to a heading or footnote, or say why a link doesn't open.
$('#file-body').addEventListener('click', (e) => {
  const a = e.target.closest('a');
  if (!a) return;
  if (a.dataset.anchor) { e.preventDefault(); scrollToId(a.dataset.anchor); }
  else if (a.dataset.note) { e.preventDefault(); toast(a.dataset.note); }
});

$('#file-toc').addEventListener('click', () => {
  openSheet('Contents', 'toc', (body) => {
    body.replaceChildren();
    for (const hd of fileState.headings.filter((x) => x.level <= 3)) {
      const b = el('button', 'toc-row lvl-' + hd.level, hd.text);
      b.type = 'button';
      b.addEventListener('click', () => { closeSheet(); scrollToId(hd.id); });
      body.append(b);
    }
  });
});

// ---- Feedback on a file: a message to the session that names the file ----

function updateFab() {
  const r = fileState.sid && rowFor(fileState.sid);
  $('#file-feedback').hidden = !(view === 'file' && r && canAnswer());
}

function openFeedback() {
  const d = fileState.data;
  const sid = fileState.sid;
  const path = d ? d.path : fileState.path;
  const key = 'f:' + fileState.key;
  openSheet('Feedback', 'feedback', (body) => {
    const r = rowFor(sid);
    body.replaceChildren(el('div', 'sheet-ctx', path));
    const hint = !r ? 'This session isn\'t running.'
      : r.state === 'working' ? 'Claude is working. It reads this when it finishes what it\'s doing.'
        : r.state === 'needs_you' ? 'Claude is waiting for your answer to a request first. Answer that, then send this.'
          : r.wake ? 'Claude gets this right away, with the file\'s path.'
            : 'This session can take messages from your phone once it finishes its next reply on the Mac.';
    const ta = el('textarea', 'compose');
    ta.rows = 7;
    ta.placeholder = 'What should Claude change? Select text in the file to quote it here.';
    ta.value = drafts[key] || '';
    ta.addEventListener('input', () => { drafts[key] = ta.value; });
    const status = el('div', 'act-status');
    const buttons = [];
    const row = el('div', 'ans-actions');
    row.append(actButton('Send to Claude', 'go', buttons, () => {
      const text = ta.value.trim();
      if (!text) { ta.focus(); return; }
      runAct(buttons, status, { action: 'send', session: sid, text: 'Feedback on ' + path + ':\n\n' + text }, () => {
        ta.value = '';
        delete drafts[key];
        setTimeout(() => { if (sheet.kind === 'feedback') closeSheet(); }, 1200);
      });
    }));
    body.append(el('p', 'sheet-hint', hint), ta, row, status);
  });
}
$('#file-feedback').addEventListener('click', openFeedback);

// Select text in a file, then "Quote in feedback" adds it to your feedback as a quote.
document.addEventListener('selectionchange', () => {
  if (view !== 'file') return;
  const s = getSelection();
  const t = s && !s.isCollapsed ? s.toString().trim() : '';
  const ok = Boolean(t && s.anchorNode && $('#file-body').contains(s.anchorNode) && canAnswer() && rowFor(fileState.sid));
  fileState.sel = ok ? t : '';
  $('#file-quote').hidden = !ok;
});
$('#file-quote').addEventListener('pointerdown', (e) => e.preventDefault());  // keep the selection
$('#file-quote').addEventListener('click', () => {
  const t = fileState.sel;
  if (!t) return;
  const key = 'f:' + fileState.key;
  const quote = t.slice(0, 2000).split('\n').map((l) => '> ' + l).join('\n');
  drafts[key] = (drafts[key] ? drafts[key].replace(/\s*$/, '') + '\n\n' : '') + quote + '\n\n';
  try { getSelection().removeAllRanges(); } catch (_) { /* nothing selected */ }
  $('#file-quote').hidden = true;
  openFeedback();
});

// ---- Agents and background commands ----

function agentsLine(ag) {
  const parts = [];
  if (ag.agents) parts.push(ag.agents === 1 ? '1 agent running' : ag.agents + ' agents running');
  if (ag.tasks) parts.push(ag.tasks === 1 ? '1 background command' : ag.tasks + ' background commands');
  return parts.join(' · ');
}

// Under the spinner: what the agents are doing, one line; tap for the details.
function renderAgentBar(r) {
  const box = $('#conv-agentbar');
  const ag = r && r.agents;
  const key = ag ? [ag.agents, ag.tasks, ag.label].join('|') : '';
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.replaceChildren();
  if (!ag) return;
  const b = el('button', 'agentbar');
  b.type = 'button';
  const t = el('span', 'agentbar-text', agentsLine(ag) + (ag.label ? ' · ' + ag.label : ''));
  b.append(icon('Agents', '15'), t, el('span', 'chev', '›'));
  b.addEventListener('click', () => openAgents(r.hid));
  box.append(b);
}

const agentsState = { sid: null, data: null, busy: false, showDone: false, out: {} };
const STATUS_LABEL = { running: 'Running', done: 'Done', failed: 'Failed', stopped: 'Stopped', ended: 'Ended' };

function openAgents(sid) {
  if (agentsState.sid !== sid) Object.assign(agentsState, { sid, data: null, showDone: false, out: {} });
  openSheet('Agents and background work', 'agents', (body) => {
    if (agentsState.data) renderAgents(); else body.replaceChildren(el('p', 'sheet-empty', 'Loading…'));
  });
  loadAgents();
}

async function loadAgents() {
  if (agentsState.busy) return;
  const sid = agentsState.sid;
  agentsState.busy = true;
  try {
    const d = await getJSONOrError('/api/agents?id=' + encodeURIComponent(sid));
    if (agentsState.sid === sid) {
      agentsState.data = d;
      if (sheet.kind === 'agents') renderAgents();
    }
  } catch (e) {
    if (sheet.kind === 'agents' && !agentsState.data) $('#sheet-body').replaceChildren(el('p', 'sheet-empty', 'Could not load: ' + e.message));
  }
  agentsState.busy = false;
}

function modelName(m) {
  const x = String(m || '').match(/^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?/);
  return x ? x[1][0].toUpperCase() + x[1].slice(1) + ' ' + x[2] + (x[3] ? '.' + x[3] : '') : m ? m[0].toUpperCase() + m.slice(1) : '';
}

function took(a) {
  const end = a.ended || (a.status === 'running' ? Date.now() / 1000 - skew : a.last_at);
  return a.started && end ? elapsed(end - a.started) : '';
}

function agentRow(a, sid) {
  const row = el(a.viewable ? 'a' : 'div', 'ag-row s-' + a.status);
  if (a.viewable) row.href = '#/s/' + encodeURIComponent(sid) + '/a/' + encodeURIComponent(a.id || a.tuid);
  const head = el('div', 'ag-head');
  head.append(el('span', 'ag-dot'), el('span', 'ag-name', a.description), el('span', 'ag-status', STATUS_LABEL[a.status] || a.status));
  row.append(head);
  const meta = [a.type, modelName(a.model), a.background ? 'background' : '',
    a.status === 'running' ? 'started ' + agoText(a.started) : took(a) ? 'took ' + took(a) : '',
    a.tools ? a.tools + (a.tools === 1 ? ' tool call' : ' tool calls') : ''].filter(Boolean);
  row.append(el('div', 'ag-meta', meta.join(' · ')));
  if (a.status === 'running') {
    if (a.last) row.append(el('div', 'ag-step', '› ' + a.last));
    if (a.say) row.append(el('div', 'ag-say', a.say));
  } else if (a.summary) row.append(el('div', 'ag-say', a.summary));
  return row;
}

function taskRow(t, sid) {
  const row = el('div', 'ag-row task s-' + t.status);
  const head = el('button', 'ag-head');
  head.type = 'button';
  head.append(el('span', 'ag-dot'), el('span', 'ag-name', t.description || t.command), el('span', 'ag-status', STATUS_LABEL[t.status] || t.status));
  row.append(head);
  const meta = [t.tool === 'Monitor' ? 'monitor' : 'command', 'started ' + agoText(t.started),
    t.out_at ? 'last output ' + agoText(t.out_at) : ''].filter(Boolean);
  row.append(el('div', 'ag-meta', meta.join(' · ')));
  if (t.summary && t.status !== 'running') row.append(el('div', 'ag-say', t.summary));
  const out = el('div', 'task-out-wrap');
  const paint = () => {
    out.replaceChildren();
    if (!(t.id in agentsState.out)) return;
    if (t.command) out.append(el('pre', 'task-cmd', t.command));
    out.append(el('pre', 'task-out', agentsState.out[t.id] || '(no output yet)'));
  };
  head.addEventListener('click', async () => {
    if (t.id in agentsState.out) { delete agentsState.out[t.id]; paint(); return; }
    agentsState.out[t.id] = 'Loading…';
    paint();
    try {
      const j = await getJSONOrError('/api/task?id=' + encodeURIComponent(sid) + '&task=' + encodeURIComponent(t.id));
      agentsState.out[t.id] = j.text;
    } catch (e) { agentsState.out[t.id] = e.message; }
    paint();
    const pre = out.querySelector('.task-out');
    if (pre) pre.scrollTop = pre.scrollHeight;
  });
  paint();
  row.append(out);
  return row;
}

function renderAgents() {
  const body = $('#sheet-body');
  const d = agentsState.data;
  const sid = agentsState.sid;
  const y = body.scrollTop;
  body.replaceChildren();
  if (!d.agents.length && !d.tasks.length) {
    body.append(el('p', 'sheet-empty', 'This session hasn\'t started any agents or background commands.'));
    return;
  }
  if (d.agents.length) {
    body.append(el('h3', 'sheet-sec', 'Agents'));
    for (const a of d.agents) body.append(agentRow(a, sid));
  }
  if (d.tasks.length) {
    const run = d.tasks.filter((t) => t.status === 'running');
    const rest = d.tasks.filter((t) => t.status !== 'running');
    body.append(el('h3', 'sheet-sec', 'Background commands'));
    if (!run.length) body.append(el('p', 'sheet-note', 'None running.'));
    for (const t of run) body.append(taskRow(t, sid));
    if (rest.length) {
      const show = agentsState.showDone || rest.length <= 2;
      if (show) for (const t of rest) body.append(taskRow(t, sid));
      const b = el('button', 'link more-link', show && rest.length > 2 ? 'Hide finished commands' : 'Show ' + rest.length + ' finished');
      b.type = 'button';
      b.hidden = rest.length <= 2;
      b.addEventListener('click', () => { agentsState.showDone = !agentsState.showDone; renderAgents(); });
      body.append(b);
    }
  }
  body.scrollTop = y;
}

// ---- One agent's own conversation ----

const agentState = { sid: null, id: null, items: [], cursor: null, end: null, more: false, busy: false, info: null,
  openTools: new Set() };

function agentInfo() {
  const d = agentsState.sid === agentState.sid && agentsState.data;
  return d ? d.agents.find((a) => a.id === agentState.id || a.tuid === agentState.id) : null;
}

function agentHeader() {
  const a = agentInfo();
  $('#agent-name').textContent = a ? a.description : 'Agent';
  $('#agent-sub').textContent = a ? [STATUS_LABEL[a.status] || a.status, a.type, modelName(a.model)].filter(Boolean).join(' · ') : '';
  const w = $('#agent-working');
  w.replaceChildren();
  if (a && a.status === 'running') {
    const s = spinner({ hid: a.id, since: a.started, turn_tokens: 0 }, 'working-row');
    s.querySelector('.spin-meta').textContent = ' (' + elapsed(Date.now() / 1000 - skew - a.started) + (a.tools ? ' · ' + a.tools + ' tool calls' : '') + ')';
    w.append(s);
  }
}

async function openAgent(sid, id) {
  const same = agentState.sid === sid && agentState.id === id && agentState.items.length;
  linkCtx.sid = sid;
  if (agentsState.sid !== sid) Object.assign(agentsState, { sid, data: null, showDone: false, out: {} });
  if (!same) {
    Object.assign(agentState, { sid, id, items: [], cursor: null, end: null, more: false, busy: false });
    agentState.openTools.clear();
    $('#agent-conv').replaceChildren(el('p', 'empty', 'Loading…'));
    $('#agent-earlier').hidden = true;
  }
  agentHeader();
  loadAgents().then(agentHeader);
  if (same) return;
  agentState.busy = true;
  try {
    const j = await getJSONOrError('/api/history?id=' + encodeURIComponent(sid) + '&agent=' + encodeURIComponent(id));
    if (agentState.id !== id) return;
    Object.assign(agentState, { items: j.items, cursor: j.cursor, more: j.more, end: j.end });
    renderAgentConv(true);
  } catch (e) {
    if (agentState.id === id) $('#agent-conv').replaceChildren(el('p', 'empty', 'Could not load this agent: ' + e.message));
  } finally {
    if (agentState.id === id) agentState.busy = false;
  }
}

function renderAgentConv(stick) {
  linkCtx.sid = agentState.sid;
  renderItems($('#agent-conv'), agentState.items, agentState.openTools, true);
  $('#agent-earlier').hidden = !agentState.more;
  agentHeader();
  if (stick && view === 'agent') scrollTo(0, document.documentElement.scrollHeight);
}

async function pollAgent() {
  const s = agentState;
  if (!s.id || s.end == null || s.busy) return;
  const id = s.id;
  s.busy = true;
  try {
    loadAgents().then(() => { if (view === 'agent') agentHeader(); });
    const j = await getJSON('/api/history?id=' + encodeURIComponent(s.sid) + '&agent=' + encodeURIComponent(id) + '&since=' + s.end);
    if (s.id === id && !j.reset && j.items.length) {
      const stick = nearBottom();
      s.end = j.end;
      s.items = s.items.concat(j.items);
      renderAgentConv(stick);
    } else if (s.id === id && j.end) s.end = j.end;
  } catch (_) { /* try again on the next tick */ }
  s.busy = false;
}

$('#agent-earlier').addEventListener('click', async () => {
  const s = agentState;
  if (s.busy || !s.more) return;
  const id = s.id;
  s.busy = true;
  try {
    const j = await getJSON('/api/history?id=' + encodeURIComponent(s.sid) + '&agent=' + encodeURIComponent(id) + '&before=' + s.cursor);
    if (s.id === id) {
      const h0 = document.documentElement.scrollHeight;
      const y0 = scrollY;
      Object.assign(s, { items: j.items.concat(s.items), cursor: j.cursor, more: j.more });
      renderAgentConv(false);
      scrollTo(0, y0 + document.documentElement.scrollHeight - h0);
    }
  } catch (_) { /* try again */ }
  s.busy = false;
});

// ---- Polling ----

async function tick() {
  await refresh();
  if (conv.id) pollConv();
  if (view === 'file') pollFile();
  if (view === 'agent') pollAgent();
  if (sheet.kind === 'agents') loadAgents();
}

function schedule() {
  clearInterval(timer);
  if (document.visibilityState === 'visible') {
    tick();
    timer = setInterval(tick, 4000);
  }
}

// Back on screen: load a newer app version if there is one, otherwise refresh right away.
function resume() {
  if (document.visibilityState !== 'visible') { clearInterval(timer); return; }
  if (updateReady) { location.reload(); return; }
  schedule();
}

// Refresh button: spins, fetches fresh data, and picks up a newer app version.
$('#refresh').addEventListener('click', async () => {
  const b = $('#refresh');
  b.classList.remove('spin');
  void b.offsetWidth;  // restart the spin animation
  b.classList.add('spin');
  postJSON('/api/refresh-usage', {}).catch(() => {});  // ask the Mac for fresh plan numbers too
  await tick();
  if (updateReady) location.reload();
});
$('#refresh').addEventListener('animationend', () => $('#refresh').classList.remove('spin'));

// ---- Notifications ----

const standalone = navigator.standalone === true || matchMedia('(display-mode: standalone)').matches;

function b64u(s) {
  const bin = atob((s + '='.repeat((4 - (s.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(bin, (ch) => ch.charCodeAt(0));
}

async function postJSON(url, data) {
  const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || 'HTTP ' + r.status);
  return j;
}

async function sendTest(btn) {
  btn.disabled = true;
  btn.textContent = 'Sending…';
  try {
    const j = await postJSON('/api/test', {});
    const res = j.results || [];
    btn.textContent = res.some((x) => x.ok) ? 'Sent' : 'Failed: ' + ((res[0] && (res[0].error || res[0].status)) || 'no phone signed up');
  } catch (e) {
    btn.textContent = 'Failed: ' + e.message;
  }
  setTimeout(() => { btn.disabled = false; btn.textContent = 'Send a test'; }, 5000);
}

async function setupNotify() {
  const box = $('#notify');
  box.replaceChildren();
  // Until notifications are on, the setup sits above the list where it can't be missed.
  const place = (top) => { box.classList.toggle('pinned', top); if (top) list.before(box); else list.after(box); };
  place(true);
  if (!('serviceWorker' in navigator)) {
    box.append(el('p', null, 'This browser cannot receive notifications.'));
    return;
  }
  let reg;
  try {
    reg = await navigator.serviceWorker.register('/sw.js');
    await navigator.serviceWorker.ready;
  } catch (e) {
    box.append(el('p', null, 'Notifications could not start: ' + e.message));
    return;
  }
  if (!('PushManager' in window) || !('Notification' in window)) {
    box.append(el('p', null, standalone
      ? 'This iPhone cannot receive web notifications. It needs iOS 16.4 or later.'
      : 'To get notifications, add this page to your Home Screen: tap Share, then “Add to Home Screen”, and open it from there.'));
    return;
  }
  const sub = await reg.pushManager.getSubscription();
  if (Notification.permission === 'granted' && sub) {
    postJSON('/api/subscribe', sub.toJSON()).catch(() => {});
    const p = el('p', 'on', 'Notifications are on. ');
    const b = el('button', 'link', 'Send a test');
    b.addEventListener('click', () => sendTest(b));
    p.append(b);
    box.append(p);
    place(false);
    return;
  }
  if (Notification.permission === 'denied') {
    box.append(el('p', null, 'Notifications are blocked. Turn them on in Settings › Notifications › Claude Watch.'));
    return;
  }
  const btn = el('button', 'primary', 'Turn on notifications');
  const msg = el('p', 'hint', 'Get a notification when a session needs you while you are away from the Mac.');
  btn.addEventListener('click', async () => {
    btn.disabled = true;
    try {
      const perm = await Notification.requestPermission();
      if (perm !== 'granted') throw new Error('permission was not granted');
      const { key } = await (await fetch('/api/vapid-public-key')).json();
      const s = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64u(key) });
      await postJSON('/api/subscribe', s.toJSON());
      setupNotify();
    } catch (e) {
      btn.disabled = false;
      msg.textContent = 'Could not turn on notifications: ' + e.message;
    }
  });
  box.append(btn, msg);
}

// ---- Appearance (stored on this phone only) ----

function savedTheme() {
  try { return localStorage.getItem('cw-theme') || 'auto'; } catch (_) { return 'auto'; }
}

function applyTheme(t) {
  const root = document.documentElement;
  if (t === 'light' || t === 'dark') root.setAttribute('data-theme', t); else root.removeAttribute('data-theme');
  // Keep the status-bar colour in step with the chosen theme.
  $('#tc-light').setAttribute('content', t === 'dark' ? '#1b1a18' : '#f4f3ee');
  $('#tc-dark').setAttribute('content', t === 'light' ? '#f4f3ee' : '#1b1a18');
  try { if (t === 'auto') localStorage.removeItem('cw-theme'); else localStorage.setItem('cw-theme', t); } catch (_) { /* not saved */ }
}

function renderPrefs() {
  const box = $('#prefs');
  const cur = savedTheme();
  const seg = el('div', 'seg');
  seg.setAttribute('role', 'group');
  seg.setAttribute('aria-label', 'Appearance');
  for (const [value, label] of [['auto', 'Auto'], ['light', 'Light'], ['dark', 'Dark']]) {
    const b = el('button', null, label);
    b.type = 'button';
    b.setAttribute('aria-pressed', String(value === cur));
    b.addEventListener('click', () => { applyTheme(value); renderPrefs(); });
    seg.append(b);
  }
  box.replaceChildren(el('span', null, 'Appearance'), seg);
}

applyTheme(savedTheme());
renderPrefs();

document.addEventListener('visibilitychange', resume);
// iOS sometimes resumes a Home Screen app without a visibilitychange; these catch it.
window.addEventListener('pageshow', (e) => { if (e.persisted) resume(); });
window.addEventListener('focus', () => { if (Date.now() - lastOk > 10000) resume(); });
setInterval(updateConn, 5000);
route();
schedule();
setupNotify();
