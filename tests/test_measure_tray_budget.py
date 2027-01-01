"""The tray budget script must fail when a budget is broken, and measure what it says it does.

No tray is started: the child process, the clock and (for the verdicts) the samples are stand-ins.
"""

from __future__ import annotations

import ctypes
import importlib.util
import os
import sys
import time
import tomllib
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the script reads Windows counters")

_REPO = Path(__file__).resolve().parents[1]
_MB = 2**20
_Sample = tuple[float, float, float]


@pytest.fixture
def budget() -> ModuleType:
    script = _REPO / "scripts" / "measure_tray_budget.py"
    spec = importlib.util.spec_from_file_location("measure_tray_budget", script)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Child:
    """Stands in for the tray; `alive_polls` is how often it still answers that it runs."""

    pid = 4242

    def __init__(self, alive_polls: int) -> None:
        self._alive_polls = alive_polls
        self.returncode: int | None = None
        self.ended: list[str] = []

    def poll(self) -> int | None:
        if self._alive_polls <= 0:
            self.returncode = 3
            return 3
        self._alive_polls -= 1
        return None

    def terminate(self) -> None:
        self.ended.append("terminate")

    def wait(self, timeout: float) -> int:
        self.ended.append("wait")
        return 0


class _Run:
    """One run of the script's `main` for a 10 s window: a first sample and two in the window."""

    def __init__(self, budget: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
        self.budget = budget
        self.child = _Child(alive_polls=1000)
        self.command: list[str] = []
        self.env: dict[str, str] = {}
        self.config: dict[str, dict[str, list[str]]] = {}
        self.sampled_at: list[float] = []
        self._clock = 1000.0
        self._monkeypatch = monkeypatch

    def _popen(self, command: list[str], cwd: str, env: dict[str, str]) -> _Child:
        self.command = command
        self.env = env
        self.config = tomllib.loads(Path(cwd, "config.toml").read_text(encoding="utf-8"))
        return self.child

    def _sleep(self, seconds: float) -> None:
        self._clock += seconds

    def main(self, samples: list[_Sample], *arguments: str) -> int:
        feed = iter(samples)

        def sample(pid: int) -> _Sample:
            assert pid == self.child.pid
            self.sampled_at.append(self._clock - 1000.0)
            try:
                return next(feed)
            except StopIteration:
                raise OSError("cannot open the process") from None

        patch: Callable[..., None] = self._monkeypatch.setattr
        patch(self.budget.subprocess, "Popen", self._popen)
        patch(self.budget.time, "sleep", self._sleep)
        patch(self.budget.time, "monotonic", lambda: self._clock)
        patch(self.budget, "sample", sample)
        patch(sys, "argv", ["measure_tray_budget.py", "--seconds", "10", *arguments])
        code: int = self.budget.main()
        return code


@pytest.fixture
def run(budget: ModuleType, monkeypatch: pytest.MonkeyPatch) -> _Run:
    return _Run(budget, monkeypatch)


def test_just_inside_both_budgets_passes_whatever_the_working_set(
    run: _Run, capsys: pytest.CaptureFixture[str]
) -> None:
    # 0.04 s of processor time in a window of 10 s is 0.4% of one core.
    code = run.main([(66.0, 19.0, 1.0), (300.0, 19.0, 1.0), (300.0, 24.9, 1.04)], "--exe", "x.exe")
    assert code == 0
    assert "PASS" in capsys.readouterr().out
    assert run.child.ended == ["terminate", "wait"]
    assert run.command == ["x.exe", "tray"]
    assert run.sampled_at == [10.0, 15.0, 20.0]  # the start of the tray is not judged


@pytest.mark.parametrize(
    "samples",
    [
        pytest.param([(66.0, 19.0, 1.0), (66.0, 25.0, 1.0), (66.0, 19.0, 1.0)], id="one-peak"),
        pytest.param([(66.0, 19.0, 1.0), (66.0, 19.0, 1.0), (66.0, 19.0, 1.051)], id="processor"),
    ],
)
def test_one_broken_budget_fails(
    run: _Run, capsys: pytest.CaptureFixture[str], samples: list[_Sample]
) -> None:
    assert run.main(samples) == 1
    assert "FAIL" in capsys.readouterr().out
    assert run.child.ended == ["terminate", "wait"]


def test_a_source_run_starts_this_checkout_with_an_exclusion_list(run: _Run) -> None:
    assert run.main([(66.0, 19.0, 1.0)] * 3) == 0
    base = getattr(sys, "_base_executable", sys.executable)
    assert run.command == [base, "-m", "reclaim.tray"]
    assert run.env["PYTHONPATH"] == str(_REPO / "src")
    assert run.env.keys() >= os.environ.keys()
    assert run.config["exclusions"]["project_names"]  # without a list the tray refuses to start


@pytest.mark.parametrize("alive_polls", [0, 1])
def test_a_tray_that_ends_early_is_never_a_pass(run: _Run, alive_polls: int) -> None:
    run.child = _Child(alive_polls)
    assert run.main([(66.0, 19.0, 1.0)] * 3) == 2


def test_the_tray_is_ended_when_measuring_fails(run: _Run) -> None:
    with pytest.raises(OSError, match="cannot open"):
        run.main([(66.0, 19.0, 1.0)])
    assert run.child.ended == ["terminate", "wait"]


def test_sample_tells_private_memory_from_the_working_set(budget: ModuleType) -> None:
    """Memory that is reserved for this process but never written to is private and not resident."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.VirtualAlloc.restype = ctypes.c_void_p
    kernel32.VirtualAlloc.argtypes = [
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_ulong,
        ctypes.c_ulong,
    ]
    kernel32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong]
    commit_and_reserve, read_write, release = 0x3000, 0x04, 0x8000

    before = budget.sample(os.getpid())
    block = kernel32.VirtualAlloc(None, 64 * _MB, commit_and_reserve, read_write)
    assert block
    try:
        taken = budget.sample(os.getpid())
    finally:
        assert kernel32.VirtualFree(block, 0, release)
    given_back = budget.sample(os.getpid())

    assert 48 < taken[1] - before[1] < 96
    assert abs(taken[0] - before[0]) < 32
    assert taken[1] - given_back[1] > 32  # the figure of now, not the highest so far


def test_sample_reads_all_processor_time_of_the_process(budget: ModuleType) -> None:
    earlier = time.process_time()
    cpu = budget.sample(os.getpid())[2]
    later = time.process_time()
    assert earlier - 0.05 <= cpu <= later + 0.05
    assert earlier > 0.1  # otherwise the line above would accept nearly anything
