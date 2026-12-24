'use strict';
// research_styles.js — formatmallar för profilen `research`, gemensamma för Word (md2docx.js)
// och InDesign (md2idml.js). Namnen är desamma i båda, så att en formgivare känner igen
// styckeformaten från Word-filen. Mått i punkter (pt) om inget annat anges.

const PAGE = {
  // A4 i pt
  width: 595.28, height: 841.89,
  marginTop: 70.87, marginBottom: 70.87, marginInner: 79.37, marginOuter: 79.37,  // 25 / 25 / 28 / 28 mm
};

const COLORS = {
  ink:      '1A1A1A',   // brödtext
  heading:  '1F3A5F',   // rubriker, länkar, tunna linjer i tabellhuvud
  muted:    '5F6B7A',   // metadata, sidfot, källmeta
  rule:     'C9CED6',   // tunna linjer
  headFill: 'E9EDF2',   // tabellhuvud
  altFill:  'F6F7F9',   // varannan tabellrad
  quoteBar: 'A7B3C2',   // citatlinje
  codeFill: 'F4F5F7',
};

const FONTS = {
  serif: 'Georgia',     // brödtext och rubriker: lugn, läsbar, finns i Windows, macOS och InDesign-installationer
  sans:  'Arial',       // tabeller, metadata, sidfot
  mono:  'Consolas',
};

// Styckeformat. size/leading i pt, before/after i pt, indent/hanging i pt.
const PARA = {
  'Titel':          { font: 'serif', size: 26, leading: 32, color: 'heading', after: 10 },
  'Underrubrik':    { font: 'serif', size: 13.5, leading: 18, color: 'muted', italic: true, after: 24 },
  'Överrad':        { font: 'sans', size: 8.5, leading: 11, color: 'muted', bold: true, tracking: 80, caps: true, after: 72 },
  'Försättsmeta':   { font: 'sans', size: 9.5, leading: 13, color: 'ink' },
  'Kolofon':        { font: 'sans', size: 8, leading: 11, color: 'muted', after: 4 },
  'Innehåll rubrik':{ font: 'serif', size: 17, leading: 22, color: 'heading', after: 14 },
  'Innehåll 1':     { font: 'serif', size: 10.5, leading: 15, color: 'ink', before: 5 },
  'Innehåll 2':     { font: 'serif', size: 9.5, leading: 13.5, color: 'muted', indent: 14 },
  'Rubrik 1':       { font: 'serif', size: 17, leading: 22, color: 'heading', before: 26, after: 8, keepNext: true, ruleBelow: true },
  'Rubrik 2':       { font: 'serif', size: 12.5, leading: 16, color: 'heading', bold: true, before: 16, after: 4, keepNext: true },
  'Rubrik 3':       { font: 'serif', size: 10.5, leading: 14, color: 'ink', bold: true, italic: true, before: 10, after: 2, keepNext: true },
  'Brödtext':       { font: 'serif', size: 10.5, leading: 15, color: 'ink', after: 7 },
  'Ingress':        { font: 'serif', size: 11.5, leading: 16.5, color: 'ink', after: 8 },
  'Punktlista':     { font: 'serif', size: 10.5, leading: 15, color: 'ink', after: 3, indent: 18, hanging: 12 },
  'Numrerad lista': { font: 'serif', size: 10.5, leading: 15, color: 'ink', after: 3, indent: 18, hanging: 14 },
  'Citat':          { font: 'serif', size: 10, leading: 14.5, color: 'ink', italic: true, indent: 20, right: 20, before: 4, after: 6 },
  'Tabellhuvud':    { font: 'sans', size: 8.5, leading: 11, color: 'heading', bold: true },
  'Tabelltext':     { font: 'sans', size: 8.5, leading: 11.5, color: 'ink' },
  'Källpost':       { font: 'serif', size: 9.5, leading: 13, color: 'ink', after: 6, indent: 30, hanging: 30 },
  'Kod':            { font: 'mono', size: 8.5, leading: 11.5, color: 'ink', indent: 10 },
  'Sidfot':         { font: 'sans', size: 8, leading: 10, color: 'muted' },
};

// Teckenformat
const CHAR = {
  'Fet':              { bold: true },
  'Kursiv':           { italic: true },
  'Fet kursiv':       { bold: true, italic: true },
  'Kod':              { font: 'mono', sizeScale: 0.9 },
  'Länk':             { color: 'heading' },
  'Källhänvisning':   { },                                   // [n] – eget format så att formgivaren kan styra det
  'Källmeta':         { font: 'sans', sizeScale: 0.84, color: 'muted' },
  'Källnummer':       { font: 'sans', bold: true, sizeScale: 0.9, color: 'heading' },
  'Bedömning':        { bold: true, color: 'heading' },
};

// Avsnitt i v2-rapporten som får särskild behandling (normaliserad H2-titel)
const SECTIONS = {
  shortAnswer: 'kort svar',
  evidence:    'evidensläge',
  references:  'källförteckning',
  appendix:    'bilagor',
};
// Avsnitt som börjar på ny sida
const NEW_PAGE = ['källförteckning', 'bilagor'];

// Kolumnvikter för kända tabeller (matchas på rubrik i gemener, prefix räcker)
const COLUMN_WEIGHTS = {
  'delfråga': 42, 'bedömning': 22, 'säkerhet': 12, 'viktigaste källor': 16, 'källor': 14,
  'id': 6, 'påstående': 38, 'läsnivå': 11, 'status': 9, 'citat': 30,
  'nr': 5, 'titel': 45, 'skäl': 40, 'roll i rapporten': 14, 'ställningstagande': 14,
};

// Relativa kolumnbredder: korta värden (nr, bokstav, [n], tal) ger smal kolumn, kända
// rubriker fasta vikter, annars efter textmängd.
function columnWeights(header, rows, plain) {
  return header.map((h, c) => {
    const key = plain(h || '').toLowerCase().trim();
    const known = Object.keys(COLUMN_WEIGHTS).find(k => key === k) || Object.keys(COLUMN_WEIGHTS).find(k => key.startsWith(k));
    const lens = rows.map(r => plain(r[c] || '').length);
    const avg = lens.reduce((a, b) => a + b, 0) / Math.max(1, lens.length);
    const max = Math.max(0, ...lens);
    if (max <= 12) return Math.max(5, Math.min(16, 1.35 * Math.max(max, key.length) + 2));
    if (known) return COLUMN_WEIGHTS[known];
    return Math.max(6, Math.min(60, 0.6 * avg + 0.15 * max + 0.3 * key.length));
  });
}

module.exports = { PAGE, COLORS, FONTS, PARA, CHAR, SECTIONS, NEW_PAGE, COLUMN_WEIGHTS, columnWeights };
