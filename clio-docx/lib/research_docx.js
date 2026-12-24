'use strict';
// research_docx.js — profilen `research` för md2docx.js: v2-rapporter ur clio-research.
//
// Försättsblad (överrad, titel, underrubrik, datum, nivå, spridning, protokoll, spridningstext),
// innehållsförteckning med sidnummer, lugn typografi med namngivna formatmallar, evidenstabell
// med fasta kolumnbredder, källförteckning med hängande indrag och läsnivå på egen rad,
// bilagor på ny sida i liggande format, sidfot med titel, spridning och sidnummer.
//
// Formatmallarnas namn och mått kommer från research_styles.js och är desamma i md2idml.js.

const {
  Document, Packer, Paragraph, TextRun, HeadingLevel, Table, TableRow, TableCell,
  WidthType, BorderStyle, AlignmentType, ShadingType, TableLayoutType, VerticalAlign,
  Footer, PageNumber, ExternalHyperlink, InternalHyperlink, Bookmark, PageReference,
  Tab, TabStopType, LeaderType, LineRuleType, SectionType, PageOrientation, LevelFormat,
} = require('docx');
const fs = require('fs');
const path = require('path');
const md = require('./mdmodel');
const S = require('./research_styles');

const pt = v => Math.round(v * 20);          // pt → twips
const hp = v => Math.round(v * 2);           // pt → halva punkter
const color = c => S.COLORS[c] || c;

const A4_W = 11906, A4_H = 16838;
const M = { top: pt(S.PAGE.marginTop), bottom: pt(S.PAGE.marginBottom), left: pt(S.PAGE.marginInner), right: pt(S.PAGE.marginOuter) };
const TEXT_W = A4_W - M.left - M.right;
const TEXT_W_LANDSCAPE = A4_H - M.left - M.right;

// ── Formatmallar ────────────────────────────────────────────────────────────
const STYLE_ID = name => 'Clio' + name.normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^A-Za-z0-9]/g, '');
const HEADING_IDS = { 'Rubrik 1': 'Heading1', 'Rubrik 2': 'Heading2', 'Rubrik 3': 'Heading3' };
const pid = name => HEADING_IDS[name] || STYLE_ID(name);

function runProps(def, base = {}) {
  const r = {};
  const fontName = def.font ? S.FONTS[def.font] : null;
  if (fontName) r.font = { ascii: fontName, hAnsi: fontName, cs: fontName, eastAsia: fontName };
  if (def.size) r.size = hp(def.size);
  else if (def.sizeScale && base.size) r.size = hp(base.size * def.sizeScale);
  if (def.color) r.color = color(def.color);
  if (def.bold) r.bold = true;
  if (def.italic) r.italics = true;
  if (def.caps) r.allCaps = true;
  if (def.tracking) r.characterSpacing = Math.round(def.tracking / 1000 * (def.size || 10) * 20);
  return r;
}

function paraProps(def) {
  const p = { spacing: { before: pt(def.before || 0), after: pt(def.after || 0) } };
  if (def.leading) { p.spacing.line = pt(def.leading); p.spacing.lineRule = LineRuleType.AT_LEAST; }
  if (def.indent || def.hanging || def.right) {
    p.indent = {};
    if (def.indent) p.indent.left = pt(def.indent);
    if (def.hanging) p.indent.hanging = pt(def.hanging);
    if (def.right) p.indent.right = pt(def.right);
  }
  if (def.keepNext) { p.keepNext = true; p.keepLines = true; }
  if (def.ruleBelow) p.border = { bottom: { style: BorderStyle.SINGLE, size: 4, space: 4, color: S.COLORS.rule } };
  return p;
}

function buildStyles() {
  const body = S.PARA['Brödtext'];
  const paragraphStyles = Object.entries(S.PARA).map(([name, def]) => ({
    id: pid(name),
    name: HEADING_IDS[name] ? `heading ${name.slice(-1)}` : name,
    basedOn: 'Normal',
    next: HEADING_IDS[name] || name === 'Titel' ? STYLE_ID('Brödtext') : pid(name),
    quickFormat: true,
    run: runProps(def),
    paragraph: { ...paraProps(def), ...(HEADING_IDS[name] ? { outlineLevel: Number(name.slice(-1)) - 1 } : {}) },
  }));
  const characterStyles = Object.entries(S.CHAR).map(([name, def]) => ({
    id: STYLE_ID('Tecken ' + name),
    name: name === 'Kod' ? 'Kod (tecken)' : name,
    basedOn: 'DefaultParagraphFont',
    run: runProps(def, body),
  }));
  return {
    default: {
      document: { run: runProps(body), paragraph: paraProps(body) },
    },
    paragraphStyles,
    characterStyles,
  };
}

const numbering = {
  config: [
    { reference: 'clio-punkt', levels: [0, 1, 2].map(l => ({
      level: l, format: LevelFormat.BULLET, text: ['•', '–', '·'][l], alignment: AlignmentType.LEFT,
      style: { paragraph: { indent: { left: pt(18 + 14 * l), hanging: pt(12) } }, run: { color: S.COLORS.heading } },
    })) },
    { reference: 'clio-nummer', levels: [0].map(l => ({
      level: l, format: LevelFormat.DECIMAL, text: '%1.', alignment: AlignmentType.LEFT,
      style: { paragraph: { indent: { left: pt(18), hanging: pt(14) } } },
    })) },
  ],
};

// ── Inline ──────────────────────────────────────────────────────────────────
const CHAR_ID = name => STYLE_ID('Tecken ' + name);

function runs(text, extra = {}) {
  const out = [];
  const parts = String(text).replace(/<br\s*\/?>/gi, '\u2028').split('\u2028');
  parts.forEach((part, k) => {
    if (k > 0) out.push(new TextRun({ break: 1 }));
    for (const tok of md.inline(part)) {
      const base = { text: tok.s, ...extra };
      switch (tok.t) {
        case 'bold':       out.push(new TextRun({ ...base, style: CHAR_ID('Fet'), bold: true })); break;
        case 'italic':     out.push(new TextRun({ ...base, style: CHAR_ID('Kursiv'), italics: true })); break;
        case 'bolditalic': out.push(new TextRun({ ...base, style: CHAR_ID('Fet kursiv'), bold: true, italics: true })); break;
        case 'code':       out.push(new TextRun({ ...base, style: CHAR_ID('Kod') })); break;
        case 'cite':       out.push(new TextRun({ ...base, style: CHAR_ID('Källhänvisning') })); break;
        case 'link':
          if (/^https?:/.test(tok.href)) out.push(new ExternalHyperlink({ link: tok.href, children: [new TextRun({ ...base, style: CHAR_ID('Länk') })] }));
          else out.push(new TextRun(base));
          break;
        default:           out.push(new TextRun(base));
      }
    }
  });
  return out.length ? out : [new TextRun('')];
}

const P = (style, children, extra = {}) => new Paragraph({ style: pid(style), children, ...extra });

// ── Tabeller ────────────────────────────────────────────────────────────────

const RULE = { style: BorderStyle.SINGLE, size: 2, color: S.COLORS.rule };
const STRONG = { style: BorderStyle.SINGLE, size: 8, color: S.COLORS.heading };
const NONE = { style: BorderStyle.NONE, size: 0, color: 'FFFFFF' };

function makeTable(block, width) {
  const header = block.header || block.rows[0].map(() => '');
  const weights = S.columnWeights(header, block.rows, md.plain);
  const total = weights.reduce((a, b) => a + b, 0);
  const widths = weights.map(w => Math.floor(width * w / total));
  widths[widths.length - 1] += width - widths.reduce((a, b) => a + b, 0);
  const scoreCol = header.findIndex(h => /^bedömning/i.test(md.plain(h)));
  const align = a => a === 'center' ? AlignmentType.CENTER : a === 'right' ? AlignmentType.RIGHT : AlignmentType.LEFT;

  const cell = (text, c, isHead, fill) => {
    let children;
    if (!isHead && c === scoreCol && /^\s*\d\b/.test(text)) {
      const m = text.match(/^\s*(\d)\s*[–-]?\s*(.*)$/);
      children = [new TextRun({ text: m[1], style: CHAR_ID('Bedömning') }), ...(m[2] ? [new TextRun('  '), ...runs(m[2])] : [])];
    } else children = runs(text);
    return new TableCell({
      width: { size: widths[c], type: WidthType.DXA },
      shading: fill ? { type: ShadingType.CLEAR, color: 'auto', fill } : undefined,
      verticalAlign: VerticalAlign.TOP,
      margins: { top: pt(3.5), bottom: pt(3.5), left: pt(5), right: pt(5) },
      borders: isHead ? { top: STRONG, bottom: STRONG, left: NONE, right: NONE } : undefined,
      children: [P(isHead ? 'Tabellhuvud' : 'Tabelltext', children, { alignment: align(block.align[c]) })],
    });
  };
  const rows = [];
  if (block.header) rows.push(new TableRow({ tableHeader: true, cantSplit: true,
    children: block.header.map((h, c) => cell(h, c, true, S.COLORS.headFill)) }));
  block.rows.forEach((r, ri) => rows.push(new TableRow({ cantSplit: true,
    children: r.map((t, c) => cell(t, c, false, ri % 2 === 1 ? S.COLORS.altFill : null)) })));
  return new Table({
    width: { size: width, type: WidthType.DXA },
    columnWidths: widths,
    layout: TableLayoutType.FIXED,
    borders: { top: STRONG, bottom: STRONG, left: NONE, right: NONE, insideHorizontal: RULE, insideVertical: NONE },
    rows,
  });
}

// ── Källpost ────────────────────────────────────────────────────────────────
const REF_RE = /^\s*(?:\[(\d+)\]|(\d+)\.)\s+(.*)$/;
const REF_META_RE = /\s(?=(?:Källtyp|Land enligt metadata|Roll|Ställningstagande|Läsnivå)\s*:)/;

function makeReference(text) {
  const m = text.match(REF_RE);
  const n = m[1] || m[2];
  const rest = m[3];
  const cut = rest.search(REF_META_RE);
  const main = cut >= 0 ? rest.slice(0, cut) : rest;
  const meta = cut >= 0 ? rest.slice(cut + 1) : '';
  const children = [new TextRun({ text: `[${n}]`, style: CHAR_ID('Källnummer') }), new TextRun({ children: [new Tab()] }), ...runs(main)];
  if (meta) {
    children.push(new TextRun({ break: 1 }));
    // "Läsnivå: fulltext." får värdet i fetstil, resten dämpat
    for (const piece of meta.split(/(Läsnivå\s*:\s*[^.]+)/)) {
      if (!piece) continue;
      const lm = piece.match(/^(Läsnivå\s*:\s*)(.+)$/);
      if (lm) children.push(new TextRun({ text: lm[1], style: CHAR_ID('Källmeta') }), new TextRun({ text: lm[2], style: CHAR_ID('Källmeta'), bold: true }));
      else children.push(new TextRun({ text: piece, style: CHAR_ID('Källmeta') }));
    }
  }
  return P('Källpost', children, { tabStops: [{ type: TabStopType.LEFT, position: pt(S.PARA['Källpost'].indent) }] });
}

// ── Brödtext ────────────────────────────────────────────────────────────────
function renderBlocks(blocks, ctx) {
  const out = [];
  let section = '';
  let listNo = 0;
  for (const b of blocks) {
    switch (b.type) {
      case 'heading': {
        const lvl = Math.min(Math.max(b.level - 1, 1), 3);    // ## → Rubrik 1, ### → Rubrik 2, #### → Rubrik 3
        const style = `Rubrik ${lvl}`;
        if (b.level === 2) section = md.sectionKey(b.text);
        const anchor = `_Toc_clio_${ctx.toc.length + 1}`;
        if (lvl <= 2) ctx.toc.push({ level: lvl, text: md.plain(b.text), anchor, section: section });
        const pageBreakBefore = (b.level === 2 && section === S.SECTIONS.references && out.length > 0)
          || (out.length === 0 && ctx.breakFirst);
        if (b.level === 2 && section === S.SECTIONS.appendix) ctx.appendixStart = out.length;
        out.push(new Paragraph({
          heading: [null, HeadingLevel.HEADING_1, HeadingLevel.HEADING_2, HeadingLevel.HEADING_3][lvl],
          pageBreakBefore,
          children: [new Bookmark({ id: anchor, children: runs(b.text) })],
        }));
        break;
      }
      case 'para': {
        if (section === S.SECTIONS.references && REF_RE.test(b.text)) out.push(makeReference(b.text));
        else out.push(P(section === S.SECTIONS.shortAnswer ? 'Ingress' : 'Brödtext', runs(b.text)));
        break;
      }
      case 'list': {
        listNo++;
        const style = b.ordered ? 'Numrerad lista' : 'Punktlista';
        b.items.forEach((item, k) => out.push(P(style, runs(item), {
          numbering: { reference: b.ordered ? 'clio-nummer' : 'clio-punkt', level: 0, ...(b.ordered ? { instance: listNo } : {}) },
          ...(k === b.items.length - 1 ? { spacing: { after: pt(S.PARA['Brödtext'].after + 2) } } : {}),
        })));
        break;
      }
      case 'table': {
        const inAppendix = ctx.appendixStart !== undefined;
        out.push(makeTable(b, inAppendix ? TEXT_W_LANDSCAPE : TEXT_W));
        out.push(new Paragraph({ spacing: { before: 0, after: pt(10) }, children: [] }));
        break;
      }
      case 'quote':
        for (const q of b.paras) out.push(P('Citat', runs(q), {
          border: { left: { style: BorderStyle.SINGLE, size: 12, space: 10, color: S.COLORS.quoteBar } },
        }));
        break;
      case 'code':
        for (const line of b.lines) out.push(P('Kod', [new TextRun({ text: line || ' ' })], {
          shading: { type: ShadingType.CLEAR, color: 'auto', fill: S.COLORS.codeFill },
        }));
        out.push(new Paragraph({ spacing: { after: pt(6) }, children: [] }));
        break;
      case 'hr':
        out.push(new Paragraph({ spacing: { before: pt(6), after: pt(10) }, children: [],
          border: { bottom: { style: BorderStyle.SINGLE, size: 4, space: 1, color: S.COLORS.rule } } }));
        break;
    }
  }
  return out;
}

// ── Försättsblad och innehåll ───────────────────────────────────────────────
function coverPage(doc, opts) {
  const meta = doc.meta;
  const rows = [
    ['Datum', meta.date],
    ['Nivå', meta.level && (md.LEVEL_LABEL[meta.level] || meta.level)],
    ['Spridning', meta.spread && (md.SPREAD_LABEL[meta.spread] || meta.spread)],
    ['Protokoll', meta.protocol],
  ].filter(r => r[1]);
  const metaTable = new Table({
    width: { size: pt(260), type: WidthType.DXA },
    columnWidths: [pt(70), pt(190)],
    layout: TableLayoutType.FIXED,
    borders: { top: RULE, bottom: RULE, left: NONE, right: NONE, insideHorizontal: RULE, insideVertical: NONE },
    rows: rows.map(([k, v]) => new TableRow({ children: [
      new TableCell({ width: { size: pt(70), type: WidthType.DXA }, margins: { top: pt(3), bottom: pt(3), left: 0, right: pt(4) },
        children: [P('Försättsmeta', [new TextRun({ text: k, color: S.COLORS.muted })])] }),
      new TableCell({ width: { size: pt(190), type: WidthType.DXA }, margins: { top: pt(3), bottom: pt(3), left: pt(4), right: 0 },
        children: [P('Försättsmeta', runs(v))] }),
    ] })),
  });
  return [
    P('Överrad', [new TextRun(opts.kicker)], { spacing: { before: pt(60), after: pt(90) } }),
    P('Titel', runs(doc.title)),
    ...(doc.subtitle ? [P('Underrubrik', runs(doc.subtitle))] : [new Paragraph({ spacing: { after: pt(18) }, children: [] })]),
    metaTable,
  ];
}

function tocPage(toc) {
  const tabStops = [{ type: TabStopType.RIGHT, position: TEXT_W, leader: LeaderType.DOT }];
  return [
    P('Innehåll rubrik', [new TextRun('Innehåll')]),
    ...toc.map(e => P(e.level === 1 ? 'Innehåll 1' : 'Innehåll 2', [
      new InternalHyperlink({ anchor: e.anchor, children: [new TextRun(e.text)] }),
      new TextRun({ children: [new Tab()] }),
      new PageReference(e.anchor),
    ], { tabStops })),
  ];
}

function footer(text, width) {
  return new Footer({ children: [P('Sidfot', [
    new TextRun(text),
    new TextRun({ children: [new Tab(), 'Sida ', PageNumber.CURRENT, ' av ', PageNumber.TOTAL_PAGES] }),
  ], { tabStops: [{ type: TabStopType.RIGHT, position: width }] })] });
}

function shorten(s, n) { return s.length <= n ? s : s.slice(0, n - 1).replace(/\s+\S*$/, '') + ' …'; }

// ── Ingång ──────────────────────────────────────────────────────────────────
async function render(input, output, options = {}) {
  const source = fs.readFileSync(input, 'utf8');
  const doc = md.researchDoc(source, {
    title: options.title, subtitle: options.subtitle, date: options.date,
  });
  if (!doc.meta.date) doc.meta.date = options.fallbackDate;
  if (!doc.title) doc.title = path.basename(input, path.extname(input));
  const ctx = { toc: [], breakFirst: doc.blocks.length > 0 && doc.blocks[0].type === 'heading' };
  const body = renderBlocks(doc.blocks, ctx);
  const main = ctx.appendixStart !== undefined ? body.slice(0, ctx.appendixStart) : body;
  const appendix = ctx.appendixStart !== undefined ? body.slice(ctx.appendixStart) : [];

  const spread = doc.meta.spread ? `Spridning: ${(md.SPREAD_LABEL[doc.meta.spread] || doc.meta.spread).toLowerCase()}` : '';
  const footText = [shorten(md.plain(doc.title), 70), spread].filter(Boolean).join('  ·  ');
  const pageProps = { margin: M, size: { width: A4_W, height: A4_H } };
  const colophon = doc.colophon.length ? doc.colophon : [];

  const sections = [
    { properties: { page: pageProps },
      footers: { default: new Footer({ children: colophon.map(t => P('Kolofon', runs(t))) }) },
      children: coverPage(doc, options) },
    { properties: { type: SectionType.NEXT_PAGE, page: pageProps },
      footers: { default: footer(footText, TEXT_W) },
      children: [...tocPage(ctx.toc),
        ...(ctx.breakFirst ? [] : [new Paragraph({ pageBreakBefore: true, spacing: { after: 0 }, children: [] })]), ...main] },
  ];
  if (appendix.length) sections.push({
    properties: { type: SectionType.NEXT_PAGE, page: { margin: M, size: { width: A4_W, height: A4_H, orientation: PageOrientation.LANDSCAPE } } },
    footers: { default: footer(footText, TEXT_W_LANDSCAPE) },
    children: appendix,
  });

  const document = new Document({
    title: md.plain(doc.title),
    subject: doc.subtitle ? md.plain(doc.subtitle) : 'Evidensrapport',
    creator: 'Arvas International AB · clio-research',
    description: [doc.meta.protocol, doc.meta.level && `nivå ${doc.meta.level}`, spread].filter(Boolean).join(', '),
    styles: buildStyles(),
    numbering,
    sections,
  });
  const buf = await Packer.toBuffer(document);
  fs.writeFileSync(output, buf);
  return { title: doc.title, sections: sections.length, toc: ctx.toc.length };
}

module.exports = { render };
