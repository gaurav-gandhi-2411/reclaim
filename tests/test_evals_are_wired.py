from __future__ import annotations

# `testpaths = ["tests"]` hides evals/ from a bare pytest, so an eval file runs only where a list
# names it. 18 of them ran nowhere until 27 Dec 2026.
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

_DATASET = "needs a downloaded dataset that is not committed (evals/ai_fixtures/fetch_*.py)"
RUN_BY_HAND = {
    "evals/test_ai_content_tag_gold.py": _DATASET,
    "evals/test_ai_copydays_gold.py": _DATASET,
    "evals/test_ai_copydays_realistic_distribution.py": _DATASET,
    "evals/test_ai_document_gold.py": _DATASET,
    "evals/test_ai_document_templated_gold.py": _DATASET,
    "evals/test_ai_paws_embedding_gold.py": _DATASET,
    "evals/test_ai_ranker_gold.py": "needs labels from three local models, and retrains the model",
    "evals/test_ai_semantic_grouping_gold.py": _DATASET,
}


def test_every_eval_file_runs_in_ci_or_says_why_not() -> None:
    files = {p.relative_to(REPO).as_posix() for p in (REPO / "evals").rglob("test_*.py")}
    workflows = "".join(
        p.read_text(encoding="utf-8") for p in (REPO / ".github" / "workflows").glob("*.yml")
    )
    commands = "\n".join(ln for ln in workflows.splitlines() if "pytest " in ln and "#" not in ln)
    in_ci = {f for f in files if f in commands}
    assert files - in_ci == set(RUN_BY_HAND)
    verify = (REPO / "scripts" / "verify.py").read_text(encoding="utf-8")
    listed = {f for f in files if f'"{f}",' in verify}
    assert not listed & set(RUN_BY_HAND)
    # These two run in CI only: large generated trees.
    assert in_ci - listed == {"evals/test_e2e_scale.py", "evals/test_scanner_memory.py"}
