"""
main.py — clio-research, kommandorad för research-pipeline v2.

Användning (från clio-tools-roten):
  python3 clio-research/main.py --protocol clio-research-021 [--niva snabb] [--save-to KATALOG]
  python3 clio-research/main.py --list
  python3 clio-research/main.py --status clio-research-021_20261115_142300
  python3 clio-research/main.py --resume clio-research-021_20261115_142300 [--force]

Flödet ligger i pipeline.py, start och återupptag i run_control.py, tillståndet i
run_state.py (~/clio-research-runs/<run_id>/, utanför repot; CLIO_RESEARCH_RUNS_DIR).
Det äldre åttafasflödet (R1.x) ligger i legacy/legacy_main.py.

Slutkoder: 0 ready_for_human, 2 protokollfel, 3 paused_limit/paused_auth, 4 needs_human.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent
ROOT_DIR = BASE_DIR.parent

sys.path.insert(0, str(BASE_DIR))

import run_control  # noqa: E402
import run_state as rs  # noqa: E402
from pipeline import (  # noqa: E402,F401  (re-exporteras för testerna)
    EXIT_HUMAN, EXIT_OK, EXIT_PAUSED, EXIT_PROTOCOL, Steps, default_steps, exit_code, run_pipeline,
)
from run_control import (  # noqa: E402,F401
    INBOX_DIR, PROTOCOL_JSON, open_run, prepare_resume, runs_dir, start_run,
)

logger = logging.getLogger("clio-research")


# ── Kommandon ─────────────────────────────────────────────────────────────────

def cmd_run(protocol_ref: str, niva: str | None = None, steps: Steps | None = None,
            save_to: str | None = None) -> int:
    import protocol_parser as pp
    try:
        state, run_dir, protocol = run_control.start_run(protocol_ref, niva=niva, save_to=save_to)
    except (pp.ProtocolError, FileNotFoundError) as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_PROTOCOL
    print(f"Körning {state.run_id} i {run_dir}")
    state = run_pipeline(state, run_dir, protocol, steps)
    _print_state(state)
    return exit_code(state)


def cmd_resume(run_id: str, force: bool = False, steps: Steps | None = None,
               manual_draft: str | None = None, manual_claims: str | None = None) -> int:
    state, run_dir, protocol = run_control.open_run(run_id)
    if manual_draft:
        if not force:
            print("--manual-draft kräver --force")
            return EXIT_PROTOCOL
        try:
            version = run_control.import_manual_draft(state, run_dir, Path(manual_draft),
                                                      Path(manual_claims) if manual_claims else None)
        except (OSError, ValueError) as exc:
            print(f"{run_id}: {exc}")
            return EXIT_PROTOCOL
        print(f"{run_id}: manuellt reviderat utkast importerat som v{version}")
        state = run_pipeline(state, run_dir, protocol, steps)
        _print_state(state)
        return exit_code(state)
    if not run_control.prepare_resume(state, run_dir, force):
        print(f"{run_id}: status {state.status}, inget att återuppta"
              + (" (använd --force)" if state.status == "needs_human" else ""))
        return exit_code(state)
    state = run_pipeline(state, run_dir, protocol, steps)
    _print_state(state)
    return exit_code(state)


def cmd_list() -> None:
    print("\n=== clio-research v2 ===\n\nINBOX:")
    inbox = run_control.INBOX_DIR
    for f in sorted(list(inbox.glob("*.md")) + list(inbox.glob("*.json"))):
        print(f"  {f.name}")
    base = run_control.runs_dir()
    print(f"\nKÖRNINGAR ({base}):")
    for d in sorted(base.glob("*/" + rs.STATE_FILE)) if base.exists() else []:
        st = rs.load_state(d.parent)
        print(f"  {st.run_id}  {st.status}  ({st.current_step}, utkast v{st.draft_version})")
    print()


def cmd_status(run_id: str) -> int:
    try:
        state, run_dir, _ = run_control.open_run(run_id)
    except FileNotFoundError as exc:
        print(exc)
        return EXIT_HUMAN
    _print_state(state)
    print(f"Katalog: {run_dir}")
    return EXIT_OK


def _print_state(state: rs.RunState) -> None:
    last = state.history[-1]["note"] if state.history else ""
    print(f"{state.run_id}: {state.status} (steg {state.current_step}, utkast v{state.draft_version}, "
          f"granskningsvarv {state.review_round}, revisionsvarv {state.revision_round})")
    if last:
        print(f"  {last}")
    print(f"  tokens in={state.usage['input_tokens']} out={state.usage['output_tokens']}")


# ── Ingång ────────────────────────────────────────────────────────────────────

def _setup() -> None:
    from dotenv import load_dotenv
    load_dotenv(ROOT_DIR / ".env", override=True)
    load_dotenv(BASE_DIR / ".env", override=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
        datefmt="%H:%M:%S",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="clio-research — evidenspipeline v2")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--protocol", metavar="ID", help="Kör protokoll från inbox/ (ID.md före ID.json)")
    group.add_argument("--list", action="store_true", help="Lista protokoll och körningar")
    group.add_argument("--status", metavar="RUN_ID", help="Visa status för körning")
    group.add_argument("--resume", metavar="RUN_ID", help="Återuppta pausad eller avbruten körning")
    parser.add_argument("--niva", choices=("snabb", "standard", "delbar"), help="Skriver över protokollets nivå")
    parser.add_argument("--force", action="store_true", help="--resume även efter needs_human")
    parser.add_argument("--manual-draft", metavar="FIL",
                        help="Med --resume --force efter needs_human: manuellt reviderat utkast som nästa "
                             "version; rapportkontroll, S3a och ett extra granskningsvarv (REVISE → needs_human)")
    parser.add_argument("--manual-claims", metavar="FIL", help="Register (02_claims-format) till --manual-draft")
    parser.add_argument("--save-to", metavar="KATALOG",
                        help="Leveransmapp (t.ex. /mnt/wde2/Dropbox/.../21_UFO_klassificeringar); "
                             "rapporten hamnar i KATALOG/v2_<datum>/")
    args = parser.parse_args(argv)
    _setup()

    if args.list:
        cmd_list()
        return 0
    if args.status:
        return cmd_status(args.status)
    if args.resume:
        return cmd_resume(args.resume, force=args.force, manual_draft=args.manual_draft,
                          manual_claims=args.manual_claims)
    return cmd_run(args.protocol, niva=args.niva, save_to=args.save_to)


if __name__ == "__main__":
    sys.exit(main())
