from __future__ import annotations

import ast
from pathlib import Path

import pytest

# Structural (not behavioral) proof, promoted from a throwaway audit scratchpad script into this
# repo's established safety-gate convention (mirrors evals/test_ai_safety_gate.py's AST-scan
# structure). Proves two properties by parsing src/reclaim/executor.py and src/reclaim/purge.py
# with Python's `ast` module -- never string/regex matching, which a comment or a docstring
# mentioning "shutil.rmtree" could trivially fool either direction:
#
# 1. Every DIRECT call to a real filesystem-mutation primitive (`shutil.rmtree`, `os.rmdir`,
#    `send2trash.send2trash`, `os.rename`, `os.unlink`) anywhere in these two files is lexically
#    confined to one of five functions: `_atomic_move` / `unlink_clear_readonly` /
#    `rmtree_reparse_point_safe` (executor.py's three crash-safe/reparse-point-safe move/delete
#    primitives, ADR-0004 and K2b) or `apply_batch` (executor.py) / `purge_expired` (purge.py)
#    themselves (the two batch entry points that call those primitives directly, or through one
#    of the three wrapper homes, for their recycle-bin/direct-delete/permanent-purge branches).
#    K2b (audit finding, this session): `os.rmdir` joined the forbidden-primitive set and
#    `rmtree_reparse_point_safe` joined the allowed-homes set together, as one pair -- `os.rmdir`
#    is the correct, safe removal call for a top-level path that turns out to be a reparse point
#    (a junction/symlink), used INSIDE `rmtree_reparse_point_safe` precisely to avoid the silent
#    no-op `shutil.rmtree` suffers when handed one directly (see that function's own module
#    comment in executor.py) -- both the primitive and its one legitimate home had to be added
#    together, or this gate would have flagged K2b's own fix as a violation.
#    `purge.py` no longer calls `shutil.rmtree`/`os.rmdir` directly at all (K2b) -- both go
#    through the SAME imported `rmtree_reparse_point_safe` wrapper `unlink_clear_readonly` was
#    already the precedent for (purge.py's `os.unlink` has never been a direct call in this file
#    either); see section 1's purge-specific tests below for how this is proven with teeth.
# 2. Inside `apply_batch`'s per-candidate loop, Audit P0-1's pre-flight-check guard
#    (`_preflight_skip_reason` + its `if skip_reason is not None: continue`) structurally
#    precedes the first statement that can reach a mutation primitive -- sufficient to prove by
#    comparing statement-list positions within the loop body, since Python executes a statement
#    list top-to-bottom with no branch that can skip an earlier guard.
#
# Section 3 proves this gate has teeth (house rule 85a: a control that would pass vacuously is
# worth exactly nothing) by reproducing the same two adversarial cases the original audit used --
# against scratch copies only, written to a pytest `tmp_path` and parsed from there; neither
# negative test ever writes to the real tracked executor.py/purge.py.

_SRC_ROOT = Path(__file__).resolve().parent.parent / "src" / "reclaim"
_EXECUTOR_PATH = _SRC_ROOT / "executor.py"
_PURGE_PATH = _SRC_ROOT / "purge.py"

_FORBIDDEN_MUTATION_PRIMITIVES = {
    "shutil.rmtree",
    "os.rmdir",
    "send2trash.send2trash",
    "os.rename",
    "os.unlink",
}

_ALLOWED_HOMES_EXECUTOR = {
    "_atomic_move",
    "unlink_clear_readonly",
    "rmtree_reparse_point_safe",
    "apply_batch",
}
# ADR-0047 addendum, per (function, primitive) and NOT a whole-function allowance: the discard of a
# redundant vault copy may call exactly `os.rmdir` (the empty `<batch>` parent; it refuses a
# non-empty directory, so a sibling item's vault copy is never touched). The copy itself goes
# through the two wrappers above. `shutil.rmtree`/`os.unlink`/`os.rename`/`send2trash` there is a
# violation, which is what stops `os.rmdir(parent)` turning into `shutil.rmtree(parent)`.
# `_rmdir_clear_readonly` likewise: an empty folder or a link, never a tree.
_ALLOWED_PRIMITIVES_EXECUTOR = {
    "_discard_redundant_vault_copy": {"os.rmdir"},
    "_rmdir_clear_readonly": {"os.rmdir"},
}
_ALLOWED_HOMES_PURGE = {"purge_expired"}

# Wrapper functions (defined in executor.py) purge.py imports and calls INSTEAD of ever calling a
# forbidden primitive directly -- the same "audited wrapper, not a bare primitive" pattern
# `_ALLOWED_HOMES_EXECUTOR` already establishes for executor.py itself. Used by section 1's
# purge-specific "guard the guard" test to prove purge.py's real mutations genuinely still
# happen, confined to `purge_expired`, now that neither `shutil.rmtree`/`os.rmdir` nor `os.unlink`
# is ever called bare in this file (K2b made this uniformly true for all three; `os.unlink` via
# `unlink_clear_readonly` was already this shape before K2b).
_PURGE_WRAPPER_NAMES = {"rmtree_reparse_point_safe", "unlink_clear_readonly"}

# apply_batch's own preflight guard call, and the allowed-home wrapper functions a mutation can
# additionally reach through (rather than only ever via a bare primitive call) -- see
# `_MUTATION_REACHING_NAMES` below, used only for the loop-order proof in section 2.
_PREFLIGHT_GUARD_CALL_NAME = "_preflight_skip_reason"
_MUTATION_REACHING_NAMES = _FORBIDDEN_MUTATION_PRIMITIVES | {
    "_atomic_move",
    "unlink_clear_readonly",
    "rmtree_reparse_point_safe",
    # ADR-0047 addendum: the two helpers that discard a vault copy are mutation-reaching too, so
    # a call placed before the preflight guard is caught by the loop-order proof.
    "_settle_vault_residue",
    "_discard_redundant_vault_copy",
}

# Audit-traced real call sites into `apply_batch` (section 4): `cli.py::_run_apply` (the CLI
# `apply` command) and `api/service.py::run_apply` (POST /api/apply's background task). Both
# import it via `from reclaim.executor import apply_batch` (confirmed by grep when this test was
# written), so both call it as the bare name `apply_batch(...)`, not a qualified attribute.
_EXPECTED_APPLY_BATCH_CALLER_FILES = frozenset({"cli.py", "api/service.py"})


# --- AST helpers ---------------------------------------------------------------------------------


def _call_target_name(call: ast.Call) -> str | None:
    """The dotted or plain name a `Call` node's callee resolves to syntactically -- `"os.unlink"`
    for `os.unlink(...)`, `"apply_batch"` for a bare `apply_batch(...)`, `None` for anything more
    exotic (a call through a subscript, a chained attribute more than one level deep, ...), none
    of which any call site relevant to this file's two mutation-scoping proofs actually uses."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return f"{func.value.id}.{func.attr}"
    return None


def _top_level_functions(tree: ast.Module) -> list[ast.FunctionDef]:
    return [n for n in ast.iter_child_nodes(tree) if isinstance(n, ast.FunctionDef)]


def _primitive_call_homes(source: str, names: set[str]) -> dict[str, list[str]]:
    """For each name in `names`, the list of module-level (outermost) function names whose body
    contains at least one direct `Call` to it -- one list entry per occurrence, so a name called
    twice in the same function appears twice. A name never called anywhere in `source` maps to an
    empty list, never a `KeyError` -- callers must not mistake "never called" for "not scanned".
    A nested `def` (there are none inside the loop bodies this file cares about) is still
    attributed to its OUTERMOST enclosing module-level function, since `ast.walk` over a
    top-level FunctionDef descends into everything lexically nested inside it.
    """
    tree = ast.parse(source)
    homes: dict[str, list[str]] = {name: [] for name in names}
    for top_fn in _top_level_functions(tree):
        for node in ast.walk(top_fn):
            if isinstance(node, ast.Call):
                target = _call_target_name(node)
                if target in homes:
                    homes[target].append(top_fn.name)
    return homes


def _mutation_primitive_violations(
    source: str,
    allowed_homes: set[str],
    allowed_primitives: dict[str, set[str]] | None = None,
) -> dict[str, list[str]]:
    """Section 1's core check: every mutation-primitive call whose home function is NOT in
    `allowed_homes` (all primitives allowed there) and is not an explicitly allowed
    (function, primitive) pair in `allowed_primitives`, keyed by primitive name. Empty dict ==
    full confinement."""
    per_function = allowed_primitives or {}
    homes = _primitive_call_homes(source, _FORBIDDEN_MUTATION_PRIMITIVES)
    return {
        primitive: bad
        for primitive, found_in in homes.items()
        if (
            bad := [
                fn
                for fn in found_in
                if fn not in allowed_homes and primitive not in per_function.get(fn, set())
            ]
        )
    }


def _find_function(tree: ast.Module, name: str) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"no function named {name!r} found")


def _find_first_for_loop(fn: ast.FunctionDef) -> ast.For:
    for node in ast.walk(fn):
        if isinstance(node, ast.For):
            return node
    raise AssertionError(f"no for-loop found inside {fn.name!r}")


def _stmt_calls_any(stmt: ast.stmt, names: set[str]) -> bool:
    """True if `stmt`'s own subtree (an `if`/`try` block's nested body included) contains a
    direct `Call` to any name in `names`."""
    for node in ast.walk(stmt):
        if isinstance(node, ast.Call) and _call_target_name(node) in names:
            return True
    return False


def _assert_preflight_guard_precedes_mutation(loop_body: list[ast.stmt]) -> None:
    """Section 2's core check, reused by both the real-file positive test and the synthetic
    negative test: within one per-candidate loop body (a plain list of top-level statements, in
    source order), the pre-flight-check call and its `if ...: continue` guard must structurally
    precede the first statement that can reach a mutation primitive -- either directly or via
    `_atomic_move`/`unlink_clear_readonly`. Raises `AssertionError` (via a plain `assert`, so
    `pytest.raises(AssertionError)` catches it the same way a failed test would) the moment any
    part of that invariant doesn't hold, rather than returning a bool -- this is shared directly
    by a test function, not merely a predicate an outer test interprets.
    """
    guard_indices = [
        i for i, stmt in enumerate(loop_body) if _stmt_calls_any(stmt, {_PREFLIGHT_GUARD_CALL_NAME})
    ]
    assert guard_indices, (
        f"no statement in this loop body calls {_PREFLIGHT_GUARD_CALL_NAME!r} -- the pre-flight "
        "guard itself is missing"
    )
    guard_call_idx = guard_indices[0]

    guard_continue_idx = guard_call_idx + 1
    assert guard_continue_idx < len(loop_body), (
        "the preflight guard call is the loop body's last statement -- no if/continue follows it"
    )
    guard_if_stmt = loop_body[guard_continue_idx]
    assert isinstance(guard_if_stmt, ast.If), (
        f"expected the statement right after the {_PREFLIGHT_GUARD_CALL_NAME!r} call to be an "
        f"`if`/`continue` guard, found {type(guard_if_stmt).__name__} instead"
    )
    assert any(isinstance(n, ast.Continue) for n in ast.walk(guard_if_stmt)), (
        "the if-block immediately following the preflight guard call has no `continue` in it -- "
        "a skip reason would be computed but never actually skip the item"
    )

    mutation_indices = [
        i for i, stmt in enumerate(loop_body) if _stmt_calls_any(stmt, _MUTATION_REACHING_NAMES)
    ]
    assert mutation_indices, "no statement in this loop body can reach a mutation primitive"
    first_mutation_idx = mutation_indices[0]

    assert first_mutation_idx > guard_continue_idx, (
        f"a mutation-reaching statement (loop-body index {first_mutation_idx}) appears at or "
        f"before the preflight guard's if/continue (index {guard_continue_idx}) -- the guard "
        "does not structurally precede every mutation path"
    )


def _files_calling(root: Path, target_name: str) -> set[str]:
    """Every `.py` file under `root` (relative posix path) containing at least one direct `Call`
    node whose callee resolves to the bare name `target_name` -- AST-based so a comment/docstring
    merely mentioning the name (there are several, in both executor.py and purge.py) can never
    produce a false positive."""
    callers: set[str] = set()
    for py_file in sorted(root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _call_target_name(node) == target_name:
                callers.add(py_file.relative_to(root).as_posix())
    return callers


def _apply_batch_calls_missing_scan_index(root: Path) -> dict[str, list[str]]:
    """Q3 rebase fix (docs/AUDIT-2026-08.md): for every `.py` file under `root`, every enclosing
    top-level function containing a bare `apply_batch(...)` call whose keyword arguments do NOT
    include `scan_index=` -- keyed by relative file path, value is the list of enclosing function
    names. Presence of the keyword alone is what this checks (not its runtime value): the real
    bug this proof exists to catch is a call site omitting `scan_index=` entirely and silently
    falling back to `apply_batch`'s `scan_index: ScanIndex | None = None` default, which disables
    the M1 full-subtree re-walk for that call site's irreversible directory candidates while the
    cheaper top-level `(dev, ino)` identity check still runs -- see `_preflight_skip_reason`'s
    docstring. Found live during PR #39's rebase onto post-P0-K1a main: `api/service.py::
    mcp_execute_delete` called `apply_batch(...)` with no `scan_index=` at all, unlike
    `run_apply`'s call a few dozen lines above it in the same file -- this exact AST-level gate
    did not previously check for it (only which FILES call `apply_batch`, not which keyword
    arguments each call passes), so the gap survived a passing `test_apply_batch_real_callers_
    are_exactly_the_known_closed_set` run undetected until a live adversarial re-verification
    pass caught it."""
    missing: dict[str, list[str]] = {}
    for py_file in sorted(root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for top_fn in _top_level_functions(tree):
            for node in ast.walk(top_fn):
                if isinstance(node, ast.Call) and _call_target_name(node) == "apply_batch":
                    kw_names = {kw.arg for kw in node.keywords}
                    if "scan_index" not in kw_names:
                        missing.setdefault(py_file.relative_to(root).as_posix(), []).append(
                            top_fn.name
                        )
    return missing


# --- 1. Static: every mutation primitive is confined to its expected allowed home -------------


def test_executor_mutation_primitives_confined_to_allowed_homes() -> None:
    """`restore_batch` calls ONLY `_atomic_move` (never a primitive directly) and so needs no
    entry of its own in `_ALLOWED_HOMES_EXECUTOR` -- proven by this same scan finding no
    restore_batch-homed primitive call (if one ever appeared there, this test would catch it)."""
    source = _EXECUTOR_PATH.read_text(encoding="utf-8")
    violations = _mutation_primitive_violations(
        source, _ALLOWED_HOMES_EXECUTOR, _ALLOWED_PRIMITIVES_EXECUTOR
    )
    assert violations == {}, (
        f"executor.py has mutation-primitive call(s) outside the allowed homes "
        f"{sorted(_ALLOWED_HOMES_EXECUTOR)}: {violations}"
    )


def test_executor_scan_actually_found_every_real_mutation_primitive() -> None:
    """Guards the guard (house rule 85a): a scan that found zero calls anywhere would trivially
    "pass" the test above without proving anything. The one primitive that is not found is
    `shutil.rmtree`, on purpose: it opens subfolders by name long after listing them, so a folder
    replaced by a junction meanwhile leads it out of the tree. Every tree goes through
    `_remove_held_tree`. The test with a planted `shutil.rmtree` below proves the scan sees one."""
    source = _EXECUTOR_PATH.read_text(encoding="utf-8")
    homes = _primitive_call_homes(source, _FORBIDDEN_MUTATION_PRIMITIVES)
    empty = {name for name, found_in in homes.items() if not found_in}
    assert empty == {"shutil.rmtree"}


def _mentions_rmtree(source: str) -> bool:
    return any(
        (isinstance(node, ast.Attribute) and node.attr == "rmtree")
        or (isinstance(node, ast.ImportFrom) and any(a.name == "rmtree" for a in node.names))
        for node in ast.walk(ast.parse(source))
    )


@pytest.mark.parametrize("name", ["executor.py", "agent_artifacts.py"])
def test_plain_rmtree_is_not_even_mentioned(name: str) -> None:
    """Also not under another name, which the scan for direct calls would not see."""
    assert not _mentions_rmtree((_EXECUTOR_PATH.parent / name).read_text(encoding="utf-8"))
    for planted in ("from shutil import rmtree as wipe", "wipe = shutil.rmtree"):
        assert _mentions_rmtree(planted)


def test_purge_mutation_primitives_confined_to_allowed_homes() -> None:
    """K2b: purge.py no longer directly calls any forbidden primitive at all (`shutil.rmtree`/
    `os.rmdir` now go through the imported `rmtree_reparse_point_safe` wrapper, the same way
    `os.unlink` already went through `unlink_clear_readonly` before this fix) -- this assertion
    (0 violations) is therefore expected to pass, but vacuously; see the wrapper-confinement test
    directly below for the version of this proof that still has teeth (house rule 85a)."""
    source = _PURGE_PATH.read_text(encoding="utf-8")
    violations = _mutation_primitive_violations(source, _ALLOWED_HOMES_PURGE)
    assert violations == {}, (
        f"purge.py has mutation-primitive call(s) outside the allowed homes "
        f"{sorted(_ALLOWED_HOMES_PURGE)}: {violations}"
    )


def test_purge_scan_actually_found_a_real_mutation_primitive() -> None:
    """Guards the guard (house rule 85a), K2b revision: purge.py calls zero forbidden primitives
    directly now (see the test above) -- its real mutations happen entirely through two imported,
    audited wrapper functions (`rmtree_reparse_point_safe`, `unlink_clear_readonly`), both defined
    and confined in executor.py. This proves BOTH wrappers are genuinely called, and confined to
    `purge_expired` -- the direct equivalent, for the wrapper-mediated shape, of the old bare-
    primitive proof this test replaces."""
    source = _PURGE_PATH.read_text(encoding="utf-8")
    homes = _primitive_call_homes(source, _PURGE_WRAPPER_NAMES)
    for wrapper_name in _PURGE_WRAPPER_NAMES:
        assert homes[wrapper_name], f"scan found zero {wrapper_name} calls in purge.py"
        assert all(home in _ALLOWED_HOMES_PURGE for home in homes[wrapper_name]), (
            f"{wrapper_name} is called from outside the allowed home(s) "
            f"{sorted(_ALLOWED_HOMES_PURGE)} in purge.py: {homes[wrapper_name]}"
        )


# --- 2. Runtime shape: apply_batch's preflight guard precedes every mutation path --------------


def test_apply_batch_preflight_guard_precedes_every_mutation_reaching_statement() -> None:
    """Audit P0-1's structural guarantee: `apply_batch`'s per-candidate loop can never reach
    `_atomic_move` / `send2trash.send2trash` / `shutil.rmtree` (the direct-delete branch) without
    first passing through `_preflight_skip_reason` and its `if skip_reason is not None: continue`
    guard. Statement-list-position proof, not a behavioral one -- see
    `_assert_preflight_guard_precedes_mutation`'s docstring for why position alone suffices."""
    tree = ast.parse(_EXECUTOR_PATH.read_text(encoding="utf-8"))
    apply_batch_fn = _find_function(tree, "apply_batch")
    for_loop = _find_first_for_loop(apply_batch_fn)
    _assert_preflight_guard_precedes_mutation(for_loop.body)


# --- 3. Teeth: the same two adversarial cases the original audit used, against scratch copies --


def test_call_graph_gate_has_teeth_against_a_rogue_mutation_call_in_an_unrelated_function(
    tmp_path: Path,
) -> None:
    """Reproduces the original audit's first adversarial case: a `shutil.rmtree` call planted in
    a function that has no business making one. Built by appending to a COPY of the real source
    text (never mutating anything in place), written to a scratch file under `tmp_path`, parsed
    from there -- the real tracked executor.py is never touched."""
    real_source = _EXECUTOR_PATH.read_text(encoding="utf-8")
    rogue_source = real_source + (
        "\n\n"
        "def _rogue_unrelated_helper(path: str) -> None:\n"
        "    # planted only for this test, never present in the real tracked file -- proves the\n"
        "    # gate would catch a rogue call reaching a mutation primitive outside its allowed\n"
        "    # home, rather than merely asserting it in prose.\n"
        "    shutil.rmtree(path)\n"
    )
    scratch = tmp_path / "executor_scratch_rogue_call.py"
    scratch.write_text(rogue_source, encoding="utf-8")

    violations = _mutation_primitive_violations(
        scratch.read_text(encoding="utf-8"),
        _ALLOWED_HOMES_EXECUTOR,
        _ALLOWED_PRIMITIVES_EXECUTOR,
    )
    assert "_rogue_unrelated_helper" in violations.get("shutil.rmtree", []), (
        "the call-graph gate failed to flag a rogue shutil.rmtree call planted in an unrelated "
        "function -- it has no teeth"
    )


@pytest.mark.parametrize(
    ("needle", "replacement", "primitive"),
    [
        # Mutant M3 of the data-safety review: the empty-parent `os.rmdir` becomes a recursive
        # delete that would wipe sibling items' vault copies.
        ("os.rmdir(to_extended(parent))", "shutil.rmtree(to_extended(parent))", "shutil.rmtree"),
        ("os.rmdir(to_extended(parent))", "os.unlink(to_extended(parent))", "os.unlink"),
        ("os.rmdir(to_extended(parent))", "os.rename(to_extended(parent), '/x')", "os.rename"),
    ],
)
def test_gate_catches_a_widened_primitive_in_the_discard_function(
    tmp_path: Path, needle: str, replacement: str, primitive: str
) -> None:
    """The allowance for `_discard_redundant_vault_copy` is per primitive (`os.rmdir` only): the
    GATE ITSELF, not a behavioural test, must flag any other primitive planted there. Built on a
    COPY of the real source under `tmp_path`; the tracked executor.py is never touched."""
    real_source = _EXECUTOR_PATH.read_text(encoding="utf-8")
    assert real_source.count(needle) == 1, "the mutation site moved; update this test"
    mutant = tmp_path / "executor_scratch_widened_discard.py"
    mutant.write_text(real_source.replace(needle, replacement), encoding="utf-8")

    violations = _mutation_primitive_violations(
        mutant.read_text(encoding="utf-8"),
        _ALLOWED_HOMES_EXECUTOR,
        _ALLOWED_PRIMITIVES_EXECUTOR,
    )
    assert "_discard_redundant_vault_copy" in violations.get(primitive, []), violations


def test_gate_allows_exactly_os_rmdir_in_the_discard_function() -> None:
    """The positive side of the per-primitive allowance: the real `os.rmdir` is found there, and
    nothing else is."""
    source = _EXECUTOR_PATH.read_text(encoding="utf-8")
    homes = _primitive_call_homes(source, _FORBIDDEN_MUTATION_PRIMITIVES)
    in_discard = {p for p, found in homes.items() if "_discard_redundant_vault_copy" in found}
    assert in_discard == {"os.rmdir"}


_BROKEN_ORDER_SCRATCH_SOURCE = """
def apply_batch(candidates):
    for candidate in candidates:
        vault_path = _compute_vault_path(candidate)
        try:
            _atomic_move(candidate.path, vault_path, is_dir=candidate.is_dir)
        except Exception as exc:
            pass
        skip_reason = _preflight_skip_reason(candidate)
        if skip_reason is not None:
            continue
"""


def test_call_graph_gate_has_teeth_against_a_reordered_guard_running_after_the_mutation(
    tmp_path: Path,
) -> None:
    """Reproduces the original audit's second adversarial case: the preflight guard moved to run
    AFTER the mutation call it's supposed to gate -- the exact bug shape this proof exists to
    catch. Uses a scratch, minimal-but-structurally-faithful stand-in for `apply_batch`'s
    per-candidate loop (a `for` loop; a mutation call inside a `try`; the guard) rather than a
    text-surgery copy of the real 1,500+-line executor.py: splicing exact substrings out of the
    real file would make this test break on any unrelated comment/formatting change to that file
    -- fragility unrelated to the safety property under test. The position-comparison ALGORITHM
    under test (`_assert_preflight_guard_precedes_mutation`) is identical either way, and is
    already proven against the real file by the positive test above.
    """
    scratch = tmp_path / "apply_batch_scratch_reordered_guard.py"
    scratch.write_text(_BROKEN_ORDER_SCRATCH_SOURCE, encoding="utf-8")

    tree = ast.parse(scratch.read_text(encoding="utf-8"))
    broken_apply_batch = _find_function(tree, "apply_batch")
    for_loop = _find_first_for_loop(broken_apply_batch)
    with pytest.raises(AssertionError, match="does not structurally precede"):
        _assert_preflight_guard_precedes_mutation(for_loop.body)


@pytest.mark.parametrize(
    "planted",
    [
        "_settle_vault_residue(candidate.path, vault_path, resolved_vault_dir, "
        "copy_made=True, exact=False)",
        "_discard_redundant_vault_copy(vault_path, resolved_vault_dir)",
    ],
)
def test_gate_catches_a_vault_discard_call_placed_before_the_preflight_guard(
    tmp_path: Path, planted: str
) -> None:
    """ADR-0047 addendum: `_settle_vault_residue` and `_discard_redundant_vault_copy` can delete
    a vault copy, so a call planted ahead of `_preflight_skip_reason` must fail the loop-order
    proof. Built on a COPY of the real executor source under `tmp_path`; the tracked file is
    never touched. (With those two names absent from `_MUTATION_REACHING_NAMES` this very plant
    passes the proof, which is how the gap was found.)"""
    real_source = _EXECUTOR_PATH.read_text(encoding="utf-8")
    needle = "            skip_reason = _preflight_skip_reason(\n"
    assert real_source.count(needle) == 1, "the preflight call site moved; update this test"
    scratch = tmp_path / "executor_scratch_discard_before_guard.py"
    scratch.write_text(
        real_source.replace(needle, f"            {planted}\n{needle}"), encoding="utf-8"
    )

    tree = ast.parse(scratch.read_text(encoding="utf-8"))
    for_loop = _find_first_for_loop(_find_function(tree, "apply_batch"))
    with pytest.raises(AssertionError, match="does not structurally precede"):
        _assert_preflight_guard_precedes_mutation(for_loop.body)


# --- 4. Closed set: apply_batch's real call sites can't grow silently ---------------------------


def test_apply_batch_real_callers_are_exactly_the_known_closed_set() -> None:
    """Audit-traced real call sites into `apply_batch`: `cli.py::_run_apply` (the CLI `apply`
    command) and `api/service.py::run_apply` (POST /api/apply's background task). A future PR
    adding a new caller elsewhere in `src/reclaim/` -- a bypass around the pre-flight/safety-
    re-check machinery this whole gate file exists to protect -- must touch this allowlist
    consciously rather than silently growing the real call-graph with nobody noticing (house rule
    85a: a control's surface should be named explicitly, not left to shrink or grow unnoticed).

    Deliberately scoped to `src/reclaim/` only (evals/tests/ legitimately call `apply_batch`
    directly in fixtures) and to calls literally spelled `apply_batch(...)` -- both known call
    sites import it via `from reclaim.executor import apply_batch` (confirmed by grep when this
    test was written), so a future `import reclaim.executor as x; x.apply_batch(...)` call style
    would need this scan taught the attribute form too, and would otherwise simply be invisible
    to `_files_calling` rather than falsely passing -- see `test_executor_scan_actually_found_
    every_real_mutation_primitive` above for the same "a scan finding nothing proves nothing"
    concern applied here: if this ever silently scanned zero files, `_EXPECTED_APPLY_BATCH_
    CALLER_FILES` (non-empty) would still make the equality assertion below fail loudly, not
    pass vacuously.
    """
    callers = _files_calling(_SRC_ROOT, "apply_batch")
    assert callers == set(_EXPECTED_APPLY_BATCH_CALLER_FILES), (
        f"apply_batch's real call sites changed: expected exactly "
        f"{sorted(_EXPECTED_APPLY_BATCH_CALLER_FILES)}, found {sorted(callers)}"
    )


# --- 5. Every real apply_batch call passes scan_index= (Q3 rebase fix) -------------------------


def test_apply_batch_every_real_call_passes_scan_index() -> None:
    """The closed-caller-SET proof above (section 4) only proves which FILES call `apply_batch`
    -- it says nothing about which keyword arguments each call passes, so it did not catch
    `api/service.py::mcp_execute_delete` omitting `scan_index=` entirely during PR #39's rebase
    onto post-P0-K1a main (see `_apply_batch_calls_missing_scan_index`'s docstring for the full
    incident). This closes that gap: every top-level function anywhere under `src/reclaim/` that
    calls bare `apply_batch(...)` must pass `scan_index=` explicitly -- `cli.py::_run_apply`,
    `api/service.py::run_apply`, and `api/service.py::mcp_execute_delete` alike -- so a future
    caller (or a future rebase) that drops it is caught here, not discovered by a live
    adversarial pass against a real filesystem."""
    missing = _apply_batch_calls_missing_scan_index(_SRC_ROOT)
    assert missing == {}, (
        f"apply_batch call(s) found without an explicit scan_index= keyword argument -- this "
        f"silently disables the M1 full-subtree re-walk identity re-check for that call site's "
        f"irreversible directory candidates: {missing}"
    )
