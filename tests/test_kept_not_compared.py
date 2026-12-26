from __future__ import annotations

# ADR-0047 point 15: the dashboard lists kept vault copies WITHOUT comparing anything; only the
# explicit `reclaim recover` CLI compares (hash both sides, every time). Replaces the rejected
# stored-fingerprint shortcut, which reported "matches" for an original that a still-open writer
# had changed (NTFS metadata cannot prove an open file unchanged).
import builtins
import ctypes
import hashlib
import json
import os
import shutil
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

import pytest
from test_delete_postcondition import _apply, _candidate, _x
from test_manifest_schema_versioning import _make_test_api_client
from test_vault_no_orphan import _make_tree, _skip_preflight

import reclaim.executor as executor_module
import reclaim.recovery as recovery_module
from reclaim import cli, fsverify
from reclaim.executor import SourceStillPresentError
from reclaim.recovery import kept_vault_copies

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = ctypes.c_void_p
k32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
]
k32.WriteFile.argtypes = [
    ctypes.c_void_p,
    ctypes.c_char_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.c_void_p,
]
k32.SetFilePointerEx.argtypes = [ctypes.c_void_p, ctypes.c_int64, ctypes.c_void_p, wintypes.DWORD]
k32.SetFileTime.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
k32.CloseHandle.argtypes = [ctypes.c_void_p]


def _copy_then_fail(src: Path, dst: Path, *, is_dir: bool, **_k: object) -> None:
    """The vault copy is complete, then the source removal fails (file in use)."""
    os.makedirs(os.path.dirname(_x(dst)), exist_ok=True)  # noqa: PTH103, PTH120
    if is_dir:
        shutil.copytree(_x(src), _x(dst))
    else:
        shutil.copy2(_x(src), _x(dst))
    raise SourceStillPresentError("source could not be removed (file in use)")


def _keep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pre: Any = None) -> tuple[Path, Path]:
    """Leave one kept vault copy; `pre(top)` runs after the tree exists, before the keep."""
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    _make_tree(top)
    if pre is not None:
        pre(top)
    monkeypatch.setattr(executor_module, "_atomic_move", _copy_then_fail)
    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)])
    vault = report.items[0].vault_path
    assert vault is not None
    return top, vault


def _recover_lines(tmp_path: Path, capsys: pytest.CaptureFixture[str], *flags: str) -> list[str]:
    cli.main(
        [
            "recover",
            "--manifest",
            str(tmp_path / "manifest.jsonl"),
            "--vault-dir",
            str(tmp_path / "vault"),
            *flags,
        ]
    )
    return [ln for ln in capsys.readouterr().out.splitlines() if "KEPT_VAULT_COPY" in ln]


def test_api_status_reads_no_content_of_a_kept_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    top, vault = _keep(tmp_path, monkeypatch)
    client = _make_test_api_client(tmp_path, manifest_path=tmp_path / "manifest.jsonl")

    hashed: list[str] = []
    compared: list[object] = []
    opened: list[str] = []
    real_sha, real_open = fsverify._sha256_of, builtins.open
    roots = (os.path.normcase(_x(top)), os.path.normcase(_x(vault)))

    def counting_open(file: Any, *a: Any, **k: Any) -> Any:
        if isinstance(file, (str, os.PathLike)) and os.path.normcase(os.fspath(file)).startswith(
            roots
        ):
            opened.append(os.fspath(file))
        return real_open(file, *a, **k)

    monkeypatch.setattr(fsverify, "_sha256_of", lambda p: (hashed.append(p), real_sha(p))[1])
    monkeypatch.setattr(
        recovery_module, "copy_is_redundant", lambda *a, **k: compared.append(a) or False
    )
    monkeypatch.setattr(builtins, "open", counting_open)

    body = client.get("/api/recovery/status").json()

    monkeypatch.setattr(builtins, "open", real_open)
    assert len(body["kept_copies"]) == 1 and body["has_needs_review"] is True
    assert body["kept_copies"][0]["original_state"] == "not_compared"
    assert hashed == [] and compared == [] and opened == []


def test_cli_recover_reports_differs_for_a_held_handle_frozen_mtime_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The reviewer's scenario (a process keeps the original open, froze mtime, and writes after
    the keep): no metadata shortcut may call this a match; the CLI re-hashes every time."""
    held: dict[str, int] = {}

    def pre(top: Path) -> None:
        h = k32.CreateFileW(_x(top / "a.bin"), 0xC0000000, 7, None, 3, 0x80, None)
        assert h not in (None, ctypes.c_void_p(-1).value), ctypes.get_last_error()
        ft = wintypes.FILETIME(0xFFFFFFFF, 0xFFFFFFFF)  # SetFileTime(-1): freeze mtime
        assert k32.SetFileTime(h, None, None, ctypes.byref(ft))
        n = wintypes.DWORD(0)
        k32.SetFilePointerEx(h, 0, None, 0)
        assert k32.WriteFile(h, bytes([1]) * 8, 8, ctypes.byref(n), None)  # same bytes
        held["h"] = h

    _top, _vault = _keep(tmp_path, monkeypatch, pre)
    try:
        assert [k.original_state for k in kept_vault_copies(tmp_path / "manifest.jsonl")] == [
            "matches"
        ]
        n = wintypes.DWORD(0)
        k32.SetFilePointerEx(held["h"], 0, None, 0)
        assert k32.WriteFile(held["h"], b"\x00" * 1000, 1000, ctypes.byref(n), None)
        lines = _recover_lines(tmp_path, capsys, "--compare-all")  # handle still open
    finally:
        k32.CloseHandle(held["h"])
    assert len(lines) == 1 and "KEPT_VAULT_COPY [differs]" in lines[0]
    states = [k.original_state for k in kept_vault_copies(tmp_path / "manifest.jsonl")]
    assert states == ["differs"]


def test_cli_recover_reports_matches_for_an_identical_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _keep(tmp_path, monkeypatch)
    lines = _recover_lines(tmp_path, capsys, "--compare-all")
    assert len(lines) == 1 and "KEPT_VAULT_COPY [matches]" in lines[0]
    assert "not_compared" not in lines[0]


def test_cli_recover_listing_and_dry_run_read_no_content_and_say_not_compared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _keep(tmp_path, monkeypatch)

    def boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("plain recover read file content")

    monkeypatch.setattr(fsverify, "copy_is_redundant", boom)
    monkeypatch.setattr(recovery_module, "copy_is_redundant", boom)
    monkeypatch.setattr(fsverify, "_sha256_of", boom)
    for flags in ((), ("--apply",)):
        lines = _recover_lines(tmp_path, capsys, *flags)
        assert len(lines) == 1 and "KEPT_VAULT_COPY [not_compared]" in lines[0]
    cli.main(["recover", "--manifest", str(tmp_path / "manifest.jsonl")])
    err = capsys.readouterr().err
    assert "not compared" in err and "--compare-all" in err and '--compare "' in err
    assert "comparing kept copy" not in err


def test_cli_plain_recover_still_reports_a_gone_original_as_missing_without_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    top, _vault = _keep(tmp_path, monkeypatch)

    def boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("plain recover read file content")

    monkeypatch.setattr(fsverify, "copy_is_redundant", boom)
    monkeypatch.setattr(recovery_module, "copy_is_redundant", boom)
    monkeypatch.setattr(fsverify, "_sha256_of", boom)
    present = _recover_lines(tmp_path, capsys)
    assert len(present) == 1 and "KEPT_VAULT_COPY [not_compared]" in present[0]

    shutil.rmtree(_x(top))
    gone = _recover_lines(tmp_path, capsys)
    assert len(gone) == 1 and "KEPT_VAULT_COPY [missing]" in gone[0]
    assert "the original is GONE, so this vault copy is the ONLY copy" in gone[0]


def test_cli_recover_compare_one_reports_matches_then_differs_with_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    top, vault = _keep(tmp_path, monkeypatch)
    flags = ("--compare", str(vault))
    cap = capsys.readouterr  # progress goes to stderr; read both streams per run
    argv = ["recover", "--manifest", str(tmp_path / "manifest.jsonl"), *flags]
    cli.main(argv)
    res = cap()
    assert "KEPT_VAULT_COPY [matches]" in res.out
    assert "comparing kept copy 1/1" in res.err and "-> matches" in res.err

    with open(_x(top / "a.bin"), "ab") as fh:  # noqa: PTH123
        fh.write(b"changed")
    cli.main(argv)
    res = cap()
    assert "KEPT_VAULT_COPY [differs]" in res.out and "-> differs" in res.err


def test_cli_recover_compare_of_an_unknown_path_is_a_usage_error_and_deletes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    top, vault = _keep(tmp_path, monkeypatch)
    code = cli.main(
        ["recover", "--manifest", str(tmp_path / "manifest.jsonl"), "--compare", str(tmp_path)]
    )
    assert code == 2 and "not a kept vault copy" in capsys.readouterr().err
    assert top.exists() and vault.exists()


def test_recover_never_deletes_even_when_the_compare_says_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`recover` has no delete path (advice only), so there is no compare-then-act to guard;
    pin that: a "matches" verdict (and a forced one) leaves both copies untouched."""
    top, vault = _keep(tmp_path, monkeypatch)
    monkeypatch.setattr(recovery_module, "copy_is_redundant", lambda *a, **k: True)
    cli.main(
        ["recover", "--apply", "--manifest", str(tmp_path / "manifest.jsonl"), "--compare-all"]
    )
    assert top.exists() and vault.exists()


def test_kept_vault_copies_only_restricts_the_comparison_to_the_listed_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _top, vault = _keep(tmp_path, monkeypatch)
    manifest = tmp_path / "manifest.jsonl"
    other = tmp_path / "elsewhere"
    assert [k.original_state for k in kept_vault_copies(manifest, only=[other])] == ["not_compared"]
    assert [k.original_state for k in kept_vault_copies(manifest, only=[vault])] == ["matches"]


def test_cli_given_a_not_compared_copy_prints_the_cautious_text_not_a_key_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No path hands the CLI "not_compared" today; if one ever does, it must read as "may be the
    only copy", never crash and never read as redundant."""
    _keep(tmp_path, monkeypatch)
    real = recovery_module.compute_reconciliation

    def no_compare(*a: Any, **k: Any) -> Any:
        k["compare"] = False
        return real(*a, **k)

    monkeypatch.setattr(recovery_module, "compute_reconciliation", no_compare)
    lines = _recover_lines(tmp_path, capsys)
    assert len(lines) == 1 and "KEPT_VAULT_COPY [not_compared]" in lines[0]
    assert "may be the only copy: never delete it blindly" in lines[0]
    assert "redundant" not in lines[0]


def test_listing_a_one_gib_kept_copy_without_comparing_is_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    top, vault = _keep(tmp_path, monkeypatch)
    # Grow one file on each side to 1 GiB (sparse/lazily zeroed): a comparing listing would have
    # to read 2 GiB; the API listing must not touch the content.
    for side in (top, vault):
        with open(_x(side / "a.bin"), "r+b") as fh:  # noqa: PTH123
            fh.truncate(1 << 30)
    client = _make_test_api_client(tmp_path, manifest_path=tmp_path / "manifest.jsonl")

    # The deterministic check: the dashboard path must never reach the content comparison. A
    # wall-clock bound alone flaked on a shared CI runner (0.704 s vs 0.5 s, PR #270 run
    # 50533201812) because it also timed the app's first-request startup.
    def no_content_read(*a: Any, **k: Any) -> bool:
        raise AssertionError("the dashboard listing compared content")

    monkeypatch.setattr(recovery_module, "copy_is_redundant", no_content_read)
    client.get("/api/recovery/status")  # warm-up: app startup is not what this test measures

    started = time.perf_counter()
    body = client.get("/api/recovery/status").json()
    elapsed = time.perf_counter() - started

    assert body["kept_copies"][0]["original_state"] == "not_compared"
    # Backstop only: comparing 2 GiB measured ~4 s/GiB (ADR-0047), so 2 s still catches a read.
    assert elapsed < 2.0, f"API kept-copy listing took {elapsed:.3f}s"


# --- review 1: validate before writing; compare_only/stat_missing reach both entry points -------


def _keep_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path, Path]:
    """Two kept copies A and B: returns (top_a, vault_a, top_b, vault_b)."""
    _skip_preflight(monkeypatch)
    tops = [tmp_path / "src" / "a", tmp_path / "src" / "b"]
    for top in tops:
        _make_tree(top)
    monkeypatch.setattr(executor_module, "_atomic_move", _copy_then_fail)
    report = _apply(
        tmp_path, [_candidate(t, is_dir=True, size_bytes=9000, retention_days=30) for t in tops]
    )
    vaults = [item.vault_path for item in report.items]
    assert all(v is not None for v in vaults)
    return tops[0], vaults[0], tops[1], vaults[1]  # type: ignore[return-value]


def _add_orphan_intent(tmp_path: Path) -> None:
    """An orphaned `apply` intent that `recover --apply` WOULD resolve by appending a record."""
    manifest = tmp_path / "manifest.jsonl"
    row = json.loads(manifest.read_text(encoding="utf-8").splitlines()[0])
    row.update(phase="intent", intent_id="orphan-1", operation="apply")
    row.pop("failure_reason", None)
    row["vault_path"] = str(tmp_path / "vault" / "never-created")
    with manifest.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "extra", [(), ("--apply",), ("--compare-all",), ("--apply", "--compare-all")]
)
def test_unknown_compare_path_exits_2_and_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra: tuple[str, ...],
) -> None:
    _keep(tmp_path, monkeypatch)
    _add_orphan_intent(tmp_path)
    manifest = tmp_path / "manifest.jsonl"
    before = _sha(manifest)
    code = cli.main(
        ["recover", "--manifest", str(manifest), "--compare", str(tmp_path / "nope"), *extra]
    )
    assert code == 2 and "not a kept vault copy" in capsys.readouterr().err
    assert _sha(manifest) == before, "an unknown --compare path must not write the manifest"
    # Control: the same orphan IS resolved (the manifest changes) by a valid --apply run.
    assert cli.main(["recover", "--apply", "--manifest", str(manifest)]) == 1
    assert _sha(manifest) != before


@pytest.mark.parametrize("apply_flag", [(), ("--apply",)])
def test_compare_one_leaves_the_other_copy_not_compared(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    apply_flag: tuple[str, ...],
) -> None:
    _top_a, vault_a, _top_b, vault_b = _keep_two(tmp_path, monkeypatch)
    real = fsverify.copy_is_redundant

    def only_a(original: Path, vault: Path, **k: Any) -> bool:
        if Path(vault) == vault_b:
            raise AssertionError("copy B was compared although only A was requested")
        return real(original, vault, **k)

    monkeypatch.setattr(recovery_module, "copy_is_redundant", only_a)
    cli.main(
        [
            "recover",
            "--manifest",
            str(tmp_path / "manifest.jsonl"),
            *apply_flag,
            "--compare",
            str(vault_a),
        ]
    )
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "KEPT_VAULT_COPY" in ln]
    by_vault = {str(v): ln for v in (vault_a, vault_b) for ln in lines if str(v) in ln}
    assert "[matches]" in by_vault[str(vault_a)]
    assert "[not_compared]" in by_vault[str(vault_b)]


def test_plain_recover_apply_still_reports_a_gone_original_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    top, _vault = _keep(tmp_path, monkeypatch)
    shutil.rmtree(_x(top))
    cli.main(["recover", "--apply", "--manifest", str(tmp_path / "manifest.jsonl")])
    out = capsys.readouterr().out
    assert "KEPT_VAULT_COPY [missing]" in out


def test_not_compared_hint_is_true_after_a_compare_of_another_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _top_a, vault_a, _top_b, _vault_b = _keep_two(tmp_path, monkeypatch)
    cli.main(["recover", "--manifest", str(tmp_path / "manifest.jsonl"), "--compare", str(vault_a)])
    err = capsys.readouterr().err
    assert "1 kept vault copy(ies) not compared (their contents were not read" in err
    assert "none is shown" not in err


# --- review 2: pin the stat-error case and the --compare path normalisation ----------------------


def test_plain_recover_maps_an_unreadable_original_to_not_compared_never_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only a definite "absent" may read as `missing`: a stat error ("unknown") says nothing
    about whether the original is gone, so it gets the cautious not_compared text."""
    _keep(tmp_path, monkeypatch)

    def boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("plain recover read file content")

    monkeypatch.setattr(fsverify, "copy_is_redundant", boom)
    monkeypatch.setattr(recovery_module, "copy_is_redundant", boom)
    monkeypatch.setattr(fsverify, "_sha256_of", boom)
    monkeypatch.setattr(recovery_module, "entry_state", lambda _p: "unknown")
    lines = _recover_lines(tmp_path, capsys)
    assert len(lines) == 1 and "KEPT_VAULT_COPY [not_compared]" in lines[0]
    assert "missing" not in lines[0].split("—")[0]
    assert "may be the only copy: never delete it blindly" in lines[0]


def _spelling_swapcase(vault: Path) -> str:
    return str(vault).swapcase()


def _spelling_forward_slashes(vault: Path) -> str:
    return str(vault).replace("\\", "/")


def _spelling_trailing_separator(vault: Path) -> str:
    return str(vault) + os.sep


def _spelling_dotdot(vault: Path) -> str:
    return str(vault.parent / "detour" / ".." / vault.name)


@pytest.mark.parametrize(
    "spell",
    [_spelling_swapcase, _spelling_forward_slashes, _spelling_trailing_separator, _spelling_dotdot],
    ids=["case", "forward-slashes", "trailing-separator", "dotdot"],
)
def test_compare_matches_the_kept_copy_whatever_the_path_spelling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    spell: Any,
) -> None:
    _top, vault = _keep(tmp_path, monkeypatch)
    code = cli.main(
        ["recover", "--manifest", str(tmp_path / "manifest.jsonl"), "--compare", spell(vault)]
    )
    out = capsys.readouterr()
    assert code == 1 and "KEPT_VAULT_COPY [matches]" in out.out, out.err


def test_compare_matches_a_path_relative_to_the_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _top, vault = _keep(tmp_path, monkeypatch)
    monkeypatch.chdir(vault.parent)
    code = cli.main(
        ["recover", "--manifest", str(tmp_path / "manifest.jsonl"), "--compare", vault.name]
    )
    out = capsys.readouterr()
    assert code == 1 and "KEPT_VAULT_COPY [matches]" in out.out, out.err
