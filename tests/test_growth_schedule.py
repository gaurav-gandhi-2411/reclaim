from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path

import pytest

from reclaim import cli, growth_schedule
from reclaim.autoclean_schedule import SchtasksOutcome
from reclaim.config import Config, GrowthConfig

# The growth snapshot has its own scheduled task so the ~150 s snapshot can never shorten the
# ~1 s 80 % alert check's life. No test here touches the real Task Scheduler or PowerShell:
# both runners are injected fakes (the real ones also refuse under pytest).

_NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
_ISS = Path(__file__).resolve().parents[1] / "packaging" / "reclaim.iss"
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
    assert growth_schedule.task_name("alice") == "Reclaim Growth Snapshot (alice)"


def test_xml_is_utf16le_with_bom_and_has_the_required_definition() -> None:
    raw = growth_schedule.build_task_xml(str(_EXE), str(_EXE.parent))

    assert raw[:2] == b"\xff\xfe"
    root = _root(raw)  # parses as the UTF-16 it declares
    trigger = "t:Triggers/t:TimeTrigger"
    assert _text(root, f"{trigger}/t:Repetition/t:Interval") == "PT4H"
    assert _text(root, f"{trigger}/t:Repetition/t:StopAtDurationEnd") == "false"
    # 30 min after the disk check's 09:00 boundary, so the two tasks never start together.
    assert _text(root, f"{trigger}/t:StartBoundary") == "2026-01-01T09:30:00"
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

    assert name == "Reclaim Growth Snapshot (alice)"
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

    with pytest.raises(growth_schedule.NotAnInstalledBuildError, match="installed Reclaim"):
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

    assert query.calls[0][1] == "Reclaim Growth Snapshot (alice)"
    assert status.registered and status.state == "Ready"


def test_query_task_failure_raises_task_query_error(tmp_path: Path) -> None:
    with pytest.raises(growth_schedule.TaskQueryError):
        growth_schedule.query_task(
            username="alice",
            runner=FakeQuery(SchtasksOutcome(1, "boom")),
            diag_log_path=tmp_path / "diag.log",
        )


def test_reconcile_registers_when_growth_is_enabled(tmp_path: Path) -> None:
    fake = FakeSchtasks()

    status = growth_schedule.reconcile_task(
        _config(enabled=True),
        exe_path=_EXE,
        username="alice",
        runner=fake,
        query_runner=FakeQuery(_ABSENT),
        diag_log_path=tmp_path / "diag.log",
    )

    assert "up to date" in status
    assert [c[0] for c in fake.calls] == ["/create"]


def test_reconcile_unregisters_when_growth_is_disabled(tmp_path: Path) -> None:
    fake = FakeSchtasks()

    status = growth_schedule.reconcile_task(
        _config(enabled=False),
        exe_path=_EXE,
        username="alice",
        runner=fake,
        query_runner=FakeQuery(_ABSENT),
        diag_log_path=tmp_path / "diag.log",
    )

    assert "removed" in status
    assert fake.calls == [["/delete", "/tn", "Reclaim Growth Snapshot (alice)", "/f"]]


def test_reconcile_disabled_with_no_task_is_a_quiet_no_op(tmp_path: Path) -> None:
    status = growth_schedule.reconcile_task(
        _config(enabled=False),
        username="alice",
        runner=FakeSchtasks(SchtasksOutcome(1, "ERROR: cannot find")),
        query_runner=FakeQuery(_ABSENT),
        diag_log_path=tmp_path / "diag.log",
    )
    assert "no growth snapshot task to remove" in status


def test_reconcile_on_a_source_run_reports_instead_of_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(growth_schedule, "compiled_exe_dir", lambda: None)
    fake = FakeSchtasks()

    status = growth_schedule.reconcile_task(
        _config(enabled=True), runner=fake, diag_log_path=tmp_path / "diag.log"
    )

    assert status.startswith("nothing to do") and "installed Reclaim" in status
    assert fake.calls == []


# --- CLI: `reclaim growth reconcile-task` ---------------------------------------------------------


def _wire_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeSchtasks) -> None:
    monkeypatch.setattr(growth_schedule, "run_schtasks", fake)
    monkeypatch.setattr(growth_schedule, "run_powershell", FakeQuery(_ABSENT))
    monkeypatch.setattr(growth_schedule, "compiled_exe_dir", lambda: _EXE.parent)
    monkeypatch.setattr(growth_schedule, "default_diagnostic_log_path", lambda: tmp_path / "d.log")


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


def test_cli_reconcile_task_unregisters_when_growth_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    _wire_cli(tmp_path, monkeypatch, fake)
    config = tmp_path / "config.toml"
    config.write_text("[growth]\nenabled = false\n", encoding="utf-8")

    assert cli.main(["growth", "--config", str(config), "reconcile-task"]) == 0

    assert [c[0] for c in fake.calls] == ["/delete"]


def test_cli_reconcile_task_registration_error_exits_nonzero_with_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _wire_cli(tmp_path, monkeypatch, FakeSchtasks(SchtasksOutcome(1, "ERROR: Access is denied.")))
    config = tmp_path / "config.toml"
    config.write_text("[growth]\nenabled = true\n", encoding="utf-8")

    assert cli.main(["growth", "--config", str(config), "reconcile-task"]) == 1

    err = capsys.readouterr().err
    assert "could not update the snapshot task" in err and "Access is denied" in err


# --- installer text ------------------------------------------------------------------------------


def _iss_run_entries() -> list[str]:
    text = _ISS.read_text(encoding="utf-8")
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
    text = _ISS.read_text(encoding="utf-8")
    proc = re.search(r"procedure UnregisterGrowthTask\(\);.*?^end;", text, re.MULTILINE | re.DOTALL)
    assert proc is not None, "UnregisterGrowthTask missing from packaging/reclaim.iss"
    body = proc.group(0)
    name_expr = re.search(
        r"TaskName := '([^']*)' \+ ExpandConstant\('\{username\}'\) \+ '([^']*)';", body
    )
    assert name_expr is not None
    assert name_expr.group(1) + "{user}" + name_expr.group(2) == growth_schedule.task_name("{user}")
    assert "GetRegisteredTaskCommandPath(TaskName)" in body
    assert "CurrentOwnerPath = ThisExePath" in body
    assert "'/delete /tn \"' + TaskName + '\" /f'" in body
    assert "ResultCode <>" not in body
    uninstall_step = re.search(
        r"procedure CurUninstallStepChanged.*?^end;", text, re.MULTILINE | re.DOTALL
    )
    assert uninstall_step is not None
    assert "UnregisterGrowthTask();" in uninstall_step.group(0)
