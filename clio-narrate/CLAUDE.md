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

### 1. Rensa och dela upp .md till taltext-chunks

```bash
scp C:/Users/fredr/git/clio-tools/clio-narrate/md_to_tts.py clioadmin@192.168.1.189:/tmp/md_to_tts.py
ssh clioadmin@192.168.1.189 "~/venv-tts/bin/python /tmp/md_to_tts.py"
```

Skriptet rensar markdown-syntax och delar upp texten i chunk-filer på max
4 000 tecken vid styckesbrytningar. Output: `manus_tts1.txt`, `manus_tts2.txt`, ...
Uppdatera `src`-raden i `md_to_tts.py` för varje nytt manus.

### 2. Kör TTS på alla chunk-filer och konkatenera

```bash
scp C:/Users/fredr/git/clio-tools/clio-narrate/run_tts_parts.py clioadmin@192.168.1.189:/tmp/run_tts_parts.py
ssh clioadmin@192.168.1.189 "~/venv-tts/bin/python /tmp/run_tts_parts.py"
```

Skriptet hämtar alla `*_tts*.txt`-filer automatiskt (via glob), kör edge-tts
med retry (upp till 5 försök, exponentiell backoff), och konkatenerar med ffmpeg
till `manus_NARRAT.mp3`. Uppdatera `SRC`-raden för varje nytt manus.

Hoppar automatiskt över chunk-filer som redan har en `.mp3` — säkert att köra om.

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

## Lokal Piper (offline, ingen internet)

Kräver setup en gång:

```powershell
.\clio-narrate\piper_setup.ps1
```

Kör TTS (röst: NST, svenska, kvinna — ingen svensk manlig Piper-röst finns):

```powershell
.\clio-narrate\run_piper_tts.ps1 `
  -InputTxt "C:\...\manus_tts.txt" `
  -OutputMp3 "C:\...\manus_NARRAT.mp3"
```

ffmpeg-sökväg i `run_piper_tts.ps1` pekar på `C:\Program Files\digiKam\ffmpeg.exe`.

---

## Rensningsskript — anpassa per fil

Skriptet `md_to_tts.py` i den här mappen är en mall. Uppdatera `src`-raden
för varje nytt manus. Det tar aldrig bort taltext — bara markdown-syntax och källhänvisningar.
