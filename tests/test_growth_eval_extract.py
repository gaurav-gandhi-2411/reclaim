from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import growth_eval_extract as gx


def test_collapse_excluded_aggregates_worktrees_and_keeps_ancestors() -> None:
    root = "C:\\Users\\u\\ml-projects"
    rows = [
        (root, 100),  # an ancestor that merely contains excluded dirs keeps its own total
        (f"{root}\\keep", 7),
        (f"{root}\\fr-en-wt-audit", 10),  # a worktree: no full project name in it
        (f"{root}\\fr-en-wt-audit\\.venv", 4),  # nested in a top-most excluded row: not summed
        (f"{root}\\FR-EN-Transformer-wt-x", 5),
        (f"{root}\\backup-intent-router-1", 3),
        (f"{root}\\shipdoc-extract", 2),
    ]
    out = gx.collapse_excluded(rows)
    assert out == [(root, 100), (f"{root}\\keep", 7), (gx.EXCLUDED_KEY, 20)]
    assert not any("fr-en" in p.lower() for p, _ in out)
