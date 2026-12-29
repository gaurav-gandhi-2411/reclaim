"""Unit tests for packaging/detached_job.py's decision helpers: the start gate, the low-RAM abort,
disk floors, and what an abort may delete. The scheduled-task launch and the reaper-survival
behaviour are proven on the real machine (packaging/DETACHED_JOBS.md, "Proof")."""

from __future__ import annotations

import datetime as dt
import functools
import importlib.util
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "packaging" / "detached_job.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("detached_job", _SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["detached_job"] = mod
    spec.loader.exec_module(mod)
    return mod


dj = _load()
_REAL_NOTIFY = dj.notify  # the autouse fixture swaps it for a recorder; one test checks the real
TOASTS: list[tuple[str, str]] = []


@pytest.fixture(autouse=True)
def _no_real_tasks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may register a real scheduled task or write to the real jobs dir, even when the
    guard under test is broken: a mutant that dropped the 8 GB check once let the launch-refusal
    test register and run a real ReclaimJob-x from the real D:\\reclaim-build\\jobs."""
    monkeypatch.setattr(dj, "JOBS_ROOT", tmp_path / "jobs")
    monkeypatch.setattr(dj, "CLEANUP_ROOT", tmp_path)
    # Nor may it keep failure evidence in the real D:\reclaim-build\failed or show a real toast.
    monkeypatch.setattr(dj, "FAILED_ROOT", tmp_path / "failed")
    TOASTS.clear()
    monkeypatch.setattr(dj, "notify", lambda title, body: TOASTS.append((title, body)) or "ok")
    real_run = dj.subprocess.run

    def guarded(cmd: list[str], *a: object, **k: object) -> object:
        if cmd and cmd[0] in (dj.SCHTASKS, dj.POWERSHELL):
            pytest.fail(f"a test reached the real {cmd[0]}: {cmd}")
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(dj.subprocess, "run", guarded)
    # A test run started from Git Bash must not trip launch's Git Bash refusal by accident.
    for var in ("MSYSTEM", "MSYS_NO_PATHCONV", "MSYS2_ARG_CONV_EXCL"):
        monkeypatch.delenv(var, raising=False)


def test_parse_disk_floors() -> None:
    assert dj.parse_disk_floors(["c:=20", "D:=50.5"]) == {"C:": 20.0, "D:": 50.5}


@pytest.mark.parametrize("bad", ["C20", "C:", "CC:=1", "1:=5", "C:=-1", "C:=x"])
def test_parse_disk_floors_rejects_malformed(bad: str) -> None:
    with pytest.raises(ValueError):
        dj.parse_disk_floors([bad])


def test_disk_breaches_counts_unreadable_drive_as_breach() -> None:
    floors = {"C:": 20.0, "D:": 50.0}
    assert dj.disk_breaches({"C:": 20.0, "D:": 51.0}, floors) == []
    assert dj.disk_breaches({"C:": 19.9, "D:": 51.0}, floors) == ["C:"]
    assert dj.disk_breaches({"C:": 30.0}, floors) == ["D:"]


def test_start_gate_needs_three_consecutive_good_samples() -> None:
    ok = 0
    for ram in (9, 9, 7.9, 8, 8):
        ok = dj.start_gate_step(ok, ram, 8.0, True)
    assert ok == 2
    assert dj.start_gate_step(ok, 8.0, 8.0, True) == 3
    assert dj.start_gate_step(2, 30.0, 8.0, False) == 0


def test_low_ram_resets_on_a_good_sample() -> None:
    low = 0
    for ram in (1.5, 3.0, 1.5):
        low = dj.low_ram_step(low, ram, 2.0)
    assert low == 1
    assert dj.low_ram_step(low, 1.9, 2.0) == 2


def test_plan_cleanup_deletes_only_new_entries(tmp_path: Path) -> None:
    root = tmp_path / "root"
    out = root / "build"
    out.mkdir(parents=True)
    (out / "old.txt").write_text("keep")
    (out / "old_dir").mkdir()
    before = {"old.txt", "old_dir"}
    (out / "new.bin").write_bytes(b"x")
    (out / "new_dir").mkdir()
    (out / "new_dir" / "f").write_text("y")
    delete, notes = dj.plan_cleanup(out, before, root)
    assert sorted(p.name for p in delete) == ["new.bin", "new_dir"]
    assert notes == []


def test_plan_cleanup_refuses_outside_or_equal_to_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / "x").write_text("x")
    assert dj.plan_cleanup(other, set(), root)[0] == []
    assert "REFUSED" in dj.plan_cleanup(other, set(), root)[1][0]
    (root / "y").write_text("y")
    assert dj.plan_cleanup(root, set(), root)[0] == []


def _junction(link: Path, target: Path) -> None:
    subprocess.run(  # noqa: S603 -- fixed command, test paths only
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],  # noqa: S607
        check=True,
        capture_output=True,
    )


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows-only")
def test_plan_cleanup_never_deletes_through_a_junction(tmp_path: Path) -> None:
    root = tmp_path / "root"
    out = root / "build"
    out.mkdir(parents=True)
    target = tmp_path / "precious"
    target.mkdir()
    (target / "only_copy.txt").write_text("data")
    partial = out / "partial"
    partial.mkdir()
    _junction(partial / "link", target)
    _junction(out / "toplink", target)
    delete, notes = dj.plan_cleanup(out, set(), root)
    assert delete == []
    assert len(notes) == 2 and all("REFUSED" in n for n in notes)


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows-only")
def test_cleanup_dir_reached_through_a_junction_is_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "f").write_text("f")
    _junction(root / "via", elsewhere)
    assert not dj.is_under(root / "via", root)
    assert dj.plan_cleanup(root / "via", set(), root)[0] == []


def test_holds_reparse_point_false_for_plain_tree(tmp_path: Path) -> None:
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "b" / "f").write_text("f")
    assert dj.holds_reparse_point(tmp_path / "a") is False
    assert dj.holds_reparse_point(tmp_path / "missing") is True


_OK = ["--no-watch", "--expect-line", "ok"]


def test_launch_refuses_a_start_floor_below_8_gb(capsys: pytest.CaptureFixture[str]) -> None:
    rc = dj.main(
        ["launch", "--name", "x", *_OK, "--start-ram-gb", "7.9", "--", "cmd", "/c", "exit"]
    )
    assert rc == 2
    assert "8 GB build floor" in capsys.readouterr().err


def test_launch_refuses_cleanup_outside_the_build_root(capsys: pytest.CaptureFixture[str]) -> None:
    rc = dj.main(
        ["launch", "--name", "x", *_OK, "--cleanup", r"C:\Users", "--", "cmd", "/c", "exit"]
    )
    assert rc == 2
    assert "must be strictly inside" in capsys.readouterr().err


def test_launch_refuses_a_job_with_no_success_check(capsys: pytest.CaptureFixture[str]) -> None:
    assert dj.main(["launch", "--name", "x", "--", "cmd", "/c", "exit"]) == 2
    assert "declare a success check" in capsys.readouterr().err
    assert not (dj.JOBS_ROOT / "x").exists()


@pytest.mark.parametrize(
    "args",
    [
        ["cmd.exe", "C:/", "build.cmd"],  # /c
        ["python", "C:/Users/me/AppData/Local/Temp/x.py"],  # /tmp/x.py
        ["tool", "--out=D:/out"],  # --out=/d/out
        ["gcc", "-IC:/x"],  # -I/c/x
    ],
)
def test_launch_refuses_a_command_git_bash_rewrote(
    args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert dj.main(["launch", "--name", "x", *_OK, "--", *args]) == 2
    assert "Git Bash path conversion" in capsys.readouterr().err
    assert not (dj.JOBS_ROOT / "x").exists()


def test_mangled_args_leaves_windows_paths_and_switches_alone() -> None:
    ok = ["cmd.exe", "/c", r"D:\b\x.cmd", "/VERYSILENT", r"/LOG=D:\l.log", "http://h/x", "a:b"]
    assert dj.mangled_args(ok) == []


# Arguments that each break a naive command-line round trip: spaces, quotes, a trailing
# backslash, cmd metacharacters, %VAR%, a switch that Git Bash would rewrite, non-ASCII.
_TRICKY = ["/c", r"D:\a b\c.cmd", 'say "hi"', "trail\\", "a&b|c<d>e^f", "%PATH%", "", "ünï"]


def _fake_schtasks(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake(cmd: list[str], *_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(dj.subprocess, "run", fake)
    return calls


def test_the_stored_command_round_trips_exactly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """launch stores the argv it was given, byte for byte, and the runner hands that argv to
    the child unchanged: the child prints its own argv and it must equal what was launched."""
    calls = _fake_schtasks(monkeypatch)
    echo = "import json, sys; print('ARGV=' + json.dumps(sys.argv[1:]))"
    cmd = [sys.executable, "-c", echo, *_TRICKY]
    assert dj.main(["launch", "--name", "rt", "--cwd", str(tmp_path), *_OK, "--", *cmd]) == 0
    assert [c[1] for c in calls] == ["/Create", "/Run"]
    job_dir = dj.JOBS_ROOT / "rt"
    assert json.loads((job_dir / "spec.json").read_text(encoding="utf-8"))["command"] == cmd
    _readings(monkeypatch, [9.0])
    spec = json.loads((job_dir / "spec.json").read_text(encoding="utf-8"))
    spec["gate_seconds"], spec["expect_lines"] = 0.05, ["ARGV="]
    (job_dir / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    assert dj.Runner(job_dir, cleanup_root=tmp_path).run() == 0
    out = (job_dir / "output.log").read_text(encoding="utf-8")
    line = next(x for x in out.splitlines() if x.startswith("ARGV="))
    assert json.loads(line[len("ARGV=") :]) == _TRICKY


def _git_bash() -> Path | None:
    """Git for Windows' bash (not WSL's System32\\bash.exe, which is a different program)."""
    import shutil

    git = shutil.which("git")
    if not git:
        return None
    # git.exe sits in Git\cmd, Git\bin or Git\mingw64\bin; bash.exe in Git\bin or Git\usr\bin.
    for root in Path(git).resolve().parents[:3]:
        for cand in (root / "bin" / "bash.exe", root / "usr" / "bin" / "bash.exe"):
            if cand.exists() and "system32" not in str(cand).lower():
                return cand
    return None


_DRIVER = """
import json, subprocess, sys, types
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import detached_job as dj
root = Path(sys.argv[2])
dj.JOBS_ROOT, dj.CLEANUP_ROOT, dj.SCHTASKS = root / "jobs", root, str(root / "no-schtasks.exe")
dj.subprocess = types.SimpleNamespace(
    run=lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, "", ""))
argv = ["launch", "--name", "gb", "--no-watch", "--expect-line", "x", "--"]
raise SystemExit(dj.main(argv + sys.argv[3:]))
"""


@pytest.mark.skipif(_git_bash() is None, reason="needs Git for Windows' bash")
@pytest.mark.parametrize("no_conv", [True, False])
def test_a_launch_from_git_bash_round_trips_or_is_refused(tmp_path: Path, no_conv: bool) -> None:
    """Through a real Git Bash: with MSYS_NO_PATHCONV=1 the stored command is exactly what was
    typed; without it, bash turns /c into C:/ and launch refuses instead of storing that."""
    bash = _git_bash()
    assert bash is not None
    driver = tmp_path / "driver.py"
    driver.write_text(_DRIVER, encoding="utf-8")
    env = {
        k: v for k, v in os.environ.items() if k not in ("MSYS_NO_PATHCONV", "MSYS2_ARG_CONV_EXCL")
    }
    if no_conv:
        env["MSYS_NO_PATHCONV"] = "1"
    py, script_dir = sys.executable.replace("\\", "/"), str(_SCRIPT.parent)
    line = f"'{py}' '{driver}' '{script_dir}' '{tmp_path}' cmd.exe /c 'D:\\b\\x.cmd' /tmp/y"
    r = subprocess.run(  # noqa: S603 -- Git's own bash, a script the test wrote
        [str(bash), "-c", line], capture_output=True, text=True, env=env, check=False
    )
    spec_path = tmp_path / "jobs" / "gb" / "spec.json"
    if no_conv:
        assert r.returncode == 0, r.stderr
        stored = json.loads(spec_path.read_text(encoding="utf-8"))["command"]
        assert stored == ["cmd.exe", "/c", r"D:\b\x.cmd", "/tmp/y"]
    else:
        assert r.returncode == 2 and "Git Bash with path conversion on" in r.stderr
        assert not spec_path.exists()


# ---- spec validation ----------------------------------------------------------------------------


def _spec(tmp_path: Path, **over: object) -> dict[str, object]:
    spec: dict[str, object] = {
        "name": "t",
        "command": [sys.executable, "-c", "pass"],
        "cwd": str(tmp_path),
        "start_ram_gb": 8.0,
        "abort_ram_gb": 2.0,
        "disk_floors": {"C:": 1.0},
        "cleanup": [],
        "wait_max_min": 1.0,
        "gate_seconds": 0.05,
        "sample_seconds": 0.1,
        "limit_hours": 1,
        "cancel": dj.CANCEL_CAPABILITY,  # as a launch by this version records it
    }
    spec.update(over)
    cleanup = spec["cleanup"]
    if "evidence" not in over and isinstance(cleanup, list) and cleanup:
        # A job with --cleanup must declare its logs; these jobs never write this one. It sits
        # OUTSIDE the cleanup dir, so its absence keeps the copy "complete" and the cleanup runs
        # as before (a missing declared path inside a cleanup dir would block it).
        spec["evidence"] = [str(tmp_path / "never_written.log")]
    return spec


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"start_ram_gb": float("nan")}, "finite"),
        ({"start_ram_gb": 7.99}, "8 GB build floor"),
        ({"abort_ram_gb": 0}, "abort_ram_gb"),
        ({"abort_ram_gb": 8.0}, "abort_ram_gb"),
        ({"sample_seconds": 0}, "above 0"),
        ({"limit_hours": 0}, "limit_hours"),
        ({"limit_hours": 1.5}, "limit_hours"),
        ({"limit_hours": True}, "finite"),
        ({"abort_ram_gb": 0.4}, "abort_ram_gb"),
        ({"sample_seconds": 61}, "at most 60"),
        ({"gate_seconds": 1e6}, "at most 60"),
        ({"disk_floors": {"C:": "20"}}, "disk_floors"),
        ({"cwd": None}, "cwd"),
        ({"wait_max_min": 60}, "wait_max_min"),
        ({"command": []}, "command"),
        ({"command": "cmd /c x"}, "command"),
        ({"cleanup": ["relative\\out"]}, "absolute"),
    ],
)
def test_validate_spec_rejects(tmp_path: Path, over: dict[str, object], needle: str) -> None:
    errs = dj.validate_spec(_spec(tmp_path, **over), tmp_path / "jobs", tmp_path)
    assert any(needle in e for e in errs), errs


def test_validate_spec_accepts_the_floor_itself(tmp_path: Path) -> None:
    assert dj.validate_spec(_spec(tmp_path, start_ram_gb=8.0), tmp_path / "jobs", tmp_path) == []


def test_only_a_declared_soak_may_start_below_8_gb(tmp_path: Path) -> None:
    jobs = tmp_path / "jobs"
    soak = _spec(tmp_path, kind="soak", start_ram_gb=3.0)
    assert dj.validate_spec(soak, jobs, tmp_path) == []
    for over in ({"kind": "build"}, {}):  # explicit build, and an older spec with no kind
        spec = _spec(tmp_path, start_ram_gb=3.0, **over)
        assert any("8 GB build floor" in e for e in dj.validate_spec(spec, jobs, tmp_path))
    low = _spec(tmp_path, kind="soak", start_ram_gb=2.9, abort_ram_gb=2.0)
    assert any("3 GB soak floor" in e for e in dj.validate_spec(low, jobs, tmp_path))


@pytest.mark.parametrize("kind", ["Soak", "Verify", "test", "", None, 3, ["soak"], {"soak": 1}])
def test_an_unknown_kind_is_refused_not_treated_as_a_build(tmp_path: Path, kind: object) -> None:
    errs = dj.validate_spec(_spec(tmp_path, kind=kind), tmp_path / "jobs", tmp_path)
    assert any("kind must be one of" in e for e in errs), errs


def test_launch_records_the_kind_and_applies_its_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cmd = ["--start-ram-gb", "3", "--", "cmd", "/c", "exit"]
    assert dj.main(["launch", "--name", "x", *_OK, *cmd]) == 2
    assert "8 GB build floor" in capsys.readouterr().err
    seen: list[dict[str, object]] = []
    monkeypatch.setattr(dj, "validate_spec", lambda spec, *a: seen.append(spec) or ["stop"])
    dj.main(["launch", "--name", "x", "--kind", "soak", *_OK, *cmd])
    assert seen and seen[0]["kind"] == "soak" and seen[0]["start_ram_gb"] == 3.0


def test_cleanup_dir_may_not_be_the_root_or_hold_the_jobs_dir(tmp_path: Path) -> None:
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    assert dj.cleanup_dir_problems(tmp_path, jobs, tmp_path)
    assert dj.cleanup_dir_problems(jobs, jobs, tmp_path)
    assert dj.cleanup_dir_problems(jobs / "other_job", jobs, tmp_path)
    assert dj.cleanup_dir_problems(tmp_path / "build", jobs, tmp_path) == []
    # With the jobs dir outside the root, only the root-equality check refuses the root itself.
    root = tmp_path / "root"
    assert "strictly inside" in " ".join(dj.cleanup_dir_problems(root, jobs, root))


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows-only")
def test_cleanup_dir_that_is_a_junction_inside_the_root_is_refused(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    _junction(tmp_path / "alias", tmp_path / "real")
    problems = dj.cleanup_dir_problems(tmp_path / "alias", tmp_path / "jobs", tmp_path)
    assert problems and "junction" in problems[0]


def test_plan_cleanup_before_set_is_case_insensitive(tmp_path: Path) -> None:
    out = tmp_path / "build"
    out.mkdir()
    (out / "Keep.txt").write_text("k")
    (out / "other.TXT").write_text("o")
    assert dj.plan_cleanup(out, {"keep.txt", "OTHER.txt"}, tmp_path)[0] == []


def test_task_xml_is_well_formed_and_escapes(tmp_path: Path) -> None:
    import xml.etree.ElementTree as ET

    job_dir = tmp_path / 'a & "b" <c>'
    xml = dj.task_xml("n_1", r"C:\py\pythonw.exe", r"C:\x y\detached_job.py", job_dir, 3)
    root = ET.fromstring(xml.replace('encoding="UTF-16"', ""))  # noqa: S314 -- our own XML
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    args = root.find(".//t:Arguments", ns)
    assert args is not None and args.text == f'"C:\\x y\\detached_job.py" run "{job_dir}"'
    assert root.findtext(".//t:ExecutionTimeLimit", namespaces=ns) == "PT3H"


# ---- the runner, with a real child and faked RAM/disk readings ---------------------------------


def _runner(tmp_path: Path, **over: object) -> object:
    job_dir = tmp_path / "jobs" / "t"
    job_dir.mkdir(parents=True)
    (job_dir / "spec.json").write_text(json.dumps(_spec(tmp_path, **over)), encoding="utf-8")
    return dj.Runner(job_dir, cleanup_root=tmp_path)


def _readings(monkeypatch: pytest.MonkeyPatch, ram: list[float], disk: float = 100.0) -> None:
    """free_ram_gb returns ram[i] on call i, then the last value forever."""
    it = iter(ram)
    last = [ram[-1]]

    def fake_ram() -> float:
        last[0] = next(it, last[0])
        return last[0]

    monkeypatch.setattr(dj, "free_ram_gb", fake_ram)
    monkeypatch.setattr(dj, "disk_free_gb", lambda _drive: disk)


def _status(tmp_path: Path) -> dict[str, object]:
    path = tmp_path / "jobs" / "t" / "status.json"
    return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def _log(tmp_path: Path) -> str:
    return (tmp_path / "jobs" / "t" / "runner.log").read_text(encoding="utf-8")


def _diag(tmp_path: Path, tail: int = 40) -> str:
    """status.json and the runner-log tail, as an assertion message (evaluated only on failure).
    CI once failed `r.run() == 0` with nothing to say why; this makes the next one explain itself.
    Never raises: a missing file is itself part of the diagnosis."""
    job_dir = tmp_path / "jobs" / "t"
    parts = []
    for name in ("status.json", "runner.log"):
        try:
            text = (job_dir / name).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            text = f"<unreadable: {e}>"
        if name == "runner.log":
            text = "\n".join(text.splitlines()[-tail:])
        parts.append(f"--- {name} ---\n{text}")
    return "\n".join(parts)


def test_diag_shows_status_and_log_tail_and_survives_missing_files(tmp_path: Path) -> None:
    assert "<unreadable" in _diag(tmp_path)
    job_dir = tmp_path / "jobs" / "t"
    job_dir.mkdir(parents=True)
    (job_dir / "status.json").write_text('{"state": "aborted"}', encoding="utf-8")
    (job_dir / "runner.log").write_text("\n".join(f"line{i}" for i in range(100)), encoding="utf-8")
    text = _diag(tmp_path, tail=3)
    assert '"state": "aborted"' in text and "line99" in text and "line96" not in text


def test_runner_done_and_output_captured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _readings(monkeypatch, [9.0])
    r = _runner(
        tmp_path,
        command=[sys.executable, "-c", "print('hello from job')"],
        expect_lines=["hello from job"],
    )
    assert r.run() == 0, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "done"
    assert "hello from job" in (tmp_path / "jobs" / "t" / "output.log").read_text()
    assert _log(tmp_path).rstrip().splitlines()[-1].endswith("END state=done rc=0 reason=-")


def test_rc_0_with_no_success_check_is_suspect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The build-12 try-1 shape: `cmd C:/` exited 0 having built nothing (a spec written before
    success checks existed, or hand-edited to drop them)."""
    _readings(monkeypatch, [9.0])
    r = _runner(tmp_path, command=[sys.executable, "-c", "pass"])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    st = _status(tmp_path)
    assert (st["state"], st["rc"], st["reason"]) == ("suspect", 0, "no success check declared")
    assert "END state=suspect rc=0" in _log(tmp_path)
    assert dj.main(["status", "t"]) == 1
    assert '"suspect"' in capsys.readouterr().out


def test_rc_0_without_the_expected_line_is_suspect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    r = _runner(
        tmp_path, command=[sys.executable, "-c", "print('half done')"], expect_lines=["==> DONE."]
    )
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "suspect"
    assert "expected line not in output: '==> DONE.'" in _log(tmp_path)


def test_an_expected_file_older_than_the_job_is_suspect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stale installer from an earlier build must not pass for this build's output."""
    _readings(monkeypatch, [9.0])
    old = tmp_path / "reclaim-setup.exe"
    old.write_bytes(b"old build")
    os.utime(old, (1_700_000_000, 1_700_000_000))
    missing = tmp_path / "never-written.exe"
    r = _runner(
        tmp_path, command=[sys.executable, "-c", "pass"], expect_files=[str(old), str(missing)]
    )
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    st = _status(tmp_path)
    assert st["state"] == "suspect" and st["artifacts"] == []
    assert "unchanged since the job started" in str(st["reason"])
    assert "missing" in str(st["reason"])


@pytest.mark.parametrize("age_s", [0.0, 1.5, -3600.0])  # just written, inside the slack, future
def test_a_recent_file_the_job_did_not_touch_is_suspect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, age_s: float
) -> None:
    """Freshness alone is not proof (verifier finding on #223): a file written a moment before
    the job, or future-dated, passed a bare `mtime >= start - 2 s` check."""
    import time

    _readings(monkeypatch, [9.0])
    f = tmp_path / "reclaim-setup.exe"
    f.write_bytes(b"not this job's")
    os.utime(f, (time.time() - age_s, time.time() - age_s))
    r = _runner(tmp_path, command=[sys.executable, "-c", "pass"], expect_files=[str(f)])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "suspect"


def test_a_copied_in_file_keeping_an_old_mtime_is_suspect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job that only copies an old installer into place (copy2 keeps its mtime) built nothing."""
    _readings(monkeypatch, [9.0])
    old, dest = tmp_path / "old.exe", tmp_path / "out" / "reclaim-setup.exe"
    old.write_bytes(b"old build")
    os.utime(old, (1_700_000_000, 1_700_000_000))
    dest.parent.mkdir()
    job = f"import shutil; shutil.copy2(r'{old}', r'{dest}')"
    r = _runner(tmp_path, command=[sys.executable, "-c", job], expect_files=[str(dest)])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert "mtime is outside the job's run" in str(_status(tmp_path)["reason"])


@pytest.mark.parametrize(
    ("env", "on"),
    [
        ({}, False),
        ({"MSYSTEM": "MINGW64"}, True),
        ({"MSYSTEM": "MINGW64", "MSYS_NO_PATHCONV": "1"}, False),
        ({"MSYSTEM": "MINGW64", "MSYS2_ARG_CONV_EXCL": "*"}, False),
        ({"MSYSTEM": "MINGW64", "MSYS2_ARG_CONV_EXCL": "--foo"}, True),
    ],
)
def test_git_bash_conversion_on(env: dict[str, str], on: bool) -> None:
    assert dj.git_bash_conversion_on(env) is on


def test_launch_from_git_bash_with_conversion_on_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Conversion also makes shapes no pattern can tell from real Windows values
    (/c/a:/c/b -> C:\\a;C:\\b), so the environment, not the argv, decides."""
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    assert dj.main(["launch", "--name", "x", *_OK, "--", "tool", r"C:\a;C:\b"]) == 2
    assert "Git Bash with path conversion on" in capsys.readouterr().err
    assert not (dj.JOBS_ROOT / "x").exists()


def test_a_fresh_expected_file_is_done_and_its_sha_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    _readings(monkeypatch, [9.0])
    out = tmp_path / "dist" / "reclaim-setup.exe"
    out.parent.mkdir()
    job = f"open(r'{out}', 'wb').write(b'new build'); print('==> DONE.')"
    r = _runner(
        tmp_path,
        command=[sys.executable, "-c", job],
        expect_files=[str(out)],
        expect_lines=["==> DONE."],
    )
    assert r.run() == 0, _diag(tmp_path)  # type: ignore[attr-defined]
    st = _status(tmp_path)
    assert st["state"] == "done"
    [art] = st["artifacts"]  # type: ignore[misc]
    assert art["sha256"] == hashlib.sha256(b"new build").hexdigest() and art["bytes"] == 9
    assert f"artifact {out} bytes=9" in _log(tmp_path)


def _slow_assign(monkeypatch: pytest.MonkeyPatch, seconds: object) -> list[int]:
    """Delay the Job Object assignment (a loaded runner thread reaching it late); `seconds` is
    a float or a callable giving one per call. Returns the job handles made, for the test."""
    real = dj._job_for
    jobs: list[int] = []

    def late(handle: int) -> int | None:
        time.sleep(seconds() if callable(seconds) else seconds)  # type: ignore[operator]
        job = real(handle)
        if job:
            jobs.append(job)
        return job

    monkeypatch.setattr(dj, "_job_for", late)
    return jobs


def test_a_slow_assignment_cannot_abort_a_short_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mechanism of the CI flake (main run 50595146926): the child used to run from the moment
    of Popen, finished before the runner assigned it to a Job Object, Windows refused the
    assignment of an ended process, and the run aborted. The child now starts suspended, so it
    cannot end before it is contained, however late the assignment."""
    _readings(monkeypatch, [9.0])
    _slow_assign(monkeypatch, 1.5)
    out = tmp_path / "dist" / "reclaim-setup.exe"
    out.parent.mkdir()
    job = f"open(r'{out}', 'wb').write(b'new build'); print('==> DONE.')"
    r = _runner(
        tmp_path,
        command=[sys.executable, "-c", job],
        expect_files=[str(out)],
        expect_lines=["==> DONE."],
    )
    assert r.run() == 0, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "done"


def test_a_slow_assignment_keeps_the_freshness_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An expected file the job did not write is never accepted, whatever the timing."""
    _readings(monkeypatch, [9.0])
    _slow_assign(monkeypatch, 0.5)
    out = tmp_path / "dist" / "reclaim-setup.exe"
    out.parent.mkdir()
    out.write_bytes(b"old build")
    r = _runner(
        tmp_path,
        command=[sys.executable, "-c", "print('==> DONE.')"],
        expect_files=[str(out)],
        expect_lines=["==> DONE."],
    )
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    st = _status(tmp_path)
    assert st["state"] == "suspect" and "unchanged since the job started" in str(st["reason"])


def test_a_slow_assignment_still_reports_a_nonzero_rc_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    _slow_assign(monkeypatch, 0.5)
    job = "print('==> DONE.'); raise SystemExit(4)"
    r = _runner(tmp_path, command=[sys.executable, "-c", job], expect_lines=["==> DONE."])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert (_status(tmp_path)["state"], _status(tmp_path)["rc"]) == ("failed", 4)


def _pid_alive(pid: int) -> bool:
    return dj.pid_alive(pid) is True


def test_a_detached_grandchild_of_a_fast_child_is_contained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A child that spawns a detached grandchild and exits at once must leave the grandchild
    inside the Job Object (it ends with the job), never loose. Started suspended, the child
    spawns nothing before it is contained."""
    _readings(monkeypatch, [9.0])
    jobs = _slow_assign(monkeypatch, 0.3)
    pid_file = tmp_path / "grandchild.pid"
    child = (
        "import subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],\n"
        "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n"
        "    creationflags=0x00000008 | 0x00000200)\n"  # DETACHED_PROCESS | NEW_PROCESS_GROUP
        f"open(r'{pid_file}', 'w').write(str(p.pid))\n"
        "print('==> DONE.')\n"
    )
    r = _runner(tmp_path, command=[sys.executable, "-c", child], expect_lines=["==> DONE."])
    grandchild = 0
    try:
        assert r.run() == 0, _diag(tmp_path)  # type: ignore[attr-defined]
        grandchild = int(pid_file.read_text(encoding="utf-8"))
        assert _pid_alive(grandchild)
        [job] = jobs
        k32 = dj.ctypes.windll.kernel32
        k32.OpenProcess.restype = dj.ctypes.c_void_p
        h = k32.OpenProcess(0x1000, False, grandchild)  # PROCESS_QUERY_LIMITED_INFORMATION
        assert h
        inside = dj.ctypes.c_int(0)
        try:
            assert k32.IsProcessInJob(
                dj.ctypes.c_void_p(h), dj.ctypes.c_void_p(job), dj.ctypes.byref(inside)
            )
        finally:
            k32.CloseHandle(dj.ctypes.c_void_p(h))
        assert inside.value, "the grandchild escaped the Job Object"
        k32.TerminateJobObject(dj.ctypes.c_void_p(job), 1)  # what closing the job does
        deadline = time.monotonic() + 15
        while _pid_alive(grandchild) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not _pid_alive(grandchild)
    finally:
        if not grandchild and pid_file.exists():
            grandchild = int(pid_file.read_text(encoding="utf-8"))
        if grandchild and _pid_alive(grandchild):  # only the process this test started, by PID
            subprocess.run(  # noqa: S603
                [dj.TASKKILL, "/PID", str(grandchild), "/F"], capture_output=True, check=False
            )


def test_the_suspended_child_is_killed_when_it_cannot_be_contained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No Job Object: the child has run nothing (it is suspended); it is killed, not resumed."""
    _readings(monkeypatch, [9.0])
    marker = tmp_path / "ran"
    monkeypatch.setattr(dj, "_job_for", lambda _handle: None)
    r = _runner(tmp_path, command=[sys.executable, "-c", f"open(r'{marker}', 'w').close()"])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    time.sleep(0.5)
    assert not marker.exists()
    assert "Job Object" in str(_status(tmp_path)["reason"])
    # The abort path alone ends it (no separate kill before it): it confirmed the child dead.
    assert "child tree ended" in _log(tmp_path)


class _FakeCall:
    """A kernel32 function stand-in: callable, and accepts `.restype` like a ctypes function."""

    def __init__(self, fn: Callable[..., object]) -> None:
        self.fn = fn
        self.restype: object = None

    def __call__(self, *a: object) -> object:
        return self.fn(*a)


class _CountingK32:
    """kernel32 stand-in for resume_threads: the real snapshot, fake thread handles. Records every
    CloseHandle. ResumeThread returns `previous[n]` for its n-th call (default 1, the documented
    previous suspend count of a thread that was suspended once)."""

    def __init__(self, previous: dict[int, int] | None = None, default: int = 1) -> None:
        self.real = dj.ctypes.WinDLL("kernel32")  # its own instance: restypes stay in this test
        self.real.CreateToolhelp32Snapshot.restype = dj.ctypes.c_void_p
        self.closed: list[int] = []
        self.opened: list[int] = []
        self.snap: int | None = None
        self.resume_calls = 0
        self.previous = previous or {}
        self.default = default
        self.CreateToolhelp32Snapshot = _FakeCall(self._snapshot)
        self.OpenThread = _FakeCall(self._open)
        self.ResumeThread = _FakeCall(self._resume)
        self.CloseHandle = _FakeCall(self._close)
        self.Thread32First = self.real.Thread32First
        self.Thread32Next = self.real.Thread32Next

    def _snapshot(self, *a: object) -> int | None:
        self.snap = self.real.CreateToolhelp32Snapshot(*a)
        return self.snap

    def _open(self, _access: int, _inherit: bool, _tid: int) -> int:
        self.opened.append(0x10000 + len(self.opened))
        return self.opened[-1]

    def _resume(self, _h: object) -> int:
        self.resume_calls += 1
        return self.previous.get(self.resume_calls, self.default)

    def _close(self, h: object) -> int:
        handle = int(h.value)  # type: ignore[attr-defined]
        self.closed.append(handle)
        return int(self.real.CloseHandle(h)) if handle == self.snap else 1


# pytest's own process: it always has several threads; the stand-in never touches them.
_SELF_THREADS = 2


def test_resume_threads_closes_every_handle_it_opens() -> None:
    k = _CountingK32()
    assert dj.resume_threads(os.getpid(), k) is True
    assert len(k.opened) >= _SELF_THREADS
    assert sorted(h for h in k.closed if h != k.snap) == sorted(k.opened)  # every thread handle
    assert k.snap in k.closed and len(k.closed) == len(k.opened) + 1  # and the snapshot, once


@pytest.mark.parametrize(
    ("previous", "default"),
    [({2: 0xFFFFFFFF}, 1), ({2: 2}, 1), ({}, 0)],
    ids=["one refused", "one still suspended", "none was suspended"],
)
def test_resume_threads_is_false_without_proof_that_the_child_runs(
    previous: dict[int, int], default: int
) -> None:
    k = _CountingK32(previous, default)
    assert dj.resume_threads(os.getpid(), k) is False
    assert k.resume_calls >= _SELF_THREADS  # it kept going: the others were resumed
    assert len(k.closed) == len(k.opened) + 1  # and nothing leaked on the failure path


def test_resume_threads_really_starts_a_suspended_child_once(tmp_path: Path) -> None:
    """The real API: a suspended child has written nothing, runs after the resume, and a second
    call on a running process reports False (nothing was suspended)."""
    marker = tmp_path / "ran"
    code = f"open(r'{marker}', 'w').close(); import time; time.sleep(60)"
    child = subprocess.Popen(  # noqa: S603 -- this interpreter, a literal program
        [sys.executable, "-c", code],
        stdin=subprocess.DEVNULL,
        creationflags=dj._CREATE_SUSPENDED,
    )
    try:
        time.sleep(0.5)
        assert not marker.exists()
        assert dj.resume_threads(child.pid) is True
        deadline = time.monotonic() + 60
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert marker.exists()
        assert dj.resume_threads(child.pid) is False
    finally:  # only the tree this test started (a venv python has a child of its own), by PID
        subprocess.run(  # noqa: S603
            [dj.TASKKILL, "/PID", str(child.pid), "/T", "/F"], capture_output=True, check=False
        )
        child.wait(timeout=30)


def test_a_failed_resume_aborts_and_kills_the_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    marker = tmp_path / "ran"
    monkeypatch.setattr(dj, "resume_threads", lambda _pid: False)
    r = _runner(tmp_path, command=[sys.executable, "-c", f"open(r'{marker}', 'w').close()"])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    time.sleep(0.5)
    assert not marker.exists()
    assert "could not resume" in str(_status(tmp_path)["reason"])


def test_the_delay_before_assignment_never_aborts_a_trivial_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stress: a random 0-60 ms delay before assignment, N runs (RECLAIM_JOB_STRESS, default 15;
    600 was used to check the fix) of a trivial child. Expected aborts: 0."""
    import random

    rng = random.Random(42)  # noqa: S311 -- timing jitter, not security
    _readings(monkeypatch, [9.0])
    _slow_assign(monkeypatch, lambda: rng.uniform(0.0, 0.06))
    aborted: list[str] = []
    for i in range(int(os.environ.get("RECLAIM_JOB_STRESS", "15"))):
        base = tmp_path / f"run{i}"
        base.mkdir()
        r = _runner(
            base, command=[sys.executable, "-c", "print('==> DONE.')"], expect_lines=["==> DONE."]
        )
        if r.run() != 0:  # type: ignore[attr-defined]
            aborted.append(_diag(base))
    assert not aborted, f"{len(aborted)} aborted; first:\n{aborted[0]}"


def test_a_failed_rc_is_failed_even_when_the_checks_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    job = "print('==> DONE.'); raise SystemExit(4)"
    r = _runner(tmp_path, command=[sys.executable, "-c", job], expect_lines=["==> DONE."])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert (_status(tmp_path)["state"], _status(tmp_path)["rc"]) == ("failed", 4)


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"expect_files": "x"}, "expect_files must be"),
        ({"expect_lines": [""]}, "expect_lines must be"),
        ({"expect_files": ["relative.exe"]}, "absolute"),
        ({"command": ["cmd.exe", "C:/", "x"]}, "Git Bash"),
        ({"cwd": "C:/Users/me"}, "Git Bash"),
        ({"expect_files": ["C:/Users/me/AppData/Local/Temp/x.exe"]}, "Git Bash"),  # /tmp/x.exe
    ],
)
def test_validate_spec_rejects_bad_checks_and_mangled_paths(
    tmp_path: Path, over: dict[str, object], needle: str
) -> None:
    errs = dj.validate_spec(_spec(tmp_path, **over), tmp_path / "jobs", tmp_path)
    assert any(needle in e for e in errs), errs


def test_runner_failed_keeps_rc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _readings(monkeypatch, [9.0])
    r = _runner(tmp_path, command=[sys.executable, "-c", "raise SystemExit(3)"])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert (_status(tmp_path)["state"], _status(tmp_path)["rc"]) == ("failed", 3)


def test_runner_gate_waits_then_gives_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _readings(monkeypatch, [9.0, 9.0, 7.9, 9.0, 9.0, 7.9])
    marker = tmp_path / "ran"
    r = _runner(
        tmp_path,
        wait_max_min=0.005,
        command=[sys.executable, "-c", f"open(r'{marker}', 'w').close()"],
    )
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "gave_up"
    assert not marker.exists()


# The job creates its cleanup dir (a cleanup dir may not exist before the job starts), writes
# partial output there, and starts a grandchild whose PID it records outside the cleanup dir.
_SLOW_JOB = (
    "import pathlib, subprocess, sys, time\n"
    "p = pathlib.Path(sys.argv[1]); p.mkdir(parents=True)\n"
    "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "pathlib.Path(sys.argv[2]).write_text(str(g.pid))\n"
    "time.sleep(60)\n"
)


def _abort_case(tmp_path: Path) -> tuple[Path, Path, Path, list[str]]:
    out = tmp_path / "build"
    new = out / "partial"
    gpid = tmp_path / "grandchild.pid"
    return out, new, gpid, [sys.executable, "-c", _SLOW_JOB, str(new), str(gpid)]


def _wait_for(path: Path) -> None:
    import time

    for _ in range(200):
        if path.exists() and path.stat().st_size:
            return
        time.sleep(0.05)


def _alive(pid: int) -> bool:
    out = subprocess.run(  # noqa: S603 -- fixed system binary, a PID the test recorded
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return str(pid) in out


def test_runner_aborts_on_low_ram_ends_the_tree_and_cleans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, new, gpid, cmd = _abort_case(tmp_path)
    ram = [9.0, 9.0, 9.0]

    def fake_ram() -> float:
        if ram:
            return ram.pop(0)
        _wait_for(gpid)  # abort only once the job has written output and started a grandchild
        return 1.0

    monkeypatch.setattr(dj, "free_ram_gb", fake_ram)
    monkeypatch.setattr(dj, "disk_free_gb", lambda _drive: 100.0)
    r = _runner(tmp_path, command=cmd, cleanup=[str(out)])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    st = _status(tmp_path)
    assert st["state"] == "aborted" and "free RAM" in str(st["reason"])
    assert out.is_dir() and not new.exists()
    assert not _alive(int(gpid.read_text()))
    assert "child tree ended" in _log(tmp_path)


def test_runner_aborts_on_a_disk_floor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out, new, gpid, cmd = _abort_case(tmp_path)
    monkeypatch.setattr(dj, "free_ram_gb", lambda: 9.0)
    calls = [0]

    def fake_disk(_drive: str) -> float:
        calls[0] += 1
        if calls[0] <= 3:
            return 100.0
        _wait_for(gpid)
        return 0.5

    monkeypatch.setattr(dj, "disk_free_gb", fake_disk)
    r = _runner(tmp_path, command=cmd, cleanup=[str(out)])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert "disk floor" in str(_status(tmp_path)["reason"])
    assert not new.exists()


def test_watchdog_crash_still_kills_and_cleans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, new, gpid, cmd = _abort_case(tmp_path)
    _readings(monkeypatch, [9.0])

    def broken(*_a: object) -> int:
        _wait_for(gpid)
        raise RuntimeError("sampler broke")

    monkeypatch.setattr(dj, "low_ram_step", broken)
    r = _runner(tmp_path, command=cmd, cleanup=[str(out)])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    st = _status(tmp_path)
    assert st["state"] == "aborted" and "watchdog failed" in str(st["reason"])
    assert not new.exists()
    assert "END state=aborted" in _log(tmp_path)


def test_two_low_samples_abort_even_if_ram_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0, 9.0, 9.0, 1.0, 1.0, 9.0])
    r = _runner(tmp_path, command=[sys.executable, "-c", "import time; time.sleep(5)"])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "aborted"


def test_ram_exactly_at_the_abort_floor_does_not_abort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0, 9.0, 9.0, 2.0])
    r = _runner(
        tmp_path,
        command=[sys.executable, "-c", "import time; time.sleep(0.6); print('slept')"],
        expect_lines=["slept"],
    )
    assert r.run() == 0, _diag(tmp_path)  # type: ignore[attr-defined]


def test_cleanup_is_skipped_when_the_kill_is_not_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, new, gpid, cmd = _abort_case(tmp_path)
    ram = [9.0, 9.0, 9.0]

    def fake_ram() -> float:
        if ram:
            return ram.pop(0)
        _wait_for(gpid)
        return 1.0

    monkeypatch.setattr(dj, "free_ram_gb", fake_ram)
    monkeypatch.setattr(dj, "disk_free_gb", lambda _drive: 100.0)
    real_kill = dj.Runner.kill

    def unconfirmed(self: object, child: object, job: object) -> bool:
        real_kill(self, child, job)  # really end it, but report it as unconfirmed
        return False

    monkeypatch.setattr(dj.Runner, "kill", unconfirmed)
    r = _runner(tmp_path, command=cmd, cleanup=[str(out)])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert new.exists()
    assert "cleanup SKIPPED" in _log(tmp_path)


def test_no_job_object_means_no_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _readings(monkeypatch, [9.0])
    monkeypatch.setattr(dj, "_job_for", lambda _handle: None)
    r = _runner(tmp_path, command=[sys.executable, "-c", "import time; time.sleep(30)"])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    st = _status(tmp_path)
    assert st["state"] == "aborted" and "Job Object" in str(st["reason"])


def test_kill_reports_an_unconfirmed_kill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Stubborn:
        pid = 0
        returncode = None

        def wait(self, timeout: float) -> int:
            raise subprocess.TimeoutExpired("x", timeout)

    monkeypatch.setattr(dj.subprocess, "run", lambda *_a, **_k: None)  # no real taskkill
    r = _runner(tmp_path)
    assert r.kill(Stubborn(), None) is False  # type: ignore[attr-defined]
    assert "still alive" in _log(tmp_path)


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows-only")
def test_abort_never_cleans_a_cleanup_dir_the_job_made_a_junction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    precious = tmp_path / "precious"  # inside the cleanup root, so only the re-check guards it
    precious.mkdir()
    (precious / "only_copy.txt").write_text("data")
    out = tmp_path / "build"
    flag = tmp_path / "linked"
    job = (
        "import pathlib, subprocess, sys, time\n"
        f"subprocess.run(['cmd', '/c', 'mklink', '/J', r'{out}', r'{precious}'], check=True)\n"
        f"pathlib.Path(r'{flag}').write_text('1')\n"
        "time.sleep(60)\n"
    )
    ram = [9.0, 9.0, 9.0]

    def fake_ram() -> float:
        if ram:
            return ram.pop(0)
        _wait_for(flag)
        return 1.0

    monkeypatch.setattr(dj, "free_ram_gb", fake_ram)
    monkeypatch.setattr(dj, "disk_free_gb", lambda _drive: 100.0)
    r = _runner(tmp_path, command=[sys.executable, "-c", job], cleanup=[str(out)])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert (precious / "only_copy.txt").read_text() == "data"
    assert "REFUSED cleanup" in _log(tmp_path)


def test_a_cleanup_dir_that_already_exists_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    out = tmp_path / "shared"
    out.mkdir()
    marker = tmp_path / "ran"
    r = _runner(
        tmp_path,
        cleanup=[str(out)],
        command=[sys.executable, "-c", f"open(r'{marker}', 'w')"],
    )
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert "already exists" in str(_status(tmp_path)["reason"]) and not marker.exists()


@pytest.mark.parametrize("spec_text", ["[]", "{}", '{"cleanup": null}', "not json"])
def test_a_malformed_spec_ends_with_an_end_line(tmp_path: Path, spec_text: str) -> None:
    job_dir = tmp_path / "jobs" / "t"
    job_dir.mkdir(parents=True)
    (job_dir / "spec.json").write_text(spec_text, encoding="utf-8")
    assert dj.Runner(job_dir, cleanup_root=tmp_path).run() == 1
    assert "END state=error" in _log(tmp_path)


def test_a_malformed_cleanup_entry_is_an_error(tmp_path: Path) -> None:
    errs = dj.validate_spec(_spec(tmp_path, cleanup=[5]), tmp_path / "jobs", tmp_path)
    assert any("cleanup must be a list of strings" in e for e in errs)


def test_a_rerun_of_the_task_does_not_repeat_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    count = tmp_path / "count"
    r = _runner(
        tmp_path,
        command=[sys.executable, "-c", f"open(r'{count}', 'a').write('x')"],
        expect_files=[str(count)],
    )
    assert r.run() == 0, _diag(tmp_path)  # type: ignore[attr-defined]
    again = dj.Runner(tmp_path / "jobs" / "t", cleanup_root=tmp_path)
    assert again.run() == 1, _diag(tmp_path)
    assert count.read_text() == "x" and _status(tmp_path)["state"] == "done"


def test_save_outlasts_a_reader_holding_status_open(tmp_path: Path) -> None:
    import threading

    r = _runner(tmp_path)
    status = tmp_path / "jobs" / "t" / "status.json"
    status.write_text("{}")
    f = status.open()  # Windows denies replacing a file another handle has open
    threading.Timer(0.6, f.close).start()
    r.save(state="waiting")  # type: ignore[attr-defined]
    assert json.loads(status.read_text())["state"] == "waiting"


def test_runner_refuses_a_hand_edited_spec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _readings(monkeypatch, [9.0])
    marker = tmp_path / "ran"
    r = _runner(
        tmp_path, start_ram_gb=4.0, command=[sys.executable, "-c", f"open(r'{marker}','w')"]
    )
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "error" and not marker.exists()
    assert "END state=error" in _log(tmp_path)


def test_status_reports_a_runner_that_stopped_sampling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(dj, "JOBS_ROOT", tmp_path / "jobs")
    job = tmp_path / "jobs" / "t"
    job.mkdir(parents=True)
    (job / "spec.json").write_text(json.dumps(_spec(tmp_path)), encoding="utf-8")
    old = (dj._now() - dt.timedelta(minutes=10)).isoformat()
    (job / "status.json").write_text(json.dumps({"state": "running", "heartbeat": old}))
    assert dj.main(["status", "t"]) == 3
    assert '"stale"' in capsys.readouterr().out
    fresh = dj._now().isoformat()
    (job / "status.json").write_text(json.dumps({"state": "running", "heartbeat": fresh}))
    assert dj.main(["status", "t"]) == 2
    # gate_seconds 20: a runner may be silent up to 3 x 20 + 60 = 120 s before it is stale.
    (job / "spec.json").write_text(json.dumps(_spec(tmp_path, gate_seconds=20)), encoding="utf-8")
    quiet = (dj._now() - dt.timedelta(seconds=90)).isoformat()
    (job / "status.json").write_text(json.dumps({"state": "running", "heartbeat": quiet}))
    assert dj.main(["status", "t"]) == 2


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows-only")
def test_abort_never_cleans_through_an_ancestor_the_job_made_a_junction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Data-safety pass 3: the cleanup dir a\b is new at start; the job then turns a into a
    # junction to victim, so a\b resolves to victim\b, which holds files the job never made.
    victim = tmp_path / "victim"
    (victim / "b").mkdir(parents=True)
    (victim / "b" / "precious.txt").write_text("data")
    flag = tmp_path / "linked"
    ancestor = tmp_path / "a"
    job = (
        "import pathlib, subprocess, time\n"
        f"subprocess.run(['cmd', '/c', 'mklink', '/J', r'{ancestor}', r'{victim}'], check=True)\n"
        f"pathlib.Path(r'{flag}').write_text('1')\n"
        "time.sleep(60)\n"
    )
    ram = [9.0, 9.0, 9.0]

    def fake_ram() -> float:
        if ram:
            return ram.pop(0)
        _wait_for(flag)
        return 1.0

    monkeypatch.setattr(dj, "free_ram_gb", fake_ram)
    monkeypatch.setattr(dj, "disk_free_gb", lambda _drive: 100.0)
    r = _runner(tmp_path, command=[sys.executable, "-c", job], cleanup=[str(tmp_path / "a" / "b")])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert (victim / "b" / "precious.txt").read_text() == "data"
    assert "REFUSED cleanup" in _log(tmp_path)


def test_save_never_writes_through_a_link_left_at_the_tmp_name(tmp_path: Path) -> None:
    r = _runner(tmp_path)
    victim = tmp_path / "victim.txt"
    victim.write_text("DATA")
    os.link(victim, tmp_path / "jobs" / "t" / "status.json.tmp")
    r.save(state="waiting")  # type: ignore[attr-defined]
    assert victim.read_text() == "DATA"
    assert _status(tmp_path)["state"] == "waiting"


@pytest.mark.parametrize("cmd", ["status", "forget"])
def test_status_and_forget_refuse_a_name_that_is_a_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cmd: str
) -> None:
    monkeypatch.setattr(dj, "JOBS_ROOT", tmp_path / "jobs")
    monkeypatch.setattr(dj.subprocess, "run", lambda *_a, **_k: pytest.fail("ran schtasks"))
    assert dj.main([cmd, r"..\outside"]) == 2


# ---- orphaned jobs: a runner that died leaving a non-terminal status.json ----------------------


def _orphan_job(tmp_path: Path, **status: object) -> Path:
    """A job dir whose status says running, heartbeat 10 min old (stale), runner_pid 4242."""
    job = tmp_path / "jobs" / "t"
    job.mkdir(parents=True)
    (job / "spec.json").write_text(json.dumps(_spec(tmp_path)), encoding="utf-8")
    old = (dj._now() - dt.timedelta(minutes=10)).isoformat()
    st: dict[str, object] = {
        "name": "t",
        "state": "running",
        "heartbeat": old,
        "runner_pid": 4242,
        "child_pid": 77,
        "free_ram_gb": 5.5,
    }
    st.update(status)
    st = {k: v for k, v in st.items() if v is not None}  # a None override drops that key
    (job / "status.json").write_text(json.dumps(st), encoding="utf-8")
    (job / "runner.log").write_text("earlier line\n", encoding="utf-8")
    return job


class _Facts:
    """Injected answers for the two checks, and a spy on the task deletion."""

    def __init__(self, job: Path) -> None:
        self.job = job
        self.deleted: list[list[str]] = []
        self.state_at_delete: object = None

    def install(
        self, monkeypatch: pytest.MonkeyPatch, *, alive: bool | None, running: bool | None
    ) -> None:
        monkeypatch.setattr(dj, "pid_alive", lambda _pid: alive)
        monkeypatch.setattr(dj, "task_running", lambda _task: running)
        real = dj.subprocess.run

        def run(cmd: list[str], *a: object, **k: object) -> object:
            if cmd and cmd[0] == dj.SCHTASKS:
                assert cmd[1] == "/Delete", f"only /Delete may run, got {cmd}"
                self.deleted.append(cmd)
                self.state_at_delete = json.loads((self.job / "status.json").read_text())["state"]
                return subprocess.CompletedProcess(cmd, 0, "SUCCESS", "")
            return real(cmd, *a, **k)

        monkeypatch.setattr(dj.subprocess, "run", run)


def test_orphaned_job_status_says_orphaned_with_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    job = _orphan_job(tmp_path)
    _Facts(job).install(monkeypatch, alive=False, running=False)
    assert dj.main(["status", "t"]) == 4
    out = json.loads(capsys.readouterr().out)
    assert out["state"] == "orphaned" and "pid 4242 is not alive" in out["orphan_proof"]
    # status PROVED it, so it recorded it (state first); see the orphan-recording tests below
    assert json.loads((job / "status.json").read_text())["state"] == "orphaned"


def test_forget_records_the_orphan_before_deleting_the_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _orphan_job(tmp_path)
    facts = _Facts(job)
    facts.install(monkeypatch, alive=False, running=False)
    assert dj.main(["forget", "t"]) == 0
    assert facts.deleted == [[dj.SCHTASKS, "/Delete", "/TN", "ReclaimJob-t", "/F"]]
    assert facts.state_at_delete == "orphaned"  # terminal on disk BEFORE the delete ran
    st = json.loads((job / "status.json").read_text())
    assert st["state"] == "orphaned" and st["orphaned_from"] == "running"
    assert st["runner_pid"] == 4242 and st["child_pid"] == 77 and st["free_ram_gb"] == 5.5
    assert st["ended"] and "not alive" in st["reason"]
    log = (job / "runner.log").read_text()
    assert log.startswith("earlier line\n") and "END state=orphaned" in log
    assert (job / "spec.json").exists()  # logs and spec are never deleted
    assert dj.main(["status", "t"]) == 1  # now a recorded terminal state
    assert dj.main(["forget", "t"]) == 0  # and forgetting again needs no proof


@pytest.mark.parametrize(
    ("alive", "running", "needle"),
    [
        (True, False, "is alive"),
        (False, True, "is Running"),
        (None, False, "could not tell whether runner pid"),
        (False, None, "could not tell whether task"),
    ],
)
def test_forget_refuses_unless_every_check_proves_the_orphan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    alive: bool | None,
    running: bool | None,
    needle: str,
) -> None:
    job = _orphan_job(tmp_path)
    facts = _Facts(job)
    facts.install(monkeypatch, alive=alive, running=running)
    before = (job / "status.json").read_text()
    assert dj.main(["forget", "t"]) == 1
    assert needle in capsys.readouterr().err
    assert facts.deleted == [] and (job / "status.json").read_text() == before
    assert dj.main(["status", "t"]) == 3  # stale, not orphaned
    assert json.loads(capsys.readouterr().out)["state"] == "stale"


def test_forget_refuses_a_fresh_heartbeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job = _orphan_job(tmp_path, heartbeat=dj._now().isoformat())
    facts = _Facts(job)
    facts.install(monkeypatch, alive=False, running=False)
    assert dj.main(["forget", "t"]) == 1 and facts.deleted == []
    assert dj.main(["status", "t"]) == 2


@pytest.mark.parametrize("pid", [None, 0, -5, "4242", True, 1.5])
def test_forget_refuses_a_missing_or_bad_runner_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pid: object
) -> None:
    job = _orphan_job(tmp_path, runner_pid=pid)
    facts = _Facts(job)
    facts.install(monkeypatch, alive=False, running=False)
    assert dj.main(["forget", "t"]) == 1 and facts.deleted == []
    assert dj.main(["status", "t"]) == 3


@pytest.mark.parametrize("hb", [None, "garbage", "2026-10-31T18:23:00"])
def test_forget_refuses_an_unusable_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hb: str | None
) -> None:
    job = _orphan_job(tmp_path, heartbeat=hb)  # None drops the key; the last is timezone-naive
    facts = _Facts(job)
    facts.install(monkeypatch, alive=False, running=False)
    assert dj.main(["forget", "t"]) == 1 and facts.deleted == []


def test_forget_does_not_delete_when_the_terminal_state_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _orphan_job(tmp_path)
    facts = _Facts(job)
    facts.install(monkeypatch, alive=False, running=False)

    def denied(*_a: object, **_k: object) -> None:
        raise OSError("denied")

    monkeypatch.setattr(dj.Path, "write_text", denied)
    assert dj.main(["forget", "t"]) == 1 and facts.deleted == []


@pytest.mark.parametrize(
    "state", ["done", "failed", "aborted", "gave_up", "error", "suspect", "cancelled"]
)
def test_terminal_jobs_are_unchanged_and_need_no_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    job = _orphan_job(tmp_path, state=state)
    facts = _Facts(job)
    facts.install(monkeypatch, alive=False, running=False)
    monkeypatch.setattr(dj, "pid_alive", lambda _p: pytest.fail("checked a terminal job"))
    monkeypatch.setattr(dj, "task_running", lambda _t: pytest.fail("checked a terminal job"))
    before = (job / "status.json").read_text()
    assert dj.main(["status", "t"]) == (0 if state == "done" else 1)
    assert dj.main(["forget", "t"]) == 0 and len(facts.deleted) == 1
    assert (job / "status.json").read_text() == before


def _fake_query(monkeypatch: pytest.MonkeyPatch, out: str, rc: int = 0) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(cmd: list[str], *_a: object, **_k: object) -> object:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, rc, out, "")

    monkeypatch.setattr(dj.subprocess, "run", run)
    return calls


def _row(status: str, task: str = "\\ReclaimJob-t") -> str:
    return f'"HOST","{task}","N/A","{status}","Interactive only","11/1/2026"\n'


@pytest.mark.parametrize(
    ("out", "rc", "want"),
    [
        (_row("Running"), 0, True),
        (_row("Ready"), 0, False),
        (_row("Disabled"), 0, False),
        (_row("Could not start"), 0, False),
        (_row("Running"), 1, None),  # query failed (e.g. task not found)
        ("", 0, None),
        ("garbage, not csv \x00\n", 0, None),
        ('"only","two"\n', 0, None),
        (_row("Laufend"), 0, None),  # unrecognized (localized) status never proves "not running"
        (_row("Ready", "\\ReclaimJob-other"), 0, None),  # a row for a different task
        (_row("Ready") + _row("Running"), 0, None),  # ambiguous
    ],
)
def test_task_running_parses_defensively(
    monkeypatch: pytest.MonkeyPatch, out: str, rc: int, want: bool | None
) -> None:
    calls = _fake_query(monkeypatch, out, rc)
    assert dj.task_running("ReclaimJob-t") is want
    assert calls[0][:4] == [dj.SCHTASKS, "/Query", "/TN", "ReclaimJob-t"]


def test_task_running_is_unknown_when_schtasks_cannot_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> object:
        raise OSError("no schtasks")

    monkeypatch.setattr(dj.subprocess, "run", boom)
    assert dj.task_running("ReclaimJob-t") is None


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 API")
def test_pid_alive_sees_this_process_and_a_finished_child() -> None:
    assert dj.pid_alive(os.getpid()) is True
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()  # it exits by itself; our handle stays open so the pid cannot be reused yet
    assert dj.pid_alive(p.pid) is False


def test_task_running_is_unknown_when_schtasks_output_cannot_be_decoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def undecodable(*_a: object, **_k: object) -> object:
        # what text=True raises for a 0x81 byte under cp1252
        raise UnicodeDecodeError("cp1252", b"\x81", 0, 1, "character maps to <undefined>")

    monkeypatch.setattr(dj.subprocess, "run", undecodable)
    assert dj.task_running("ReclaimJob-t") is None


@pytest.mark.parametrize("pid", [0x7FFFFFFF + 1, 2**32, 2**64])
def test_forget_refuses_a_pid_beyond_the_win32_range_without_calling_the_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pid: int
) -> None:
    job = _orphan_job(tmp_path, runner_pid=pid)
    facts = _Facts(job)
    facts.install(monkeypatch, alive=False, running=False)
    monkeypatch.setattr(dj, "pid_alive", lambda _p: pytest.fail("called pid_alive"))
    ok, why = dj.orphan_verdict("t", json.loads((job / "status.json").read_text()))
    assert not ok and "no usable runner_pid" in why
    assert dj.main(["forget", "t"]) == 1 and facts.deleted == []


def test_forget_accepts_the_largest_valid_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _orphan_job(tmp_path, runner_pid=0x7FFFFFFF)
    facts = _Facts(job)
    facts.install(monkeypatch, alive=False, running=False)
    assert dj.main(["forget", "t"]) == 0 and len(facts.deleted) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"heartbeat": "2099-01-01T00:00:00+00:00"},  # the runner saved again
        {"state": "done"},  # the runner finished
        {"runner_pid": 9999},  # a new runner took over
    ],
)
def test_forget_refuses_when_status_changes_between_the_checks_and_the_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: dict[str, object],
) -> None:
    job = _orphan_job(tmp_path)
    facts = _Facts(job)
    facts.install(monkeypatch, alive=False, running=False)
    written: list[str] = []

    def runner_writes_late(_task: str) -> bool:
        st = json.loads((job / "status.json").read_text())
        st.update(change)
        (job / "status.json").write_text(json.dumps(st), encoding="utf-8")
        written.append((job / "status.json").read_text())
        return False  # the last check still says "not running"

    monkeypatch.setattr(dj, "task_running", runner_writes_late)
    assert dj.main(["forget", "t"]) == 1
    assert "changed while the orphan checks ran" in capsys.readouterr().err
    assert facts.deleted == []  # task kept
    assert (job / "status.json").read_text() == written[0]  # the runner's write survives
    assert not (job / "status.json.tmp").exists()
    assert (job / "runner.log").read_text() == "earlier line\n"  # no END line


def test_forget_refuses_when_status_becomes_unreadable_before_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _orphan_job(tmp_path)
    facts = _Facts(job)
    facts.install(monkeypatch, alive=False, running=False)

    def corrupts(_task: str) -> bool:
        (job / "status.json").write_text("{not json", encoding="utf-8")
        return False

    monkeypatch.setattr(dj, "task_running", corrupts)
    assert dj.main(["forget", "t"]) == 1 and facts.deleted == []
    assert (job / "status.json").read_text() == "{not json"


# ---- failure evidence: a job that does not end `done` keeps its logs and toasts ----------------
# Build 15 (3 Nov 2026) failed with its Nuitka logs inside a scratch clone deleted 11 minutes
# later; nothing recorded why. These pin that every non-done end keeps a reviewable copy.


def _kept(tmp_path: Path, name: str = "t") -> Path:
    return tmp_path / "failed" / name


def test_a_forced_failure_keeps_its_logs_evidence_tail_and_toasts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    build_log = tmp_path / "clone" / "nuitka_build.log.stderr"
    build_log.parent.mkdir()
    build_log.write_text("".join(f"gcc line {i}\n" for i in range(500)), encoding="utf-8")
    job = (
        "import sys\n"
        "print('stage 5 started', flush=True)\n"
        "print('fatal: cc1.exe died', file=sys.stderr, flush=True)\n"
        "raise SystemExit(1)\n"
    )
    r = _runner(tmp_path, command=[sys.executable, "-c", job], evidence=[str(build_log)])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    kept = _kept(tmp_path)
    for name in ("spec.json", "status.json", "runner.log", "output.log", "MANIFEST.txt"):
        assert (kept / name).is_file(), name
    assert json.loads((kept / "status.json").read_text())["state"] == "failed"
    assert "END state=failed rc=1" in (kept / "runner.log").read_text()
    assert (kept / "evidence" / "0-nuitka_build.log.stderr").read_bytes() == build_log.read_bytes()
    tail = (kept / "tail-200.txt").read_text(encoding="utf-8")
    assert "fatal: cc1.exe died" in tail  # the command's stderr
    assert "gcc line 499" in tail and "gcc line 300" in tail and "gcc line 299" not in tail
    assert len(TOASTS) == 1
    title, body = TOASTS[0]
    assert "failed" in title and "t: failed" in body and str(kept) in body
    assert "toast: ok" in (kept / "MANIFEST.txt").read_text()
    # The job's own files stay where they were too: nothing is moved or deleted.
    assert (tmp_path / "jobs" / "t" / "output.log").is_file()
    assert "failure kept in" in _log(tmp_path)


def test_a_done_job_keeps_nothing_and_does_not_toast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    r = _runner(
        tmp_path,
        command=[sys.executable, "-c", "print('ok')"],
        expect_lines=["ok"],
        evidence=[str(tmp_path / "somewhere" / "build.log")],
    )
    assert r.run() == 0, _diag(tmp_path)  # type: ignore[attr-defined]
    assert not (tmp_path / "failed").exists() and TOASTS == []


@pytest.mark.parametrize(
    ("over", "state"),
    [
        ({"command": [sys.executable, "-c", "pass"]}, "suspect"),  # rc 0, no success check
        ({"wait_max_min": 0.001}, "gave_up"),
        ({"start_ram_gb": "x"}, "error"),
    ],
)
def test_every_non_done_end_keeps_and_toasts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, over: dict[str, object], state: str
) -> None:
    _readings(monkeypatch, [7.0] if state == "gave_up" else [9.0])
    assert _runner(tmp_path, **over).run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == state
    assert (_kept(tmp_path) / "runner.log").is_file()
    assert len(TOASTS) == 1 and f"t: {state}" in TOASTS[0][1]


_FAIL_CMD = [sys.executable, "-c", "raise SystemExit(1)"]


def _failed_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **over: object) -> None:
    _readings(monkeypatch, [9.0])
    assert _runner(tmp_path, command=_FAIL_CMD, **over).run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "failed"


@pytest.mark.parametrize("kind", ["verify", "soak"])
def test_a_failed_quiet_kind_keeps_its_evidence_but_does_not_toast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    _failed_job(tmp_path, monkeypatch, kind=kind)
    kept = _kept(tmp_path)
    for name in ("spec.json", "status.json", "runner.log", "output.log", "MANIFEST.txt"):
        assert (kept / name).is_file(), name
    assert TOASTS == []
    assert f"toast: skipped (kind={kind})" in (kept / "MANIFEST.txt").read_text()
    assert f"toast: skipped (kind={kind})" in _log(tmp_path)  # the job log shows the choice too


@pytest.mark.parametrize("over", [{"kind": "build"}, {"kind": "install"}, {}])
def test_a_failed_build_install_or_kindless_old_spec_toasts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, over: dict[str, object]
) -> None:
    _failed_job(tmp_path, monkeypatch, **over)  # {} is an old spec with no kind: a build
    assert len(TOASTS) == 1 and "t: failed" in TOASTS[0][1]
    assert "toast: ok" in (_kept(tmp_path) / "MANIFEST.txt").read_text()


def test_a_spec_with_an_unknown_kind_that_reaches_keep_failure_toasts() -> None:
    assert dj.TOAST_KINDS == ("build", "install")
    for spec in ({"kind": "bogus"}, {"kind": 3}, {"kind": None}, {}, "not a dict", None):
        assert dj._job_kind(spec) == "build", spec


@pytest.mark.parametrize("kind", ["build", "install", "verify", "soak"])
def test_a_cancelled_job_of_any_kind_does_not_toast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    _readings(monkeypatch, [9.0])
    r = _runner(tmp_path, kind=kind)
    (tmp_path / "jobs" / "t" / "cancel.request").write_text('{"reason": "x"}', encoding="utf-8")
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "cancelled"
    assert TOASTS == [] and not (tmp_path / "failed").exists()


def test_install_and_verify_have_the_build_ram_floor(tmp_path: Path) -> None:
    jobs = tmp_path / "jobs"
    for kind in ("install", "verify"):
        assert dj.validate_spec(_spec(tmp_path, kind=kind), jobs, tmp_path) == []
        low = _spec(tmp_path, kind=kind, start_ram_gb=3.0)
        assert any(f"8 GB {kind} floor" in e for e in dj.validate_spec(low, jobs, tmp_path))


def test_launch_accepts_the_new_kinds_and_rejects_a_bogus_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[dict[str, object]] = []
    monkeypatch.setattr(dj, "validate_spec", lambda spec, *a: seen.append(spec) or ["stop"])
    cmd = ["--", "cmd", "/c", "exit"]
    for kind in ("verify", "install"):
        dj.main(["launch", "--name", "x", "--kind", kind, *_OK, *cmd])
    dj.main(["launch", "--name", "x", *_OK, *cmd])  # no --kind: still a build
    assert [s["kind"] for s in seen] == ["verify", "install", "build"]
    with pytest.raises(SystemExit) as e:
        dj.main(["launch", "--name", "x", "--kind", "bogus", *_OK, *cmd])
    assert e.value.code == 2 and "invalid choice" in capsys.readouterr().err
    assert len(seen) == 3  # the bogus kind never reached validation


# Like _SLOW_JOB, but the partial output holds files with content (an empty dir would let an
# implementation that only mkdirs the copy pass).
_CONTENT_JOB = (
    "import pathlib, subprocess, sys, time\n"
    "p = pathlib.Path(sys.argv[1]); p.mkdir(parents=True)\n"
    "(p / 'build.log').write_bytes(b''.join(b'gcc line %d\\n' % i for i in range(300)))\n"
    "(p / 'sub').mkdir(); (p / 'sub' / 'deep.txt').write_bytes(b'\\x00\\xffdeep')\n"
    "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "pathlib.Path(sys.argv[2]).write_text(str(g.pid))\n"
    "time.sleep(60)\n"
)


def _abort_with_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **over: object
) -> tuple[object, Path, Path, Path]:
    """A runner whose job writes partial files into its cleanup dir, then is aborted on low
    RAM. Returns (runner, cleanup dir, the partial dir, the grandchild pid file); not yet run."""
    out = tmp_path / "build"
    new = out / "partial"
    gpid = tmp_path / "grandchild.pid"
    ram = [9.0, 9.0, 9.0]

    def fake_ram() -> float:
        if ram:
            return ram.pop(0)
        _wait_for(gpid)
        return 1.0

    monkeypatch.setattr(dj, "free_ram_gb", fake_ram)
    monkeypatch.setattr(dj, "disk_free_gb", lambda _drive: 100.0)
    cmd = [sys.executable, "-c", _CONTENT_JOB, str(new), str(gpid)]
    spec: dict[str, object] = {"command": cmd, "cleanup": [str(out)], "evidence": [str(new)]}
    spec.update(over)
    return _runner(tmp_path, **spec), out, new, gpid


def test_an_abort_keeps_the_evidence_before_its_cleanup_deletes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_file = tmp_path / "build" / "partial" / "build.log"  # also declared on its own: a tail
    r, _out, new, gpid = _abort_with_content(
        tmp_path, monkeypatch, evidence=[str(tmp_path / "build" / "partial"), str(log_file)]
    )
    want = (b"".join(b"gcc line %d\n" % i for i in range(300)), b"\x00\xffdeep")
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "aborted"
    assert not new.exists()  # the abort's cleanup still removed the partial output...
    kept = _kept(tmp_path) / "evidence" / "0-partial"  # ...after it was kept, bytes and all
    assert (kept / "build.log").read_bytes() == want[0]
    assert (kept / "sub" / "deep.txt").read_bytes() == want[1]
    assert len(TOASTS) == 1 and "aborted" in TOASTS[0][1]
    assert not _alive(int(gpid.read_text()))
    assert "cleanup SKIPPED" not in _log(tmp_path)
    # Item 5: the tail was taken from the kept copy, the original being gone by then.
    assert "gcc line 299" in (_kept(tmp_path) / "tail-200.txt").read_text()
    # Item 7: the MANIFEST holds the evidence-copy notes too, not only evidence-notes.txt.
    assert "kept " in (_kept(tmp_path) / "MANIFEST.txt").read_text()
    assert str(new / "build.log") in (_kept(tmp_path) / "MANIFEST.txt").read_text()


def test_an_abort_whose_evidence_copy_fails_leaves_the_partial_output_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "failed").write_text(
        "a file where the failure dir should be"
    )  # FAILED_ROOT blocked
    r, _out, new, gpid = _abort_with_content(tmp_path, monkeypatch)
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert (new / "build.log").is_file() and (new / "sub" / "deep.txt").is_file()  # not deleted
    assert not any("removed" in line for line in _log(tmp_path).splitlines())
    assert "cleanup SKIPPED: the declared evidence was not kept in full" in _log(tmp_path)
    st = _status(tmp_path)
    assert st["state"] == "aborted" and "cleanup skipped" in str(st["reason"])
    assert len(TOASTS) == 1 and str(tmp_path / "jobs" / "t") in TOASTS[0][1]
    assert not _alive(int(gpid.read_text()))


def test_an_abort_whose_evidence_hit_the_cap_leaves_the_partial_output_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # build.log (~3.3 KB) cannot fit; the cap is a default argument, bound at def time, so the
    # patch passes it explicitly.
    monkeypatch.setattr(dj, "copy_evidence", functools.partial(dj.copy_evidence, cap=100))
    r, _out, new, _gpid = _abort_with_content(tmp_path, monkeypatch)
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert (new / "build.log").is_file()  # the original that was NOT fully copied survives
    kept = _kept(tmp_path)
    assert not (kept / "evidence" / "0-partial" / "build.log").exists()
    manifest = (kept / "MANIFEST.txt").read_text()
    assert "SKIPPED" in manifest and "INCOMPLETE" in manifest and "cleanup skipped" in manifest
    assert "cleanup skipped" in str(_status(tmp_path)["reason"])
    assert len(list((tmp_path / "failed").iterdir())) == 1  # one dir: finish reused the same one


def test_evidence_never_follows_a_junction_and_respects_the_cap(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("not evidence")
    src = tmp_path / "logs"
    src.mkdir()
    (src / "small.log").write_text("x" * 10)
    (src / "big.log").write_text("y" * 100)
    link = src / "link"
    r = subprocess.run(  # noqa: S603 -- fixed system binary
        ["cmd", "/c", "mklink", "/J", str(link), str(outside)],  # noqa: S607
        capture_output=True,
        check=False,
    )
    assert r.returncode == 0, r
    dest = tmp_path / "dest"
    dest.mkdir()
    notes, complete = dj.copy_evidence([str(src), str(tmp_path / "missing.log")], dest, cap=50)
    assert not complete  # big.log and the link were not kept
    kept = dest / "evidence" / "0-logs"
    assert (kept / "small.log").read_text() == "x" * 10
    assert not (kept / "big.log").exists() and any("over the" in n for n in notes)
    assert not (kept / "link").exists() and any("not followed" in n for n in notes)
    assert any("NOT COPIED" in n and "missing.log" in n for n in notes)
    assert (outside / "secret.txt").exists()


def test_a_second_failure_under_the_same_name_never_overwrites_the_first(tmp_path: Path) -> None:
    root = tmp_path / "failed"
    first = dj.new_failure_dir(root, "b15")
    (first / "MANIFEST.txt").write_text("first")
    second = dj.new_failure_dir(root, "b15")
    assert (first.name, second.name) == ("b15", "b15-2")
    assert (first / "MANIFEST.txt").read_text() == "first"


def test_a_toast_that_fails_still_keeps_the_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    monkeypatch.setattr(dj, "notify", lambda _t, _b: "toast failed: rc=1 boom")
    r = _runner(tmp_path, command=[sys.executable, "-c", "raise SystemExit(2)"])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert (_kept(tmp_path) / "output.log").is_file()
    assert "toast failed: rc=1 boom" in (_kept(tmp_path) / "MANIFEST.txt").read_text()
    assert "toast failed" in _log(tmp_path)


def test_an_unwritable_failure_root_still_toasts_with_the_job_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    (tmp_path / "failed").write_text("a file where the dir should be")
    r = _runner(tmp_path, command=[sys.executable, "-c", "raise SystemExit(2)"])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "failed"
    assert len(TOASTS) == 1 and str(tmp_path / "jobs" / "t") in TOASTS[0][1]
    assert "KEEPING FAILED" in _log(tmp_path)


def test_a_recorded_orphan_keeps_its_logs_and_toasts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _orphan_job(tmp_path)
    _Facts(job).install(monkeypatch, alive=False, running=False)
    assert dj.main(["forget", "t"]) == 0
    kept = _kept(tmp_path)
    assert json.loads((kept / "status.json").read_text())["state"] == "orphaned"
    assert "END state=orphaned" in (kept / "runner.log").read_text()
    assert len(TOASTS) == 1 and "t: orphaned" in TOASTS[0][1]


def test_no_cleanup_dir_may_hold_or_sit_inside_the_failure_root(tmp_path: Path) -> None:
    jobs = tmp_path / "jobs"
    assert dj.cleanup_dir_problems(tmp_path / "failed", jobs, tmp_path)
    assert dj.cleanup_dir_problems(tmp_path / "failed" / "x", jobs, tmp_path)
    assert dj.cleanup_dir_problems(tmp_path / "build", jobs, tmp_path) == []


def test_validate_spec_rejects_relative_or_mangled_evidence(tmp_path: Path) -> None:
    jobs = tmp_path / "jobs"

    def errs(evidence: list[str]) -> list[str]:
        return dj.validate_spec(_spec(tmp_path, evidence=evidence), jobs, tmp_path)  # type: ignore[no-any-return]

    assert any("absolute" in e for e in errs(["x.log"]))
    assert errs(["C:/x/y.log"])
    assert errs([""])
    assert errs([str(tmp_path / "a.log")]) == []


def test_tail_lines_reads_only_the_end(tmp_path: Path) -> None:
    p = tmp_path / "big.log"
    p.write_bytes(b"".join(b"line %d\n" % i for i in range(100_000)))
    lines = dj.tail_lines(p)
    assert len(lines) == 200 and lines[0] == "line 99800" and lines[-1] == "line 99999"
    short = tmp_path / "short.log"
    short.write_text("a\nb")
    assert dj.tail_lines(short) == ["a", "b"]


def test_notify_sends_escaped_text_to_windows_powershell(monkeypatch: pytest.MonkeyPatch) -> None:
    import base64

    seen: list[list[str]] = []

    class R:
        returncode, stdout, stderr = 0, "", ""

    monkeypatch.setattr(dj.subprocess, "run", lambda cmd, **_k: seen.append(cmd) or R())
    assert _REAL_NOTIFY("job <x> & y", "body") == "ok"
    cmd = seen[0]
    assert cmd[0] == dj.POWERSHELL and cmd[-2] == "-EncodedCommand"
    script = base64.b64decode(cmd[-1]).decode("utf-16-le")
    assert dj.TOAST_AUMID in script and "<x>" not in script
    b64 = script.split("FromBase64String('")[1].split("'")[0]
    assert "job &lt;x&gt; &amp; y" in base64.b64decode(b64).decode("utf-8")

    class Bad:
        returncode, stdout, stderr = 1, "", "type not found"

    monkeypatch.setattr(dj.subprocess, "run", lambda cmd, **_k: Bad())
    assert _REAL_NOTIFY("t", "b").startswith("toast failed: rc=1 type not found")


def test_toast_text_drops_characters_xml_cannot_carry(monkeypatch: pytest.MonkeyPatch) -> None:
    import base64
    import xml.etree.ElementTree as ET  # parsing our own generated toast XML

    seen: list[list[str]] = []

    class R:
        returncode, stdout, stderr = 0, "", ""

    monkeypatch.setattr(dj.subprocess, "run", lambda cmd, **_k: seen.append(cmd) or R())
    assert _REAL_NOTIFY("a\x01b\x0bc", "lone \ud800 surrogate & <ok>\tline\n") == "ok"
    script = base64.b64decode(seen[0][-1]).decode("utf-16-le")
    b64 = script.split("FromBase64String('")[1].split("'")[0]
    root = ET.fromstring(base64.b64decode(b64).decode("utf-8"))  # noqa: S314 -- our own XML
    texts = [t.text for t in root.iter("text")]
    assert texts == ["a?b?c", "lone ? surrogate & <ok>\tline\n"]


# ---- review findings on the failure evidence (PR #252) ---------------------------------------


def _stale_orphan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    job = _orphan_job(tmp_path)
    _Facts(job).install(monkeypatch, alive=False, running=False)
    return job


def test_status_that_proves_an_orphan_records_it_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    job = _stale_orphan(tmp_path, monkeypatch)
    assert dj.main(["status", "t"]) == 4  # nobody ran `forget`: status alone records it
    out = json.loads(capsys.readouterr().out)  # stdout stays pure JSON
    assert out["state"] == "orphaned"
    st = json.loads((job / "status.json").read_text())
    assert st["state"] == "orphaned" and st["orphaned_from"] == "running" and st["ended"]
    assert "END state=orphaned" in (job / "runner.log").read_text()
    kept = _kept(tmp_path)
    assert json.loads((kept / "status.json").read_text())["state"] == "orphaned"
    assert len(TOASTS) == 1 and "t: orphaned" in TOASTS[0][1]
    # Idempotent: a second status and a forget add no failure dir and no toast.
    assert dj.main(["status", "t"]) == 1
    assert dj.main(["forget", "t"]) == 0
    assert [p.name for p in (tmp_path / "failed").iterdir()] == ["t"] and len(TOASTS) == 1


def test_status_on_a_stale_job_it_cannot_prove_dead_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _orphan_job(tmp_path)
    _Facts(job).install(monkeypatch, alive=None, running=False)  # cannot tell
    before = (job / "status.json").read_text()
    assert dj.main(["status", "t"]) == 3
    assert (job / "status.json").read_text() == before
    assert not (tmp_path / "failed").exists() and TOASTS == []


def test_status_does_not_report_orphaned_when_the_record_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _stale_orphan(tmp_path, monkeypatch)
    monkeypatch.setattr(dj, "record_orphan", lambda *_a: False)
    assert dj.main(["status", "t"]) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["state"] == "stale" and "could not be recorded" in out["orphan_unproven"]


def test_launch_records_a_proved_orphan_and_leaves_live_jobs_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orphan = _orphan_job(tmp_path)
    live = tmp_path / "jobs" / "live"
    live.mkdir()
    (live / "spec.json").write_text(json.dumps(_spec(tmp_path)), encoding="utf-8")
    fresh = json.dumps({"state": "running", "heartbeat": dj._now().isoformat(), "runner_pid": 1})
    (live / "status.json").write_text(fresh, encoding="utf-8")
    (tmp_path / "jobs" / "never").mkdir()  # no status.json: skipped without a word
    checked: list[int] = []
    monkeypatch.setattr(dj, "pid_alive", lambda pid: checked.append(pid) or False)
    monkeypatch.setattr(dj, "task_running", lambda _task: False)
    _fake_schtasks(monkeypatch)
    assert dj.main(["launch", "--name", "next", "--cwd", str(tmp_path), *_OK, "--", "x"]) == 0
    assert json.loads((orphan / "status.json").read_text())["state"] == "orphaned"
    assert (live / "status.json").read_text() == fresh and checked == [4242]  # fresh: no probe
    assert len(TOASTS) == 1 and "t: orphaned" in TOASTS[0][1]


def test_finish_is_idempotent_and_never_overwrites_the_recorded_end_state(
    tmp_path: Path,
) -> None:
    r = _runner(tmp_path)
    assert r.finish("failed", 3, "first") == 1  # type: ignore[attr-defined]
    assert r.finish("error", None, "second") == 1  # type: ignore[attr-defined]
    st = _status(tmp_path)
    assert st["state"] == "failed" and st["rc"] == 3 and st["reason"] == "first"
    assert _log(tmp_path).count("END state=") == 1
    assert [p.name for p in (tmp_path / "failed").iterdir()] == ["t"] and len(TOASTS) == 1
    assert r.finish("done", 0, "") == 1  # type: ignore[attr-defined]  # a done never replaces a failure


def test_a_lone_surrogate_in_a_note_neither_raises_nor_doubles_the_failure(
    tmp_path: Path,
) -> None:
    bad = "C:\\logs\\\udc80.log"  # not encodable as UTF-8: it reaches notes, MANIFEST and toast
    r = _runner(tmp_path, evidence=[bad])
    assert r.finish("failed", 1, f"stage died on {bad}") == 1  # type: ignore[attr-defined]
    assert r.finish("error", None, "run() re-finishing after an escape") == 1  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "failed"  # not overwritten by `error`
    assert [p.name for p in (tmp_path / "failed").iterdir()] == ["t"]  # one dir, not t-2
    assert len(TOASTS) == 1
    manifest = (_kept(tmp_path) / "MANIFEST.txt").read_text(encoding="utf-8")
    assert "\\udc80" in manifest and "job t ended failed" in manifest
    assert "END state=failed" in _log(tmp_path)


def test_keep_failure_keeps_the_job_files_even_when_the_evidence_walk_blows_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _orphan_job(tmp_path)
    (job / "output.log").write_text("hello\n")

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("evidence walk exploded")

    monkeypatch.setattr(dj, "copy_evidence", boom)
    spec = {"evidence": [str(tmp_path / "x.log")]}
    dest, notes = dj.keep_failure(job, spec, "failed", "r")
    assert dest is not None
    for name in ("spec.json", "status.json", "runner.log", "output.log", "MANIFEST.txt"):
        assert (dest / name).is_file(), name
    assert any("KEEPING FAILED (evidence)" in n for n in notes) and len(TOASTS) == 1


@pytest.mark.parametrize(
    "rel", ["failed", "failed/t/evidence", "jobs", "jobs/t/output.log", "."], ids=str
)
def test_evidence_that_is_or_holds_the_failure_or_jobs_dir_is_refused(
    tmp_path: Path, rel: str
) -> None:
    jobs = tmp_path / "jobs"
    problems = dj.validate_spec(_spec(tmp_path, evidence=[str(tmp_path / rel)]), jobs, tmp_path)
    assert any("evidence path" in e and "contain or be inside" in e for e in problems), problems
    # And through launch, so no job dir or task is created for it.
    argv = ["launch", "--name", "e", "--cwd", str(tmp_path), *_OK]
    assert dj.main([*argv, "--evidence", str(tmp_path / rel), "--", "x"]) == 2
    assert not (jobs / "e").exists()


def test_the_byte_budget_spent_writes_one_summary_note_and_stops_walking(tmp_path: Path) -> None:
    src = tmp_path / "logs"
    src.mkdir()
    for i in range(50):
        (src / f"f{i:02}.log").write_bytes(b"x" * 10)
    dest = tmp_path / "dest"
    dest.mkdir()
    notes, complete = dj.copy_evidence([str(src), str(tmp_path / "later.log")], dest, cap=10)
    assert not complete
    assert [n for n in notes if n.startswith("kept ")] == [f"kept {src / 'f00.log'} (10 bytes)"]
    assert sum(n.startswith("STOPPED") and "byte budget spent" in n for n in notes) == 1
    assert len(notes) == 3 and notes[-1].startswith("INCOMPLETE")  # kept, STOPPED, INCOMPLETE
    assert len(list((dest / "evidence" / "0-logs").iterdir())) == 1  # nothing past the budget


def test_the_entry_cap_stops_a_huge_tree_with_one_summary_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dj, "MAX_EVIDENCE_ENTRIES", 5)
    src = tmp_path / "logs"
    src.mkdir()
    for i in range(40):
        (src / f"f{i:02}.log").write_bytes(b"")  # empty: the byte budget never runs out
    dest = tmp_path / "dest"
    dest.mkdir()
    notes, complete = dj.copy_evidence([str(src)], dest)
    assert not complete
    assert sum(n.startswith("STOPPED") and "5 entries visited" in n for n in notes) == 1
    assert len(list((dest / "evidence" / "0-logs").iterdir())) == 4  # the dir + 4 files = 5
    assert len(notes) <= 4 + 2


def test_a_complete_copy_reports_complete_and_a_missing_path_is_not_a_loss(
    tmp_path: Path,
) -> None:
    f = tmp_path / "a.log"
    f.write_text("x")
    dest = tmp_path / "dest"
    dest.mkdir()
    notes, complete = dj.copy_evidence([str(f), str(tmp_path / "never_made.log")], dest)
    assert complete and any("never_made.log: it does not exist" in n for n in notes)
    assert (dest / "evidence" / "0-a.log").read_text() == "x"


def test_a_destination_side_file_not_found_is_a_loss_not_a_missing_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # copy2 raises FileNotFoundError for a target over MAX_PATH (LongPathsEnabled=0) or a source
    # that vanished mid-copy; the source DOES exist, so this must make the copy incomplete, or an
    # abort deletes the only copy (second review of #252, proven end to end).
    f = tmp_path / "a.log"
    f.write_text("x")
    dest = tmp_path / "dest"
    dest.mkdir()

    def fail_copy(src: object, dst: object, **kw: object) -> None:
        raise FileNotFoundError(2, "The system cannot find the path specified", str(dst))

    monkeypatch.setattr(dj.shutil, "copy2", fail_copy)
    notes, complete = dj.copy_evidence([str(f)], dest)
    assert not complete
    assert not any("it does not exist" in n for n in notes)
    assert f.read_text() == "x"


def test_a_declared_log_missing_inside_a_cleanup_dir_blocks_the_cleanup(tmp_path: Path) -> None:
    # The job wrote nuitka.log but declared build.log: deleting the cleanup dir would lose the
    # real log, so the copy is incomplete and the caller skips the cleanup.
    out = tmp_path / "out"
    out.mkdir()
    (out / "nuitka.log").write_text("real log")
    dest = tmp_path / "dest"
    dest.mkdir()
    notes, complete = dj.copy_evidence([str(out / "build.log")], dest, cleanup_dirs=[str(out)])
    assert not complete
    assert any("inside a cleanup dir" in n for n in notes)
    # Outside every cleanup dir a missing path is still "nothing to keep".
    notes, complete = dj.copy_evidence([str(tmp_path / "gone.log")], dest, cleanup_dirs=[str(out)])
    assert complete
    # Lexical, case-insensitive containment; a sibling with a common prefix is not inside.
    assert dj._inside_any(Path(str(out).upper()) / "x.log", [str(out)])
    assert not dj._inside_any(tmp_path / "out2" / "x.log", [str(out)])


def test_an_abort_with_a_misnamed_declared_log_keeps_the_real_log(tmp_path: Path) -> None:
    # Through the Runner's own abort step: the job wrote nuitka.log but declared build.log, so
    # keep_evidence reports incomplete and the abort must not delete the cleanup dir.
    out = tmp_path / "out"
    out.mkdir()
    (out / "nuitka.log").write_text("gcc line 1\n")
    r = dj.Runner(tmp_path / "jobs" / "t", cleanup_root=tmp_path)
    r.spec = _spec(tmp_path, cleanup=[str(out)], evidence=[str(out / "build.log")])
    assert r.keep_evidence() is False
    assert r.evidence_complete is False
    assert (out / "nuitka.log").read_text() == "gcc line 1\n"


def test_a_job_with_cleanup_must_declare_evidence(tmp_path: Path) -> None:
    out = dj.CLEANUP_ROOT / "fresh_out_never_made"
    spec = _spec(tmp_path, cleanup=[str(out)], evidence=[])
    assert any("--evidence" in e for e in dj.validate_spec(spec, dj.JOBS_ROOT, dj.CLEANUP_ROOT))
    spec["evidence"] = [str(out / "build.log")]
    assert not any("--evidence" in e for e in dj.validate_spec(spec, dj.JOBS_ROOT, dj.CLEANUP_ROOT))


def test_a_non_ascii_job_name_is_refused_and_say_never_raises(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not dj.valid_name("日本")
    assert dj.valid_name("build15-abc_1")

    class Cp1252Out:
        encoding = "cp1252"

        def __init__(self) -> None:
            self.written: list[str] = []

        def write(self, s: str) -> int:
            s.encode(self.encoding)  # raises like a redirected cp1252 console
            self.written.append(s)
            return len(s)

        def flush(self) -> None:
            pass

    out = Cp1252Out()
    monkeypatch.setattr(dj.sys, "stdout", out)
    dj._say("job 日本 recorded")
    assert "\\u65e5" in "".join(out.written)


def test_launch_survives_a_corrupt_job_dir_in_the_orphan_sweep() -> None:
    bad = dj.JOBS_ROOT / "corrupt"
    bad.mkdir(parents=True)
    (bad / "status.json").write_bytes(b"\xff\xfe not json")
    (bad / "spec.json").write_text("{", encoding="utf-8")
    dj.sweep_orphans()  # must not raise
    assert (bad / "status.json").read_bytes() == b"\xff\xfe not json"


# ---- operator cancel: ends `cancelled`, never a failure dir or a toast --------------------------


def _cancel_when_started(gpid: Path, reason: str) -> object:
    """A thread that, once the job's grandchild pid file exists (the job is running and has
    written partial output), cancels it through the real `cancel` subcommand."""
    import threading

    rc: list[int] = []

    def go() -> None:
        _wait_for(gpid)
        rc.append(dj.main(["cancel", "t", "--reason", reason]))

    th = threading.Thread(target=go)
    th.start()
    th.rc = rc  # type: ignore[attr-defined]
    return th


def test_a_running_job_cancelled_mid_run_ends_cancelled_without_a_toast_or_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    out = tmp_path / "build"
    new = out / "partial"
    gpid = tmp_path / "grandchild.pid"
    cmd = [sys.executable, "-c", _CONTENT_JOB, str(new), str(gpid)]
    r = _runner(tmp_path, command=cmd, cleanup=[str(out)], evidence=[str(new)])
    th = _cancel_when_started(gpid, "superseded by a newer commit")
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    th.join(timeout=30)  # type: ignore[attr-defined]
    assert th.rc == [0]  # type: ignore[attr-defined]
    st = _status(tmp_path)
    assert st["state"] == "cancelled"
    assert "superseded by a newer commit" in str(st["reason"])
    assert not _alive(int(gpid.read_text()))  # the whole child tree was ended
    assert not (tmp_path / "failed").exists()  # no failure dir
    assert TOASTS == []  # no toast
    log = _log(tmp_path)
    assert "END state=cancelled rc=None reason=cancelled by operator" in log
    assert f"child tree ended (rc={dj._KILL_EXIT_CODE})" in log  # the Job Object kill's own code
    assert "cleanup SKIPPED: cancelled by operator; partial output left in place" in log
    assert "removed " not in log and "ABORT" not in log
    # the cleanup dir is untouched: what the job wrote there is still there
    assert (new / "build.log").is_file() and (new / "sub" / "deep.txt").is_file()


def test_a_job_cancelled_while_waiting_at_the_start_gate_never_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [7.0])  # the gate can never open
    marker = tmp_path / "ran"
    r = _runner(
        tmp_path,
        wait_max_min=30,
        command=[sys.executable, "-c", f"open(r'{marker}', 'w').close()"],
    )
    assert dj.main(["cancel", "t", "--reason", "not needed"]) == 0  # waiting: no status yet
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    st = _status(tmp_path)
    assert st["state"] == "cancelled" and "not needed" in str(st["reason"])
    assert not marker.exists() and "started child" not in _log(tmp_path)
    assert not (tmp_path / "failed").exists() and TOASTS == []
    assert "END state=cancelled" in _log(tmp_path)


def test_a_cancel_noticed_while_the_gate_is_waiting_ends_the_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    _readings(monkeypatch, [7.0])
    r = _runner(tmp_path, wait_max_min=30, gate_seconds=0.05)
    job_dir = tmp_path / "jobs" / "t"

    def go() -> None:
        for _ in range(200):  # the runner is waiting once it has written status.json
            if (job_dir / "status.json").exists():
                break
            import time

            time.sleep(0.05)
        dj.main(["cancel", "t"])

    th = threading.Thread(target=go)
    th.start()
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    th.join(timeout=30)
    assert _status(tmp_path)["state"] == "cancelled" and TOASTS == []


def test_a_genuine_failure_in_the_same_harness_still_keeps_evidence_and_toasts_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    r = _runner(tmp_path, command=[sys.executable, "-c", "raise SystemExit(3)"])
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert _status(tmp_path)["state"] == "failed"
    assert (_kept(tmp_path) / "MANIFEST.txt").is_file()
    assert len(TOASTS) == 1 and "t: failed" in TOASTS[0][1]


def test_a_child_that_fails_before_the_cancel_is_seen_is_still_failed_and_toasts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    request = tmp_path / "jobs" / "t" / dj.CANCEL_FILE
    # The request lands, then the child exits 3 at once. sample_seconds is long, so the watch
    # returns on the exit and never samples: a cancel must not relabel a real outcome.
    job = f"import pathlib; pathlib.Path(r'{request}').write_text('{{}}'); raise SystemExit(3)"
    r = _runner(tmp_path, command=[sys.executable, "-c", job], sample_seconds=30)
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert (_status(tmp_path)["state"], _status(tmp_path)["rc"]) == ("failed", 3)
    assert len(TOASTS) == 1 and "t: failed" in TOASTS[0][1]
    assert (_kept(tmp_path) / "MANIFEST.txt").is_file()


def test_a_child_that_fails_while_the_cancel_is_being_read_is_still_failed_and_toasts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The verifier's window: the watch times out with the child alive, then the child exits 3
    while the request is being read. It exits 1, the code the kill also gives, so only the poll
    before the kill can tell it ended by itself."""
    import time

    _readings(monkeypatch, [9.0])
    request = tmp_path / "jobs" / "t" / dj.CANCEL_FILE
    real_read = dj.Runner.cancel_requested

    def slow_read(self: object) -> str | None:
        asked = real_read(self)  # type: ignore[arg-type]
        if asked is not None:
            time.sleep(2.5)  # the child (exits 1.5 s after start) is gone by the time we act
        return asked

    monkeypatch.setattr(dj.Runner, "cancel_requested", slow_read)
    job = (
        f"import pathlib, time; pathlib.Path(r'{request}').write_text('{{}}');"
        " time.sleep(1.5); raise SystemExit(1)"
    )
    r = _runner(tmp_path, command=[sys.executable, "-c", job], sample_seconds=1)
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert (_status(tmp_path)["state"], _status(tmp_path)["rc"]) == ("failed", 1)
    assert len(TOASTS) == 1 and "t: failed" in TOASTS[0][1]


def test_a_child_that_fails_between_the_poll_and_the_kill_keeps_its_own_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The narrower window: the child is alive at the poll and exits 3 on its own before the
    kill lands. The kill sets its own exit code, so rc 3 proves it ended by itself: failed."""
    _readings(monkeypatch, [9.0])
    request = tmp_path / "jobs" / "t" / dj.CANCEL_FILE
    real_kill = dj.Runner.kill

    def late_kill(self: object, child: subprocess.Popen[bytes], job: object) -> bool:
        child.wait(timeout=30)  # let the child finish on its own first
        return real_kill(self, child, job)  # type: ignore[arg-type]

    monkeypatch.setattr(dj.Runner, "kill", late_kill)
    job = (
        f"import pathlib, time; pathlib.Path(r'{request}').write_text('{{}}');"
        " time.sleep(2.5); raise SystemExit(3)"
    )
    r = _runner(tmp_path, command=[sys.executable, "-c", job], sample_seconds=1)
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert (_status(tmp_path)["state"], _status(tmp_path)["rc"]) == ("failed", 3)
    assert len(TOASTS) == 1 and "t: failed" in TOASTS[0][1]
    assert "already exited rc=3" in _log(tmp_path)


def test_a_malformed_request_of_any_shape_still_cancels_quietly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deeply nested JSON raises RecursionError (not ValueError): it must still read as a cancel,
    never escape as an error or abort that toasts or cleans."""
    _readings(monkeypatch, [9.0])
    r = _runner(tmp_path)
    (tmp_path / "jobs" / "t" / dj.CANCEL_FILE).write_text("[" * 200_000, encoding="utf-8")
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    st = _status(tmp_path)
    assert st["state"] == "cancelled" and "unreadable" in str(st["reason"])
    assert TOASTS == [] and not (tmp_path / "failed").exists()


def test_a_cancel_whose_kill_is_not_confirmed_is_aborted_and_toasts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    real_kill = dj.Runner.kill

    def unconfirmed(self: object, child: object, job: object) -> bool:
        real_kill(self, child, job)  # really end it, but report it as unconfirmed
        return False

    monkeypatch.setattr(dj.Runner, "kill", unconfirmed)
    gpid = tmp_path / "grandchild.pid"
    cmd = [sys.executable, "-c", _SLOW_JOB, str(tmp_path / "build" / "partial"), str(gpid)]
    r = _runner(tmp_path, command=cmd)
    th = _cancel_when_started(gpid, "stop it")
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    th.join(timeout=30)  # type: ignore[attr-defined]
    st = _status(tmp_path)
    # A child that may still run unwatched is a genuine failure: kept and toasted, never quiet.
    assert st["state"] == "aborted" and "not confirmed dead" in str(st["reason"])
    assert len(TOASTS) == 1 and (tmp_path / "failed").is_dir()
    assert "removed " not in _log(tmp_path)  # still no cleanup


def test_the_cancel_subcommand_refuses_an_unknown_job_and_a_finished_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert dj.main(["cancel", "nope"]) == 1
    assert "no job named nope" in capsys.readouterr().err
    assert dj.main(["cancel", "..\\x"]) == 2  # a name that is a path is refused like the others
    job = _orphan_job(tmp_path, state="done")
    assert dj.main(["cancel", "t"]) == 1
    assert "already ended (state=done)" in capsys.readouterr().err
    assert not (job / dj.CANCEL_FILE).exists()


def _refuse_status_reads(
    monkeypatch: pytest.MonkeyPatch, refused: int, error: type[OSError] = PermissionError
) -> list[float]:
    """The first `refused` reads of status.json fail as they do while the runner replaces it.
    Returns the list that collects the pauses in between; nothing really sleeps."""
    real, reads, naps = Path.read_text, [], []

    def read_text(self: Path, *a: object, **kw: object) -> str:
        if self.name == "status.json":
            reads.append(self)
            if len(reads) <= refused:
                raise error(13, "being replaced", str(self))
        return real(self, *a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(dj.time, "sleep", naps.append)
    return naps


def _fake_deletes(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    deletes: list[list[str]] = []

    def run(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        deletes.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(dj.subprocess, "run", run)
    return deletes


@pytest.mark.parametrize(("refused", "rc"), [(1, 0), (19, 0), (20, 1)])
def test_a_cancel_waits_out_the_runner_replacing_its_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: int, rc: int
) -> None:
    job = _orphan_job(tmp_path, state="running")
    naps = _refuse_status_reads(monkeypatch, refused)
    assert dj.main(["cancel", "t", "--reason", "x"]) == rc
    assert (job / dj.CANCEL_FILE).exists() is (rc == 0)
    assert sum(naps) < 2.5


@pytest.mark.parametrize(("refused", "rc"), [(1, 0), (19, 0), (20, 3)])
def test_status_waits_out_the_runner_replacing_its_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    refused: int,
    rc: int,
) -> None:
    _orphan_job(tmp_path, state="done")
    naps = _refuse_status_reads(monkeypatch, refused)
    assert dj.main(["status", "t"]) == rc
    # On stdout: `wait` repeats what `status` said there, so its report keeps the reason.
    assert ("cannot be read" in capsys.readouterr().out) is (rc == 3)
    assert sum(naps) < 2.5
    assert rc == 0 or sum(naps) > 1.5  # given up only after a real wait


def test_a_stale_status_needs_only_one_good_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    job = _orphan_job(tmp_path, state="running")
    real, reads = Path.read_text, []

    def read_text(self: Path, *a: object, **kw: object) -> str:
        if self == job / "status.json":
            reads.append(self)
            if len(reads) > 1:
                raise PermissionError(13, "being replaced", str(self))
        return real(self, *a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(dj, "orphan_verdict", lambda _name, st: (False, f"stored {st['state']}"))
    assert dj.main(["status", "t"]) == 3
    # The verdict gets the state as the runner wrote it, not the "stale" shown to the user.
    assert '"orphan_unproven": "stored running"' in capsys.readouterr().out


@pytest.mark.parametrize(("command", "rc"), [("status", 3), ("forget", 1)])
def test_a_status_file_that_vanishes_before_the_read_is_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, rc: int
) -> None:
    _orphan_job(tmp_path, state="done")
    _refuse_status_reads(monkeypatch, 99, FileNotFoundError)
    deletes = _fake_deletes(monkeypatch)
    assert dj.main([command, "t"]) == rc
    assert deletes == []


def test_a_cancel_refuses_a_status_with_broken_contents(tmp_path: Path) -> None:
    job = _orphan_job(tmp_path, state="running")
    (job / "status.json").write_text("{", encoding="utf-8")
    assert dj.main(["cancel", "t", "--reason", "x"]) == 1
    assert not (job / dj.CANCEL_FILE).exists()


@pytest.mark.parametrize(("refused", "rc"), [(1, 0), (19, 0), (20, 1)])
def test_forget_waits_out_the_runner_replacing_its_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: int, rc: int
) -> None:
    _orphan_job(tmp_path, state="done")
    naps = _refuse_status_reads(monkeypatch, refused)
    deletes = _fake_deletes(monkeypatch)
    assert dj.main(["forget", "t"]) == rc
    assert len(deletes) == (rc == 0)  # an unreadable status never costs the job its task
    assert sum(naps) < 2.5


def test_the_cancel_subcommand_writes_the_request_for_a_running_or_waiting_job(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    job = _orphan_job(tmp_path, state="running")  # non-terminal
    assert dj.main(["cancel", "t", "--reason", "verify superseded"]) == 0
    assert "cancel request recorded" in capsys.readouterr().out
    req = json.loads((job / dj.CANCEL_FILE).read_text(encoding="utf-8"))
    assert req["reason"] == "verify superseded" and req["requested_by_pid"] == os.getpid()
    assert dt.datetime.fromisoformat(req["requested"]).tzinfo is not None
    assert not list(job.glob("*.tmp"))  # written atomically: no temp file left
    # it kills nothing and records no end state: that is the runner's job
    assert json.loads((job / "status.json").read_text())["state"] == "running"
    waiting = tmp_path / "jobs" / "w"
    waiting.mkdir()
    (waiting / "spec.json").write_text(json.dumps(_spec(tmp_path)), encoding="utf-8")
    assert dj.main(["cancel", "w"]) == 0 and (waiting / dj.CANCEL_FILE).is_file()


def test_status_and_forget_handle_a_cancelled_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(monkeypatch, [9.0])
    r = _runner(tmp_path, wait_max_min=30)
    (tmp_path / "jobs" / "t" / dj.CANCEL_FILE).write_text(
        json.dumps({"reason": "x"}), encoding="utf-8"
    )
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert "cancelled" in dj.TERMINAL
    facts = _Facts(tmp_path / "jobs" / "t")
    facts.install(monkeypatch, alive=False, running=False)
    assert dj.main(["status", "t"]) == 1  # finished, not done
    assert dj.main(["forget", "t"]) == 0 and len(facts.deleted) == 1
    assert TOASTS == []  # neither command toasts for a cancelled job
    assert dj.main(["cancel", "t"]) == 1  # and a second cancel is refused: it already ended


# ---- second-review findings: kill code, capability, concurrent cancels, deep JSON ----------------


def test_a_child_that_exits_1_by_itself_between_the_poll_and_the_kill_is_failed_and_toasts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kill's own exit code (0xC0DE) is not 1, so a child that exits 1 on its own in the
    poll-to-kill window is judged by its own outcome, and a build toasts."""
    _readings(monkeypatch, [9.0])
    request = tmp_path / "jobs" / "t" / dj.CANCEL_FILE
    real_kill = dj.Runner.kill

    def late_kill(self: object, child: subprocess.Popen[bytes], job: object) -> bool:
        child.wait(timeout=30)  # the child ends on its own (rc 1) before the kill lands
        return real_kill(self, child, job)  # type: ignore[arg-type]

    monkeypatch.setattr(dj.Runner, "kill", late_kill)
    job = (
        f"import pathlib, time; pathlib.Path(r'{request}').write_text('{{}}');"
        " time.sleep(2.5); raise SystemExit(1)"
    )
    r = _runner(tmp_path, command=[sys.executable, "-c", job], sample_seconds=1, kind="build")
    assert r.run() == 1, _diag(tmp_path)  # type: ignore[attr-defined]
    assert (_status(tmp_path)["state"], _status(tmp_path)["rc"]) == ("failed", 1)
    assert len(TOASTS) == 1 and "t: failed" in TOASTS[0][1]


def test_the_job_object_kill_gives_a_code_no_program_returns_and_taskkill_gives_1(
    tmp_path: Path,
) -> None:
    assert dj._KILL_EXIT_CODE not in range(0, 256) and dj._KILL_EXIT_CODE != 1
    r = _runner(tmp_path)
    for use_job in (True, False):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        job = dj._job_for(int(child._handle)) if use_job else None  # type: ignore[attr-defined]
        try:
            assert r.kill(child, job) is True  # type: ignore[attr-defined]
            expect = dj._KILL_EXIT_CODE if use_job else 1
            assert child.returncode == expect == r.kill_exit_code  # type: ignore[attr-defined]
        finally:
            if child.poll() is None:
                child.kill()  # our own child, by handle
                child.wait()


def test_cancel_refuses_a_job_whose_runner_predates_cancel_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    job = _orphan_job(tmp_path, state="running")
    spec = json.loads((job / "spec.json").read_text(encoding="utf-8"))
    assert spec["cancel"] == dj.CANCEL_CAPABILITY  # the helper spec models a current launch
    del spec["cancel"]  # an older runner's spec
    (job / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    capsys.readouterr()
    assert dj.main(["cancel", "t"]) == 1
    assert "predates cancel; it will not see the request" in capsys.readouterr().err
    assert not (job / dj.CANCEL_FILE).exists() and not list(job.glob("*.tmp"))


def test_launch_records_the_cancel_capability_in_the_spec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, object]] = []
    monkeypatch.setattr(dj, "validate_spec", lambda spec, *a: seen.append(spec) or ["stop"])
    dj.main(["launch", "--name", "x", *_OK, "--", "cmd", "/c", "exit"])
    assert seen and seen[0]["cancel"] == dj.CANCEL_CAPABILITY


def test_concurrent_cancels_all_succeed_and_leave_no_temp_file(tmp_path: Path) -> None:
    import threading

    job = _orphan_job(tmp_path, state="running")
    rcs: list[int] = []

    def go() -> None:
        for _ in range(40):
            rcs.append(dj.main(["cancel", "t", "--reason", "race"]))

    threads = [threading.Thread(target=go) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert rcs == [0] * 160
    assert (job / dj.CANCEL_FILE).is_file() and not list(job.glob("*.tmp"))


def test_cancel_and_status_refuse_a_too_deeply_nested_status_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    job = _orphan_job(tmp_path, state="running")
    (job / "status.json").write_text("[" * 200_000, encoding="utf-8")
    capsys.readouterr()
    assert dj.main(["cancel", "t"]) == 1
    assert "unreadable" in capsys.readouterr().err and not (job / dj.CANCEL_FILE).exists()
    assert dj.main(["status", "t"]) == 1
    assert "unreadable" in capsys.readouterr().err


def test_launch_onto_an_existing_job_dir_is_refused_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    job = tmp_path / "jobs" / "x"
    job.mkdir(parents=True)
    (job / "spec.json").write_text("old", encoding="utf-8")
    monkeypatch.setattr(dj, "sweep_orphans", lambda: pytest.fail("launch went past the refusal"))
    assert dj.main(["launch", "--name", "x", *_OK, "--", "cmd", "/c", "exit"]) == 2
    assert "exists; pick a new --name" in capsys.readouterr().err
    assert (job / "spec.json").read_text(encoding="utf-8") == "old"


# --- being told when a job ends (build 19 sat finished from 20:44 to 23:35, 28 Dec 2026) ----------


def _watched(tmp_path: Path, state: str) -> Path:
    job = dj.JOBS_ROOT / "w"
    job.mkdir(parents=True, exist_ok=True)
    (job / "spec.json").write_text(json.dumps(_spec(tmp_path)), encoding="utf-8")
    body = {"state": state, "heartbeat": dj._now().isoformat(), "runner_pid": 1}
    (job / "status.json").write_text(json.dumps(body), encoding="utf-8")
    return job


def test_launch_refuses_to_start_a_job_nobody_would_hear_about(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert dj.main(["launch", "--name", "x", "--expect-line", "ok", "--", "tool"]) == 2
    assert "--watch" in capsys.readouterr().err
    assert not (dj.JOBS_ROOT / "x").exists()


@pytest.mark.parametrize(("end", "code"), [("done", 0), ("failed", 1), ("aborted", 1)])
def test_wait_returns_only_when_the_job_has_ended(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    end: str,
    code: int,
) -> None:
    job = _watched(tmp_path, "waiting")
    (job / "output.log").write_text("first\nlast line\n", encoding="utf-8")
    states = ["running", "running", end]
    monkeypatch.setattr(dj.time, "sleep", lambda _s: _watched(tmp_path, states.pop(0)))

    assert dj.main(["wait", "w"]) == code

    assert states == []
    out = capsys.readouterr().out
    assert f'"state": "{end}"' in out and "last line" in out
    assert '"state": "running"' not in out


def test_wait_gives_up_on_a_job_that_stops_reporting_but_not_on_one_bad_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    job = _watched(tmp_path, "running")
    slept: list[float] = []

    def tear_then_finish(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 1:
            (job / "status.json").write_text("{", encoding="utf-8")  # caught mid-write
        else:
            _watched(tmp_path, "done")

    monkeypatch.setattr(dj.time, "sleep", tear_then_finish)
    assert dj.main(["wait", "w"]) == 0 and len(slept) == 2

    (job / "status.json").write_text("{", encoding="utf-8")
    slept.clear()
    monkeypatch.setattr(dj.time, "sleep", slept.append)
    assert dj.main(["wait", "w"]) == 3
    assert len(slept) == dj.WAIT_STALE_POLLS - 1
    assert "stopped reporting" in capsys.readouterr().out


def test_launch_with_watch_stays_until_the_end_and_passes_the_result_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_schtasks(monkeypatch)
    monkeypatch.setattr(dj.time, "sleep", lambda _s: _watched(tmp_path, "failed"))
    argv = ["launch", "--name", "w", "--cwd", str(tmp_path), "--watch", "--expect-line", "ok"]
    assert dj.main([*argv, "--", "tool"]) == 1


@pytest.mark.parametrize("error", [PermissionError("held mid-replace"), TypeError("not a dict")])
def test_wait_counts_only_unreadable_polls_in_a_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    _watched(tmp_path, "done")
    limit = dj.WAIT_STALE_POLLS
    answers: list[int | Exception] = [error] * (limit - 1) + [2] + [error] * (limit - 1) + [0]

    def status(_a: object) -> int:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(dj, "status", status)
    monkeypatch.setattr(dj.time, "sleep", lambda _s: None)
    assert dj.main(["wait", "w"]) == 0
    assert answers == []


def test_wait_ends_with_the_orphan_code_and_shows_the_end_of_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    job = _watched(tmp_path, "running")
    (job / "output.log").write_text("\n".join(f"line {i}" for i in range(1, 21)), encoding="utf-8")
    monkeypatch.setattr(dj, "status", lambda _a: 4)
    monkeypatch.setattr(dj.time, "sleep", lambda _s: pytest.fail("a proved orphan has ended"))
    assert dj.main(["wait", "w"]) == 4
    out = capsys.readouterr().out
    assert "line 20" in out and "line 16" in out and "line 15" not in out


def test_wait_refuses_names_it_cannot_watch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(dj.time, "sleep", lambda _s: pytest.fail("nothing to wait for"))
    assert dj.main(["wait", "../elsewhere"]) == 2
    assert dj.main(["wait", "nope"]) == 1
    assert "no job named nope" in capsys.readouterr().err
