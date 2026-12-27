'use strict';
// mdmodel.js — Markdown → blockmodell, gemensam för research-profilen i md2docx.js och md2idml.js.
//
// Blocktyper:
//   { type: 'heading', level, text }
//   { type: 'para', text }
//   { type: 'list', ordered, items: [text] }
//   { type: 'table', header: [cell], rows: [[cell]], align: ['left'|'center'|'right'] }
//   { type: 'quote', paras: [text] }
//   { type: 'code', lines: [text] }
//   { type: 'hr' }
// Inline-text tolkas med inline(text) → [{ t: 'text'|'bold'|'italic'|'bolditalic'|'code'|'link'|'cite', s, href }].
//
// researchDoc(md) plockar ut det som v2-rapporten (clio-research/report_writer.py) lägger
// runt avsnitten: H1-titeln, metaraden "Datum: … Nivå: … Spridning: … Protokoll: …",
// valfri underrubrik (en kursiv rad direkt under H1 eller front matter `subtitle:`) och
// sidfotstexten efter den sista `---`-linjen (kolofon).

function splitRow(line) {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|') && !s.endsWith('\\|')) s = s.slice(0, -1);
  const cells = [];
  let cur = '';
  for (let i = 0; i < s.length; i++) {
    if (s[i] === '\\' && s[i + 1] === '|') { cur += '|'; i++; continue; }
    if (s[i] === '|') { cells.push(cur.trim()); cur = ''; continue; }
    cur += s[i];
  }
  cells.push(cur.trim());
  return cells;
}

const SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const LIST_RE = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;

function parseBlocks(md) {
  const lines = md.replace(/\r\n?/g, '\n').split('\n');
  const blocks = [];
  let i = 0;
  let para = [];
  const flush = () => { if (para.length) { blocks.push({ type: 'para', text: para.join(' ') }); para = []; } };

  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*(```|~~~)/.test(line)) {
      flush();
      const fence = line.trim().slice(0, 3);
      const code = []; i++;
      while (i < lines.length && !lines[i].trim().startsWith(fence)) { code.push(lines[i]); i++; }
      i++;
      blocks.push({ type: 'code', lines: code });
      continue;
    }
    if (/^\s*\|/.test(line)) {
      flush();
      const tbl = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) { tbl.push(lines[i]); i++; }
      let align = null;
      const rows = [];
      tbl.forEach((ln, k) => {
        if (k === 1 && SEP_RE.test(ln)) {
          align = splitRow(ln).map(c => (c.startsWith(':') && c.endsWith(':')) ? 'center' : c.endsWith(':') ? 'right' : 'left');
        } else if (!SEP_RE.test(ln)) rows.push(splitRow(ln));
      });
      const header = align ? rows.shift() : null;
      const cols = Math.max(header ? header.length : 0, ...rows.map(r => r.length));
      const pad = r => Array.from({ length: cols }, (_, c) => r[c] || '');
      blocks.push({ type: 'table', header: header ? pad(header) : null, rows: rows.map(pad),
                    align: pad(align || []).map(a => a || 'left') });
      continue;
    }
    if (/^\s*>/.test(line)) {
      flush();
      const paras = []; let cur = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) {
        const s = lines[i].replace(/^\s*>\s?/, '');
        if (!s.trim()) { if (cur.length) { paras.push(cur.join(' ')); cur = []; } } else cur.push(s.trim());
        i++;
      }
      if (cur.length) paras.push(cur.join(' '));
      blocks.push({ type: 'quote', paras });
      continue;
    }
    const lm = line.match(LIST_RE);
    if (lm && !/^\s*[-*_]{3,}\s*$/.test(line)) {
      flush();
      const ordered = /\d/.test(lm[2]);
      const items = [];
      while (i < lines.length) {
        const m = lines[i].match(LIST_RE);
        if (m && /\d/.test(m[2]) === ordered) { items.push(m[3].trim()); i++; continue; }
        // fortsättningsrad (indragen) hör till föregående punkt
        if (items.length && /^\s{2,}\S/.test(lines[i]) && !LIST_RE.test(lines[i])) { items[items.length - 1] += ' ' + lines[i].trim(); i++; continue; }
        break;
      }
      blocks.push({ type: 'list', ordered, items });
      continue;
    }
    const hm = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/);
    if (hm) { flush(); blocks.push({ type: 'heading', level: hm[1].length, text: hm[2] }); i++; continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { flush(); blocks.push({ type: 'hr' }); i++; continue; }
    if (!line.trim()) { flush(); i++; continue; }
    // hård radbrytning: två mellanslag eller backslash i radslut
    para.push(line.replace(/(\s{2,}|\\)$/, '\u2028').trim());
    i++;
  }
  flush();
  return blocks;
}

// ── Inline ──────────────────────────────────────────────────────────────────
const INLINE_RE = new RegExp([
  '(`[^`]+`)',                                   // 1 kod
  '(\\*\\*\\*[^*]+\\*\\*\\*)',                   // 2 fet kursiv
  '(\\*\\*[^*]+?\\*\\*|__[^_]+?__)',             // 3 fet
  '(\\*[^*\\s][^*]*?\\*|(?<![\\w])_[^_\\s][^_]*?_(?![\\w]))', // 4 kursiv
  '(\\[[^\\]]+\\]\\([^)\\s]+\\))',               // 5 länk
  '(https?:\\/\\/[^\\s<>()]+[^\\s<>().,;:!?\'"])', // 6 bar url
  '(\\[\\d+(?:\\s*[,;–-]\\s*\\d+)*\\])',          // 7 källhänvisning [n]
].join('|'), 'g');

function inline(text) {
  const out = [];
  let last = 0, m;
  INLINE_RE.lastIndex = 0;
  while ((m = INLINE_RE.exec(text)) !== null) {
    if (m.index > last) out.push({ t: 'text', s: text.slice(last, m.index) });
    const tok = m[0];
    if (m[1]) out.push({ t: 'code', s: tok.slice(1, -1) });
    else if (m[2]) out.push({ t: 'bolditalic', s: tok.slice(3, -3) });
    else if (m[3]) out.push({ t: 'bold', s: tok.slice(2, -2) });
    else if (m[4]) out.push({ t: 'italic', s: tok.slice(1, -1) });
    else if (m[5]) { const lm = tok.match(/^\[([^\]]+)\]\(([^)]+)\)$/); out.push({ t: 'link', s: lm[1], href: lm[2] }); }
    else if (m[6]) out.push({ t: 'link', s: tok, href: tok });
    else if (m[7]) out.push({ t: 'cite', s: tok });
    last = INLINE_RE.lastIndex;
  }
  if (last < text.length) out.push({ t: 'text', s: text.slice(last) });
  return out;
}

function plain(text) {
  return inline(text).map(t => t.s).join('');
}

// ── Research-rapport ────────────────────────────────────────────────────────
const META_KEYS = { 'datum': 'date', 'nivå': 'level', 'spridning': 'spread', 'protokoll': 'protocol' };

function parseFrontMatter(md) {
  const m = md.match(/^\uFEFF?---\n([\s\S]*?)\n---\n/);
  if (!m) return { fm: {}, body: md.replace(/^\uFEFF/, '') };
  const fm = {};
  for (const ln of m[1].split('\n')) {
    const kv = ln.match(/^([\w-]+):\s*(.*)$/);
    if (kv) fm[kv[1].toLowerCase()] = kv[2].replace(/^["']|["']$/g, '').trim();
  }
  return { fm, body: md.slice(m[0].length) };
}

function parseMetaLine(text) {
  const meta = {};
  const s = plain(text);
  const re = /(Datum|Nivå|Spridning|Protokoll)\s*:\s*(.+?)(?=\.\s+(?:Datum|Nivå|Spridning|Protokoll)\s*:|\.?\s*$)/gi;
  let m;
  while ((m = re.exec(s)) !== null) meta[META_KEYS[m[1].toLowerCase()]] = m[2].trim();
  return meta;
}

function researchDoc(md, overrides = {}) {
  const { fm, body } = parseFrontMatter(md.replace(/\r\n?/g, '\n'));
  let blocks = parseBlocks(body);
  const doc = { title: fm.title || '', subtitle: fm.subtitle || '', meta: {}, colophon: [], blocks: [] };
  for (const [k, v] of Object.entries(fm)) if (META_KEYS[k] || ['date', 'level', 'spread', 'protocol'].includes(k)) doc.meta[META_KEYS[k] || k] = v;

  const h1 = blocks.findIndex(b => b.type === 'heading' && b.level === 1);
  if (h1 >= 0) {
    doc.title = doc.title || blocks[h1].text;
    blocks.splice(h1, 1);
    // underrubrik och metarad direkt efter H1 (i valfri ordning)
    for (let k = 0; k < 2 && h1 < blocks.length && blocks[h1].type === 'para'; k++) {
      const t = blocks[h1].text.trim();
      if (/^(\*\*)?(Datum|Nivå|Spridning|Protokoll)\s*:/i.test(t)) {
        doc.meta = { ...parseMetaLine(t), ...doc.meta };
        blocks.splice(h1, 1);
      } else if (/^[*_][^*_].*[*_]$/.test(t) && !doc.subtitle) {
        doc.subtitle = t.slice(1, -1).trim();
        blocks.splice(h1, 1);
      } else break;
    }
  }
  // Kolofon: stycken efter den sista linjen, om inget annat än stycken följer
  let hr = -1;
  for (let k = blocks.length - 1; k >= 0; k--) if (blocks[k].type === 'hr') { hr = k; break; }
  if (hr >= 0 && hr < blocks.length - 1 && blocks.slice(hr + 1).every(b => b.type === 'para')) {
    doc.colophon = blocks.slice(hr + 1).map(b => b.text);
    blocks = blocks.slice(0, hr);
  }
  doc.blocks = blocks;
  for (const [k, v] of Object.entries(overrides)) if (v) {
    if (k === 'title' || k === 'subtitle') doc[k] = v; else doc.meta[k] = v;
  }
  return doc;
}

// Rubriktyp i v2-rapporten, för stilval (normaliserad H2-titel).
function sectionKey(text) {
  return plain(text).toLowerCase().replace(/[^a-zåäö ]/g, '').trim();
}

const LEVEL_LABEL = { snabb: 'Snabb', standard: 'Standard', delbar: 'Delbar' };
const SPREAD_LABEL = { intern: 'Intern', delbar: 'Delbar' };

module.exports = { parseBlocks, inline, plain, researchDoc, parseMetaLine, sectionKey, splitRow, LEVEL_LABEL, SPREAD_LABEL };
