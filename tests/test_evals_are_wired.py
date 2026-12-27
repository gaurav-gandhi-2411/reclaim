from __future__ import annotations

# `testpaths = ["tests"]` hides evals/ from a bare pytest, so an eval file runs only where a list
# names it. 18 of them ran nowhere until 27 Dec 2026.
import re
import runpy
from collections.abc import Iterable
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

_DATASET = "needs a downloaded dataset that is not committed (evals/ai_fixtures/fetch_*.py)"
RUN_BY_HAND = {
    "evals/test_ai_content_tag_gold.py": _DATASET,
    "evals/test_ai_copydays_gold.py": _DATASET,
    "evals/test_ai_copydays_realistic_distribution.py": _DATASET,
    "evals/test_ai_document_gold.py": _DATASET,
    "evals/test_ai_document_templated_gold.py": _DATASET,
    "evals/test_ai_paws_embedding_gold.py": "needs PAWS, downloaded by hand (ADR-0017)",
    "evals/test_ai_ranker_gold.py": "needs labels from three local models, and retrains the model",
    "evals/test_ai_semantic_grouping_gold.py": _DATASET,
}


def _run_by(workflows: Iterable[str]) -> set[str]:
    """The files named as arguments of a pytest command: not in a comment, a step's name, an
    `echo` or an `--ignore`."""
    found: set[str] = set()
    for text in workflows:
        for line in text.splitlines():
            if re.match(r"\s*(- )?run: uv run pytest ", line):
                command = line.split(" #")[0].split("run: uv run pytest ", 1)[1]
                found.update(a for a in command.split() if a.startswith("evals/"))
    return found


def test_only_a_file_a_step_really_runs_counts() -> None:
    lines = [
        "        run: uv run pytest tests/ evals/yes.py --ignore=evals/no1.py -v",
        "        # run: uv run pytest evals/no2.py",
        "      - name: uv run pytest evals/no3.py",
        "        run: echo uv run pytest evals/no4.py",
        "        run: uv run pytest evals/also.py # evals/no5.py",
    ]
    assert _run_by(["\n".join(lines)]) == {"evals/yes.py", "evals/also.py"}


def test_every_eval_file_runs_in_ci_or_says_why_not() -> None:
    files = {p.relative_to(REPO).as_posix() for p in (REPO / "evals").rglob("test_*.py")}
    folder = REPO / ".github" / "workflows"
    workflows = {p.name: p.read_text(encoding="utf-8") for p in folder.glob("*.yml")}
    # Switched off or allowed to fail is the same as not run.
    for name, text in workflows.items():
        assert not re.search(r"^\s*(if: false|continue-on-error: true)", text, re.M), name
    for name in ("ci.yml", "eval.yml"):
        assert re.search(r"^  pull_request:", workflows[name], re.M), name
    assert "schedule:" in workflows["scale-nightly.yml"]

    in_ci = _run_by(workflows.values())
    assert files - in_ci == set(RUN_BY_HAND)
    assert in_ci <= files
    listed = set(runpy.run_path(str(REPO / "scripts" / "verify.py"))["_SAFETY_GATE_FILES"])
    assert listed <= in_ci
    # In CI only: minutes long, or large generated trees.
    assert in_ci - listed == {
        "evals/test_candidate_generation_perf.py",
        "evals/test_e2e_scale.py",
        "evals/test_scanner_memory.py",
    }


def test_no_eval_has_the_name_of_a_test() -> None:
    """verify.py gives both to one pytest, which then cannot import the second."""
    evals = {p.name for p in (REPO / "evals").rglob("test_*.py")}
    assert not evals & {p.name for p in (REPO / "tests").rglob("test_*.py")}
