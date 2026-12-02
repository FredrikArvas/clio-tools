"""
Migrera befintliga skywatcher_class-värden från uap.encounter
till uap.encounter.classification (system='skywatcher').

Idempotent: hoppar över encounters som redan har en skywatcher-rad.
"""
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

_BASE_DIR = Path(__file__).parent
load_dotenv(_BASE_DIR.parent / ".env", override=True)
load_dotenv(_BASE_DIR / ".env", override=True)

UAP_DB_HOST = os.getenv("UAP_DB_HOST", "")
UAP_DB_NAME = os.getenv("UAP_DB_NAME", "uap")
UAP_DB_USER = os.getenv("UAP_DB_USER", "odoo")
UAP_DB_PASSWORD = os.getenv("UAP_DB_PASSWORD", "")

SKYWATCHER_LABELS = {
    "I":    "I — Tetra",
    "II":   "II — Tic Tac",
    "III":  "III — Blob",
    "IV":   "IV — Beam",
    "V":    "V — Manta Ray",
    "VI":   "VI — Bright Star",
    "VII":  "VII — Jellyfish",
    "VIII": "VIII — Hornet",
    "IX":   "IX — Egg",
    "X":    "X — Teardrop",
}

if not UAP_DB_HOST or not UAP_DB_PASSWORD:
    sys.exit("UAP_DB_HOST och UAP_DB_PASSWORD måste vara satta i clio-uap/.env")

conn = psycopg2.connect(
    host=UAP_DB_HOST, dbname=UAP_DB_NAME, user=UAP_DB_USER, password=UAP_DB_PASSWORD,
)
cur = conn.cursor()

cur.execute("""
    SELECT e.id, e.skywatcher_class, e.skywatcher_confidence
    FROM uap_encounter e
    WHERE e.skywatcher_class IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM uap_encounter_classification c
          WHERE c.encounter_id = e.id AND c.system = 'skywatcher'
      )
""")
rows = cur.fetchall()
print(f"Encounters att migrera: {len(rows)}")

now = datetime.now(timezone.utc)
batch = []
for enc_id, sw_class, sw_conf in rows:
    label = SKYWATCHER_LABELS.get(sw_class, sw_class)
    confidence = sw_conf if sw_conf else "auto_low"
    batch.append((enc_id, "skywatcher", sw_class, label, confidence, "auto_shape", now))

if batch:
    cur.executemany("""
        INSERT INTO uap_encounter_classification
            (encounter_id, system, class_value, label, confidence, source, classified_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
    """, batch)
    conn.commit()
    print(f"Migrerade {len(batch)} rader.")
else:
    print("Inga nya rader att migrera.")

cur.close()
conn.close()
