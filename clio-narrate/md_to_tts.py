"""
md_to_tts.py — Rensa Markdown-manus till taltext och dela upp i chunk-filer.

Uppdatera src-raden för varje nytt manus.
Kör på servern: ~/venv-tts/bin/python /tmp/md_to_tts.py
"""
import re
from pathlib import Path

src = Path("/mnt/wde2/Dropbox/ftg/CfD Citizen For Disclosure/Föredrag/2026-12_Amiraler/uap-foredrag-manus_v4.md")

MAX_CHUNK = 4000  # tecken per chunk — säker marginal mot edge-tts


def clean(raw: str) -> str:
    raw = re.sub(r"(?m)^>.*$", "", raw)                   # Blockquotes (källhänvisningar)
    raw = re.sub(r"(?m)^#{1,6}\s+", "", raw)              # Rubriker
    raw = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", raw)   # Fetstil/kursiv
    raw = re.sub(r"(?m)^\|.*$", "", raw)                   # Tabeller
    raw = re.sub(r"(?m)^---+\s*$", "", raw)                # Horisontella linjer
    raw = re.sub(r"[✅⚠️]|\[KOLLA\]", "", raw)            # Symboler
    raw = re.sub(r"\n{3,}", "\n\n", raw)                   # Tomrader
    return "\n".join(l.rstrip() for l in raw.splitlines()).strip()


def split_chunks(text: str, max_chars: int = MAX_CHUNK) -> list:
    """Dela vid styckesbrytningar så att varje chunk håller sig under max_chars."""
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks = []
    current = []
    current_len = 0

    for para in paragraphs:
        para_len = len(para)
        # Om ett enstaka stycke är för stort, dela vid meningsgränser
        if para_len > max_chars:
            if current:
                chunks.append("\n\n".join(current))
                current = []
                current_len = 0
            sentences = re.split(r"(?<=[.!?])\s+", para)
            sub = []
            sub_len = 0
            for s in sentences:
                if sub_len + len(s) + 1 > max_chars and sub:
                    chunks.append(" ".join(sub))
                    sub = [s]
                    sub_len = len(s)
                else:
                    sub.append(s)
                    sub_len += len(s) + 1
            if sub:
                current = [" ".join(sub)]
                current_len = sub_len
            continue

        if current_len + para_len + 2 > max_chars and current:
            chunks.append("\n\n".join(current))
            current = [para]
            current_len = para_len
        else:
            current.append(para)
            current_len += para_len + 2

    if current:
        chunks.append("\n\n".join(current))

    return chunks


raw = src.read_text(encoding="utf-8")
text = clean(raw)
chunks = split_chunks(text)

# Ta bort gamla tts-filer med samma stam
stem = src.stem
for old in src.parent.glob(f"{stem}_tts*.txt"):
    old.unlink()

for i, chunk in enumerate(chunks, 1):
    dst = src.with_name(f"{stem}_tts{i}.txt")
    dst.write_text(chunk, encoding="utf-8")
    print(f"  tts{i}: {len(chunk)} tecken → {dst.name}")

print(f"\nKlart: {len(chunks)} filer, totalt {len(text)} tecken")
