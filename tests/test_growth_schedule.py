from __future__ import annotations

import ctypes
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path

import pytest
from installer_script import installer_script

from reclaim import cli, disk_schedule, growth, growth_schedule
from reclaim.autoclean_schedule import SchtasksOutcome
from reclaim.branding import PRODUCT_NAME
from reclaim.config import Config, GrowthConfig
from reclaim.growth import Measurement, Root, Snapshot
from reclaim.growth_alerts import recent_growth_line

# The growth snapshot has its own scheduled task so the ~150 s snapshot can never shorten the
# ~1 s 80 % alert check's life. No test here touches the real Task Scheduler or PowerShell:
# both runners are injected fakes (the real ones also refuse under pytest).

_NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
_EXE = Path(r"C:\Users\someone\AppData\Local\Programs\Reclaim\reclaim.exe")


class FakeSchtasks:
    """Records every schtasks argv and the XML bytes of each `/create`."""

    def __init__(self, result: SchtasksOutcome | None = None) -> None:
        self.calls: list[list[str]] = []
        self.created_xml: list[bytes] = []
        self.result = result or SchtasksOutcome(0, "SUCCESS")

    def __call__(self, argv: Sequence[str]) -> SchtasksOutcome:
        self.calls.append(list(argv))
        if argv[0] == "/create":
            self.created_xml.append(Path(argv[argv.index("/xml") + 1]).read_bytes())
        return self.result


class FakeQuery:
    def __init__(self, outcome: SchtasksOutcome) -> None:
        self.outcome = outcome
        self.calls: list[tuple[str, str]] = []

    def __call__(self, script: str, name: str) -> SchtasksOutcome:
        self.calls.append((script, name))
        return self.outcome


_ABSENT = SchtasksOutcome(0, '{"registered":false}')
_PRESENT = SchtasksOutcome(
    0,
    '{"registered":true,"state":"Ready","last_run_time":null,"next_run_time":null,"last_result":0}',
)


def _config(*, enabled: bool) -> Config:
    return Config(growth=GrowthConfig(enabled=enabled))


def _root(xml_bytes: bytes) -> ET.Element:
    return ET.fromstring(xml_bytes.decode("utf-16"))  # noqa: S314 -- our own generated XML


def _text(root: ET.Element, path: str) -> str:
    node = root.find(path, _NS)
    assert node is not None, path
    assert node.text is not None
    return node.text


def test_task_name_embeds_the_username_in_the_growth_shape() -> None:
    assert growth_schedule.task_name("alice") == f"{PRODUCT_NAME} Growth Snapshot (alice)"


def test_xml_is_utf16le_with_bom_and_has_the_required_definition() -> None:
    raw = growth_schedule.build_task_xml(str(_EXE), str(_EXE.parent))

    assert raw[:2] == b"\xff\xfe"
    root = _root(raw)  # parses as the UTF-16 it declares
    trigger = "t:Triggers/t:TimeTrigger"
    assert _text(root, f"{trigger}/t:Repetition/t:Interval") == "PT4H"
    assert _text(root, f"{trigger}/t:Repetition/t:StopAtDurationEnd") == "false"
    # 30 min BEFORE the disk check's 09:00 boundary (see the offset test below).
    assert _text(root, f"{trigger}/t:StartBoundary") == "2026-01-01T08:30:00"
    settings = "t:Settings"
    assert _text(root, f"{settings}/t:ExecutionTimeLimit") == "PT15M"
    assert _text(root, f"{settings}/t:MultipleInstancesPolicy") == "IgnoreNew"
    assert _text(root, f"{settings}/t:StartWhenAvailable") == "true"
    assert _text(root, f"{settings}/t:DisallowStartIfOnBatteries") == "false"
    assert _text(root, f"{settings}/t:StopIfGoingOnBatteries") == "false"
    assert _text(root, "t:Principals/t:Principal/t:LogonType") == "InteractiveToken"
    assert root.find("t:Principals/t:Principal/t:RunLevel", _NS) is None  # never elevated
    assert _text(root, "t:Actions/t:Exec/t:Command") == str(_EXE)
    assert _text(root, "t:Actions/t:Exec/t:Arguments") == "growth snapshot --scheduled"
    assert _text(root, "t:Actions/t:Exec/t:WorkingDirectory") == str(_EXE.parent)


def test_a_snapshot_is_caught_up_after_sign_in_and_after_unlock_for_this_account_only() -> None:
    root = _root(growth_schedule.build_task_xml(str(_EXE), "C:\\", user_id=r"R&D\o<b>"))
    for trigger in ("LogonTrigger", "SessionStateChangeTrigger"):
        assert _text(root, f"t:Triggers/t:{trigger}/t:UserId") == r"R&D\o<b>"
        assert _text(root, f"t:Triggers/t:{trigger}/t:Delay") == "PT2M"
    state = "t:Triggers/t:SessionStateChangeTrigger/t:StateChange"
    assert _text(root, state) == "SessionUnlock"


def test_xml_escapes_paths_with_markup_characters() -> None:
    exe = r"C:\R&D <x>\reclaim.exe"
    root = _root(growth_schedule.build_task_xml(exe, r"C:\R&D <x>"))
    assert _text(root, "t:Actions/t:Exec/t:Command") == exe


def test_register_creates_the_task_with_overwrite_and_returns_its_name(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    diag = tmp_path / "diag.log"

    name = growth_schedule.register_task(
        exe_path=_EXE, username="alice", runner=fake, diag_log_path=diag
    )

    assert name == f"{PRODUCT_NAME} Growth Snapshot (alice)"
    argv = fake.calls[0]
    assert argv[:3] == ["/create", "/tn", name] and "/f" in argv
    assert fake.created_xml[0][:2] == b"\xff\xfe"
    assert "growth snapshot task" in diag.read_text(encoding="utf-8")


def test_register_failure_raises_with_the_log_location(tmp_path: Path) -> None:
    fake = FakeSchtasks(SchtasksOutcome(1, "ERROR: Access is denied."))

    with pytest.raises(growth_schedule.TaskRegistrationError) as err:
        growth_schedule.register_task(
            exe_path=_EXE, username="alice", runner=fake, diag_log_path=tmp_path / "diag.log"
        )

    assert "Access is denied" in str(err.value) and str(tmp_path / "diag.log") in str(err.value)


def test_register_from_a_source_run_raises_not_an_installed_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(growth_schedule, "compiled_exe_dir", lambda: None)
    fake = FakeSchtasks()

    with pytest.raises(growth_schedule.NotAnInstalledBuildError, match=f"installed {PRODUCT_NAME}"):
        growth_schedule.register_task(runner=fake, diag_log_path=tmp_path / "diag.log")
    assert fake.calls == []


def test_unregister_is_idempotent(tmp_path: Path) -> None:
    diag = tmp_path / "diag.log"
    deleted = growth_schedule.unregister_task(
        username="alice", runner=FakeSchtasks(), query_runner=FakeQuery(_ABSENT), diag_log_path=diag
    )
    assert deleted is True

    absent = growth_schedule.unregister_task(
        username="alice",
        runner=FakeSchtasks(SchtasksOutcome(1, "ERROR: The system cannot find the file")),
        query_runner=FakeQuery(_ABSENT),
        diag_log_path=diag,
    )
    assert absent is False


def test_unregister_raises_when_the_task_exists_but_cannot_be_removed(tmp_path: Path) -> None:
    with pytest.raises(growth_schedule.TaskRegistrationError):
        growth_schedule.unregister_task(
            username="alice",
            runner=FakeSchtasks(SchtasksOutcome(1, "ERROR: Access is denied.")),
            query_runner=FakeQuery(_PRESENT),
            diag_log_path=tmp_path / "diag.log",
        )


def test_query_task_uses_this_tasks_name_and_parses_status(tmp_path: Path) -> None:
    query = FakeQuery(_PRESENT)

    status = growth_schedule.query_task(
        username="alice", runner=query, diag_log_path=tmp_path / "diag.log"
    )

    assert query.calls[0][1] == f"{PRODUCT_NAME} Growth Snapshot (alice)"
    assert status.registered and status.state == "Ready"


def test_query_task_failure_raises_task_query_error(tmp_path: Path) -> None:
    with pytest.raises(growth_schedule.TaskQueryError):
        growth_schedule.query_task(
            username="alice",
            runner=FakeQuery(SchtasksOutcome(1, "boom")),
            diag_log_path=tmp_path / "diag.log",
        )


def _owner(command: str | None, *, actions: int = 1, registered: bool = True) -> FakeQuery:
    """The typed owner query's UTF-8 JSON answer for a task whose action runs `command`."""
    if not registered:
        return FakeQuery(_ABSENT)
    body = json.dumps({"registered": True, "actions": actions, "command": command, "enabled": True})
    return FakeQuery(SchtasksOutcome(0, body))


def _reconcile(
    tmp_path: Path, fake: FakeSchtasks, *, enabled: bool = True, query: FakeQuery | None = None
) -> str:
    return growth_schedule.reconcile_task(
        _config(enabled=enabled),
        exe_path=_EXE,
        username="alice",
        runner=fake,
        query_runner=query or FakeQuery(_ABSENT),
        diag_log_path=tmp_path / "diag.log",
    )


def _present_exe(tmp_path: Path, folder: str = "Other Install") -> Path:
    exe = tmp_path / folder / "reclaim.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"MZ")
    return exe


def test_reconcile_registers_when_growth_is_enabled(tmp_path: Path) -> None:
    fake = FakeSchtasks()

    status = _reconcile(tmp_path, fake)

    assert "up to date" in status
    assert [c[0] for c in fake.calls] == ["/create"]


def test_reconcile_registers_nothing_while_growth_is_off(tmp_path: Path) -> None:
    fake = FakeSchtasks()

    status = _reconcile(tmp_path, fake, enabled=False)

    assert "growth is off" in status and "not registered" in status
    assert fake.calls == []


def test_reconcile_refreshes_its_own_task(tmp_path: Path) -> None:
    fake = FakeSchtasks()

    status = _reconcile(tmp_path, fake, query=_owner(str(_EXE)))

    assert "up to date" in status
    assert [c[0] for c in fake.calls] == ["/create"]


def test_reconcile_refreshes_when_the_owner_path_differs_only_by_case(tmp_path: Path) -> None:
    exe = _present_exe(tmp_path, "Mine")
    fake = FakeSchtasks()

    status = growth_schedule.reconcile_task(
        _config(enabled=True),
        exe_path=exe,
        username="alice",
        runner=fake,
        query_runner=_owner(str(exe).swapcase()),
        diag_log_path=tmp_path / "diag.log",
    )

    assert "up to date" in status
    assert [c[0] for c in fake.calls] == ["/create"]


def test_reconcile_refreshes_when_the_owner_uses_the_extended_length_prefix(
    tmp_path: Path,
) -> None:
    exe = _present_exe(tmp_path, "Mine")
    fake = FakeSchtasks()

    status = growth_schedule.reconcile_task(
        _config(enabled=True),
        exe_path=exe,
        username="alice",
        runner=fake,
        query_runner=_owner("\\\\?\\" + str(exe)),
        diag_log_path=tmp_path / "diag.log",
    )

    assert "up to date" in status
    assert [c[0] for c in fake.calls] == ["/create"]


def test_reconcile_refreshes_when_the_owner_uses_the_8_3_short_name(tmp_path: Path) -> None:
    if sys.platform != "win32":
        pytest.skip("8.3 names are a Windows feature")
    exe = _present_exe(tmp_path, "A Long Install Directory Name")
    buffer = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(exe), buffer, 1024)  # type: ignore[attr-defined]
    short = buffer.value
    if not short or short.lower() == str(exe).lower():
        pytest.skip("8.3 name generation is disabled on this volume")
    fake = FakeSchtasks()

    status = growth_schedule.reconcile_task(
        _config(enabled=True),
        exe_path=exe,
        username="alice",
        runner=fake,
        query_runner=_owner(short),
        diag_log_path=tmp_path / "diag.log",
    )

    assert "up to date" in status
    assert [c[0] for c in fake.calls] == ["/create"]


def test_reconcile_skips_a_task_owned_by_another_present_install(tmp_path: Path) -> None:
    other = _present_exe(tmp_path)
    fake = FakeSchtasks()

    status = _reconcile(tmp_path, fake, query=_owner(str(other)))

    assert "owned by another install" in status and str(other) in status
    assert fake.calls == []  # no /create, no /delete
    assert "owned by another install" in (tmp_path / "diag.log").read_text(encoding="utf-8")


def test_reconcile_skips_another_present_install_with_non_ascii_path(tmp_path: Path) -> None:
    # The owner is read as UTF-8 JSON, so `José` is intact and the file is found (the old schtasks
    # text path decoded it as `JosΘ`, found nothing and overwrote a live install's task).
    other = _present_exe(tmp_path, "Jos\u00e9 Install")
    fake = FakeSchtasks()

    status = _reconcile(tmp_path, fake, query=_owner(str(other)))

    assert "owned by another install" in status
    assert fake.calls == []


def test_reconcile_overwrites_a_task_whose_owner_path_no_longer_exists(tmp_path: Path) -> None:
    gone = tmp_path / "Removed Install" / "reclaim.exe"  # never created: an orphan
    fake = FakeSchtasks()

    status = _reconcile(tmp_path, fake, query=_owner(str(gone)))

    assert "up to date" in status
    assert [c[0] for c in fake.calls] == ["/create"]


@pytest.mark.parametrize(
    "answer",
    [
        SchtasksOutcome(0, "this is not json"),
        SchtasksOutcome(0, "[]"),
        SchtasksOutcome(0, '{"registered": "yes"}'),
        SchtasksOutcome(1, '{"registered": false}'),  # non-zero exit wins over any text
        _owner("C:\\x\\reclaim.exe", actions=2).outcome,
        _owner("C:\\x\\reclaim.exe", actions=0).outcome,
        _owner(None).outcome,
        _owner("").outcome,
        _owner("C:\\Jos?\\reclaim.exe").outcome,
        _owner("C:\\Jos\ufffd\\reclaim.exe").outcome,
        # Not written by this code (always absolute and resolved): an env var or a relative path
        # would "not exist" and make a present install look orphaned.
        _owner("%LOCALAPPDATA%\\Programs\\Reclaim\\reclaim.exe").outcome,
        _owner("reclaim.exe").outcome,
        _owner("Reclaim\\reclaim.exe").outcome,
        SchtasksOutcome(0, json.dumps({"registered": True, "actions": True, "command": "x"})),
        # Ours, but it does not say whether the user disabled it.
        SchtasksOutcome(0, json.dumps({"registered": True, "actions": 1, "command": str(_EXE)})),
    ],
)
def test_reconcile_fails_closed_when_the_owner_cannot_be_read(
    tmp_path: Path, answer: SchtasksOutcome
) -> None:
    fake = FakeSchtasks()

    status = _reconcile(tmp_path, fake, query=FakeQuery(answer))

    assert "could not tell" in status and "not overwriting" in status
    assert [c[0] for c in fake.calls] == ["/query"]  # there: read, never written
    assert "could not tell" in (tmp_path / "diag.log").read_text(encoding="utf-8")


def test_a_timed_out_schtasks_is_not_taken_for_no_such_task(tmp_path: Path) -> None:
    fake = FakeSchtasks(SchtasksOutcome(-1, "TimeoutExpired"))
    status = _reconcile(tmp_path, fake, query=FakeQuery(SchtasksOutcome(-1, "blocked")))
    assert "could not tell" in status
    assert [c[0] for c in fake.calls] == ["/query"]


def test_a_first_install_gets_its_task_where_powershell_does_not_run(tmp_path: Path) -> None:
    class NoSuchTask(FakeSchtasks):
        def __call__(self, argv: Sequence[str]) -> SchtasksOutcome:
            super().__call__(argv)
            return SchtasksOutcome(1 if argv[0] == "/query" else 0, "")

    fake = NoSuchTask()
    status = _reconcile(tmp_path, fake, query=FakeQuery(SchtasksOutcome(-1, "blocked")))

    assert "up to date" in status
    assert [c[0] for c in fake.calls] == ["/query", "/create"]


def test_owner_query_passes_the_task_name_out_of_band_and_forces_utf8() -> None:
    script = growth_schedule._OWNER_SCRIPT
    assert "$env:RECLAIM_TASK_NAME" in script and "Alice" not in script
    assert "UTF8Encoding" in script
    # The setting, not State: a task disabled while it runs still says Running.
    assert "enabled = [bool]$t.Settings.Enabled" in script and ".State" not in script
    # Case-insensitive like Task Scheduler itself (`/create /f` replaces a case-variant name), and
    # never -like/-match (wildcards/regex from a user name).
    assert "$_.TaskName -eq $n" in script
    assert not any(op in script for op in ("-ceq", "-like", "-match"))
    # No progress record on stderr to corrupt the JSON; an empty root folder is not an error.
    assert "$ProgressPreference = 'SilentlyContinue'" in script
    assert "-ErrorAction SilentlyContinue -ErrorVariable ev" in script
    # ...but ONLY the "not found" error is tolerated; anything else exits non-zero (fail closed).
    assert "-notlike 'CmdletizationQuery_NotFound_TaskPath*'" in script
    assert "exit 3" in script


@pytest.mark.parametrize(
    "owner", [r"\\server\share\Reclaim\reclaim.exe", "Q:\\Reclaim\\reclaim.exe"]
)
def test_reconcile_does_not_overwrite_an_owner_it_cannot_see(
    tmp_path: Path, owner: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A network share or a disconnected drive letter: "not a file" does not prove an orphan.
    real_exists = Path.exists
    monkeypatch.setattr(
        Path, "exists", lambda p: False if str(p).upper() == "Q:\\" else real_exists(p)
    )
    fake = FakeSchtasks()

    status = _reconcile(tmp_path, fake, query=_owner(owner))

    assert "could not tell" in status and "not overwriting" in status
    assert fake.calls == []


def test_a_share_that_drops_the_connection_is_an_owner_it_cannot_see(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = r"\\server\share\Reclaim\reclaim.exe"
    real = Path.is_file

    def is_file(self: Path) -> bool:
        if str(self) == owner:
            raise OSError(22, "The specified network name is no longer available", owner, 64)
        return real(self)

    monkeypatch.setattr(Path, "is_file", is_file)
    fake = FakeSchtasks()
    assert "could not tell" in _reconcile(tmp_path, fake, query=_owner(owner))
    assert fake.calls == []


def test_reconcile_deletes_only_its_own_task_and_only_while_growth_is_off(tmp_path: Path) -> None:
    present = _present_exe(tmp_path)
    fake = FakeSchtasks()
    _reconcile(tmp_path, fake, enabled=False, query=_owner(str(_EXE)))
    assert [c[0] for c in fake.calls] == ["/delete"]
    fake = FakeSchtasks()
    _reconcile(tmp_path, fake, enabled=True, query=_owner(str(_EXE)))
    assert [c[0] for c in fake.calls] == ["/create"]
    queries = [
        FakeQuery(_ABSENT),
        _owner(str(present)),
        FakeQuery(SchtasksOutcome(0, "garbage")),
    ]
    for query in queries:
        fake = FakeSchtasks()
        for enabled in (True, False):
            _reconcile(tmp_path, fake, enabled=enabled, query=query)
        assert "/delete" not in [c[0] for c in fake.calls]


def test_reconcile_on_a_source_run_reports_instead_of_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(growth_schedule, "compiled_exe_dir", lambda: None)
    fake = FakeSchtasks()

    status = growth_schedule.reconcile_task(
        _config(enabled=True), runner=fake, diag_log_path=tmp_path / "diag.log"
    )

    assert status.startswith("nothing to do") and f"installed {PRODUCT_NAME}" in status
    assert fake.calls == []


# --- the offset between the two 4-hourly tasks ----------------------------------------------------


def _iso_hms_seconds(boundary: str) -> int:
    match = re.fullmatch(r"\d{4}-\d{2}-\d{2}T(\d{2}):(\d{2}):(\d{2})", boundary)
    assert match, boundary
    h, m, s = (int(g) for g in match.groups())
    return h * 3600 + m * 60 + s


def _disk_task_start_boundary() -> str:
    root = _root(disk_schedule.build_task_xml(str(_EXE), str(_EXE.parent)))
    return _text(root, "t:Triggers/t:TimeTrigger/t:StartBoundary")


def _newest_sample_age_at_check_seconds() -> int:
    """How old the newest stored snapshot is when the disk check starts, read from the real
    definitions of both tasks (not mocked): both repeat every PT4H from their StartBoundary."""
    root = _root(growth_schedule.build_task_xml(str(_EXE), str(_EXE.parent)))
    growth_boundary = _text(root, "t:Triggers/t:TimeTrigger/t:StartBoundary")
    period = 4 * 3600
    return (
        _iso_hms_seconds(_disk_task_start_boundary()) - _iso_hms_seconds(growth_boundary)
    ) % period


def test_growth_task_runs_just_before_the_disk_check_so_the_growth_line_is_fresh() -> None:
    age = _newest_sample_age_at_check_seconds()
    cfg = GrowthConfig()
    # Never start together, and the snapshot (its budget plus 5 min for the index queries and
    # scheduler slack) has finished and is still inside the growth line's freshness limit.
    assert age > 0
    assert age >= cfg.budget_seconds + 5 * 60
    assert age <= cfg.max_end_age_h * 3600


def test_recent_growth_line_appears_at_the_offset_the_tasks_really_have(tmp_path: Path) -> None:
    check_time = 2_000_000_000.0
    newest = check_time - _newest_sample_age_at_check_seconds()
    store = tmp_path / "g.sqlite3"
    volume = Root("C:\\", "volume", "C:\\")
    scratch = Root("C:\\Users\\g\\AppData\\Local\\Temp\\claude\\proj\\sess", "scratch", "proj")
    with growth.GrowthStore(store) as db:
        for k in range(30, -1, -1):  # 4-hourly snapshots; the last one is `newest`
            grew = 1 if k <= 12 else 0
            db.write(
                Snapshot(
                    newest - 4 * 3600.0 * k,
                    120.0,
                    True,
                    [
                        Measurement(volume, 100 * growth.GIB + grew * 20 * growth.GIB),
                        Measurement(scratch, grew * 18 * growth.GIB),
                    ],
                )
            )

    line = recent_growth_line(Config(), store, check_time, "C:\\")

    assert line == "C: grew 20.0 GiB in 3 days, mostly proj"
    # The old 09:30 boundary made the newest sample ~3.5 h old: no line, ever.
    assert recent_growth_line(Config(), store, newest + 3.5 * 3600, "C:\\") is None


# --- CLI: `reclaim growth reconcile-task` ---------------------------------------------------------


def _wire_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeSchtasks) -> Path:
    diag = tmp_path / "d.log"
    monkeypatch.setattr(growth_schedule, "run_schtasks", fake)
    monkeypatch.setattr(growth_schedule, "run_powershell", FakeQuery(_ABSENT))
    monkeypatch.setattr(growth_schedule, "compiled_exe_dir", lambda: _EXE.parent)
    monkeypatch.setattr(growth_schedule, "default_diagnostic_log_path", lambda: diag)
    return diag


def test_cli_reconcile_task_registers_and_exits_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    _wire_cli(tmp_path, monkeypatch, fake)
    config = tmp_path / "config.toml"
    config.write_text("[growth]\nenabled = true\n", encoding="utf-8")

    assert cli.main(["growth", "--config", str(config), "reconcile-task"]) == 0

    assert [c[0] for c in fake.calls] == ["/create"]
    assert "up to date" in capsys.readouterr().out


def test_cli_reconcile_task_registers_nothing_when_growth_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    _wire_cli(tmp_path, monkeypatch, fake)
    config = tmp_path / "config.toml"
    config.write_text("[growth]\nenabled = false\n", encoding="utf-8")

    assert cli.main(["growth", "--config", str(config), "reconcile-task"]) == 0

    assert fake.calls == []


def test_cli_reconcile_task_registration_error_exits_nonzero_with_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _wire_cli(tmp_path, monkeypatch, FakeSchtasks(SchtasksOutcome(1, "ERROR: Access is denied.")))
    config = tmp_path / "config.toml"
    config.write_text("[growth]\nenabled = true\n", encoding="utf-8")

    assert cli.main(["growth", "--config", str(config), "reconcile-task"]) == 1

    err = capsys.readouterr().err
    assert "could not update the growth snapshot task" in err and "Access is denied" in err


def test_cli_reconcile_task_logs_an_invalid_config_to_the_diagnostic_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    diag = _wire_cli(tmp_path, monkeypatch, fake)
    config = tmp_path / "config.toml"
    config.write_text("[growth\nenabled = ", encoding="utf-8")

    assert cli.main(["growth", "--config", str(config), "reconcile-task"]) == 1

    assert fake.calls == []
    assert "invalid or unreadable" in diag.read_text(encoding="utf-8")


def test_cli_reconcile_task_logs_a_source_run_to_the_diagnostic_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    diag = _wire_cli(tmp_path, monkeypatch, fake)
    monkeypatch.setattr(growth_schedule, "compiled_exe_dir", lambda: None)
    config = tmp_path / "config.toml"
    config.write_text("[growth]\nenabled = true\n", encoding="utf-8")

    assert cli.main(["growth", "--config", str(config), "reconcile-task"]) == 0

    assert fake.calls == []
    assert f"installed {PRODUCT_NAME}" in diag.read_text(encoding="utf-8")


def test_cli_reconcile_task_refuses_when_elevated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    diag = _wire_cli(tmp_path, monkeypatch, fake)

    def _elevated() -> None:
        raise cli.ElevatedProcessError("running elevated")

    monkeypatch.setattr(cli, "assert_not_elevated", _elevated)
    config = tmp_path / "config.toml"
    config.write_text("[growth]\nenabled = true\n", encoding="utf-8")

    assert cli.main(["growth", "--config", str(config), "reconcile-task"]) == 1

    assert fake.calls == []
    assert "running elevated" in capsys.readouterr().err
    assert "running elevated" in diag.read_text(encoding="utf-8")


def test_scheduled_snapshot_exits_one_on_an_invalid_config(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[growth\nenabled = ", encoding="utf-8")
    db = tmp_path / "g.sqlite3"
    argv = ["growth", "--config", str(config), "--db", str(db), "snapshot", "--scheduled"]
    assert cli.main(argv) == 1


# --- installer text ------------------------------------------------------------------------------


def _iss_run_entries() -> list[str]:
    text = installer_script()
    section = re.search(r"^\[Run\]\s*$(.*?)(?=^\[)", text, re.MULTILINE | re.DOTALL)
    assert section is not None, "[Run] section missing from packaging/reclaim.iss"
    return [
        line
        for line in section.group(1).splitlines()
        if line.strip() and not line.lstrip().startswith(";")
    ]


def test_installer_run_entry_reconciles_the_growth_task_as_original_user() -> None:
    entries = [e for e in _iss_run_entries() if "growth reconcile-task" in e]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.startswith('Filename: "{app}\\{#MyAppExeName}"')
    assert 'Parameters: "growth reconcile-task"' in entry
    assert 'WorkingDir: "{app}"' in entry
    flags = re.search(r"Flags:\s*([^;]+)", entry)
    assert flags is not None
    flag_set = set(flags.group(1).split())
    assert {"runasoriginaluser", "runhidden", "nowait", "skipifdoesntexist"} <= flag_set
    assert not flag_set & {"postinstall", "skipifsilent", "unchecked"}


def test_uninstaller_removes_the_growth_task_with_the_name_the_app_registers() -> None:
    text = installer_script()
    proc = re.search(r"procedure UnregisterGrowthTask\(\);.*?^end;", text, re.MULTILINE | re.DOTALL)
    assert proc is not None, "UnregisterGrowthTask missing from packaging/reclaim.iss"
    body = proc.group(0)
    name_expr = re.search(
        r"TaskName := '([^']*)' \+ ExpandConstant\('\{username\}'\) \+ '([^']*)';", body
    )
    assert name_expr is not None
    assert name_expr.group(1) + "{user}" + name_expr.group(2) == growth_schedule.task_name("{user}")
    assert "GetRegisteredTaskCommandPath(TaskName)" in body
    assert "CompareText(CurrentOwnerPath, ThisExePath) = 0" in body
    # An owner path that no longer exists is an orphan; the unescape is only for FileExists.
    assert "not FileExists(XmlUnescape(CurrentOwnerPath))" in body
    # ...but only for a path read faithfully: schtasks text comes through the console code page,
    # and a garbled non-ASCII owner path must never pass for an orphan (fail closed: keep it).
    orphan = re.search(
        r"\(IsFaithfulAsciiPath\(CurrentOwnerPath\) and\s+not FileExists\(XmlUnescape\(", body
    )
    assert orphan is not None, "orphan-delete clause must be guarded by IsFaithfulAsciiPath"
    helper = re.search(
        r"function IsFaithfulAsciiPath\(const S: String\): Boolean;.*?^end;",
        text,
        re.MULTILINE | re.DOTALL,
    )
    assert helper is not None
    for clause in (
        "Result := (Length(S) >= 3) and (S[2] = ':') and (S[3] = '\\') and "
        "DirExists(Copy(S, 1, 3));",
        "if not Result then",
        "(Ord(S[I]) < 32)",
        "(Ord(S[I]) > 126)",
        "(S[I] = '?')",
        "(S[I] = '\"')",
        "(S[I] = '%')",
        "Result := False;",
    ):
        assert clause in helper.group(0), clause
    # XmlUnescape: &amp; LAST, or `&amp;lt;` (a literal "&lt;" in the path) would become "<".
    unescape = re.search(
        r"function XmlUnescape\(const S: String\): String;.*?^end;", text, re.MULTILINE | re.DOTALL
    )
    assert unescape is not None
    u = unescape.group(0)
    assert u.index("'&lt;', '<'") < u.index("'&amp;', '&'")
    assert u.index("'&gt;', '>'") < u.index("'&amp;', '&'")
    # A snapshot that started after the uninstaller's kill is stopped before the delete.
    end_at = body.index("'/end /tn \"' + TaskName + '\"'")
    assert end_at < body.index("'/delete /tn \"' + TaskName + '\" /f'")
    # Compared against the XmlEscape'd exe path (schtasks stores the escaped form).
    assert "ThisExePath := XmlEscape(ExpandConstant('{app}\\{#MyAppExeName}'));" in body
    assert "'/delete /tn \"' + TaskName + '\" /f'" in body
    assert "ResultCode <>" not in body
    uninstall_step = re.search(
        r"procedure CurUninstallStepChanged.*?^end;", text, re.MULTILINE | re.DOTALL
    )
    assert uninstall_step is not None
    assert "UnregisterGrowthTask();" in uninstall_step.group(0)
