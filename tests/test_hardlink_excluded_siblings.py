from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import structlog

import reclaim.dedup as dedup_module
import reclaim.executor as executor_module
import reclaim.preflight as preflight_module
from reclaim.config import Config, SafetyConfig
from reclaim.executor import apply_batch
from reclaim.index import ScanIndex
from reclaim.models import Candidate, Tier, Verdict
from reclaim.preflight import check_hardlink_shared_active_install
from reclaim.safety import SafetyValidator
from reclaim.scanner import scan_tree

# O2: `check_hardlink_shared_active_install` used to resolve the environment root of EVERY
# hardlink sibling name, which stats marker files in every ancestor of the sibling -- including
# siblings inside a path the user excluded ("never listed, sized or probed"). The sibling is now
# matched against the exclusions first; a hit blocks and nothing is resolved. All names below are
# made up and live under pytest's tmp_path.

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="Reclaim targets Windows/NTFS exclusively"
)

_EXCLUDED = "secretproj"
_PATTERNS = (f"*{_EXCLUDED}*",)
_NOW = 1_700_000_000.0


def _make_venv(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "pyvenv.cfg").write_text("home = C:/Python312\n", encoding="utf-8")
    (root / "Lib" / "site-packages").mkdir(parents=True)
    return root


def _share_with_excluded(tmp_path: Path) -> tuple[Path, Path]:
    """A cache file hardlinked into an excluded project's `.venv`. Returns (cache file, link)."""
    cache_file = tmp_path / "cache" / "six.py"
    cache_file.parent.mkdir()
    cache_file.write_bytes(b"shared-module-content")
    venv = _make_venv(tmp_path / _EXCLUDED / ".venv")
    link = venv / "Lib" / "site-packages" / "six.py"
    os.link(cache_file, link)
    return cache_file, link


def _recording_environment_root(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    seen: list[Path] = []
    real = dedup_module._environment_root

    def spy(path: Path) -> Path | None:
        seen.append(path)
        return real(path)

    monkeypatch.setattr(dedup_module, "_environment_root", spy)
    return seen


def test_excluded_sibling_blocks_and_is_never_resolved_or_statted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_file, link = _share_with_excluded(tmp_path)
    resolved = _recording_environment_root(monkeypatch)
    statted: list[str] = []
    real_stat = os.stat

    def spy_stat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        statted.append(str(path))
        return real_stat(path, *args, **kwargs)  # type: ignore[call-overload,no-any-return]

    monkeypatch.setattr(os, "stat", spy_stat)

    result = check_hardlink_shared_active_install(cache_file, exclusion_patterns=_PATTERNS)

    assert result.shares_with_excluded_path is True
    assert result.blocks_unattended_delete is True
    assert resolved == []  # no sibling (nor the file itself) was ever resolved
    assert not any(_EXCLUDED in text.lower() for text in statted)
    assert link.exists()


def test_excluded_sibling_is_not_named_in_the_result(tmp_path: Path) -> None:
    cache_file, _ = _share_with_excluded(tmp_path)
    result = check_hardlink_shared_active_install(cache_file, exclusion_patterns=_PATTERNS)
    assert _EXCLUDED not in repr(result).lower()
    assert result.sibling_environment_roots == ()
    assert result.own_environment_root is None


def test_non_excluded_sibling_in_another_environment_is_still_detected(tmp_path: Path) -> None:
    cache_file = tmp_path / "cache" / "six.py"
    cache_file.parent.mkdir()
    cache_file.write_bytes(b"shared-module-content")
    venv = _make_venv(tmp_path / "otherproj" / ".venv")
    os.link(cache_file, venv / "Lib" / "site-packages" / "six.py")

    result = check_hardlink_shared_active_install(cache_file, exclusion_patterns=_PATTERNS)

    assert result.is_shared_with_other_environment is True
    assert result.shares_with_excluded_path is False
    assert result.sibling_environment_roots == (venv,)


def test_sibling_in_the_same_environment_is_not_blocking(tmp_path: Path) -> None:
    venv = _make_venv(tmp_path / "otherproj" / ".venv")
    original = venv / "Lib" / "site-packages" / "m.py"
    original.write_bytes(b"x")
    os.link(original, venv / "Lib" / "site-packages" / "m_alias.py")

    result = check_hardlink_shared_active_install(original, exclusion_patterns=_PATTERNS)

    assert result.blocks_unattended_delete is False


def test_matcher_error_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_file, _ = _share_with_excluded(tmp_path)
    resolved = _recording_environment_root(monkeypatch)

    result = check_hardlink_shared_active_install(cache_file, exclusion_patterns=("re:(",))

    assert result.shares_with_excluded_path is True
    assert resolved == []


def test_unobtainable_patterns_fail_closed(tmp_path: Path) -> None:
    cache_file, _ = _share_with_excluded(tmp_path)
    result = check_hardlink_shared_active_install(cache_file, exclusion_patterns=None)
    assert result.blocks_unattended_delete is True


def test_sibling_differing_only_in_case_and_slash_style_is_still_excluded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_file = tmp_path / "cache" / "six.py"
    cache_file.parent.mkdir()
    cache_file.write_bytes(b"x")
    os.link(cache_file, tmp_path / "cache" / "six_alias.py")  # nlink 2 so the probe proceeds
    monkeypatch.setattr(
        preflight_module, "_enumerate_hardlink_siblings", lambda _p: [Path("c:/users/x/proj/f.py")]
    )
    resolved = _recording_environment_root(monkeypatch)

    result = check_hardlink_shared_active_install(
        cache_file, exclusion_patterns=("C:\\Users\\X\\PROJ\\*",)
    )

    assert result.shares_with_excluded_path is True
    assert resolved == []


# --- executor call sites -------------------------------------------------------------------------


def _candidate(path: Path, *, is_dir: bool, retention_days: int | None) -> Candidate:
    return Candidate(
        path=path,
        is_dir=is_dir,
        category="test_category",
        category_group="test_group",
        size_bytes=10,
        tier=Tier.A,
        rationale="test rationale",
        rebuild_instruction=None,
        safety_verdict=Verdict.ELIGIBLE,
        safety_reason_code="TEST_REASON",
        retention_days=retention_days,
    )


def test_apply_batch_skips_a_file_shared_with_an_excluded_path_and_leaks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Call site 1 (`_preflight_skip_reason`): direct-delete item, sibling excluded."""
    cache_file, link = _share_with_excluded(tmp_path)
    resolved = _recording_environment_root(monkeypatch)
    safety = SafetyValidator(Config(safety=SafetyConfig(deny=list(_PATTERNS))))

    with structlog.testing.capture_logs() as logs:
        report = apply_batch(
            [_candidate(cache_file, is_dir=False, retention_days=None)],
            safety=safety,
            apply=True,
            method="vault",
            vault_dir=tmp_path / "vault",
            manifest_path=tmp_path / "manifest.jsonl",
            now=_NOW,
        )

    item = report.items[0]
    assert item.succeeded is False
    assert item.skip_reason == "hardlink_shared_active_install"
    assert cache_file.exists()
    assert link.exists()
    assert resolved == []
    assert _EXCLUDED not in repr(logs).lower()
    assert _EXCLUDED not in repr(report.items).lower()


def test_apply_batch_without_a_validator_cannot_obtain_patterns_and_fails_closed(
    tmp_path: Path,
) -> None:
    cache_file, _ = _share_with_excluded(tmp_path)

    reason = executor_module._preflight_skip_reason(
        _candidate(cache_file, is_dir=False, retention_days=None),
        item_method="direct_delete",
        scan_index=None,
        allowed_roots=None,
        safety=None,
    )

    assert reason == "hardlink_shared_active_install"


def test_apply_batch_without_a_validator_fails_closed_for_a_plain_non_environment_sibling(
    tmp_path: Path,
) -> None:
    """The sibling is NOT in any Python environment, so only the fail-closed `None` patterns path
    can produce this skip (an empty pattern tuple would let it through)."""
    cache_file = tmp_path / "cache" / "blob.bin"
    cache_file.parent.mkdir()
    cache_file.write_bytes(b"shared-blob-content")
    plain = tmp_path / "plain" / "blob.bin"
    plain.parent.mkdir()
    os.link(cache_file, plain)

    reason = executor_module._preflight_skip_reason(
        _candidate(cache_file, is_dir=False, retention_days=None),
        item_method="direct_delete",
        scan_index=None,
        allowed_roots=None,
        safety=None,
    )

    assert reason == "hardlink_shared_active_install"


def test_candidate_inside_an_excluded_path_blocks_without_resolving_any_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The candidate's OWN name is matched against the exclusions too: its only sibling is plain
    and not an environment, so nothing but the candidate's own excluded name can block it."""
    candidate_path = tmp_path / _EXCLUDED / "x.bin"
    candidate_path.parent.mkdir()
    candidate_path.write_bytes(b"shared-blob-content")
    plain = tmp_path / "plain" / "x.bin"
    plain.parent.mkdir()
    os.link(candidate_path, plain)
    resolved = _recording_environment_root(monkeypatch)

    result = check_hardlink_shared_active_install(candidate_path, exclusion_patterns=_PATTERNS)

    assert result.shares_with_excluded_path is True
    assert resolved == []


def test_directory_reverify_refuses_a_file_shared_with_an_excluded_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Call site 2 (`_direct_delete_directory_mismatch`): a file inside a direct-delete directory
    candidate is hardlinked into an excluded project."""
    target = tmp_path / "victim"
    target.mkdir()
    inside = target / "six.py"
    inside.write_bytes(b"shared-module-content")
    link = _make_venv(tmp_path / _EXCLUDED / ".venv") / "Lib" / "site-packages" / "six.py"
    os.link(inside, link)
    resolved = _recording_environment_root(monkeypatch)

    with ScanIndex(tmp_path / "index.sqlite3") as index:
        scan_tree(tmp_path / "victim", index)
        candidate = _candidate(target, is_dir=True, retention_days=None)

        detail = executor_module._direct_delete_directory_mismatch(
            candidate, index, exclusion_patterns=_PATTERNS
        )
        unavailable = executor_module._direct_delete_directory_mismatch(candidate, index)

    assert detail is not None
    assert "excluded location" in detail
    assert _EXCLUDED not in detail.lower()
    assert unavailable is not None  # patterns not obtainable -> fail closed
    assert resolved == []


def test_directory_reverify_passes_an_unexcluded_hardlink_when_patterns_are_threaded(
    tmp_path: Path,
) -> None:
    """Call site 2 reached through `_preflight_skip_reason`: the validator's patterns must be
    threaded down, otherwise the default `None` fails closed and refuses EVERY nlink>1 file."""
    target = tmp_path / "victim"
    target.mkdir()
    inside = target / "six.py"
    inside.write_bytes(b"shared-module-content")
    outside = tmp_path / "plainproj" / "six_alias.py"  # not excluded, no environment markers
    outside.parent.mkdir()
    os.link(inside, outside)
    safety = SafetyValidator(Config(safety=SafetyConfig(deny=list(_PATTERNS))))

    with ScanIndex(tmp_path / "index.sqlite3") as index:
        scan_tree(target, index)
        reason = executor_module._preflight_skip_reason(
            _candidate(target, is_dir=True, retention_days=None),
            item_method="direct_delete",
            scan_index=index,
            allowed_roots=None,
            safety=safety,
        )

    assert reason is None


@pytest.mark.parametrize(
    ("dir_name", "pattern"),
    [
        ("SecretProj", "*secretproj*"),
        ("secretproj", "*SECRETPROJ*"),
        ("SecretProj", "*SecretProj*"),
    ],
)
def test_excluded_sibling_matches_regardless_of_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dir_name: str, pattern: str
) -> None:
    cache_file = tmp_path / "cache" / "six.py"
    cache_file.parent.mkdir()
    cache_file.write_bytes(b"shared-module-content")
    venv = _make_venv(tmp_path / dir_name / ".venv")
    os.link(cache_file, venv / "Lib" / "site-packages" / "six.py")
    resolved = _recording_environment_root(monkeypatch)

    result = check_hardlink_shared_active_install(cache_file, exclusion_patterns=(pattern,))

    assert result.shares_with_excluded_path is True
    assert result.blocks_unattended_delete is True
    assert resolved == []
