"""
legacy/legacy_main.py — det äldre åttafasflödet (R1.x), flyttat ur main.py.

Körs från clio-tools-roten:
  python3 clio-research/legacy/legacy_main.py --protocol clio-research-021
  python3 clio-research/legacy/legacy_main.py --list | --status RUN_ID | --resume RUN_ID

Behålls tills körningarna 001–022 är färdiga och re-indexerade, därefter raderas hela legacy/.
Delar search_runner, credibility_scorer, relevance_filter och qdrant_indexer med v2 (katalogen ovanför).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

LEGACY_DIR = Path(__file__).parent
BASE_DIR = LEGACY_DIR.parent
ROOT_DIR = BASE_DIR.parent

sys.path.insert(0, str(LEGACY_DIR))
sys.path.insert(0, str(BASE_DIR))

logger = logging.getLogger("clio-research-legacy")

INBOX_DIR = BASE_DIR / "inbox"
RUNNING_DIR = BASE_DIR / "running"
DONE_DIR = BASE_DIR / "done"



def _legacy_list() -> None:
    print("\n=== clio-research — Protokolloversikt ===\n")

    print("INBOX:")
    for f in sorted(INBOX_DIR.glob("*.json")):
        print(f"  {f.stem}")

    print("\nRUNNING:")
    for f in sorted(RUNNING_DIR.glob("*.json")):
        state = json.loads(f.read_text(encoding="utf-8"))
        phase = state.get("last_completed_phase", 0)
        print(f"  {f.stem}  (fas {phase}/8 klar)")

    print("\nDONE:")
    for f in sorted(DONE_DIR.glob("*.md")):
        print(f"  {f.stem}")
    print()


def _legacy_status(run_id: str) -> None:
    state = _load_state(run_id)
    if not state:
        state_path = RUNNING_DIR / f"{run_id}.json"
        done_path = DONE_DIR / f"{run_id}.md"
        if done_path.exists():
            print(f"{run_id}: KLAR (rapport: {done_path})")
        else:
            print(f"Ingen state-fil för: {run_id}")
        return

    print(f"\nKörning: {run_id}")
    print(f"Protokoll: {state.get('protocol_id')}")
    print(f"Startad: {state.get('started')}")
    print(f"Senaste fas: {state.get('last_completed_phase', 0)}/8")
    print(f"Källor insamlade: {state.get('sources_collected', 0)}")
    print(f"Fel: {len(state.get('errors', []))}")


def _legacy_run(protocol_id: str, resume_run_id: str | None) -> None:
    import protocol_loader
    import search_runner
    import citation_chaser
    import credibility_scorer
    import relevance_filter
    import report_builder
    import status_mailer
    import qdrant_indexer

    protocol = protocol_loader.load(protocol_id, INBOX_DIR)
    run_id = resume_run_id or protocol["run_id"]
    question = protocol["question"]["natural_language"]

    if resume_run_id:
        state = _load_state(resume_run_id)
        sources = state.get("sources", [])
        seen_ids = set(s["source_id"] for s in sources if s.get("source_id"))
        start_phase = state.get("last_completed_phase", 0) + 1
        logger.info("Återupptar körning %s från fas %d", run_id, start_phase)
    else:
        # Ladda cachade källor från tidigare körningar
        cached = qdrant_indexer.load_cached_sources(question)
        sources = cached
        seen_ids = set(s["source_id"] for s in cached if s.get("source_id"))
        if cached:
            logger.info("Laddade %d cachade källor från Qdrant", len(cached))
        start_phase = 1
        logger.info("Startar ny körning: %s", run_id)

    state = _init_state(run_id, protocol_id)
    _save_state(state, sources)

    phases = protocol["search_strategy"]["phases"]

    for phase_def in phases:
        phase_num = phase_def["phase"]
        if phase_num < start_phase:
            continue

        label = phase_def.get("label", f"Fas {phase_num}")

        if phase_num <= 4:
            logger.info("=== Fas %d: %s ===", phase_num, label)
            new = search_runner.run_phase(phase_def, protocol, seen_ids)
            sources.extend(new)

            if len(new) == 0:
                msg = f"Fas {phase_num} ({label}): Noll resultat"
                logger.warning(msg)
                question = protocol["question"].get("natural_language", "")
                status_mailer.send_anomaly(run_id, phase_num, msg, question=question)

        elif phase_num == 5:
            logger.info("=== Fas 5: Citation chase ===")
            credibility_scorer.score_all(sources)
            new = citation_chaser.chase(sources, seen_ids, depth=1)
            sources.extend(new)

        elif phase_num == 6:
            logger.info("=== Fas 6: Credibility scoring ===")
            credibility_scorer.score_all(sources)
            logger.info("=== Fas 6.5: Relevansfiltrering ===")
            relevant_sources = relevance_filter.filter_by_relevance(sources, question)
            state["relevant_sources_count"] = len(relevant_sources)
            if not relevant_sources:
                status_mailer.send_anomaly(
                    run_id, 6,
                    f"Relevansfilter returnerade 0 av {len(sources)} källor. "
                    f"Kontrollera söktermer i protokollet.",
                    question=question,
                )

        elif phase_num == 7:
            logger.info("=== Fas 7: Rapport building ===")
            report_path = report_builder.build(protocol, relevant_sources, run_id, DONE_DIR)
            state["report_path"] = str(report_path)

        elif phase_num == 8:
            logger.info("=== Fas 8: Delivery ===")
            rp = Path(state.get("report_path", ""))
            if rp.exists():
                qdrant_indexer.index_report(protocol, relevant_sources, rp, run_id)
                status_mailer.send_final_report(run_id, rp, question=question)
            else:
                logger.warning("Rapport saknas för delivery-fas")

        state["last_completed_phase"] = phase_num
        state["sources_collected"] = len(sources)
        _save_state(state, sources)

        if protocol["output"].get("status_updates") and phase_num <= 4:
            question = protocol["question"].get("natural_language", "")
            status_mailer.send_phase_complete(
                run_id, phase_num, label,
                source_count=len(sources),
                relevant_count=len([s for s in sources if s.get("phase_found") == phase_num]),
                question=question,
            )

    _move_to_done(run_id)
    logger.info("Körning %s klar. Källor: %d", run_id, len(sources))


def _init_state(run_id: str, protocol_id: str) -> dict:
    return {
        "run_id": run_id,
        "protocol_id": protocol_id,
        "started": datetime.now().isoformat(),
        "last_completed_phase": 0,
        "sources_collected": 0,
        "sources_by_phase": {},
        "errors": [],
        "report_path": None,
    }


def _save_state(state: dict, sources: list[dict]) -> None:
    state_data = {**state, "sources": sources}
    path = RUNNING_DIR / f"{state['run_id']}.json"
    path.write_text(json.dumps(state_data, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_state(run_id: str) -> dict | None:
    path = RUNNING_DIR / f"{run_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _move_to_done(run_id: str) -> None:
    src = RUNNING_DIR / f"{run_id}.json"
    if src.exists():
        dst = DONE_DIR / f"{run_id}.state.json"
        src.rename(dst)


# ── Ingång ────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv
    parser = argparse.ArgumentParser(description="clio-research — äldre flöde (R1.x)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--protocol", metavar="ID")
    group.add_argument("--list", action="store_true")
    group.add_argument("--status", metavar="RUN_ID")
    group.add_argument("--resume", metavar="RUN_ID")
    args = parser.parse_args(argv)
    load_dotenv(ROOT_DIR / ".env", override=True)
    load_dotenv(BASE_DIR / ".env", override=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
                        datefmt="%H:%M:%S")
    for directory in (INBOX_DIR, RUNNING_DIR, DONE_DIR):
        directory.mkdir(exist_ok=True)
    if args.list:
        _legacy_list()
    elif args.status:
        _legacy_status(args.status)
    elif args.protocol:
        _legacy_run(args.protocol, resume_run_id=None)
    else:
        state = _load_state(args.resume)
        if not state:
            print(f"State-fil saknas för: {args.resume}")
            return 1
        _legacy_run(state["protocol_id"], resume_run_id=args.resume)
    return 0


if __name__ == "__main__":
    sys.exit(main())
