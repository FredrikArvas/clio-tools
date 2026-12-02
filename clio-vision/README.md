# clio-vision

Bildanalys med Claude Vision API eller lokal Ollama/llava. Genererar beskrivningar, nyckelord och metadata som skrivs direkt till bildens EXIF/XMP — synlig i DigiKam.

## Körning

```powershell
python clio_vision.py <mapp-med-bilder>
python clio_vision.py <mapp> --engine claude   # Claude Sonnet (standard)
python clio_vision.py <mapp> --engine haiku    # Claude Haiku (snabbare)
python clio_vision.py <mapp> --engine ollama   # Lokalt via Ollama/llava (gratis)
python clio_vision.py <mapp> --no-write-back   # Analysera utan att skriva metadata
python clio_vision.py <mapp> --recursive       # Inkludera undermappar
```

**Utdata:** `bildnamn_VISION.md` + XMP-metadata inbäddad i bildfilen.

## Beroenden

```powershell
pip install -r requirements.txt
python check_deps.py
```

Kräver exiftool (lokal kopia finns i `exiftool-13.54_64/`).
För Ollama: `winget install Ollama.Ollama` + `ollama pull llava`.

## DigiKam-flöde

Clio skriver till bildens XMP → DigiKam läser vid "Read metadata from files" → databasen uppdateras.

### Söka i DigiKam-databasen

#### 1. Förutsättning — lägg till bildmappen i DigiKam

DigiKam indexerar bara mappar som lagts till som "Collections". Gör så här en gång per dator:

1. Öppna DigiKam
2. **Settings → Configure DigiKam → Collections**
3. Klicka **Add Collection** och välj bildmappen (t.ex. `Dropbox\bilder`)
4. Låt DigiKam scanna klart (kan ta en stund första gången)

Verifiera att databasen hittades:
```powershell
Get-Content "$env:LOCALAPPDATA\digikamrc" | Select-String "Database Name"
```

#### 2. Söka

```powershell
# Automatisk databassökning (läser sökväg från digikamrc)
python digikam_search.py "bro"

# Peka ut databas explicit
python digikam_search.py "bridge" --db "C:\Users\fredr\Pictures\digikam4.db"

# Öppna första träffen i Explorer
python digikam_search.py "bro" --open

# Fler träffar
python digikam_search.py "bro" --limit 50
```

Söker i: taggar, kommentarer, bildnamn, albumnamn och IPTC-titel.
Öppnar databasen read-only — DigiKam kan vara igång samtidigt.

```powershell
# Visa statistik och albumlista, starta clio-vision på valt album
python digikam_db.py
```

## Konfiguration

Kräver `ANTHROPIC_API_KEY` i `.env` för Claude-motorer.
