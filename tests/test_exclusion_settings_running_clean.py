from __future__ import annotations

# ADR-0059 decision 6: a running clean stops when the excluded folders grew or the file that holds
# them cannot be used.
import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from reclaim import digest, exclusion_guard, regenerable
from reclaim.config import config_signature, load_config
from reclaim.exclusion_watch import ExclusionWatch
from reclaim.executor import apply_batch
from reclaim.models import Candidate, Tier, Verdict
from reclaim.notifications import autoclean_toast_body
from reclaim.safety import SafetyValidator

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

BASE = '[safety]\ndeny = ["D:/kept"]\n'
OLD = 1_600_000_000.0


def _write_config(path: Path, text: str) -> None:
    stamp = path.stat().st_mtime_ns + 2_000_000_000 if path.exists() else None
    path.write_text(text, encoding="utf-8")
    if stamp is not None:
        os.utime(path, ns=(stamp, stamp))


def _watch(tmp_path: Path) -> tuple[ExclusionWatch, Path]:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, BASE)
    signature = config_signature(config_path)
    return ExclusionWatch(config_path, load_config(config_path), signature), config_path


def _old_files(folder: Path, count: int) -> list[Path]:
    folder.mkdir(parents=True)
    files = [folder / f"{n}.tmp" for n in range(count)]
    for file in files:
        file.write_bytes(b"x" * 10)
        os.utime(file, (OLD, OLD))
    os.utime(folder, (OLD, OLD))
    return files


def _env(tmp_path: Path, watch: ExclusionWatch, after_probe: Callable[[int], None]):
    probed: list[str] = []

    def probe(path: str) -> bool:
        probed.append(path)
        after_probe(len(probed))
        return False

    return regenerable.RegenerableEnv(
        home=tmp_path / "home",
        local_appdata=tmp_path / "local",
        temp_roots=(tmp_path / "temp",),
        crash_dump_roots=(),
        which=lambda _name: None,
        running_process_names=lambda: frozenset(),
        has_open_handle=probe,
        excluded_patterns=("D:/kept", "D:/kept/*"),
        exclusions_stop=watch.stop_reason,
    )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ('[safety]\ndeny = ["D:/kept", "{folder}"]\n', "excluded folders changed"),
        ("not toml [", "settings file could not be read"),
    ],
)
def test_a_running_clean_stops_between_two_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str, reason: str
) -> None:
    monkeypatch.delenv(exclusion_guard.HERMETIC_ENV_VAR)
    watch, config_path = _watch(tmp_path)
    files = _old_files(tmp_path / "temp" / "old", 5)
    new_text = change.replace("{folder}", (tmp_path / "temp" / "old").as_posix())

    # written while the second file is being probed: that file stays, and everything after it
    env = _env(tmp_path, watch, lambda n: _write_config(config_path, new_text) if n == 2 else None)
    audit = tmp_path / "audit.jsonl"
    report = regenerable.run_regenerable_clean(env, apply=True, audit_log_path=audit)

    assert sum(file.exists() for file in files) == 4
    stopped = [i for i in report.items if i.status == "stopped_exclusions_changed"]
    assert stopped and reason in stopped[0].detail
    assert stopped[0].files_removed == 1
    assert report.unfinished_keys == [i.key for i in stopped]
    # no further item was started
    assert report.items[report.items.index(stopped[0]) :] == stopped
    assert '"stopped_exclusions_changed": true' in audit.read_text(encoding="utf-8")
    assert '"stopped_at_time_limit": false' in audit.read_text(encoding="utf-8")
    assert digest.clean_digest(audit, report.finished_at).stopped_for_exclusions == len(stopped)


def test_a_change_that_adds_no_folder_does_not_stop_a_clean(tmp_path: Path) -> None:
    watch, config_path = _watch(tmp_path)
    files = _old_files(tmp_path / "temp" / "old", 3)
    env = _env(
        tmp_path,
        watch,
        lambda n: (
            _write_config(config_path, BASE + "[autoclean]\nenabled = true\n") if n == 1 else None
        ),
    )

    report = regenerable.run_regenerable_clean(env, apply=True, audit_log_path=None)

    assert not any(file.exists() for file in files)
    assert report.unfinished_keys == []


def _candidate(path: Path) -> Candidate:
    st = path.stat()
    return Candidate(
        path=path,
        is_dir=False,
        category="old_installer",
        category_group="old_installers",
        size_bytes=st.st_size,
        tier=Tier.B,
        rationale="test",
        rebuild_instruction=None,
        recovery_cost_note=None,
        safety_verdict=Verdict.ELIGIBLE,
        safety_reason_code=None,
        retention_days=30,
    )


def test_each_move_is_checked_against_the_list_as_it_is_now(tmp_path: Path) -> None:
    watch, config_path = _watch(tmp_path)
    validator = SafetyValidator(load_config(config_path))
    files = _old_files(tmp_path / "move" / "a", 1) + _old_files(tmp_path / "move" / "b", 1)
    candidates = [_candidate(file) for file in files]
    excluded = (tmp_path / "move" / "b").as_posix()
    # written after the batch was chosen; the validator the batch was given is the old one
    _write_config(config_path, f'[safety]\ndeny = ["D:/kept", "{excluded}"]\n')

    report = apply_batch(
        candidates,
        safety=validator,
        apply=True,
        method="vault",
        vault_dir=tmp_path / "vault",
        manifest_path=tmp_path / "vault" / "manifest.jsonl",
        exclusion_watch=watch,
    )

    assert [item.skip_reason for item in report.items] == [None, "excluded_during_this_run"]
    assert not files[0].exists()
    assert files[1].exists()


def test_the_toast_says_why_it_stopped() -> None:
    changed = autoclean_toast_body(10, None, stopped=True, exclusions_changed=True)
    limit = autoclean_toast_body(10, None, stopped=True)

    assert "excluded folders changed" in changed and "time limit" not in changed
    assert "time limit" in limit
