# clio-docx

Markdown → Word (`md2docx.js`) med profiler, och Markdown → InDesign (`md2idml.js`) för
rapporter ur clio-research v2.

## Installation

```bash
cd clio-docx
npm ci            # installerar docx (enda beroendet); md2idml.js behöver inget utöver Node
```

Node 18 eller senare. Valideringen av IDML körs med Python 3 (bara standardbiblioteket).

## Kommandon

```bash
# Word, befintliga profiler (oförändrade)
node clio-docx/md2docx.js in.md out.docx --profile aiab --header --page-numbers --date=2026-12-24
node clio-docx/md2docx.js in.md out.docx --profile capgemini

# Word, profilen research (v2-rapporter)
node clio-docx/md2docx.js in.md out.docx --profile research [--subtitle=TEXT] [--kicker=TEXT] [--date=ÅÅÅÅ-MM-DD]

# InDesign (IDML), samma typografi och formatnamn som research
node clio-docx/md2idml.js in.md out.idml [--subtitle=TEXT] [--kicker=TEXT] [--date=ÅÅÅÅ-MM-DD]
python clio-docx/idml/validate_idml.py out.idml
```

`md2idml.js` tolererar `--profile research` så att samma argumentlista kan återanvändas.
För research ignoreras `--header` och `--page-numbers` (sidfot och sidnummer finns alltid);
`--date` används bara om rapporten saknar `Datum:` i metaraden. Anropet från
`clio-research/report_writer.py` (`--profile <p> --header --page-numbers --date=…`) fungerar
alltså oförändrat med `CLIO_DOCX_PROFILE=research`.

Exempel: `examples/research_v2_exempel.md` (rapport 021 omarbetad till v2-avsnitten).
Renderat exempel ligger i Dropbox under `Clio Resarch/_v2_format/`.

## Profilen research

Indata är rapporten som `report_writer.assemble()` skriver:

```markdown
# Titel (exakt en H1)

*Valfri underrubrik som kursiv rad*        ← eller front matter `subtitle:` eller --subtitle

Datum: 2026-12-24. Nivå: delbar. Spridning: delbar. Protokoll: clio-research-021.

## Kort svar            ← H2 = avsnitt (Rubrik 1), H3 = underavsnitt (Rubrik 2)
## Evidensläge          ← tabell
## Fråga och avgränsning
## Fynd
## Motbild
## Luckor
## Metod
## Källförteckning      ← poster "[n] Författare (år). Titel. … Källtyp: … Roll: … Läsnivå: …"
## Bilagor              ← H3 Påståenderegister, Söklogg, Granskade källor som inte användes

---

Sidfotstext (spridning)  ← allt efter sista `---` blir kolofon på försättsbladet
```

Front matter (`---` / `title:`, `subtitle:`, `datum:`, `nivå:`, `spridning:`, `protokoll:`)
går också och vinner över metaraden.

Layout:

- **Försättsblad**: överrad, titel, underrubrik, tabell med datum, nivå, spridning och
  protokoll; spridningstexten (kolofonen) längst ned. Ingen sidfot.
- **Innehåll** på egen sida: H2 och H3 med sidnummer (PAGEREF-fält mot bokmärken). Word
  uppdaterar fälten när dokumentet öppnas och kan fråga om det; LibreOffice räknar dem direkt.
- **Typografi**: Georgia 10,5/15 pt i brödtext och rubriker, Arial i tabeller, metadata och
  sidfot. Dämpad blå (#1F3A5F) för rubriker; inga färgblock. Kort svar sätts som ingress.
- **Tabeller**: luftiga, med linjer bara horisontellt, rubrikrad som upprepas vid sidbrytning
  och fasta kolumnbredder (kända rubriker som Delfråga/Bedömning/Säkerhet får egna vikter,
  korta kolumner som Nr/Id/[n] blir smala). Siffran i Bedömning sätts i fetstil.
- **Källförteckning** på ny sida, hängande indrag med `[n]` i marginalen, och
  Källtyp/Land/Roll/Läsnivå på en egen dämpad rad med läsnivån i fetstil.
- **Bilagor** på ny sida i liggande A4, så att påståenderegistret med citat får plats.
- **Sidfot**: titel · spridning till vänster, "Sida X av Y" till höger.

Formatmallarna är namngivna (Brödtext, Ingress, Rubrik 1–3, Källpost, Tabelltext,
Tabellhuvud, Citat, Punktlista …, teckenformaten Fet, Kursiv, Källhänvisning, Källmeta,
Källnummer, Länk, Bedömning). Mått och färger finns på ett ställe: `lib/research_styles.js`.
Rubrik 1–3 är Words inbyggda rubrikformat (navigeringsfönstret fungerar).

## IDML

`md2idml.js` skriver ett IDML-paket (DOMVersion 7.5, öppnas av InDesign CS5.5 och senare):

```
mimetype                          första posten, okomprimerad
designmap.xml                     StoryList, lager, sektion, referenser
META-INF/container.xml
Resources/Graphic.xml             färgerna (RGB, namn "Clio …")
Resources/Styles.xml              stycke-, tecken-, cell- och tabellformat
Resources/Preferences.xml         A4, enkelsidigt, marginaler, Smart Text Reflow
MasterSpreads/MasterSpread_umaster.xml   mallsida A med sidfot och automatiskt sidnummer
Spreads/Spread_usp1.xml …         sida 1 = försättsblad, sida 2… = länkade textramar
Stories/Story_umain.xml           hela rapporten som en berättelse
Stories/Story_ucover.xml, Story_ucolophon.xml, Story_ufoot.xml
```

- Samma format som Word-profilen, med samma namn (Self-id är ASCII, Name har å/ä/ö).
- Tabeller är IDML-tabeller med en rubrikrad (`HeaderRowCount="1"`), tabellformatet
  "Clio tabell" och cellformaten Tabellhuvud, Tabellcell och Tabellcell udda.
- Källförteckning och Bilagor börjar på ny sida (`StartParagraph="NextPage"`).
- Antalet sidor uppskattas ur textmängden; resten flödar via Smart Text Reflow eller
  manuellt (klicka i överflödesmarkeringen och skift-klicka på en ny sida).
- Innehållsförteckning görs i InDesign: Layout → Innehållsförteckning med Rubrik 1 och 2.

### Vad som är verifierat och vad som inte är det

Verifierat (2026-12-24, utan InDesign):

- `validate_idml.py`: zip-ordning och okomprimerad `mimetype`, välformad XML i alla filer,
  att alla referenser i designmap finns, StoryList, ramkedjor, att alla använda format och
  färger är definierade, tabellernas rad-, kolumn- och cellantal, unika Self-id.
- Utdata granskat för hand mot IDML-specifikationens struktur.

Inte verifierat:

- **Att InDesign öppnar filen.** InDesign finns inte på laptopen. Första gången: öppna
  `_v2_format/exempel_021_v2.idml` i InDesign och kontrollera att (1) dokumentet öppnas utan
  varning, (2) ramarna ligger inom marginalerna, (3) tabellerna har rätt bredd, (4) sidfoten
  visar sidnummer, (5) Smart Text Reflow lägger till sidor vid överflöd.
- Typsnitten Georgia, Arial och Consolas antas finnas; annars markerar InDesign dem som
  saknade och formgivaren byter i formaten.
- Färgerna är RGB. För tryck behöver formgivaren konvertera till CMYK.
- Hyperlänkar blir vanlig text med teckenformatet Länk (inga IDML-hyperlänkobjekt).
- Bilagor ligger i stående format i IDML (i Word liggande).

## Kända brister

- Inline-markdown: fet, kursiv, kod, länkar, `[n]`. Inga nästlade listor, bilder eller fotnoter.
- Kolumnbredder är heuristiska; mycket långa tabeller i stående format kan bli trånga.
- Word kan fråga om fälten ska uppdateras när dokumentet öppnas (innehållsförteckningens
  sidnummer). Svara ja. En PDF ur Word eller LibreOffice har rätt sidnummer.
- `--profile research` på en v1-rapport (flera H1) fungerar men ger extra Rubrik 1.
