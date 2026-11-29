# clio-narrate — CLAUDE.md

Verksamhets- och projektkontext: `C:\Users\fredr\Dropbox\Audio\CLIO.md`

---

## Hur vi kör TTS på servern

Lokal Python 3.14 fungerar inte med edge-tts (aiohttp/websocket-kompatibilitet).
Kör alltid på servern (Python 3.12.3 + edge-tts i venv).

**Server:** `clioadmin@192.168.1.189` (LAN) eller `clioadmin@100.107.127.104` (Tailscale)
**Venv:** `~/venv-tts` (edge-tts 7.4.1)
**Dropbox på servern:** `/mnt/wde2/Dropbox/`

---

## Flöde

### 1. Rensa .md till taltext

```bash
scp C:/path/to/md_to_tts.py clioadmin@192.168.1.189:/tmp/md_to_tts.py
ssh clioadmin@192.168.1.189 "python3 /tmp/md_to_tts.py"
```

Skriptet `md_to_tts.py` tar en `.md`-fil, tar bort rubriker, blockquotes,
tabeller, symboler och skriver en ren `.txt` bredvid originalet.
Mallen finns i `clio-tools/clio-narrate/md_to_tts.py` (anpassa `src`-sökvägen).

### 2. Kör TTS

```bash
ssh clioadmin@192.168.1.189 \
  "~/venv-tts/bin/edge-tts \
    --voice sv-SE-MattiasNeural \
    --rate=-10% \
    --file '/mnt/wde2/Dropbox/stig/till/fil_tts.txt' \
    --write-media '/mnt/wde2/Dropbox/stig/till/fil_NARRAT.mp3'"
```

MP3:n synkas automatiskt via Dropbox till laptopen.

---

## Röster

| Röst | Språk | Kön |
|------|-------|-----|
| `sv-SE-MattiasNeural` | Svenska | Man |
| `sv-SE-SofieNeural` | Svenska | Kvinna |

## Hastighet

| Flagga | Effekt |
|--------|--------|
| `--rate=-10%` | Lite långsammare — bra för föredrag |
| `--rate=+0%` | Normal |
| `--rate=+15%` | Lite snabbare |

---

## Uppgradera edge-tts på servern

Venv används för att kringgå PEP 668 (Ubuntu systempaketskydd):

```bash
ssh clioadmin@192.168.1.189 "~/venv-tts/bin/pip install --upgrade edge-tts"
```

---

## Rensningsskript — anpassa per fil

Skriptet `md_to_tts.py` i den här mappen är en mall. Uppdatera `src`-raden
för varje nytt manus. Det tar aldrig bort taltext — bara markdown-syntax och källhänvisningar.
