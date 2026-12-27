'use strict';
// md2idml.js — Markdown (v2-rapport ur clio-research) → InDesign Markup Language (.idml)
//
// Användning: node md2idml.js input.md [output.idml] [--subtitle=TEXT] [--kicker=TEXT] [--date=ÅÅÅÅ-MM-DD]
//
// Ger ett IDML-paket med A4-sidor där försättsbladet är en egen textram och resten av
// rapporten är en enda berättelse (story) som flödar genom länkade textramar. Stycke- och
// teckenformat har samma namn som i Word-profilen `research` (lib/research_styles.js), så att
// en formgivare kan byta typografi i formaten i stället för i texten. Tabeller blir
// IDML-tabeller med rubrikrad som upprepas. Innehållsförteckning skapas i InDesign
// (Layout → Innehållsförteckning, format "Rubrik 1" och "Rubrik 2").
//
// Inga beroenden utöver Node (zip skrivs med node:zlib). Validera med:
//   python idml/validate_idml.py output.idml

const fs = require('fs');
const path = require('path');
const md = require('./lib/mdmodel');
const S = require('./lib/research_styles');
const { ZipWriter } = require('./lib/zip');

const DOM = '7.5';
const NS = 'http://ns.adobe.com/AdobeInDesign/idml/1.0/packaging';
const XML_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n';

// ── Hjälpare ────────────────────────────────────────────────────────────────
const esc = s => String(s)
  .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, '')
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const num = v => Number(v.toFixed(3)).toString();
const asciiId = name => name.normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^A-Za-z0-9 ]/g, '').trim();
const PS = name => `ParagraphStyle/${asciiId(name)}`;
const CS = name => `CharacterStyle/${asciiId(name)}`;
const NO_CS = 'CharacterStyle/$ID/[No character style]';
const colorRef = c => `Color/Clio ${c}`;
const hexToRgb = h => [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16)).join(' ');
const FONT_STYLE = d => d.bold && d.italic ? 'Bold Italic' : d.bold ? 'Bold' : d.italic ? 'Italic' : 'Regular';

let uid = 0;
const nextId = (prefix = 'u') => `${prefix}${(++uid).toString(16)}`;

// ── Styles.xml ──────────────────────────────────────────────────────────────
function paraStyleXml(name, d) {
  const a = [
    `Self="${PS(name)}"`, `Name="${esc(name)}"`, `NextStyle="${PS(name.startsWith('Rubrik') || name === 'Titel' ? 'Brödtext' : name)}"`,
    `PointSize="${num(d.size)}"`, `FontStyle="${FONT_STYLE(d)}"`, `FillColor="${colorRef(d.color || 'ink')}"`,
    `SpaceBefore="${num(d.before || 0)}"`, `SpaceAfter="${num(d.after || 0)}"`,
  ];
  if (d.indent) a.push(`LeftIndent="${num(d.indent)}"`);
  if (d.hanging) a.push(`FirstLineIndent="${num(-d.hanging)}"`);
  if (d.right) a.push(`RightIndent="${num(d.right)}"`);
  if (d.tracking) a.push(`Tracking="${d.tracking}"`);
  if (d.caps) a.push('Capitalization="AllCaps"');
  if (d.keepNext) a.push('KeepWithNext="2"', 'KeepAllLinesTogether="true"');
  if (d.ruleBelow) a.push('RuleBelow="true"', 'RuleBelowLineWeight="0.5"', `RuleBelowColor="${colorRef('rule')}"`,
    'RuleBelowOffset="5"', 'RuleBelowWidth="ColumnWidth"');
  if (name === 'Punktlista') a.push('BulletsAndNumberingListType="BulletList"');
  if (name === 'Numrerad lista') a.push('BulletsAndNumberingListType="NumberedList"', 'NumberingExpression="^#.^t"');
  if (name === 'Titel' || name.startsWith('Rubrik') || name === 'Innehåll rubrik') a.push('Hyphenation="false"');
  const props = [
    `<BasedOn type="object">ParagraphStyle/$ID/NormalParagraphStyle</BasedOn>`,
    `<Leading type="unit">${num(d.leading)}</Leading>`,
    `<AppliedFont type="string">${esc(S.FONTS[d.font])}</AppliedFont>`,
  ];
  if (name === 'Punktlista') props.push('<BulletChar BulletCharacterType="UnicodeOnly" BulletCharacterValue="8226"/>');
  if (name === 'Källpost' || name === 'Punktlista' || name === 'Numrerad lista') {
    props.push(`<TabList type="list"><ListItem type="record"><Alignment type="enumeration">LeftAlign</Alignment>` +
      `<AlignmentCharacter type="string">.</AlignmentCharacter><Leader type="string"></Leader>` +
      `<Position type="unit">${num(d.indent)}</Position></ListItem></TabList>`);
  }
  if (name === 'Försättsmeta') {
    props.push(`<TabList type="list"><ListItem type="record"><Alignment type="enumeration">LeftAlign</Alignment>` +
      `<AlignmentCharacter type="string">.</AlignmentCharacter><Leader type="string"></Leader>` +
      `<Position type="unit">70</Position></ListItem></TabList>`);
  }
  if (name === 'Sidfot') {
    const w = S.PAGE.width - S.PAGE.marginInner - S.PAGE.marginOuter;
    props.push(`<TabList type="list"><ListItem type="record"><Alignment type="enumeration">RightAlign</Alignment>` +
      `<AlignmentCharacter type="string">.</AlignmentCharacter><Leader type="string"></Leader>` +
      `<Position type="unit">${num(w)}</Position></ListItem></TabList>`);
  }
  return `  <ParagraphStyle ${a.join(' ')}>\n    <Properties>${props.join('')}</Properties>\n  </ParagraphStyle>`;
}

function charStyleXml(name, d) {
  const a = [`Self="${CS(name)}"`, `Name="${esc(name)}"`];
  if (d.bold || d.italic) a.push(`FontStyle="${FONT_STYLE(d)}"`);
  if (d.color) a.push(`FillColor="${colorRef(d.color)}"`);
  if (d.sizeScale) a.push(`PointSize="${num(S.PARA['Brödtext'].size * d.sizeScale)}"`);
  const props = d.font ? `<Properties><AppliedFont type="string">${esc(S.FONTS[d.font])}</AppliedFont></Properties>` : '';
  return `  <CharacterStyle ${a.join(' ')}>${props}</CharacterStyle>`;
}

const CELL_STYLES = {
  'Tabellhuvud': { fill: 'headFill', para: 'Tabellhuvud', top: 1, bottom: 1, strokeColor: 'heading' },
  'Tabellcell': { fill: null, para: 'Tabelltext', top: 0.25, bottom: 0.25, strokeColor: 'rule' },
  'Tabellcell udda': { fill: 'altFill', para: 'Tabelltext', top: 0.25, bottom: 0.25, strokeColor: 'rule' },
};

function cellStyleXml(name, d) {
  const a = [
    `Self="CellStyle/${asciiId(name)}"`, `Name="${esc(name)}"`,
    `AppliedParagraphStyle="${PS(d.para)}"`,
    `FillColor="${d.fill ? colorRef(d.fill) : 'Swatch/None'}"`,
    'TopInset="3.5"', 'BottomInset="3.5"', 'LeftInset="5"', 'RightInset="5"',
    `TopEdgeStrokeWeight="${d.top}"`, `TopEdgeStrokeColor="${colorRef(d.strokeColor)}"`,
    `BottomEdgeStrokeWeight="${d.bottom}"`, `BottomEdgeStrokeColor="${colorRef(d.strokeColor)}"`,
    'LeftEdgeStrokeWeight="0"', 'RightEdgeStrokeWeight="0"',
  ];
  return `  <CellStyle ${a.join(' ')}><Properties><BasedOn type="string">$ID/[None]</BasedOn></Properties></CellStyle>`;
}

function stylesXml() {
  const body = S.PARA['Brödtext'];
  return XML_HEAD + `<idPkg:Styles xmlns:idPkg="${NS}" DOMVersion="${DOM}">
 <RootCharacterStyleGroup Self="u_rcs">
  <CharacterStyle Self="${NO_CS}" Imported="false" Name="$ID/[No character style]"/>
${Object.entries(S.CHAR).map(([n, d]) => charStyleXml(n, d)).join('\n')}
 </RootCharacterStyleGroup>
 <RootParagraphStyleGroup Self="u_rps">
  <ParagraphStyle Self="ParagraphStyle/$ID/[No paragraph style]" Name="$ID/[No paragraph style]" Imported="false"/>
  <ParagraphStyle Self="ParagraphStyle/$ID/NormalParagraphStyle" Name="$ID/NormalParagraphStyle" Imported="false" PointSize="${num(body.size)}" FontStyle="Regular" FillColor="${colorRef('ink')}" AppliedLanguage="$ID/Swedish" Hyphenation="true">
    <Properties><BasedOn type="string">$ID/[No paragraph style]</BasedOn><Leading type="unit">${num(body.leading)}</Leading><AppliedFont type="string">${S.FONTS.serif}</AppliedFont></Properties>
  </ParagraphStyle>
${Object.entries(S.PARA).map(([n, d]) => paraStyleXml(n, d)).join('\n')}
  <ParagraphStyle Self="${PS('Tabellankare')}" Name="Tabellankare" PointSize="4" SpaceBefore="2" SpaceAfter="10">
    <Properties><BasedOn type="object">ParagraphStyle/$ID/NormalParagraphStyle</BasedOn><Leading type="unit">4</Leading></Properties>
  </ParagraphStyle>
 </RootParagraphStyleGroup>
 <RootCellStyleGroup Self="u_rcls">
  <CellStyle Self="CellStyle/$ID/[None]" Name="$ID/[None]" AppliedParagraphStyle="ParagraphStyle/$ID/[No paragraph style]"/>
${Object.entries(CELL_STYLES).map(([n, d]) => cellStyleXml(n, d)).join('\n')}
 </RootCellStyleGroup>
 <RootTableStyleGroup Self="u_rts">
  <TableStyle Self="TableStyle/$ID/[No table style]" Name="$ID/[No table style]"/>
  <TableStyle Self="TableStyle/$ID/[Basic Table]" Name="$ID/[Basic Table]"><Properties><BasedOn type="string">$ID/[No table style]</BasedOn></Properties></TableStyle>
  <TableStyle Self="TableStyle/Clio tabell" Name="Clio tabell" HeaderRegionCellStyle="CellStyle/Tabellhuvud" BodyRegionCellStyle="CellStyle/Tabellcell"
    TopBorderStrokeWeight="1" TopBorderStrokeColor="${colorRef('heading')}" BottomBorderStrokeWeight="1" BottomBorderStrokeColor="${colorRef('heading')}"
    LeftBorderStrokeWeight="0" RightBorderStrokeWeight="0" SpaceBefore="2" SpaceAfter="4">
    <Properties><BasedOn type="string">$ID/[Basic Table]</BasedOn></Properties>
  </TableStyle>
 </RootTableStyleGroup>
 <RootObjectStyleGroup Self="u_ros">
  <ObjectStyle Self="ObjectStyle/$ID/[None]" Name="$ID/[None]"/>
  <ObjectStyle Self="ObjectStyle/$ID/[Normal Graphics Frame]" Name="$ID/[Normal Graphics Frame]"/>
  <ObjectStyle Self="ObjectStyle/$ID/[Normal Text Frame]" Name="$ID/[Normal Text Frame]"/>
 </RootObjectStyleGroup>
</idPkg:Styles>
`;
}

// ── Graphic.xml ─────────────────────────────────────────────────────────────
function graphicXml() {
  const own = Object.entries(S.COLORS).map(([k, hex]) =>
    `  <Color Self="${colorRef(k)}" Model="Process" Space="RGB" ColorValue="${hexToRgb(hex)}" ColorOverride="Normal" AlternateSpace="NoAlternateColor" AlternateColorValue="" Name="Clio ${k}" ColorEditable="true" ColorRemovable="true" Visible="true" SwatchCreatorID="7937"/>`);
  return XML_HEAD + `<idPkg:Graphic xmlns:idPkg="${NS}" DOMVersion="${DOM}">
  <Color Self="Color/Black" Model="Process" Space="CMYK" ColorValue="0 0 0 100" ColorOverride="Specialblack" AlternateSpace="NoAlternateColor" AlternateColorValue="" Name="Black" ColorEditable="false" ColorRemovable="false" Visible="true" SwatchCreatorID="7937"/>
  <Color Self="Color/Paper" Model="Process" Space="CMYK" ColorValue="0 0 0 0" ColorOverride="Specialpaper" AlternateSpace="NoAlternateColor" AlternateColorValue="" Name="Paper" ColorEditable="true" ColorRemovable="false" Visible="true" SwatchCreatorID="7937"/>
  <Color Self="Color/Registration" Model="Registration" Space="CMYK" ColorValue="100 100 100 100" ColorOverride="Specialregistration" AlternateSpace="NoAlternateColor" AlternateColorValue="" Name="Registration" ColorEditable="false" ColorRemovable="false" Visible="false" SwatchCreatorID="7937"/>
${own.join('\n')}
  <Swatch Self="Swatch/None" Name="None" ColorEditable="false" ColorRemovable="false" Visible="true" SwatchCreatorID="7937"/>
  <StrokeStyle Self="StrokeStyle/$ID/Solid" Name="$ID/Solid"/>
</idPkg:Graphic>
`;
}

// ── Preferences.xml ─────────────────────────────────────────────────────────
function preferencesXml(pageCount) {
  const P = S.PAGE;
  const w = P.width - P.marginInner - P.marginOuter;
  return XML_HEAD + `<idPkg:Preferences xmlns:idPkg="${NS}" DOMVersion="${DOM}">
  <DocumentPreference PageHeight="${num(P.height)}" PageWidth="${num(P.width)}" PagesPerDocument="${pageCount}" FacingPages="false" DocumentBleedTopOffset="0" DocumentBleedBottomOffset="0" DocumentBleedInsideOrLeftOffset="0" DocumentBleedOutsideOrRightOffset="0" DocumentBleedUniformSize="true" AllowPageShuffle="true" PreserveLayoutWhenShuffling="true" PageBinding="LeftToRight" ColumnDirection="Horizontal" Intent="PrintIntent"/>
  <MarginPreference ColumnCount="1" ColumnGutter="12" Top="${num(P.marginTop)}" Bottom="${num(P.marginBottom)}" Left="${num(P.marginInner)}" Right="${num(P.marginOuter)}" ColumnDirection="Horizontal" ColumnsPositions="0 ${num(w)}"/>
  <TextPreference SmartTextReflow="true" AddPages="EndOfStory" LimitToMasterTextFrames="false" PreserveFacingPageSpreads="false" DeleteEmptyPages="false" TypographersQuotes="true"/>
  <ViewPreference HorizontalMeasurementUnits="Millimeters" VerticalMeasurementUnits="Millimeters" RulerOrigin="PageOrigin"/>
</idPkg:Preferences>
`;
}

// ── Berättelser (stories) ───────────────────────────────────────────────────
const TOKEN_STYLE = { text: null, bold: 'Fet', italic: 'Kursiv', bolditalic: 'Fet kursiv', code: 'Kod', link: 'Länk', cite: 'Källhänvisning' };

function csr(style, text) {
  return `<CharacterStyleRange AppliedCharacterStyle="${style ? CS(style) : NO_CS}"><Content>${esc(text)}</Content></CharacterStyleRange>`;
}

function inlineRanges(text) {
  const parts = String(text).replace(/<br\s*\/?>/gi, '\u2028').split('\u2028');
  const out = [];
  parts.forEach((part, k) => {
    if (k > 0) out.push(csr(null, '\u2028'));   // tvingad radbrytning
    for (const tok of md.inline(part)) out.push(csr(TOKEN_STYLE[tok.t], tok.s));
  });
  return out.length ? out : [csr(null, '')];
}

// Ett stycke: ranges är färdiga CharacterStyleRange-element. Styckeslut (<Br/>) läggs sist
// i sista teckenintervallet, utom i berättelsens sista stycke.
function paragraph(style, ranges, attrs = '') {
  return { style, ranges, attrs };
}

function serializeStory(id, paras) {
  const body = paras.map((p, i) => {
    let ranges = p.ranges.slice();
    if (i < paras.length - 1) {
      const last = ranges.pop() || csr(null, '');
      ranges.push(last.replace(/<\/CharacterStyleRange>$/, '<Br/></CharacterStyleRange>'));
    }
    return `  <ParagraphStyleRange AppliedParagraphStyle="${PS(p.style)}"${p.attrs ? ' ' + p.attrs : ''}>\n    ${ranges.join('\n    ')}\n  </ParagraphStyleRange>`;
  }).join('\n');
  return XML_HEAD + `<idPkg:Story xmlns:idPkg="${NS}" DOMVersion="${DOM}">
 <Story Self="${id}" AppliedTOCStyle="n" TrackChanges="false" StoryTitle="$ID/" AppliedNamedGrid="n">
  <StoryPreference OpticalMarginAlignment="false" OpticalMarginSize="12" FrameType="TextFrameType" StoryOrientation="Horizontal" StoryDirection="LeftToRightDirection"/>
  <InCopyExportOption IncludeGraphicProxies="true" IncludeAllResources="false"/>
${body}
 </Story>
</idPkg:Story>
`;
}

function tableXml(block, width, inAppendix) {
  const header = block.header || block.rows[0].map(() => '');
  const weights = S.columnWeights(header, block.rows, md.plain);
  const total = weights.reduce((a, b) => a + b, 0);
  const widths = weights.map(w => width * w / total);
  const tid = nextId('ut');
  const hasHead = !!block.header;
  const rows = hasHead ? [block.header, ...block.rows] : block.rows;
  const scoreCol = header.findIndex(h => /^bedömning/i.test(md.plain(h)));
  const just = a => a === 'center' ? ' Justification="CenterAlign"' : a === 'right' ? ' Justification="RightAlign"' : '';
  const cells = [];
  rows.forEach((r, ri) => r.forEach((text, ci) => {
    const isHead = hasHead && ri === 0;
    const bodyIdx = hasHead ? ri - 1 : ri;
    const cstyle = isHead ? 'Tabellhuvud' : bodyIdx % 2 === 1 ? 'Tabellcell udda' : 'Tabellcell';
    let ranges;
    if (!isHead && ci === scoreCol && /^\s*\d\b/.test(text)) {
      const m = text.match(/^\s*(\d)\s*[–-]?\s*(.*)$/);
      ranges = [csr('Bedömning', m[1]), ...(m[2] ? [csr(null, '  '), ...inlineRanges(m[2])] : [])];
    } else ranges = inlineRanges(text);
    const pstyle = isHead ? 'Tabellhuvud' : 'Tabelltext';
    cells.push(`      <Cell Self="${tid}i${ci}i${ri}" Name="${ci}:${ri}" RowSpan="1" ColumnSpan="1" AppliedCellStyle="CellStyle/${asciiId(cstyle)}" AppliedCellStylePriority="0">\n` +
      `        <ParagraphStyleRange AppliedParagraphStyle="${PS(pstyle)}"${just(block.align[ci])}>${ranges.join('')}</ParagraphStyleRange>\n      </Cell>`);
  }));
  return `<Table Self="${tid}" HeaderRowCount="${hasHead ? 1 : 0}" FooterRowCount="0" BodyRowCount="${block.rows.length}" ColumnCount="${header.length}" AppliedTableStyle="TableStyle/Clio tabell" TableDirection="LeftToRightDirection">\n` +
    rows.map((_, ri) => `      <Row Self="${tid}r${ri}" Name="${ri}" MinimumHeight="14" AutoGrow="true"/>`).join('\n') + '\n' +
    widths.map((w, ci) => `      <Column Self="${tid}c${ci}" Name="${ci}" SingleColumnWidth="${num(w)}"/>`).join('\n') + '\n' +
    cells.join('\n') + '\n    </Table>';
}

function mainStoryParas(doc, textWidth) {
  const paras = [];
  let section = '';
  for (const b of doc.blocks) {
    switch (b.type) {
      case 'heading': {
        const lvl = Math.min(Math.max(b.level - 1, 1), 3);
        if (b.level === 2) section = md.sectionKey(b.text);
        const newPage = b.level === 2 && S.NEW_PAGE.includes(section) && paras.length > 0;
        paras.push(paragraph(`Rubrik ${lvl}`, inlineRanges(b.text), newPage ? 'StartParagraph="NextPage"' : ''));
        break;
      }
      case 'para':
        if (section === S.SECTIONS.references && /^\s*(?:\[(\d+)\]|(\d+)\.)\s+/.test(b.text)) paras.push(referencePara(b.text));
        else paras.push(paragraph(section === S.SECTIONS.shortAnswer ? 'Ingress' : 'Brödtext', inlineRanges(b.text)));
        break;
      case 'list':
        b.items.forEach((item, k) => paras.push(paragraph(b.ordered ? 'Numrerad lista' : 'Punktlista', inlineRanges(item),
          k === b.items.length - 1 ? `SpaceAfter="${S.PARA['Brödtext'].after + 2}"` : '')));
        break;
      case 'table':
        paras.push(paragraph('Tabellankare', [`<CharacterStyleRange AppliedCharacterStyle="${NO_CS}">\n    ${tableXml(b, textWidth, section === S.SECTIONS.appendix)}\n    </CharacterStyleRange>`]));
        break;
      case 'quote':
        b.paras.forEach(q => paras.push(paragraph('Citat', inlineRanges(q))));
        break;
      case 'code':
        b.lines.forEach(l => paras.push(paragraph('Kod', [csr(null, l || ' ')])));
        break;
      case 'hr':
        paras.push(paragraph('Brödtext', [csr(null, '')], `RuleBelow="true" RuleBelowLineWeight="0.5" RuleBelowColor="${colorRef('rule')}"`));
        break;
    }
  }
  return paras;
}

function referencePara(text) {
  const m = text.match(/^\s*(?:\[(\d+)\]|(\d+)\.)\s+(.*)$/);
  const rest = m[3];
  const cut = rest.search(/\s(?=(?:Källtyp|Land enligt metadata|Roll|Ställningstagande|Läsnivå)\s*:)/);
  const main = cut >= 0 ? rest.slice(0, cut) : rest;
  const meta = cut >= 0 ? rest.slice(cut + 1) : '';
  const ranges = [csr('Källnummer', `[${m[1] || m[2]}]`), csr(null, '\t'), ...inlineRanges(main)];
  if (meta) {
    ranges.push(csr(null, '\u2028'));
    for (const piece of meta.split(/(Läsnivå\s*:\s*[^.]+)/)) {
      if (!piece) continue;
      const lm = piece.match(/^(Läsnivå\s*:\s*)(.+)$/);
      if (lm) ranges.push(csr('Källmeta', lm[1]),
        `<CharacterStyleRange AppliedCharacterStyle="${CS('Källmeta')}" FontStyle="Bold"><Content>${esc(lm[2])}</Content></CharacterStyleRange>`);
      else ranges.push(csr('Källmeta', piece));
    }
  }
  return paragraph('Källpost', ranges);
}

function coverStoryParas(doc, opts) {
  const meta = doc.meta;
  const rows = [
    ['Datum', meta.date],
    ['Nivå', meta.level && (md.LEVEL_LABEL[meta.level] || meta.level)],
    ['Spridning', meta.spread && (md.SPREAD_LABEL[meta.spread] || meta.spread)],
    ['Protokoll', meta.protocol],
  ].filter(r => r[1]);
  const paras = [
    paragraph('Överrad', [csr(null, opts.kicker)]),
    paragraph('Titel', inlineRanges(doc.title)),
  ];
  if (doc.subtitle) paras.push(paragraph('Underrubrik', inlineRanges(doc.subtitle)));
  rows.forEach(([k, v]) => paras.push(paragraph('Försättsmeta', [
    `<CharacterStyleRange AppliedCharacterStyle="${CS('Källmeta')}"><Content>${esc(k)}\t</Content></CharacterStyleRange>`,
    ...inlineRanges(v)], 'SpaceAfter="3"')));
  return paras;
}

// ── Sidor ───────────────────────────────────────────────────────────────────
function framePath(x1, y1, x2, y2) {
  const pt = (x, y) => `<PathPointType Anchor="${num(x)} ${num(y)}" LeftDirection="${num(x)} ${num(y)}" RightDirection="${num(x)} ${num(y)}"/>`;
  return `<Properties><PathGeometry><GeometryPathType PathOpen="false"><PathPointArray>` +
    pt(x1, y1) + pt(x1, y2) + pt(x2, y2) + pt(x2, y1) +
    `</PathPointArray></GeometryPathType></PathGeometry></Properties>`;
}

function textFrame(id, story, box, prev = 'n', next = 'n', extra = '') {
  return `  <TextFrame Self="${id}" ParentStory="${story}" PreviousTextFrame="${prev}" NextTextFrame="${next}" ContentType="TextType" AppliedObjectStyle="ObjectStyle/$ID/[Normal Text Frame]" ItemLayer="ulayer" Visible="true" Name="$ID/" ItemTransform="1 0 0 1 0 0">
   ${framePath(...box)}
   <TextFramePreference TextColumnCount="1" TextColumnFixedWidth="${num(box[2] - box[0])}" ${extra}/>
  </TextFrame>`;
}

function pageXml(id, name, master) {
  const P = S.PAGE;
  return `  <Page Self="${id}" Name="${name}" AppliedMaster="${master}" GeometricBounds="0 0 ${num(P.height)} ${num(P.width)}" ItemTransform="1 0 0 1 0 ${num(-P.height / 2)}" MasterPageTransform="1 0 0 1 0 0" OverrideList="">
   <MarginPreference ColumnCount="1" ColumnGutter="12" Top="${num(P.marginTop)}" Bottom="${num(P.marginBottom)}" Left="${num(P.marginInner)}" Right="${num(P.marginOuter)}" ColumnDirection="Horizontal" ColumnsPositions="0 ${num(P.width - P.marginInner - P.marginOuter)}"/>
  </Page>`;
}

function textBox() {
  const P = S.PAGE;
  return [P.marginInner, -P.height / 2 + P.marginTop, P.width - P.marginOuter, P.height / 2 - P.marginBottom];
}

// Ungefärligt antal sidor för huvudberättelsen; InDesign lägger till fler vid överflöd
// (Smart Text Reflow) och formgivaren kan ta bort tomma.
function estimatePages(doc) {
  const box = textBox();
  const h = box[3] - box[1];
  const charsPerLine = (box[2] - box[0]) / (S.PARA['Brödtext'].size * 0.5);
  let y = 0, extra = 0, section = '';
  for (const b of doc.blocks) {
    if (b.type === 'heading') { y += 40; if (b.level === 2) { section = md.sectionKey(b.text); if (S.NEW_PAGE.includes(section)) extra++; } }
    else if (b.type === 'para') y += Math.ceil(md.plain(b.text).length / charsPerLine) * 15 + 7;
    else if (b.type === 'list') y += b.items.reduce((a, t) => a + Math.ceil(md.plain(t).length / (charsPerLine - 4)) * 15 + 3, 0);
    else if (b.type === 'table') {
      const cols = (b.header || b.rows[0]).length;
      y += ([b.header, ...b.rows].filter(Boolean).reduce((a, r) => a + Math.max(...r.map(c => Math.ceil(md.plain(c).length / (charsPerLine * 1.25 / cols)))) * 11.5 + 8, 0)) + 16;
    }
    else if (b.type === 'quote') y += b.paras.reduce((a, t) => a + Math.ceil(md.plain(t).length / (charsPerLine - 8)) * 14.5 + 10, 0);
    else if (b.type === 'code') y += b.lines.length * 11.5;
  }
  return Math.max(1, Math.ceil(y * 1.1 / h) + extra);
}

function spreadXml(id, pageXmlStr, items, index) {
  const P = S.PAGE;
  return XML_HEAD + `<idPkg:Spread xmlns:idPkg="${NS}" DOMVersion="${DOM}">
 <Spread Self="${id}" FlattenerOverride="Default" ShowMasterItems="true" PageCount="1" BindingLocation="0" AllowPageShuffle="true" ItemTransform="1 0 0 1 0 ${num(index * (P.height + 36))}" PageTransitionType="None" PageTransitionDirection="NotApplicable" PageTransitionDuration="Medium">
${pageXmlStr}
${items.join('\n')}
 </Spread>
</idPkg:Spread>
`;
}

function masterXml(footerStory) {
  const P = S.PAGE;
  const y1 = P.height / 2 - P.marginBottom + 18;
  const box = [P.marginInner, y1, P.width - P.marginOuter, y1 + 14];
  return XML_HEAD + `<idPkg:MasterSpread xmlns:idPkg="${NS}" DOMVersion="${DOM}">
 <MasterSpread Self="umaster" Name="A-Rapport" NamePrefix="A" BaseName="Rapport" ShowMasterItems="true" PageCount="1" OverriddenPageItemProps="" PrimaryTextFrame="n" ItemTransform="1 0 0 1 0 0">
${pageXml('umasterpage', 'A', 'n')}
${textFrame('umasterfoot', footerStory, box)}
 </MasterSpread>
</idPkg:MasterSpread>
`;
}

// ── Ingång ──────────────────────────────────────────────────────────────────
function build(input, output, opts) {
  uid = 0;
  const doc = md.researchDoc(fs.readFileSync(input, 'utf8'), { subtitle: opts.subtitle, date: opts.date });
  if (!doc.title) doc.title = path.basename(input, path.extname(input));
  if (!doc.meta.date) doc.meta.date = opts.fallbackDate;
  const box = textBox();
  const textWidth = box[2] - box[0];

  const spread = doc.meta.spread ? `Spridning: ${(md.SPREAD_LABEL[doc.meta.spread] || doc.meta.spread).toLowerCase()}` : '';
  const footText = [md.plain(doc.title), spread].filter(Boolean).join('  ·  ');

  const stories = {
    ucover: serializeStory('ucover', coverStoryParas(doc, opts)),
    ucolophon: serializeStory('ucolophon', (doc.colophon.length ? doc.colophon : ['']).map(t => paragraph('Kolofon', inlineRanges(t)))),
    umain: serializeStory('umain', mainStoryParas(doc, textWidth)),
    ufoot: serializeStory('ufoot', [paragraph('Sidfot', [csr(null, footText + '\t'),
      `<CharacterStyleRange AppliedCharacterStyle="${NO_CS}"><Content><?ACE 18?></Content></CharacterStyleRange>`])]),
  };

  const bodyPages = estimatePages(doc);
  const spreads = [];
  // Sida 1: försättsblad utan mallsida (ingen sidfot), titelram och kolofonram
  const P = S.PAGE;
  spreads.push(['usp1', spreadXml('usp1', pageXml('upg1', '1', 'n'), [
    textFrame('utfcover', 'ucover', [box[0], -P.height / 2 + 150, box[2], P.height / 2 - 220]),
    textFrame('utfcolophon', 'ucolophon', [box[0], P.height / 2 - P.marginBottom - 60, box[2], P.height / 2 - P.marginBottom], 'n', 'n', 'VerticalJustification="BottomAlign"'),
  ], 0)]);
  for (let k = 0; k < bodyPages; k++) {
    const n = k + 2;
    const prev = k === 0 ? 'n' : `utf${n - 1}`;
    const next = k === bodyPages - 1 ? 'n' : `utf${n + 1}`;
    spreads.push([`usp${n}`, spreadXml(`usp${n}`, pageXml(`upg${n}`, String(n), 'umaster'),
      [textFrame(`utf${n}`, 'umain', box, prev, next)], k + 1)]);
  }
  const pageCount = spreads.length;

  const designmap = XML_HEAD + `<?aid style="50" type="document" readerVersion="6.0" featureSet="257" product="7.5(142)" ?>
<Document xmlns:idPkg="${NS}" DOMVersion="${DOM}" Self="d" StoryList="${Object.keys(stories).join(' ')}" Name="${esc(path.basename(output, '.idml'))}.indd" ZeroPoint="0 0" ActiveLayer="ulayer" CMYKProfile="Coated FOGRA39 (ISO 12647-2:2004)" RGBProfile="sRGB IEC61966-2.1" SolidColorIntent="UseColorSettings" AfterBlendingIntent="UseColorSettings" DefaultImageIntent="UseColorSettings" RGBPolicy="PreserveEmbeddedProfiles" CMYKPolicy="CombinationOfPreserveAndSafeCmyk" AccurateLABSpots="false">
 <idPkg:Graphic src="Resources/Graphic.xml"/>
 <idPkg:Styles src="Resources/Styles.xml"/>
 <idPkg:Preferences src="Resources/Preferences.xml"/>
 <Layer Self="ulayer" Name="Text" Visible="true" Locked="false" IgnoreWrap="false" ShowGuides="true" LockGuides="false" UI="true" Expendable="true" Printable="true"><Properties><LayerColor type="enumeration">LightBlue</LayerColor></Properties></Layer>
 <idPkg:MasterSpread src="MasterSpreads/MasterSpread_umaster.xml"/>
${spreads.map(([id]) => ` <idPkg:Spread src="Spreads/Spread_${id}.xml"/>`).join('\n')}
 <Section Self="usection" Length="${pageCount}" Name="" ContinueNumbering="false" IncludeSectionPrefix="false" PageNumberStyle="Arabic" PageStart="upg1" SectionPrefix="" Marker=""/>
${Object.keys(stories).map(id => ` <idPkg:Story src="Stories/Story_${id}.xml"/>`).join('\n')}
</Document>
`;

  const container = XML_HEAD + `<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
 <rootfiles>
  <rootfile full-path="designmap.xml" media-type="text/xml"/>
 </rootfiles>
</container>
`;

  const zip = new ZipWriter();
  zip.add('mimetype', 'application/vnd.adobe.indesign-idml-package', { store: true });
  zip.add('designmap.xml', designmap);
  zip.add('META-INF/container.xml', container);
  zip.add('Resources/Graphic.xml', graphicXml());
  zip.add('Resources/Styles.xml', stylesXml());
  zip.add('Resources/Preferences.xml', preferencesXml(pageCount));
  zip.add('MasterSpreads/MasterSpread_umaster.xml', masterXml('ufoot'));
  for (const [id, xml] of spreads) zip.add(`Spreads/Spread_${id}.xml`, xml);
  for (const [id, xml] of Object.entries(stories)) zip.add(`Stories/Story_${id}.xml`, xml);
  fs.writeFileSync(output, zip.toBuffer());
  return { pages: pageCount };
}

if (require.main === module) {
  const args = process.argv.slice(2);
  const opts = { kicker: 'Clio Research  ·  Evidensrapport' };
  const files = [];
  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (a.startsWith('--subtitle=')) opts.subtitle = a.slice(11);
    else if (a.startsWith('--kicker=')) opts.kicker = a.slice(9);
    else if (a.startsWith('--date=')) opts.date = a.slice(7);
    else if (a === '--profile') i++;            // samma anrop som md2docx tolereras; IDML har bara research
    else if (!a.startsWith('--')) files.push(a);
  }
  if (!files[0]) { console.error('Användning: node md2idml.js input.md [output.idml] [--subtitle=TEXT] [--kicker=TEXT] [--date=ÅÅÅÅ-MM-DD]'); process.exit(1); }
  const d = new Date();
  opts.fallbackDate = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const input = path.resolve(files[0]);
  const output = files[1] ? path.resolve(files[1]) : input.replace(/\.md$/i, '') + '.idml';
  const res = build(input, output, opts);
  console.log(`OK [idml, ${res.pages} sidor]: ${output}`);
}

module.exports = { build };
