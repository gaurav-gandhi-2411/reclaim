from __future__ import annotations

# verify.py -- the ONE canonical pre-push/pre-PR verification command for this repo.
#
# Why this exists: a real security regression (see docs/architecture/adr/0027-schema-versioning-
# for-durable-state.md's "A real regression this ADR caused" section) reached PR review
# undetected because every branch was verified with `uv run pytest tests/ -q` before pushing --
# and `pyproject.toml`'s `testpaths = ["tests"]` means that command NEVER discovers anything
# under `evals/`, including the AI recommend-only safety gate (`evals/test_ai_safety_gate.py`)
# and the SafetyValidator hard gate (`evals/test_safety_gate.py`). A second gap found in the same
# session: `evals/test_safe_mode_gate.py` (the Stage 2 safe-mode structural boundary, 18 tests)
# wasn't referenced by EITHER CI workflow at all -- dead weight, never exercised anywhere.
#
# This script is the single source of truth for "did I actually check everything that matters"
# -- run it before every push, not a hand-picked subset of it. `.github/workflows/ci.yml` and
# `eval.yml` mirror these same checks in CI as the real enforcement backstop (a local run can be
# skipped by mistake; CI cannot) -- this script exists so the FIRST time a regression is caught
# is locally, in seconds, not minutes later in a CI run against a pushed branch.
#
# Usage: uv run python scripts/verify.py
import subprocess
from collections.abc import Sequence

_JUNIT_PATH = "pytest-results.xml"

# Not here, because they take minutes: test_e2e_scale.py, test_scanner_memory.py and
# test_candidate_generation_perf.py run in CI only. The four image and document gates at the end of
# the list need the [ai] extra.
#
# Every one of the first four eval files is fast and deterministic (no [ai] extra, no network, no
# real model download -- verified: all four collect and pass with zero AI dependencies
# installed) specifically so there is no excuse to skip them in a quick local pre-push check.
# The rest of evals/ (gold-set/operating-point measurements) is deliberately NOT here -- those
# need the [ai] extra and real fixture datasets, and run in CI's ai-layer-with-extras job
# instead; bundling them into every pre-push run would make this script slow enough that people
# stop running it, which defeats the point.
#
# test_safety_adversarial.py added 2026-08-05: proves the SafetyValidator hard gate resists
# path-obfuscation bypass attempts (8.3 names, ..-traversal, subst, junctions, case) -- a
# distinct property from test_safety_gate.py's golden-tree-fixture-match check, and exactly the
# kind of file this script's own docstring warns gets silently skipped when it's left out.
#
# test_scanner_peak_rss_budget.py / test_cli_cold_start_budget.py added 2026-08-05: CI-enforced
# perf regression budgets (scan peak-RSS growth ratio, CLI cold start). Neither needs the [ai]
# extra (confirmed: no ai-layer imports, collect and pass in a bare `uv sync`) -- same reasoning
# as the three files above, no excuse to leave them for CI-only discovery. IMPORTANT:
# test_scanner_peak_rss_budget.py also has a `scale`-marked 100k-file test -- pyproject.toml
# registers that marker but does NOT set addopts to deselect it by default (verified: no
# `-m "not scale"` anywhere in [tool.pytest.ini_options]), so the `-m "not scale"` filter below
# on the pytest invocation itself is load-bearing, not decorative -- remove it and this "fast"
# pre-push gate silently starts generating a 100k-file tree on every run.
#
# test_apply_safety_preflight.py added 2026-08-20 (audit P0-1, docs/AUDIT-2026-08.md): the two
# R6 pre-flight safety guards on `apply_batch` ("no live process holds it", "not hardlink-backed
# into an active install") plus the ADR-0009 real-disk-incident regression test moved here from
# `tests/test_dedup.py` (audit P2). No [ai] extra, no network -- same "no excuse to skip it"
# reasoning as every other file in this tuple.
#
# test_apply_batch_call_graph_gate.py added 2026-08-21 (same audit, promoted from a throwaway
# scratchpad script): the AST-based structural proof that every real filesystem-mutation
# primitive in executor.py/purge.py is confined to its expected allowed-home function, AND that
# apply_batch's per-candidate pre-flight guard structurally precedes every statement that can
# reach one. No [ai] extra, no network, pure `ast` parsing of this repo's own source -- same
# "no excuse to skip it" reasoning as every other file in this tuple.
#
# test_reclaimable_bytes_link_aware_gate.py / test_cache_reclaimable_bytes_gate.py added for
# audit finding E1 (2026-08-21): the structural AST gate proving no reclaim-labeled figure
# (reclaimable_bytes/total_bytes/bytes_freed) is ever derived from a bare `.size_bytes` without
# the hardlink-aware path, plus the real-`os.link()` regression fixtures per cache category
# (uv/pnpm/conda/npm/pip/HF-hub). Same reasoning as every file above: neither needs the [ai]
# extra or network (confirmed: pure ast/stdlib + `reclaim.detectors`/`reclaim.index`, collect and
# pass in a bare `uv sync`) -- leaving a new safety/correctness gate out of this list is exactly
# the silent-skip gap this script's own docstring exists to prevent.
#
# test_apply_identity_reverify.py added 2026-08-21 (P0-K1a, live-reproduced this session):
# `apply_batch` acted on stale DB-index data with zero re-verification against live filesystem
# state at mutation time -- a content swap at a candidate's path between scan and apply caused
# the swapped content to be permanently deleted or misrouted into the vault. The six teeth-proofs
# this fix's design brief requires (delete-and-recreate, junction repoint, depth>=2 directory
# content change for both direct-delete and vaulted categories, restore-into-occupied-
# destination, and the unchanged-path regression case) plus the "still works normally" cases. No
# [ai] extra, no network -- same "no excuse to skip it" reasoning as every other file in this
# tuple.
#
# test_r2_llm_env_var_gate.py added alongside R2 (per-category LLM explainer): AST-based proof
# that reclaim.ai.category_explainer/reclaim.anthropic_key_store never read ANY environment
# variable (not just no "ANTHROPIC_API_KEY" substring -- see that file's own module docstring).
# Zero deps beyond stdlib `ast`, no [ai] extra needed -- same "no excuse to skip" bar as the
# files above.
#
# test_scan_scope_gate.py added 2026-08-22 (P0 finding, real smoke-test scan by a non-admin
# local account on a real multi-project dev machine): proves `POST /api/scan/my-files` (SIMPLE
# mode's default "Clean My Computer" action) scans ONLY the invoking user's own profile, never a
# whole-drive/volume-root traversal, plus a structural gate on app.js's own source proving the
# primary button is wired to that endpoint and never directly to `/api/scan/full-drive`. No [ai]
# extra, no network -- same "no excuse to skip" reasoning as every other file in this tuple.
#
# test_config_env_var_normalization_gate.py added alongside the 8.3 short-name P0 fix (2026-08
# session): AST-based proof that every environment-variable read in config.py routes through
# `_win_path` (gate #1: no bypass exists) AND that `_win_path` itself still calls
# `_resolve_long_path(...)` before returning (gate #2: the chokepoint hasn't been silently
# weakened). Zero deps beyond stdlib `ast`, no [ai] extra needed -- same "no excuse to skip" bar
# as every file above.
#
# test_data_path_cwd_independence_gate.py added alongside the protocol-handler log-path P0 fix
# (PR #51) and its ten-module generalization (AB1): AST-based proof that no module under
# src/reclaim/ builds a bare CWD-relative `Path("data/...")` literal -- every default must route
# through `reclaim.app_paths.data_root()` instead. Zero deps beyond stdlib `ast`, no [ai] extra
# needed -- same "no excuse to skip" bar as every file above.
#
# test_default_enabled_category_floor_gate.py added 2026-08-24 (AV4, docs/AUDIT-2026-08.md's
# AU2/AV2): a structural floor against the "default-enabled category silently finds zero
# candidates, forever, with no error" defect class -- two independent mechanisms (PR #50's 8.3
# short-name TEMP resolution, PR #76/AU1's temp-root-is-scan-root self-indexing gap) have already
# produced this exact shape, and this is not a regression test for either -- it exercises real
# `Config()` env-var-driven defaults against a real scanner walk of a real fixture tree (not a
# synthetic `ScanIndex.upsert_records` seed, which cannot see a scanner/index-shape bug) for
# every category that defaults to `enabled=True`. No [ai] extra, no network -- same "no excuse to
# skip" bar as every file above. Confirmed to have teeth: fails against the pre-PR-#76 detector
# code (verified this session by swapping in that commit's `detectors.py` and re-running).
#
# evals/growth/test_growth_eval.py added with the disk-growth attribution eval (spec
# docs/specs/disk-growth-attribution.md, ADR-0046): replays the committed real-data fixtures in
# evals/fixtures/growth through reclaim.growth's detector and a threshold baseline and asserts
# INVARIANTS only (fixtures load, events are cited and their evaluable flag matches the data,
# metrics carry provenance), never metric values. Committed files only (no D: access, no machine
# state, no [ai] extra, no network) -- same "no excuse to skip" reasoning as every file above.
#
# test_relocate_gate.py added 2026-10-24 (run spec Phase B, docs/specs/relocate.md): the
# relocate move's zero-data-loss gate -- one fixture per case in evals/fixtures/relocate/ (links,
# hardlinks, long paths, open handles, read-only and ACL-denied files, kills at every step, too
# little target space, excluded projects, a corrupted copy) plus one real process kill, each
# checked against "every original byte is still at its original path". Stdlib and icacls only.
_SAFETY_GATE_FILES: tuple[str, ...] = (
    "evals/test_safety_gate.py",
    "evals/test_safety_adversarial.py",
    "evals/test_ai_safety_gate.py",
    "evals/test_mcp_safety_gate.py",
    "evals/test_safe_mode_gate.py",
    "evals/test_scanner_peak_rss_budget.py",
    "evals/test_cli_cold_start_budget.py",
    "evals/test_apply_safety_preflight.py",
    "evals/test_apply_batch_call_graph_gate.py",
    "evals/test_reclaimable_bytes_link_aware_gate.py",
    "evals/test_cache_reclaimable_bytes_gate.py",
    "evals/test_apply_identity_reverify.py",
    "evals/test_apply_opaque_reverify.py",
    "evals/test_agent_artifacts_gate.py",
    "evals/test_r2_llm_env_var_gate.py",
    "evals/test_scan_scope_gate.py",
    "evals/test_config_env_var_normalization_gate.py",
    "evals/test_data_path_cwd_independence_gate.py",
    "evals/test_default_enabled_category_floor_gate.py",
    "evals/growth/test_growth_eval.py",
    "evals/test_relocate_gate.py",
    # Added 27 Dec 2026: these ran nowhere, and one had been wrong since August.
    # tests/test_evals_are_wired.py now fails for an eval file that no list names.
    "evals/test_dedup_pipeline.py",
    "evals/test_candidate_generation.py",
    "evals/test_executor_e2e.py",
    "evals/test_retention.py",
    "evals/test_scanner_perf.py",
    "evals/test_assistant_planner_eval.py",
    "evals/test_ai_document_similarity_gate.py",
    "evals/test_ai_image_similarity.py",
    "evals/test_ai_screenshot_ocr_degradation_gate.py",
    "evals/test_ai_version_chain_gate.py",
)

_STEPS: tuple[tuple[str, Sequence[str]], ...] = (
    ("ruff check", ["uv", "run", "ruff", "check", "."]),
    ("ruff format --check", ["uv", "run", "ruff", "format", "--check", "."]),
    ("mypy", ["uv", "run", "mypy"]),
    (
        "pytest (tests/ + safety-gate evals -- NEVER report this project's tests as fully "
        "verified without this exact file list; testpaths=['tests'] alone silently skips all "
        "of evals/)",
        [
            "uv",
            "run",
            "pytest",
            "tests/",
            *_SAFETY_GATE_FILES,
            "-m",
            "not scale",
            "--cov",
            "--cov-report=term-missing",
            f"--junitxml={_JUNIT_PATH}",
        ],
    ),
    (
        "fail if zero tests ran",
        ["uv", "run", "python", "scripts/check_junit_nonzero.py", _JUNIT_PATH],
    ),
    (
        "per-module coverage floor (safety-critical modules)",
        ["uv", "run", "python", "scripts/check_per_module_coverage.py"],
    ),
)


def main() -> int:
    for name, cmd in _STEPS:
        print(f"\n=== {name} ===", flush=True)  # flush: interleaves with the child's own stdout
        result = subprocess.run(cmd, check=False)  # noqa: S603 -- fixed argv, no shell, no user input
        if result.returncode != 0:
            print(
                f"\nFAIL: '{name}' exited {result.returncode} -- stopping here, later steps not "
                "run. Fix this, then re-run scripts/verify.py from the top."
            )
            return result.returncode
    print(
        "\nOK: all checks passed -- ruff, mypy, tests/ + safety-gate evals, and the "
        "per-module coverage floor."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
