"""
run_tts_parts.py — Kör edge-tts på alla _tts*.txt-filer i mappen, konkatenera till en MP3.

Generera split-filer först med md_to_tts.py.
Kör: ~/venv-tts/bin/python /tmp/run_tts_parts.py
"""
import asyncio, subprocess, sys
from pathlib import Path

BASE  = Path("/mnt/wde2/Dropbox/ftg/CfD Citizen For Disclosure/Föredrag/2026-12_Amiraler")
SRC   = BASE / "uap-foredrag-manus_v4.md"       # Uppdatera per manus
VOICE = "sv-SE-MattiasNeural"
RATE  = "-10%"
MAX_RETRY = 5


async def tts_file(src: Path, dst: Path, attempt: int = 1):
    import edge_tts
    text = src.read_text(encoding="utf-8").strip()
    if not text:
        print(f"  TOM fil, hoppar: {src.name}")
        return False
    try:
        await edge_tts.Communicate(text, VOICE, rate=RATE).save(str(dst))
        return True
    except Exception as e:
        if attempt >= MAX_RETRY:
            raise
        wait = 4 * attempt
        print(f"  Försök {attempt} misslyckades ({e.__class__.__name__}), väntar {wait}s...")
        await asyncio.sleep(wait)
        return await tts_file(src, dst, attempt + 1)


async def main():
    stem = SRC.stem
    # Auto-detektera split-filer från md_to_tts.py
    files = sorted(BASE.glob(f"{stem}_tts*.txt"))
    if not files:
        sys.exit(f"Inga *_tts*.txt-filer hittades i {BASE}. Kör md_to_tts.py först.")

    out = BASE / f"{stem}_NARRAT.mp3"
    parts = []

    for src_file in files:
        dst = src_file.with_suffix(".mp3")
        if dst.exists():
            print(f"  Finns redan: {dst.name}")
            parts.append(dst)
            continue
        print(f"[{src_file.name}] {len(src_file.read_text(encoding='utf-8').strip())} tecken...")
        await tts_file(src_file, dst)
        mb = dst.stat().st_size / 1_048_576
        print(f"  OK -> {dst.name} ({mb:.1f} MB)")
        parts.append(dst)

    if not parts:
        sys.exit("Inga filer genererades.")

    list_file = BASE / "parts_list.txt"
    list_file.write_text("\n".join(f"file '{p}'" for p in parts))
    print(f"\nKonkatenerar {len(parts)} filer -> {out.name}...")
    r = subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
         "-i", str(list_file), "-c", "copy", str(out)],
        capture_output=True
    )
    list_file.unlink(missing_ok=True)
    if r.returncode != 0:
        sys.exit("ffmpeg-fel: " + r.stderr.decode())
    mb = out.stat().st_size / 1_048_576
    print(f"Klar: {out.name} ({mb:.1f} MB)")


if __name__ == "__main__":
    asyncio.run(main())
