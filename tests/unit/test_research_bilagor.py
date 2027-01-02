import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "clio-research"))

import delivery  # noqa: E402
import reviewer  # noqa: E402

REPORT = """# Titel

Datum: 2027-01-02. Nivå: delbar.

## Kort svar

Ett påstående [1].

## Källförteckning

[1] Källa.

## Bilagor

### Påståenderegister

| P1 |

---

© 2027 Arvas International AB.
"""


def test_split_keeps_numbers_and_moves_lists():
    main, appendix = delivery.split_report(REPORT, "x_bilagor")
    assert "Ett påstående [1]." in main and "x_bilagor" in main
    assert "[1] Källa." not in main and "Påståenderegister" not in main
    assert appendix.startswith("# Titel – källor och bilagor")
    assert "[1] Källa." in appendix and "| P1 |" in appendix
    assert main.rstrip().endswith("AB.") and appendix.rstrip().endswith("AB.")


def test_split_without_lists_is_none():
    assert delivery.split_report("# T\n\n## Kort svar\n\nText.\n", "x") is None


def test_reviewer_draft_drops_only_appendices():
    out = reviewer.without_appendices(REPORT)
    assert "Påståenderegister" not in out
    assert "[1] Källa." in out and "Arvas" in out
