'use strict';
// Markdown for the reader view (files opened from a session on the phone).
// Builds page elements straight from the text and never hands text to the browser's HTML parser,
// so nothing in a file can run code or load anything from the web. Covers CommonMark and GitHub's
// extensions (tables, task lists, strikethrough, autolinks, footnotes, alerts, <details>), a few
// inline HTML tags, and TeX math between dollar signs, drawn with Unicode and CSS (no library).
//   MD.render(text, ctx) -> { node: DocumentFragment, headings: [{ level, text, id }] }
//   MD.slug(text)        -> a GitHub-style heading slug
//   MD.csv(text, delim)  -> a table (in a sideways-scrolling box) for CSV and TSV files
// ctx (all optional): link(dest) -> {href, external} | {anchor} | {note} | null;
//   image(src) -> url | null; wiki: true turns [[name]] into links to name.md.
(function () {
  // ---- Small helpers ----

  const h = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const ASCII_PUNCT = '!"#$%&\'()*+,-./:;<=>?@[\\]^_`{|}~';
  const isWS = (ch) => ch === undefined || /\s/.test(ch);
  const isPunct = (ch) => ch !== undefined && (ASCII_PUNCT.includes(ch) || /[\p{P}\p{S}]/u.test(ch));
  const runLen = (s, i, ch) => { let k = i; while (s[k] === ch) k++; return k - i; };
  const count = (s, re) => (s.match(re) || []).length;
  const normRef = (s) => s.trim().replace(/\s+/g, ' ').toLowerCase();
  const safeDecode = (s) => { try { return decodeURIComponent(s); } catch (_) { return s; } };

  function slug(text) {
    return String(text == null ? '' : text).trim().toLowerCase()
      .replace(/[^\p{L}\p{N}\s_-]/gu, '').replace(/\s/g, '-');
  }

  function expandTabs(line) {
    if (!line.includes('\t')) return line;
    let out = '';
    for (const ch of line) out += ch === '\t' ? ' '.repeat(4 - (out.length % 4)) : ch;
    return out;
  }

  // ---- Character references (&amp; &#169; …) ----

  const ENT = {
    amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', ensp: ' ', emsp: ' ',
    thinsp: ' ', shy: '­', zwj: '‍', zwnj: '‌', ndash: '–', mdash: '—', hellip: '…',
    copy: '©', reg: '®', trade: '™', times: '×', divide: '÷', plusmn: '±', deg: '°', middot: '·',
    bull: '•', laquo: '«', raquo: '»', ldquo: '“', rdquo: '”', lsquo: '‘', rsquo: '’', sbquo: '‚',
    bdquo: '„', larr: '←', rarr: '→', harr: '↔', uarr: '↑', darr: '↓', lArr: '⇐', rArr: '⇒', hArr: '⇔',
    le: '≤', ge: '≥', ne: '≠', asymp: '≈', equiv: '≡', infin: '∞', minus: '−', check: '✓', cross: '✗',
    sect: '§', para: '¶', dagger: '†', Dagger: '‡', prime: '′', Prime: '″', frac12: '½', frac14: '¼',
    frac34: '¾', sup1: '¹', sup2: '²', sup3: '³', micro: 'µ', euro: '€', pound: '£', yen: '¥', cent: '¢',
    iexcl: '¡', iquest: '¿', sum: '∑', prod: '∏', radic: '√', part: '∂', nabla: '∇', isin: '∈',
    notin: '∉', cap: '∩', cup: '∪', sub: '⊂', sup: '⊃', sube: '⊆', supe: '⊇', and: '∧', or: '∨',
    not: '¬', forall: '∀', exist: '∃', empty: '∅', there4: '∴', loz: '◊', star: '☆', starf: '★',
    spades: '♠', clubs: '♣', hearts: '♥', diams: '♦', alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ',
    epsilon: 'ε', zeta: 'ζ', eta: 'η', theta: 'θ', iota: 'ι', kappa: 'κ', lambda: 'λ', mu: 'μ', nu: 'ν',
    xi: 'ξ', omicron: 'ο', pi: 'π', rho: 'ρ', sigma: 'σ', tau: 'τ', upsilon: 'υ', phi: 'φ', chi: 'χ',
    psi: 'ψ', omega: 'ω', Gamma: 'Γ', Delta: 'Δ', Theta: 'Θ', Lambda: 'Λ', Xi: 'Ξ', Pi: 'Π',
    Sigma: 'Σ', Phi: 'Φ', Psi: 'Ψ', Omega: 'Ω',
  };

  function entity(name) {
    if (name[0] === '#') {
      const code = name[1] === 'x' || name[1] === 'X' ? parseInt(name.slice(2), 16) : parseInt(name.slice(1), 10);
      if (!code || code > 0x10ffff || (code >= 0xd800 && code <= 0xdfff)) return '�';
      return String.fromCodePoint(code);
    }
    return has(ENT, name) ? ENT[name] : null;
  }
  const ENTITY_RE = /&(#\d{1,7}|#[xX][\da-fA-F]{1,6}|[a-zA-Z][a-zA-Z\d]{1,31});/g;
  const decodeEntities = (s) => String(s).replace(ENTITY_RE, (m, n) => { const c = entity(n); return c == null ? m : c; });
  const unescapeMd = (s) => decodeEntities(String(s).replace(/\\([!-/:-@[-`{-~])/g, '$1'));

  // ---- Entry point ----

  function render(src, ctx) {
    const st = { ctx: ctx || {}, refs: Object.create(null), notes: Object.create(null), noteIds: [],
      noteNum: Object.create(null), noteRefSeen: Object.create(null), headings: [], slugs: Object.create(null), depth: 0 };
    let text = String(src == null ? '' : src).replace(/\r\n?/g, '\n').replace(/\u0000/g, '�').replace(/^﻿/, '');
    const frag = document.createDocumentFragment();
    // YAML front matter at the very top: shown as a small box.
    const fm = /^---[ \t]*\n([\s\S]*?)\n(?:---|\.\.\.)[ \t]*(?:\n|$)/.exec(text);
    if (fm && /^[\w"'-][^\n]*:/m.test(fm[1])) {
      frag.append(h('pre', 'md-front', fm[1]));
      text = text.slice(fm[0].length);
    }
    blocks(defs(text.split('\n').map(expandTabs), st), frag, st);
    if (st.noteIds.length) frag.append(footnotes(st));
    return { node: frag, headings: st.headings };
  }

  // ---- Blocks ----

  const FENCE_RE = /^( {0,3})(`{3,}|~{3,})(.*)$/;
  const FENCE_CLOSE_RE = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;
  const ATX_RE = /^ {0,3}(#{1,6})(?=[ \t]|$)(.*)$/;
  const HR_RE = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
  const QUOTE_RE = /^ {0,3}>/;
  const SETEXT_RE = /^ {0,3}(=+|-+)[ \t]*$/;
  const MATH_RE = /^ {0,3}(\$\$|\\\[)(.*)$/;
  const DETAILS_RE = /^ {0,3}<details(?=[\s>])([^>]*)>(.*)$/i;
  const COMMENT_RE = /^ {0,3}<!--/;
  const TAGLINE_RE = /^ {0,3}<\/?([a-zA-Z][\w-]*)(?:\s[^<>]*)?\/?>[ \t]*$/;
  const BLOCK_TAG_RE = /^ {0,3}<\/?(div|p|center|details|summary|table|thead|tbody|tr|td|th|section|article|figure|figcaption|picture|source|hr|br|img|h[1-6]|ul|ol|li|dl|dt|dd|blockquote|pre|header|footer|nav|aside|main)(?=[\s>/])/i;

  function fenceOpen(line) {
    const m = FENCE_RE.exec(line);
    if (!m || (m[2][0] === '`' && m[3].includes('`'))) return null;
    return { indent: m[1].length, fence: m[2], info: m[3].trim() };
  }

  // Pre-pass: link reference definitions and footnote definitions (outside fenced code).
  function defs(lines, st) {
    const out = [];
    let fence = null;
    for (let i = 0; i < lines.length; i++) {
      const l = lines[i];
      if (fence) {
        const c = FENCE_CLOSE_RE.exec(l);
        if (c && c[1][0] === fence[0] && c[1].length >= fence.length) fence = null;
        out.push(l);
        continue;
      }
      const f = fenceOpen(l);
      if (f) { fence = f.fence; out.push(l); continue; }
      const prev = out.length ? out[out.length - 1] : '';
      const canStart = !prev.trim() || ATX_RE.test(prev) || HR_RE.test(prev);  // not inside a paragraph
      let m = canStart && /^ {0,3}\[\^([^\]\s]+)\]:[ \t]?(.*)$/.exec(l);
      if (m) {
        const body = [m[2]];
        while (i + 1 < lines.length) {
          const nx = lines[i + 1];
          if (/^ {2,}\S/.test(nx)) { body.push(nx.replace(/^ {1,4}/, '')); i++; continue; }
          if (!nx.trim() && /^ {2,}\S/.test(lines[i + 2] || '')) { body.push(''); i++; continue; }
          break;
        }
        if (!has(st.notes, m[1])) st.notes[m[1]] = body.join('\n');
        continue;
      }
      m = canStart && /^ {0,3}\[([^\]\n]+)\]:[ \t]*(?:<([^>\n]*)>|(\S+))(?:[ \t]+(?:"([^"]*)"|'([^']*)'|\(([^)]*)\)))?[ \t]*$/.exec(l);
      if (m && m[1][0] !== '^') {
        const k = normRef(m[1]);
        if (k && !has(st.refs, k)) st.refs[k] = { dest: unescapeMd(m[2] != null ? m[2] : m[3]), title: unescapeMd(m[4] || m[5] || m[6] || '') };
        continue;
      }
      out.push(l);
    }
    return out;
  }

  function blocks(lines, parent, st) {
    if (++st.depth > 40) {  // absurdly deep nesting: show the rest as plain text
      parent.append(h('p', null, lines.join('\n')));
      st.depth--;
      return;
    }
    const n = lines.length;
    let i = 0;
    while (i < n) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      let m;
      // Fenced code (```math draws the math instead; ```latex and ```tex stay code, as on GitHub,
      // since they usually hold LaTeX source such as a paper section)
      const f = fenceOpen(line);
      if (f) {
        const buf = [];
        const strip = f.indent ? new RegExp('^ {0,' + f.indent + '}') : null;
        for (i++; i < n; i++) {
          const c = FENCE_CLOSE_RE.exec(lines[i]);
          if (c && c[1][0] === f.fence[0] && c[1].length >= f.fence.length) { i++; break; }
          buf.push(strip ? lines[i].replace(strip, '') : lines[i]);
        }
        const lang = f.info.split(/\s+/)[0];
        parent.append(/^(math|katex)$/i.test(lang) ? mathBlock(buf.join('\n')) : codeBlock(buf.join('\n'), lang));
        continue;
      }
      // Display math: $$ … $$ or \[ … \] (on one line or several)
      if ((m = MATH_RE.exec(line))) {
        const close = m[1] === '$$' ? '$$' : '\\]';
        const k = m[2].indexOf(close);
        let end = -1;
        if (k < 0) for (let j = i + 1; j < Math.min(n, i + 300); j++) if (lines[j].includes(close)) { end = j; break; }
        if (k >= 0 || end >= 0) {
          let tex;
          if (k >= 0) { tex = m[2].slice(0, k); i++; }
          else { tex = [m[2], ...lines.slice(i + 1, end), lines[end].slice(0, lines[end].indexOf(close))].join('\n'); i = end + 1; }
          parent.append(mathBlock(tex));
          continue;
        }
      }
      // HTML comment: hidden (text after it on the same line stays)
      if (COMMENT_RE.test(line)) {
        let j = i, e = -1;
        for (; j < n; j++) { e = lines[j].indexOf('-->', j === i ? line.indexOf('<!--') + 4 : 0); if (e >= 0) break; }
        if (j >= n) { i = n; continue; }
        const rest = lines[j].slice(e + 3);
        if (rest.trim()) { lines = lines.slice(); lines[j] = rest; i = j; } else i = j + 1;
        continue;
      }
      // <details> with an optional <summary>: a section that opens on a tap
      if ((m = DETAILS_RE.exec(line))) { i = details(lines, i, m, parent, st); continue; }
      // Headings
      if ((m = ATX_RE.exec(line))) {
        heading(parent, m[1].length, m[2].replace(/(^|[ \t]+)#+[ \t]*$/, '').trim(), st);
        i++;
        continue;
      }
      if (HR_RE.test(line)) { parent.append(h('hr')); i++; continue; }
      // Block quote (lazy continuation lines too); GitHub alerts start with > [!NOTE]
      if (QUOTE_RE.test(line)) {
        const buf = [];
        let para = false;
        while (i < n) {
          const l = lines[i];
          if (QUOTE_RE.test(l)) {
            const c = l.replace(/^ {0,3}> ?/, '');
            buf.push(c);
            para = Boolean(c.trim()) && !fenceOpen(c);
            i++;
            continue;
          }
          if (para && l.trim() && !startsBlock(lines, i, true)) { buf.push(l); i++; continue; }
          break;
        }
        parent.append(quote(buf, st));
        continue;
      }
      if (listItem(line)) { i = list(lines, i, parent, st); continue; }
      if (line.includes('|') && i + 1 < n && isTableStart(line, lines[i + 1])) { i = table(lines, i, parent, st); continue; }
      // Indented code
      if (/^ {4,}\S/.test(line)) {
        const buf = [];
        while (i < n && (/^ {4}/.test(lines[i]) || !lines[i].trim())) { buf.push(lines[i].slice(4)); i++; }
        while (buf.length && !buf[buf.length - 1].trim()) buf.pop();
        parent.append(codeBlock(buf.join('\n'), ''));
        continue;
      }
      // A line that is only an HTML tag (<div align="center">, </p> …): skip the tag, keep what's inside
      if ((m = TAGLINE_RE.exec(line)) && KNOWN_TAGS.has(m[1].toLowerCase())) {
        const tag = m[1].toLowerCase();
        if (tag === 'img') { const p = h('p'); inline(p, line.trim(), st); parent.append(p); }
        else if (tag === 'hr') parent.append(h('hr'));
        i++;
        continue;
      }
      // Paragraph, or a setext heading (text underlined with === or ---)
      const buf = [line];
      let setext = 0;
      for (i++; i < n; i++) {
        const l = lines[i];
        if (!l.trim()) break;
        const sx = SETEXT_RE.exec(l);
        if (sx) { setext = sx[1][0] === '=' ? 1 : 2; i++; break; }
        if (startsBlock(lines, i, true)) break;
        buf.push(l);
      }
      const body = buf.map((s) => s.replace(/^[ \t]+/, '')).join('\n').replace(/[ \t]+$/, '');
      if (setext) heading(parent, setext, body, st);
      else { const p = h('p'); inline(p, body, st); parent.append(p); }
    }
    st.depth--;
  }

  // Can line i start a block here (inPara: it would interrupt a paragraph)?
  function startsBlock(lines, i, inPara) {
    const l = lines[i];
    if (fenceOpen(l) || MATH_RE.test(l) || ATX_RE.test(l) || QUOTE_RE.test(l) || HR_RE.test(l) ||
        COMMENT_RE.test(l) || DETAILS_RE.test(l)) return true;
    if (BLOCK_TAG_RE.test(l) && TAGLINE_RE.test(l)) return true;
    const li = listItem(l);
    if (li && (!inPara || (li.content.trim() && (!li.ordered || li.start === 1)))) return true;
    return l.includes('|') && i + 1 < lines.length && isTableStart(l, lines[i + 1]);
  }

  function heading(parent, level, text, st) {
    const e = h('h' + level);
    inline(e, text, st);
    const base = slug(e.textContent) || 'section';
    let id = base;
    for (let k = 1; st.slugs[id]; k++) id = base + '-' + k;
    st.slugs[id] = true;
    e.id = 'md-' + id;
    st.headings.push({ level, text: e.textContent, id: e.id });
    parent.append(e);
  }

  function codeBlock(text, lang) {
    const pre = h('pre', 'md-pre');
    if (lang) pre.dataset.lang = lang.slice(0, 24);
    pre.append(h('code', null, text));
    return pre;
  }

  function mathBlock(tex) {
    const d = h('div', 'md-math');
    d.append(texNode(tex.trim(), true));
    return d;
  }

  function quote(buf, st) {
    const a = /^[ \t]*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*$/i.exec(buf[0] || '');
    if (a) {
      const kind = a[1].toLowerCase();
      const box = h('div', 'md-alert md-alert-' + kind);
      box.append(h('div', 'md-alert-title', kind[0].toUpperCase() + kind.slice(1)));
      blocks(buf.slice(1), box, st);
      return box;
    }
    const q = h('blockquote');
    blocks(buf, q, st);
    return q;
  }

  function details(lines, i, m, parent, st) {
    const d = h('details', 'md-details');
    if (/(^|\s)open(\s|=|$)/i.test(m[1])) d.open = true;
    const body = [m[2]];
    let depth = 1 + count(m[2], /<details(?=[\s>])/gi) - count(m[2], /<\/details\s*>/gi);
    for (i++; depth > 0 && i < lines.length; i++) {
      depth += count(lines[i], /<details(?=[\s>])/gi) - count(lines[i], /<\/details\s*>/gi);
      body.push(lines[i]);
    }
    let src = body.join('\n');
    const close = src.toLowerCase().lastIndexOf('</details');
    if (depth <= 0 && close >= 0) src = src.slice(0, close) + src.slice(close).replace(/^<\/details\s*>/i, '');
    const summary = h('summary');
    const label = h('span', 'md-summary');  // one box beside the marker, however many tags it holds
    const sm = /^\s*<summary[^>]*>([\s\S]*?)<\/summary\s*>/i.exec(src);
    if (sm) {
      inline(label, sm[1].trim().replace(/\s*\n\s*/g, ' '), st);
      src = src.slice(sm[0].length);
    } else label.textContent = 'Details';
    summary.append(label);
    const inner = h('div', 'md-details-body');
    blocks(src.split('\n'), inner, st);
    d.append(summary, inner);
    parent.append(d);
    return i;
  }

  // ---- Lists ----

  function listItem(l) {
    const m = /^( {0,3})([-*+]|(\d{1,9})([.)]))(?:([ \t]+)(.*)|[ \t]*)$/.exec(l);
    if (!m) return null;
    const markW = m[1].length + m[2].length;
    const sp = m[5] ? m[5].length : 0;
    let content = m[6] || '';
    let ci = markW + 1;
    if (content) {
      if (sp <= 4) ci = markW + sp;
      else content = ' '.repeat(sp - 1) + content;  // the item starts with indented code
    }
    return { ordered: Boolean(m[3]), start: m[3] ? parseInt(m[3], 10) : 1, marker: m[3] ? m[4] : m[2], ci, content };
  }

  function list(lines, i, parent, st) {
    const n = lines.length;
    const first = listItem(lines[i]);
    const el = h(first.ordered ? 'ol' : 'ul', 'md-list');
    if (first.ordered && first.start !== 1) el.start = first.start;
    const items = [];
    let cur = null, blank = false, loose = false;
    while (i < n) {
      const l = lines[i];
      if (!l.trim()) { if (cur) cur.lines.push(''); blank = true; i++; continue; }
      const ind = /^ */.exec(l)[0].length;
      const li = listItem(l);
      if (li && li.ordered === first.ordered && li.marker === first.marker && (!cur || ind < cur.ci) && !HR_RE.test(l)) {
        if (cur && blank) loose = true;
        cur = { ci: li.ci, lines: [li.content], inner: false };
        items.push(cur);
        blank = false;
        i++;
        continue;
      }
      if (cur && ind >= cur.ci) {
        // A blank line, then more of this item at its own indent (not a nested list): a loose list.
        if (blank && ind < cur.ci + 4 && !listItem(l.slice(cur.ci)) && cur.lines.some((x) => x.trim())) cur.inner = true;
        cur.lines.push(l.slice(cur.ci));
        blank = false;
        i++;
        continue;
      }
      const last = cur ? cur.lines[cur.lines.length - 1] : '';
      if (cur && !blank && last.trim() && !startsBlock(lines, i, true)) { cur.lines.push(l.trimStart()); i++; continue; }
      break;
    }
    if (loose || items.some((it) => it.inner)) el.classList.add('loose');
    for (const it of items) {
      while (it.lines.length && !it.lines[it.lines.length - 1].trim()) it.lines.pop();
      const li = h('li');
      let box = null;
      const t = /^\[([ xX])\](?:[ \t]+|$)/.exec(it.lines[0] || '');
      if (t) {
        const done = t[1] !== ' ';
        box = h('span', 'task-box' + (done ? ' done' : ''), done ? '✓' : '');
        box.setAttribute('role', 'img');
        box.setAttribute('aria-label', done ? 'Done' : 'Not done');
        it.lines[0] = it.lines[0].slice(t[0].length);
        li.className = 'task';
      }
      blocks(it.lines, li, st);
      if (box) {
        const p = li.firstElementChild;
        if (p && p.tagName === 'P') p.prepend(box); else li.prepend(box);
      }
      el.append(li);
    }
    parent.append(el);
    return i;
  }

  // ---- Tables ----

  function splitRow(l) {
    let s = l.trim();
    if (s.startsWith('|')) s = s.slice(1);
    if (s.endsWith('|') && !s.endsWith('\\|')) s = s.slice(0, -1);
    const cells = [];
    let cur = '';
    for (let k = 0; k < s.length; k++) {
      if (s[k] === '\\' && s[k + 1] === '|') { cur += '|'; k++; continue; }
      if (s[k] === '|') { cells.push(cur.trim()); cur = ''; continue; }
      cur += s[k];
    }
    cells.push(cur.trim());
    return cells;
  }

  function isTableStart(head, delim) {
    if (!/^ {0,3}\|?[ \t]*:?-+:?[ \t]*(\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$/.test(delim)) return false;
    if (!delim.includes('|') && !/^\s*\|/.test(head)) return false;
    return splitRow(head).length === splitRow(delim).length;
  }

  function table(lines, i, parent, st) {
    const head = splitRow(lines[i]);
    const aligns = splitRow(lines[i + 1]).map((c) =>
      (c.startsWith(':') && c.endsWith(':') ? 'center' : c.endsWith(':') ? 'right' : c.startsWith(':') ? 'left' : ''));
    const wrap = h('div', 'md-table');
    const t = h('table');
    const thead = h('thead');
    const tr = h('tr');
    head.forEach((c, k) => tr.append(cell('th', c, aligns[k], st)));
    thead.append(tr);
    t.append(thead);
    const tbody = h('tbody');
    for (i += 2; i < lines.length; i++) {
      const l = lines[i];
      if (!l.trim() || !l.includes('|') || (!/^\s*\|/.test(l) && startsBlock(lines, i, false))) break;
      const cells = splitRow(l);
      const row = h('tr');
      for (let k = 0; k < head.length; k++) row.append(cell('td', cells[k] || '', aligns[k], st));
      tbody.append(row);
    }
    if (tbody.children.length) t.append(tbody);
    wrap.append(t);
    parent.append(wrap);
    return i;
  }

  function cell(tag, text, align, st) {
    const c = h(tag);
    if (align) c.style.textAlign = align;
    inline(c, text, st);
    return c;
  }

  // ---- Footnotes ----

  const noteSlug = (id) => slug(id) || encodeURIComponent(id);

  function noteRef(id, st) {
    if (!has(st.noteNum, id)) { st.noteIds.push(id); st.noteNum[id] = st.noteIds.length; }
    const sup = h('sup', 'md-fnref');
    const a = h('a', 'md-a', String(st.noteNum[id]));
    a.dataset.anchor = 'md-fn-' + noteSlug(id);
    a.tabIndex = 0;
    a.setAttribute('role', 'link');
    if (!st.noteRefSeen[id]) { st.noteRefSeen[id] = true; a.id = 'md-fnref-' + noteSlug(id); }
    sup.append(a);
    return sup;
  }

  function footnotes(st) {
    const sec = h('section', 'md-notes');
    const ol = h('ol');
    for (let k = 0; k < st.noteIds.length; k++) {  // a note may cite further notes, so the list can grow
      const id = st.noteIds[k];
      const li = h('li');
      li.id = 'md-fn-' + noteSlug(id);
      blocks(st.notes[id].split('\n'), li, st);
      const back = h('a', 'md-a md-fn-back', '↩');
      back.dataset.anchor = 'md-fnref-' + noteSlug(id);
      back.tabIndex = 0;
      back.setAttribute('role', 'link');
      back.setAttribute('aria-label', 'Back to the text');
      const last = li.lastElementChild;
      (last && last.tagName === 'P' ? last : li).append(' ', back);
      ol.append(li);
    }
    sec.append(ol);
    return sec;
  }

  // ---- Inline ----

  const SPECIAL = /[\\`$<![*_~&\nhw]/g;  // characters that may start something; plain text in between is copied

  function inline(parent, text, st, noLinks) {
    const toks = [];
    let buf = '';
    const flush = () => { if (buf) { toks.push(buf); buf = ''; } };
    const push = (node) => { flush(); toks.push(node); };
    const ctx = st.ctx;
    const n = text.length;
    const lastClose = text.lastIndexOf(']');  // no ] after a [ means no link there: skip the search
    const lastTagClose = Object.create(null);  // is there a </tag anywhere after pos? (many unclosed tags stay fast)
    const closeAfter = (tag, pos) => {
      if (!(tag in lastTagClose)) lastTagClose[tag] = text.toLowerCase().lastIndexOf('</' + tag);
      return lastTagClose[tag] >= pos;
    };
    let i = 0;
    while (i < n) {
      SPECIAL.lastIndex = i;
      const sm = SPECIAL.exec(text);
      const next = sm ? sm.index : n;
      if (next > i) { buf += text.slice(i, next); i = next; continue; }
      const c = text[i];
      let m;
      if (c === '\\') {
        const d = text[i + 1];
        if (d === '(' || d === '[') {  // \( … \) and \[ … \] math
          const e = text.indexOf(d === '(' ? '\\)' : '\\]', i + 2);
          if (e > i + 2) { push(texNode(text.slice(i + 2, e), d === '[')); i = e + 2; continue; }
        }
        if (d === '\n') { push(h('br')); i += 2; continue; }
        if (d !== undefined && ASCII_PUNCT.includes(d)) { buf += d; i += 2; continue; }
        buf += c;
        i++;
        continue;
      }
      if (c === '`') {
        const len = runLen(text, i, '`');
        const end = closeTicks(text, i + len, len);
        if (end < 0) { buf += text.slice(i, i + len); i += len; continue; }
        let code = text.slice(i + len, end).replace(/\n/g, ' ');
        if (code.length > 1 && code[0] === ' ' && code[code.length - 1] === ' ' && code.trim()) code = code.slice(1, -1);
        push(h('code', null, code));
        i = end + len;
        continue;
      }
      if (c === '$') {
        const mm = inlineMath(text, i);
        if (mm) { push(texNode(mm.tex, mm.display)); i = mm.end; continue; }
        buf += c;
        i++;
        continue;
      }
      if (c === '<') {
        const r = angle(text, i, st, noLinks, closeAfter);
        if (r) { if (r.node) push(r.node); i = r.end; continue; }
        buf += c;
        i++;
        continue;
      }
      if (c === '!' && text[i + 1] === '[') {
        const r = i + 1 < lastClose ? linkAt(text, i + 1, st) : null;
        if (r) { push(image(r.dest, plainAlt(r.label), r.title, st)); i = r.end; continue; }
        buf += c;
        i++;
        continue;
      }
      if (c === '[') {
        if (text[i + 1] === '^' && (m = /^\[\^([^\]\s]+)\]/.exec(text.slice(i, i + 200))) && has(st.notes, m[1])) {
          push(noteRef(m[1], st));
          i += m[0].length;
          continue;
        }
        if (text[i + 1] === '[' && ctx.wiki && !noLinks && (m = /^\[\[([^\]|\n]+)(?:\|([^\]\n]+))?\]\]/.exec(text.slice(i, i + 500)))) {
          const target = m[1].trim();
          const a = link(/\.[A-Za-z0-9]{1,8}$/.test(target) ? target : target + '.md', '', st);
          a.textContent = (m[2] || target).trim();
          push(a);
          i += m[0].length;
          continue;
        }
        if (!noLinks && i < lastClose) {
          const r = linkAt(text, i, st);
          if (r) {
            const a = link(r.dest, r.title, st);
            inline(a, r.label, st, true);
            push(a);
            i = r.end;
            continue;
          }
        }
        buf += c;
        i++;
        continue;
      }
      if (c === '*' || c === '_' || c === '~') {
        const len = runLen(text, i, c);
        if (c === '~' && len > 2) { buf += text.slice(i, i + len); i += len; continue; }
        const before = i > 0 ? text[i - 1] : undefined;
        const after = text[i + len];
        const lf = !isWS(after) && (!isPunct(after) || isWS(before) || isPunct(before));
        const rf = !isWS(before) && (!isPunct(before) || isWS(after) || isPunct(after));
        let open = lf, close = rf;
        if (c === '_') { open = lf && (!rf || isPunct(before)); close = rf && (!lf || isPunct(after)); }
        flush();
        toks.push({ delim: c, n: len, orig: len, open, close });
        i += len;
        continue;
      }
      if (c === '&') {
        m = /^&(#\d{1,7}|#[xX][\da-fA-F]{1,6}|[a-zA-Z][a-zA-Z\d]{1,31});/.exec(text.slice(i, i + 40));
        const ch = m && entity(m[1]);
        if (ch != null) { buf += ch; i += m[0].length; continue; }
        buf += c;
        i++;
        continue;
      }
      if (c === '\n') {  // two trailing spaces: a line break; otherwise a space
        if (/ {2,}$/.test(buf)) { buf = buf.replace(/ +$/, ''); push(h('br')); } else buf = buf.replace(/ +$/, '') + ' ';
        i++;
        while (text[i] === ' ') i++;
        continue;
      }
      // h / w: a bare web address at the start of a word
      if (!noLinks && (text.startsWith('http', i) || text.startsWith('www.', i)) && !/[\p{L}\p{N}_\/.:@-]/u.test(text[i - 1] || ' ')) {
        m = /^(?:https?:\/\/|www\.)[^\s<>]+/.exec(text.slice(i, i + 2048));
        const url = m ? trimUrl(m[0]) : '';
        if (url && /[\p{L}\p{N}]/u.test(url.replace(/^(?:https?:\/\/|www\.)/, ''))) {
          const a = link(url.startsWith('www.') ? 'https://' + url : url, '', st);
          a.textContent = url;
          push(a);
          i += url.length;
          continue;
        }
      }
      buf += c;
      i++;
    }
    flush();
    emphasis(toks);
    for (const t of toks) parent.append(t && t.delim ? t.delim.repeat(t.n) : t);
  }

  function closeTicks(s, from, len) {
    let k = from;
    while ((k = s.indexOf('`', k)) >= 0) {
      const l = runLen(s, k, '`');
      if (l === len) return k;
      k += l;
    }
    return -1;
  }

  // $…$ like pandoc: no space just inside the dollars, and no digit right after the closing one
  // ("about $76 at $4.89/hr" stays text). $$…$$ inside a paragraph is display math.
  function inlineMath(s, i) {
    if (s[i + 1] === '$') {
      const e = s.indexOf('$$', i + 2);
      return e > i + 2 && s.slice(i + 2, e).trim() ? { tex: s.slice(i + 2, e), display: true, end: e + 2 } : null;
    }
    if (isWS(s[i + 1])) return null;
    const stop = Math.min(s.length, i + 3000);
    for (let k = i + 1; k < stop; k++) {
      const ch = s[k];
      if (ch === '\\') { k++; continue; }
      if (ch === '$') {
        if (/\s/.test(s[k - 1]) || /\d/.test(s[k + 1] || '')) return null;
        return { tex: s.slice(i + 1, k), display: false, end: k + 1 };
      }
    }
    return null;
  }

  function trimUrl(u) {
    for (;;) {
      const last = u[u.length - 1];
      if (last === undefined) return u;
      if ('?!.,:;*_~\'"'.includes(last)) { u = u.slice(0, -1); continue; }
      if (last === ')' && count(u, /\(/g) < count(u, /\)/g)) { u = u.slice(0, -1); continue; }
      if (/&[a-zA-Z0-9]+;$/.test(u)) { u = u.replace(/&[a-zA-Z0-9]+;$/, ''); continue; }
      return u;
    }
  }

  const plainAlt = (label) => decodeEntities(label.replace(/\\([!-/:-@[-`{-~])/g, '$1')
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/[*_`~]+/g, '')).trim();

  // [text](dest "title"), [text][ref], [ref][], [ref]: the parts, or null.
  function linkAt(s, i, st) {
    let depth = 0, k = i;
    const stop = Math.min(s.length, i + 4000);
    for (; k < stop; k++) {
      const ch = s[k];
      if (ch === '\\') { k++; continue; }
      if (ch === '`') {
        const len = runLen(s, k, '`');
        const e = closeTicks(s, k + len, len);
        k = (e >= 0 ? e + len : k + len) - 1;
        continue;
      }
      if (ch === '[') { if (++depth > 32) return null; } else if (ch === ']' && --depth === 0) break;
    }
    if (k >= stop) return null;
    const label = s.slice(i + 1, k);
    let j = k + 1;
    if (s[j] === '(') {
      j++;
      while (j < s.length && /[ \t\n]/.test(s[j])) j++;
      let dest = '';
      if (s[j] === '<') {
        const e = s.indexOf('>', j);
        if (e < 0 || s.slice(j, e).includes('\n')) return null;
        dest = s.slice(j + 1, e);
        j = e + 1;
      } else {
        const start = j;
        let d = 0;
        for (; j < s.length; j++) {
          const ch = s[j];
          if (ch === '\\' && j + 1 < s.length) { j++; continue; }
          if (ch === '(') d++;
          else if (ch === ')') { if (d === 0) break; d--; } else if (/\s/.test(ch)) break;
        }
        dest = s.slice(start, j);
      }
      while (j < s.length && /[ \t\n]/.test(s[j])) j++;
      let title = '';
      const q = s[j];
      if (q === '"' || q === "'" || q === '(') {
        const e = s.indexOf(q === '(' ? ')' : q, j + 1);
        if (e < 0) return null;
        title = s.slice(j + 1, e);
        j = e + 1;
        while (j < s.length && /[ \t\n]/.test(s[j])) j++;
      }
      if (s[j] !== ')') return null;
      return { label, dest: unescapeMd(dest), title: unescapeMd(title), end: j + 1 };
    }
    if (s[j] === '[') {
      const e = s.indexOf(']', j + 1);
      if (e >= 0 && !s.slice(j + 1, e).includes('[')) {
        const named = s.slice(j + 1, e).trim();
        const def = st.refs[normRef(named || label)];
        if (def) return { label, dest: def.dest, title: def.title, end: e + 1 };
        if (named) return null;
      }
    }
    const def = label.trim() ? st.refs[normRef(label)] : null;
    return def ? { label, dest: def.dest, title: def.title, end: k + 1 } : null;
  }

  function defaultLink(dest) {
    if (/^(https?:|mailto:)/i.test(dest)) return { href: dest, external: true };
    if (dest.startsWith('#')) return { anchor: 'md-' + slug(safeDecode(dest.slice(1))) };
    return null;
  }

  function link(dest, title, st) {
    const spec = st.ctx.link ? st.ctx.link(dest) : defaultLink(dest);
    const a = h('a', 'md-a');
    if (spec && spec.href && !/^\s*(javascript|vbscript|data|file):/i.test(spec.href)) {
      a.href = spec.href;
      if (spec.external) { a.target = '_blank'; a.rel = 'noopener noreferrer'; }
    } else if (spec && (spec.anchor || spec.note)) {
      if (spec.anchor) a.dataset.anchor = spec.anchor; else a.dataset.note = spec.note;
      a.tabIndex = 0;
      a.setAttribute('role', 'link');
    } else a.className = 'md-a md-a-off';
    if (title) a.title = title;
    return a;
  }

  function image(src, alt, title, st) {
    const ctx = st.ctx;
    const url = ctx.image ? ctx.image(src) : (/^data:image\/(png|gif|jpe?g|webp|svg\+xml)[;,]/i.test(src) ? src : null);
    if (!url || /^\s*(javascript|vbscript|file):/i.test(url)) return imgOff(alt, src, false);
    const img = h('img', 'md-img');
    img.alt = alt || '';
    if (title) img.title = title;
    img.loading = 'lazy';
    img.decoding = 'async';
    img.addEventListener('error', () => img.replaceWith(imgOff(alt, src, true)), { once: true });
    img.src = url;
    return img;
  }

  function imgOff(alt, src, broken) {
    const name = alt || String(src || '').split(/[/?#]/).filter(Boolean).pop() || 'Image';
    return h('span', 'md-img-off', name + (broken ? ' (image not found)' : ' (image not shown)'));
  }

  // Inline HTML, read by our own small tag reader (never the browser's HTML parser).
  const TAG_RE = /^<(\/?)([a-zA-Z][a-zA-Z0-9-]*)((?:\s+[^\s"'<>/=]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?)*)\s*(\/?)>/;
  const PAIRED = { b: 'strong', strong: 'strong', i: 'em', em: 'em', u: 'u', s: 'del', del: 'del', strike: 'del',
    ins: 'ins', mark: 'mark', sub: 'sub', sup: 'sup', kbd: 'kbd', code: 'code', tt: 'code', small: 'small',
    span: 'span', abbr: 'abbr', q: 'q', cite: 'cite', var: 'var', samp: 'samp', font: 'span', big: 'span', a: 'a' };
  const LITERAL = new Set(['code', 'tt', 'kbd', 'samp']);
  // Real HTML element names. Anything else that looks like a tag (<pid>, <session-id>, <your message>)
  // is a placeholder in prose and stays as text.
  const KNOWN_TAGS = new Set(('a abbr address article aside audio b bdi bdo big blockquote body br button canvas caption ' +
    'center cite code col colgroup data dd del details dfn dialog div dl dt em embed fieldset figcaption figure font ' +
    'footer form h1 h2 h3 h4 h5 h6 head header hgroup hr html i iframe img input ins kbd label legend li link main map ' +
    'mark math menu meta meter nav noscript object ol optgroup option output p param picture pre progress q rp rt ' +
    'ruby s samp script section select small source span strike strong style sub summary sup svg table tbody td ' +
    'template textarea tfoot th thead time title tr track tt u ul var video wbr').split(' '));
  const DROP = new Set(['script', 'style', 'iframe', 'object', 'noscript', 'template', 'svg', 'math', 'textarea', 'select']);

  function angle(s, i, st, noLinks, closeAfter) {
    const rest = s.slice(i, i + 4000);
    let m;
    if (rest.startsWith('<!--')) { const e = s.indexOf('-->', i + 4); return { node: null, end: e < 0 ? s.length : e + 3 }; }
    if ((m = /^<([a-zA-Z][a-zA-Z0-9+.-]{1,31}:[^\s<>]*)>/.exec(rest))) {
      const a = noLinks ? h('span') : link(m[1], '', st);
      a.textContent = m[1];
      return { node: a, end: i + m[0].length };
    }
    if ((m = /^<([a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*)>/.exec(rest))) {
      const a = noLinks ? h('span') : link('mailto:' + m[1], '', st);
      a.textContent = m[1];
      return { node: a, end: i + m[0].length };
    }
    if (!(m = TAG_RE.exec(rest)) || !KNOWN_TAGS.has(m[2].toLowerCase())) return null;
    const end = i + m[0].length;
    const tag = m[2].toLowerCase();
    if (m[1]) return { node: null, end };  // a closing tag on its own: dropped
    const attrs = parseAttrs(m[3]);
    if (tag === 'br') return { node: h('br'), end };
    if (tag === 'hr') return { node: h('hr'), end };
    if (tag === 'img') {
      const img = image(attrs.src || '', attrs.alt || '', attrs.title || '', st);
      // width="60" and the like: kept as attributes (not styles), so the page's policy allows them
      for (const k of ['width', 'height']) if (/^\d{1,4}$/.test(attrs[k] || '') && img.tagName === 'IMG') img[k] = Number(attrs[k]);
      return { node: img, end };
    }
    if (DROP.has(tag) && !m[4]) {  // <script>, <style> …: dropped with everything inside them
      const c = closeAfter(tag, end) ? findClose(s, end, tag) : null;
      return { node: null, end: c ? c.end : s.length };
    }
    const target = PAIRED[tag];
    if (target && !m[4] && closeAfter(tag, end)) {
      const c = findClose(s, end, tag);
      if (c) {
        let node;
        if (tag === 'a') {
          node = noLinks || attrs.href == null ? h('span') : link(attrs.href, attrs.title || '', st);
          if (attrs.id || attrs.name) node.id = 'md-' + slug(attrs.id || attrs.name);
        } else node = h(target);
        if (tag === 'abbr' && attrs.title) node.title = attrs.title;
        const inner = s.slice(end, c.start);
        if (LITERAL.has(tag)) node.textContent = decodeEntities(inner);
        else inline(node, inner, st, noLinks || tag === 'a');
        return { node, end: c.end };
      }
    }
    return { node: null, end };  // other tags are dropped; the text around them stays
  }

  function parseAttrs(src) {
    const out = Object.create(null);
    const re = /([^\s"'>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
    let m;
    while ((m = re.exec(src || ''))) out[m[1].toLowerCase()] = decodeEntities(m[2] ?? m[3] ?? m[4] ?? '');
    return out;
  }

  // The matching </tag>, looked for in the next 20,000 characters only (many unclosed tags stay fast).
  function findClose(s, from, tag) {
    const win = s.slice(from, from + 20000);
    const re = new RegExp('<(/?)' + tag + '(?=[\\s>/])[^<>]*>', 'gi');
    let depth = 1, m;
    while ((m = re.exec(win))) {
      if (m[1]) { if (--depth === 0) return { start: from + m.index, end: from + m.index + m[0].length }; } else if (!/\/>$/.test(m[0])) depth++;
    }
    return null;
  }

  // CommonMark's delimiter algorithm for * and _ (em, strong), plus ~ and ~~ (del).
  function emphasis(toks) {
    let from = 0;
    for (;;) {
      let ci = -1;
      for (let k = from; k < toks.length; k++) {
        const t = toks[k];
        if (t && t.delim && t.close && t.n > 0) { ci = k; break; }
      }
      if (ci < 0) return;
      const closer = toks[ci];
      let oi = -1;
      for (let k = ci - 1; k >= 0; k--) {
        const t = toks[k];
        if (!t || !t.delim || t.delim !== closer.delim || !t.open || t.n <= 0) continue;
        if (closer.delim === '~') { if (t.n === closer.n) { oi = k; break; } continue; }
        if ((t.close || closer.open) && (t.orig + closer.orig) % 3 === 0 && (t.orig % 3 !== 0 || closer.orig % 3 !== 0)) continue;
        oi = k;
        break;
      }
      if (oi < 0) { from = ci + 1; continue; }
      const opener = toks[oi];
      const use = closer.delim === '~' ? closer.n : opener.n >= 2 && closer.n >= 2 ? 2 : 1;
      const el = document.createElement(closer.delim === '~' ? 'del' : use === 2 ? 'strong' : 'em');
      for (const t of toks.slice(oi + 1, ci)) el.append(t && t.delim ? t.delim.repeat(t.n) : t);
      opener.n -= use;
      closer.n -= use;
      const repl = [];
      if (opener.n > 0) repl.push(opener);
      repl.push(el);
      if (closer.n > 0) repl.push(closer);
      toks.splice(oi, ci - oi + 1, ...repl);
      from = oi + (opener.n > 0 ? 1 : 0) + 1;  // a closer with some left over tries again
    }
  }

  // ---- Math: TeX drawn with Unicode and CSS ----

  const GREEK = {
    alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ', epsilon: 'ϵ', varepsilon: 'ε', zeta: 'ζ', eta: 'η',
    theta: 'θ', vartheta: 'ϑ', iota: 'ι', kappa: 'κ', varkappa: 'ϰ', lambda: 'λ', mu: 'μ', nu: 'ν', xi: 'ξ',
    omicron: 'ο', pi: 'π', varpi: 'ϖ', rho: 'ρ', varrho: 'ϱ', sigma: 'σ', varsigma: 'ς', tau: 'τ',
    upsilon: 'υ', phi: 'ϕ', varphi: 'φ', chi: 'χ', psi: 'ψ', omega: 'ω', digamma: 'ϝ',
  };
  const GREEK_UP = {
    Gamma: 'Γ', Delta: 'Δ', Theta: 'Θ', Lambda: 'Λ', Xi: 'Ξ', Pi: 'Π', Sigma: 'Σ', Upsilon: 'Υ', Phi: 'Φ',
    Psi: 'Ψ', Omega: 'Ω', varGamma: 'Γ', varDelta: 'Δ', varTheta: 'Θ', varLambda: 'Λ', varXi: 'Ξ',
    varPi: 'Π', varSigma: 'Σ', varUpsilon: 'Υ', varPhi: 'Φ', varPsi: 'Ψ', varOmega: 'Ω',
  };
  const SYM = {
    ell: 'ℓ', hbar: 'ℏ', hslash: 'ℏ', imath: 'ı', jmath: 'ȷ', Re: 'ℜ', Im: 'ℑ', aleph: 'ℵ', beth: 'ℶ',
    wp: '℘', infty: '∞', partial: '∂', nabla: '∇', emptyset: '∅', varnothing: '∅', forall: '∀',
    exists: '∃', nexists: '∄', neg: '¬', lnot: '¬', top: '⊤', bot: '⊥', angle: '∠', measuredangle: '∡',
    triangle: '△', square: '□', Box: '□', blacksquare: '■', Diamond: '◇', diamond: '⋄', star: '⋆',
    dagger: '†', ddagger: '‡', checkmark: '✓', prime: '′', degree: '°', sharp: '♯', flat: '♭',
    natural: '♮', clubsuit: '♣', spadesuit: '♠', heartsuit: '♡', diamondsuit: '♢', surd: '√',
    complement: '∁', therefore: '∴', because: '∵', S: '§', P: '¶', copyright: '©', pounds: '£',
    ldots: '…', dots: '…', dotsc: '…', dotso: '…', dotsb: '⋯', dotsm: '⋯', dotsi: '⋯', cdots: '⋯',
    vdots: '⋮', ddots: '⋱', iddots: '⋰', langle: '⟨', rangle: '⟩', lceil: '⌈', rceil: '⌉', lfloor: '⌊',
    rfloor: '⌋', lvert: '|', rvert: '|', vert: '|', lVert: '‖', rVert: '‖', Vert: '‖', lbrace: '{',
    rbrace: '}', lbrack: '[', rbrack: ']', backslash: '\\', colon: ':', '|': '‖', '{': '{', '}': '}',
    '%': '%', $: '$', '#': '#', '&': '&', _: '_', ' ': ' ', ',': ' ', ':': ' ', '>': ' ',
    ';': ' ', '!': '', '/': '/', quad: ' ', qquad: '  ', enspace: ' ',
    thinspace: ' ', medspace: ' ', thickspace: ' ', negthinspace: '', negmedspace: '',
    space: ' ', nobreakspace: ' ', textbackslash: '\\', textasciitilde: '~', textunderscore: '_',
  };
  const OPS = {
    pm: '±', mp: '∓', times: '×', div: '÷', cdot: '·', centerdot: '·', ast: '∗', circ: '∘', bullet: '∙',
    oplus: '⊕', ominus: '⊖', otimes: '⊗', oslash: '⊘', odot: '⊙', cup: '∪', cap: '∩', sqcup: '⊔',
    sqcap: '⊓', vee: '∨', lor: '∨', wedge: '∧', land: '∧', setminus: '∖', smallsetminus: '∖', uplus: '⊎',
    amalg: '⨿', wr: '≀', dotplus: '∔', ltimes: '⋉', rtimes: '⋊',
    le: '≤', leq: '≤', ge: '≥', geq: '≥', leqslant: '⩽', geqslant: '⩾', leqq: '≦', geqq: '≧', ne: '≠',
    neq: '≠', ll: '≪', gg: '≫', lll: '⋘', ggg: '⋙', lt: '<', gt: '>', approx: '≈', approxeq: '≊',
    sim: '∼', simeq: '≃', cong: '≅', equiv: '≡', propto: '∝', doteq: '≐', triangleq: '≜', coloneqq: '≔',
    coloneq: '≔', eqqcolon: '≕', models: '⊨', vdash: '⊢', dashv: '⊣', vDash: '⊨', prec: '≺', succ: '≻',
    preceq: '⪯', succeq: '⪰', lesssim: '≲', gtrsim: '≳', lessapprox: '⪅', gtrapprox: '⪆', asymp: '≍',
    bowtie: '⋈', nless: '≮', ngtr: '≯', nleq: '≰', ngeq: '≱', nsim: '≁', ncong: '≇', nequiv: '≢',
    in: '∈', notin: '∉', ni: '∋', owns: '∋', subset: '⊂', supset: '⊃', subseteq: '⊆', supseteq: '⊇',
    subsetneq: '⊊', supsetneq: '⊋', nsubseteq: '⊈', sqsubset: '⊏', sqsupset: '⊐', sqsubseteq: '⊑',
    sqsupseteq: '⊒', mid: '∣', nmid: '∤', parallel: '∥', nparallel: '∦', perp: '⊥',
    to: '→', rightarrow: '→', leftarrow: '←', gets: '←', leftrightarrow: '↔', Rightarrow: '⇒',
    Leftarrow: '⇐', Leftrightarrow: '⇔', implies: '⟹', impliedby: '⟸', iff: '⟺', mapsto: '↦',
    longmapsto: '⟼', longrightarrow: '⟶', longleftarrow: '⟵', longleftrightarrow: '⟷',
    Longrightarrow: '⟹', Longleftarrow: '⟸', Longleftrightarrow: '⟺', uparrow: '↑', downarrow: '↓',
    updownarrow: '↕', Uparrow: '⇑', Downarrow: '⇓', nearrow: '↗', searrow: '↘', swarrow: '↙', nwarrow: '↖',
    hookrightarrow: '↪', hookleftarrow: '↩', rightharpoonup: '⇀', leftharpoonup: '↼',
    rightleftharpoons: '⇌', leftrightharpoons: '⇋', leadsto: '⇝', rightsquigarrow: '⇝',
    twoheadrightarrow: '↠', circlearrowleft: '↺', circlearrowright: '↻', curvearrowright: '↷',
  };
  const BIG = { sum: '∑', prod: '∏', coprod: '∐', int: '∫', iint: '∬', iiint: '∭', oint: '∮', bigcup: '⋃',
    bigcap: '⋂', bigvee: '⋁', bigwedge: '⋀', bigoplus: '⨁', bigotimes: '⨂', bigodot: '⨀', bigsqcup: '⨆',
    biguplus: '⨄' };
  const FN = { log: 'log', ln: 'ln', lg: 'lg', exp: 'exp', sin: 'sin', cos: 'cos', tan: 'tan', cot: 'cot',
    sec: 'sec', csc: 'csc', sinh: 'sinh', cosh: 'cosh', tanh: 'tanh', coth: 'coth', arcsin: 'arcsin',
    arccos: 'arccos', arctan: 'arctan', arg: 'arg', deg: 'deg', det: 'det', dim: 'dim', gcd: 'gcd',
    hom: 'hom', ker: 'ker', Pr: 'Pr', min: 'min', max: 'max', sup: 'sup', inf: 'inf', lim: 'lim',
    liminf: 'lim inf', limsup: 'lim sup', argmax: 'arg max', argmin: 'arg min' };
  const LIM_FN = new Set(['min', 'max', 'sup', 'inf', 'lim', 'liminf', 'limsup', 'argmax', 'argmin', 'det', 'gcd', 'Pr']);
  const ACC = { hat: '̂', widehat: '̂', tilde: '̃', widetilde: '̃', bar: '̄',
    vec: '⃗', dot: '̇', ddot: '̈', check: '̌', breve: '̆', acute: '́',
    grave: '̀', mathring: '̊' };
  const LETTERLIKE = {
    bb: { C: 'ℂ', H: 'ℍ', N: 'ℕ', P: 'ℙ', Q: 'ℚ', R: 'ℝ', Z: 'ℤ' },
    cal: { B: 'ℬ', E: 'ℰ', F: 'ℱ', H: 'ℋ', I: 'ℐ', L: 'ℒ', M: 'ℳ', R: 'ℛ', e: 'ℯ', g: 'ℊ', o: 'ℴ' },
    frak: { C: 'ℭ', H: 'ℌ', I: 'ℑ', R: 'ℜ', Z: 'ℨ' },
  };
  const ALPHA_BASE = { bb: [0x1d538, 0x1d552, 0x1d7d8], cal: [0x1d49c, 0x1d4b6, 0], frak: [0x1d504, 0x1d51e, 0] };

  function alphabet(kind, text) {
    const ex = LETTERLIKE[kind];
    const [A, a, zero] = ALPHA_BASE[kind];
    let out = '';
    for (const ch of text) {
      if (has(ex, ch)) out += ex[ch];
      else if (ch >= 'A' && ch <= 'Z') out += String.fromCodePoint(A + ch.charCodeAt(0) - 65);
      else if (ch >= 'a' && ch <= 'z') out += String.fromCodePoint(a + ch.charCodeAt(0) - 97);
      else if (zero && ch >= '0' && ch <= '9') out += String.fromCodePoint(zero + ch.charCodeAt(0) - 48);
      else if (ch !== ' ') out += ch;
    }
    return out;
  }

  function texNode(src, display) {
    const box = h('span', display ? 'm m-display' : 'm');
    try {
      texSeq({ s: String(src), i: 0, display: Boolean(display), depth: 0 }, box, null);
    } catch (_) {
      box.className = 'm m-raw';
      box.replaceChildren(document.createTextNode(src));
    }
    return box;
  }

  function texSeq(p, parent, closer) {
    if (++p.depth > 60) throw new Error('nested too deeply');
    const s = p.s;
    while (p.i < s.length) {
      const c = s[p.i];
      if (closer && c === closer) { p.i++; break; }
      if (c === '}') { p.i++; continue; }  // a stray closing brace
      const atom = texAtom(p, parent);
      if (atom != null) parent.append(scripts(p, atom));
    }
    p.depth--;
  }

  // Leading + − ± (at the start, or after an operator, an opening bracket or a comma) hug what follows.
  function unaryHere(parent) {
    const last = parent.lastChild;
    if (!last) return true;
    if (last.nodeType === 1 && last.classList.contains('m-op')) return true;
    return /[([{,⟨⌈⌊= ]$/.test(last.textContent);
  }

  function op(ch, parent, maybeUnary) {
    const e = h('span', 'm-op', ch);
    if (maybeUnary && unaryHere(parent)) e.classList.add('m-un');
    return e;
  }

  function texAtom(p, parent) {
    const s = p.s;
    const c = s[p.i];
    if (c === ' ' || c === '\n' || c === '\t') { p.i++; return null; }
    if (c === '{') { p.i++; const g = h('span', 'm-g'); texSeq(p, g, '}'); return g; }
    if (c === '\\') return texCommand(p, parent);
    if (c === '^' || c === '_') return h('span', 'm-g');  // a script with nothing before it
    p.i++;
    if (c === '~') return document.createTextNode(' ');
    if (c === '&') return document.createTextNode(' ');
    if (/[A-Za-z]/.test(c)) return h('span', 'm-v', c);
    if (/[0-9]/.test(c)) {
      let num = c;
      while (p.i < s.length && (/[0-9]/.test(s[p.i]) || (s[p.i] === '.' && /[0-9]/.test(s[p.i + 1] || '')))) num += s[p.i++];
      return document.createTextNode(num);
    }
    if (c === '-') return op('−', parent, true);
    if (c === '+') return op('+', parent, true);
    if (c === '=' || c === '<' || c === '>') return op(c, parent, false);
    if (c === '*') return op('∗', parent, false);
    if (c === ':') return op(':', parent, false);
    if (c === "'") return document.createTextNode('′');
    if (c === ',' || c === ';') return document.createTextNode(c + ' ');
    return document.createTextNode(c);
  }

  function texArg(p) {
    const s = p.s;
    while (p.i < s.length && /\s/.test(s[p.i])) p.i++;
    const g = h('span', 'm-g');
    if (p.i >= s.length) return g;
    if (s[p.i] === '{') { p.i++; texSeq(p, g, '}'); return g; }
    if (s[p.i] === '\\') { const a = texCommand(p, g); if (a != null) g.append(a); return g; }
    const c = s[p.i++];
    if (/[A-Za-z]/.test(c)) g.append(h('span', 'm-v', c));
    else if (c === '-') g.append(op('−', g, true));
    else g.append(c === "'" ? '′' : c);
    return g;
  }

  // A raw text argument: {…} (nesting-aware) or one character.
  function texText(p) {
    const s = p.s;
    while (p.i < s.length && /\s/.test(s[p.i])) p.i++;
    if (s[p.i] !== '{') return p.i < s.length ? s[p.i++] : '';
    let depth = 0;
    const start = p.i + 1;
    for (; p.i < s.length; p.i++) {
      if (s[p.i] === '\\') { p.i++; continue; }
      if (s[p.i] === '{') depth++;
      else if (s[p.i] === '}' && --depth === 0) { const t = s.slice(start, p.i); p.i++; return textUnescape(t); }
    }
    return textUnescape(s.slice(start));
  }

  const textUnescape = (t) => t.replace(/\\([%$#&_{}])/g, '$1').replace(/\\[,;:]/g, ' ').replace(/~/g, ' ')
    .replace(/``/g, '“').replace(/''/g, '”');

  function texOpt(p) {
    const s = p.s;
    let k = p.i;
    while (k < s.length && /\s/.test(s[k])) k++;
    if (s[k] !== '[') return '';
    const e = s.indexOf(']', k);
    if (e < 0) return '';
    p.i = e + 1;
    return s.slice(k + 1, e);
  }

  function wrapArg(p, cls) {
    const e = h('span', cls);
    e.append(texArg(p));
    return e;
  }

  function lastText(node) {
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    let last = null;
    while (walker.nextNode()) if (walker.currentNode.data.trim()) last = walker.currentNode;
    return last;
  }

  function addMark(node, mark) {
    if (node.nodeType === 3) { node.data += mark; return node; }
    const t = lastText(node);
    if (t) t.data = t.data.replace(/\s*$/, (sp) => mark + sp); else node.append(mark);
    return node;
  }

  function stack(base, top, bot, cls) {
    const w = h('span', cls || 'm-limits');
    if (top) { const t = h('span', 'm-lim-top'); t.append(top); w.append(t); w.classList.add('m-hastop'); }
    const b = h('span', 'm-lim-base');
    b.append(base);
    w.append(b);
    if (bot) { const t = h('span', 'm-lim-bot'); t.append(bot); w.append(t); }
    return w;
  }

  function texCommand(p, parent) {
    const s = p.s;
    p.i++;  // the backslash
    let name;
    const word = /^[A-Za-z]+/.exec(s.slice(p.i, p.i + 40));
    if (word) { name = word[0]; p.i += name.length; } else { name = s[p.i] || ''; p.i++; }
    if (name === '\\') return h('br');
    if (!name) return null;
    if (has(GREEK, name)) return h('span', 'm-v', GREEK[name]);
    if (has(GREEK_UP, name)) return document.createTextNode(GREEK_UP[name]);
    if (has(SYM, name)) return SYM[name] ? document.createTextNode(SYM[name]) : null;
    if (has(OPS, name)) return op(OPS[name], parent, name === 'pm' || name === 'mp');
    if (has(BIG, name)) {
      const e = h('span', 'm-big', BIG[name]);
      if (p.display && !/int$/.test(name)) e.dataset.limits = '1';
      return e;
    }
    if (has(FN, name)) {
      const e = h('span', 'm-fn', FN[name]);
      if (p.display && LIM_FN.has(name)) e.dataset.limits = '1';
      return e;
    }
    if (has(ACC, name)) {
      const arg = texArg(p);
      if ((name === 'bar' || name === 'widehat' || name === 'widetilde') && [...arg.textContent.trim()].length > 1) {
        const e = h('span', 'm-over');
        e.append(arg);
        return e;
      }
      return addMark(arg, ACC[name]);
    }
    switch (name) {
      case 'frac': case 'dfrac': case 'tfrac': case 'cfrac': {
        const f = h('span', 'm-frac');
        const a = h('span', 'm-num');
        const b = h('span', 'm-den');
        a.append(texArg(p));
        b.append(texArg(p));
        f.append(a, b);
        return f;
      }
      case 'binom': case 'dbinom': case 'tbinom': case 'choose': {
        const w = h('span', 'm-binom');
        const f = h('span', 'm-frac m-nobar');
        const a = h('span', 'm-num');
        const b = h('span', 'm-den');
        a.append(texArg(p));
        b.append(texArg(p));
        f.append(a, b);
        const paren = (ch) => { const d = h('span', 'm-bigdelim', ch); d.style.fontSize = '1.9em'; return d; };
        w.append(paren('('), f, paren(')'));
        return w;
      }
      case 'sqrt': {
        const idx = texOpt(p);
        const w = h('span', 'm-sqrt');
        if (idx) w.append(h('span', 'm-root', idx));
        w.append(h('span', 'm-surd', '√'));
        const r = h('span', 'm-rad');
        r.append(texArg(p));
        w.append(r);
        return w;
      }
      case 'text': case 'textrm': case 'textnormal': case 'mbox': case 'textup': case 'hbox': case 'textsf': case 'textmd':
        return h('span', 'm-text', texText(p));
      case 'textbf': return h('span', 'm-text m-bf', texText(p));
      case 'textit': case 'emph': case 'textsl': return h('span', 'm-text m-it', texText(p));
      case 'texttt': return h('span', 'm-text m-tt', texText(p));
      case 'mathrm': case 'mathup': case 'mathnormal': return wrapArg(p, 'm-rm');
      case 'operatorname': {
        const starred = s[p.i] === '*';
        if (starred) p.i++;
        const e = wrapArg(p, 'm-fn');
        if (p.display && starred) e.dataset.limits = '1';
        return e;
      }
      case 'mathbf': return wrapArg(p, 'm-bf');
      case 'boldsymbol': case 'bm': case 'pmb': return wrapArg(p, 'm-bf m-bfit');
      case 'mathit': return wrapArg(p, 'm-it');
      case 'mathsf': return wrapArg(p, 'm-sf');
      case 'mathtt': return wrapArg(p, 'm-tt');
      case 'mathbb': case 'Bbb': case 'mathbbm': case 'mathds': return document.createTextNode(alphabet('bb', texText(p)));
      case 'mathcal': case 'mathscr': case 'cal': return document.createTextNode(alphabet('cal', texText(p)));
      case 'mathfrak': return document.createTextNode(alphabet('frak', texText(p)));
      case 'overline': return wrapArg(p, 'm-over');
      case 'underline': return wrapArg(p, 'm-under');
      case 'boxed': return wrapArg(p, 'm-boxed');
      case 'fbox': return h('span', 'm-boxed m-text', texText(p));
      case 'cancel': case 'bcancel': case 'xcancel': return wrapArg(p, 'm-cancel');
      case 'overbrace': case 'underbrace': {
        const e = wrapArg(p, name === 'overbrace' ? 'm-over' : 'm-under');
        e.dataset.limits = '1';
        return e;
      }
      case 'overset': case 'stackrel': { const top = texArg(p); return stack(texArg(p), top, null, 'm-limits'); }
      case 'underset': { const bot = texArg(p); return stack(texArg(p), null, bot, 'm-limits'); }
      case 'xrightarrow': case 'xleftarrow': case 'xRightarrow': case 'xLeftarrow': {
        const under = texOpt(p);
        const top = texArg(p);
        const arrow = op({ xrightarrow: '⟶', xleftarrow: '⟵', xRightarrow: '⟹', xLeftarrow: '⟸' }[name], parent, false);
        return stack(arrow, top, under ? h('span', 'm-text', under) : null, 'm-limits');
      }
      case 'substack': {
        const w = h('span', 'm-substack');
        for (const row of splitTop(texText(p), 'row')) {
          const line = h('span', 'm-substack-row');
          texSeq({ s: row, i: 0, display: false, depth: p.depth }, line, null);
          w.append(line);
        }
        return w;
      }
      case 'not': {
        while (s[p.i] === ' ') p.i++;
        if (s[p.i] === '=') { p.i++; return op('≠', parent, false); }
        const nx = texAtom(p, parent);
        return nx == null ? null : addMark(nx, '̸');
      }
      case 'left': case 'right': case 'middle': case 'big': case 'Big': case 'bigg': case 'Bigg':
      case 'bigl': case 'bigr': case 'Bigl': case 'Bigr': case 'biggl': case 'biggr': case 'Biggl': case 'Biggr':
      case 'bigm': case 'Bigm': case 'biggm': case 'Biggm': {
        while (p.i < s.length && /\s/.test(s[p.i])) p.i++;
        if (s[p.i] === '.') { p.i++; return null; }
        return texAtom(p, parent);  // the delimiter itself, at its normal size
      }
      case 'displaystyle': case 'textstyle': case 'scriptstyle': case 'scriptscriptstyle': case 'limits':
      case 'nolimits': case 'nonumber': case 'notag': case 'allowbreak': case 'nobreak': case 'centering':
      case 'qedhere': case 'protect': case 'relax':
        return null;
      case 'label': case 'color': texText(p); return null;
      case 'tag': { if (s[p.i] === '*') p.i++; return h('span', 'm-tag', '(' + texText(p) + ')'); }
      case 'textcolor': case 'colorbox': texText(p); return texArg(p);
      case 'href': texText(p); return texArg(p);
      case 'url': return h('span', 'm-text m-tt', texText(p));
      case 'pmod': {
        const e = h('span', 'm-g');
        e.append(' (', h('span', 'm-fn', 'mod'), ' ', texArg(p), ')');
        return e;
      }
      case 'bmod': case 'mod': return op('mod', parent, false);
      case 'begin': return texEnv(p);
      case 'end': texText(p); return null;
      case 'hspace': case 'vspace': { if (s[p.i] === '*') p.i++; texText(p); return document.createTextNode(' '); }
      case 'kern': case 'mkern': case 'mskip': case 'hskip': {
        const d = /^\s*-?[\d.]+\s*[a-z]{2}/.exec(s.slice(p.i, p.i + 20));
        if (d) p.i += d[0].length;
        return document.createTextNode(' ');
      }
      case 'phantom': case 'hphantom': case 'vphantom': texArg(p); return null;
      case 'mathbin': case 'mathrel': case 'mathop': case 'mathord': case 'mathopen': case 'mathclose':
      case 'mathpunct': case 'mathinner': case 'smash': case 'mathstrut': case 'ensuremath':
        return name === 'mathstrut' ? null : texArg(p);
      default:
        return h('span', 'm-cmd', '\\' + name);
    }
  }

  function scripts(p, base) {
    const s = p.s;
    let sup = null, sub = null, primes = '';
    let limits = base.nodeType === 1 && base.dataset.limits === '1';
    for (;;) {
      let k = p.i;
      while (k < s.length && /\s/.test(s[k])) k++;
      if (s.startsWith('\\limits', k) && !/[A-Za-z]/.test(s[k + 7] || '')) { p.i = k + 7; limits = true; continue; }
      if (s.startsWith('\\nolimits', k) && !/[A-Za-z]/.test(s[k + 9] || '')) { p.i = k + 9; limits = false; continue; }
      const c = s[k];
      if (c === '^' && !sup) { p.i = k + 1; sup = texArg(p); continue; }
      if (c === '_' && !sub) { p.i = k + 1; sub = texArg(p); continue; }
      if (c === "'" && !sup && !sub) { p.i = k + 1; primes += '′'; continue; }
      break;
    }
    if (primes) {
      const w = h('span', 'm-g');
      w.append(base, primes);
      base = w;
    }
    if (!sup && !sub) return base;
    if (limits) return stack(base, sup, sub, 'm-limits');
    const w = h('span', 'm-sc');
    w.append(base);
    if (sup && sub) {
      const ss = h('span', 'm-ss');
      const a = h('span', 'm-sup');
      const b = h('span', 'm-sub');
      a.append(sup);
      b.append(sub);
      ss.append(a, b);
      w.append(ss);
    } else {
      const e = h(sup ? 'sup' : 'sub');
      e.append(sup || sub);
      w.append(e);
    }
    return w;
  }

  // Split an environment body into rows (\\) or a row into cells (&), only at the top level.
  function splitTop(src, kind) {
    const out = [];
    let depth = 0, env = 0, last = 0;
    for (let k = 0; k < src.length; k++) {
      const c = src[k];
      if (c === '\\') {
        if (src.startsWith('\\begin', k)) env++;
        else if (src.startsWith('\\end', k)) env--;
        else if (kind === 'row' && src[k + 1] === '\\' && !depth && !env) { out.push(src.slice(last, k)); last = k + 2; k++; continue; }
        k++;
        continue;
      }
      if (c === '{') depth++;
      else if (c === '}') depth--;
      else if (kind === 'cell' && c === '&' && !depth && !env) { out.push(src.slice(last, k)); last = k + 1; }
    }
    out.push(src.slice(last));
    return out;
  }

  const ENV_ALIGN = { aligned: 'rl', align: 'rl', alignat: 'rl', alignedat: 'rl', split: 'rl', flalign: 'rl',
    eqnarray: 'rcl', cases: 'l', dcases: 'l', rcases: 'l' };
  const ENV_BOX = { pmatrix: 'm-paren', bmatrix: 'm-bracket', vmatrix: 'm-vbar', Vmatrix: 'm-vvbar' };
  const ENV_BRACE = { Bmatrix: ['{', '}'], cases: ['{', ''], dcases: ['{', ''], rcases: ['', '}'] };

  function texEnv(p) {
    const s = p.s;
    const env = texText(p).trim();
    const base = env.replace(/\*$/, '');
    let cols = '';
    if (base === 'array' || base === 'alignat' || base === 'alignedat' || base === 'tabular') cols = texText(p).replace(/[^lcr]/g, '');
    const re = /\\(begin|end)\s*\{([^}]*)\}/g;
    re.lastIndex = p.i;
    let depth = 1, m, bodyEnd = s.length, after = s.length;
    while ((m = re.exec(s))) {
      if (m[1] === 'begin') depth++;
      else if (--depth === 0) { bodyEnd = m.index; after = m.index + m[0].length; break; }
    }
    const body = s.slice(p.i, bodyEnd);
    p.i = after;
    const rows = splitTop(body, 'row').map((r) => splitTop(r.replace(/^\s*\[[^\]]*\]/, ''), 'cell'));
    while (rows.length > 1 && rows[rows.length - 1].every((c) => !c.trim())) rows.pop();
    const mode = ENV_ALIGN[base] || '';
    const tab = h('span', 'm-tab');
    for (const cells of rows) {
      const tr = h('span', 'm-tr');
      cells.forEach((src, k) => {
        const td = h('span', 'm-td');
        let a = 'center';
        if (mode === 'rl') a = k % 2 ? 'left' : 'right';
        else if (mode === 'l') a = 'left';
        else if (mode === 'rcl') a = ['right', 'center', 'left'][k % 3];
        else if (cols) a = { l: 'left', c: 'center', r: 'right' }[cols[k]] || 'center';
        td.style.textAlign = a;
        texSeq({ s: src, i: 0, display: p.display, depth: p.depth }, td, null);
        tr.append(td);
      });
      tab.append(tr);
    }
    if (ENV_BOX[base]) {
      const w = h('span', 'm-delim ' + ENV_BOX[base]);
      w.append(tab);
      return w;
    }
    const braces = ENV_BRACE[base];
    if (braces) {
      const w = h('span', 'm-delimited');
      const size = Math.max(1, rows.length) * 1.15 + 'em';
      for (const [k, ch] of braces.entries()) {
        if (k === 1) w.append(tab);
        if (!ch) continue;
        const d = h('span', 'm-bigdelim', ch);
        d.style.fontSize = size;
        w.append(d);
      }
      return w;
    }
    return tab;
  }

  // ---- CSV / TSV ----

  const NUM_RE = /^[-+−]?(?:\d+(?:[.,]\d+)*|\d*\.\d+)(?:[eE][-+]?\d+)?%?$/;

  function csv(text, delimiter) {
    const d = delimiter || ',';
    const s = String(text == null ? '' : text).replace(/^﻿/, '');
    const MAX = 5000;
    const rows = [];
    let row = [], field = '', quoted = false, more = 0;
    const endRow = () => {
      row.push(field);
      field = '';
      if (rows.length <= MAX) rows.push(row); else more++;
      row = [];
    };
    for (let i = 0; i < s.length; i++) {
      const c = s[i];
      if (quoted) {
        if (c === '"') { if (s[i + 1] === '"') { field += '"'; i++; } else quoted = false; } else field += c;
        continue;
      }
      if (c === '"' && field === '') { quoted = true; continue; }
      if (c === d) { row.push(field); field = ''; continue; }
      if (c === '\n' || c === '\r') {
        if (c === '\r' && s[i + 1] === '\n') i++;
        endRow();
        continue;
      }
      field += c;
    }
    if (field !== '' || row.length) endRow();
    const wrap = h('div', 'md-table md-csv');
    if (!rows.length) { wrap.append(h('p', 'md-empty', 'This file is empty.')); return wrap; }
    let width = 0;
    for (const r of rows) width = Math.max(width, r.length);
    width = Math.min(width, 300);
    const t = h('table');
    const thead = h('thead');
    const htr = h('tr');
    for (let k = 0; k < width; k++) htr.append(h('th', null, rows[0][k] || ''));
    thead.append(htr);
    t.append(thead);
    const tbody = h('tbody');
    for (const r of rows.slice(1)) {
      const tr = h('tr');
      for (let k = 0; k < width; k++) {
        const v = r[k] || '';
        tr.append(h('td', NUM_RE.test(v.trim()) ? 'num' : null, v));
      }
      tbody.append(tr);
    }
    if (more) {
      const tr = h('tr', 'md-more');
      const td = h('td', null, '… ' + more.toLocaleString() + ' more rows');
      td.colSpan = width;
      tr.append(td);
      tbody.append(tr);
    }
    t.append(tbody);
    wrap.append(t);
    return wrap;
  }

  window.MD = { render, slug, csv };
})();
