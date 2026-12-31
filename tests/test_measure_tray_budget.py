"""The tray budget script must fail when a budget is broken, and measure what it says it does.

No tray is started: the child process, the clock and (for the verdicts) the samples are stand-ins.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the script reads Windows counters")

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "measure_tray_budget.py"
_MB = 2**20


@pytest.fixture
def budget() -> ModuleType:
    spec = importlib.util.spec_from_file_location("measure_tray_budget", _SCRIPT)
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
        self.terminated = False

    def poll(self) -> int | None:
        if self._alive_polls <= 0:
            self.returncode = 3
            return 3
        self._alive_polls -= 1
        return None

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float) -> int:
        return 0


def _run(
    budget: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    samples: list[tuple[float, float, float]],
    alive_polls: int = 1000,
) -> tuple[int, _Child, dict[str, object]]:
    child = _Child(alive_polls)
    seen: dict[str, object] = {}
    clock = [1000.0]
    feed: Iterator[tuple[float, float, float]] = iter(samples)

    def popen(command: list[str], cwd: str, env: dict[str, str]) -> _Child:
        seen["command"] = command
        seen["config"] = Path(cwd, "config.toml").read_text(encoding="utf-8")
        return child

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    def sample(pid: int) -> tuple[float, float, float]:
        assert pid == child.pid
        return next(feed)

    monkeypatch.setattr(budget.subprocess, "Popen", popen)
    monkeypatch.setattr(budget.time, "sleep", sleep)
    monkeypatch.setattr(budget.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(budget, "sample", sample)
    monkeypatch.setattr(
        sys, "argv", ["measure_tray_budget.py", "--seconds", "10", "--exe", "x.exe"]
    )
    return budget.main(), child, seen


def test_inside_both_budgets_passes_whatever_the_working_set(
    budget: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, child, seen = _run(
        budget, monkeypatch, [(66.0, 19.0, 1.0), (300.0, 19.0, 1.0), (300.0, 19.5, 1.0)]
    )
    assert code == 0
    assert "PASS" in capsys.readouterr().out
    assert child.terminated
    assert seen["command"] == ["x.exe", "tray"]
    assert "project_names" in str(seen["config"])  # without a list the tray would refuse to start


@pytest.mark.parametrize(
    "samples",
    [
        pytest.param([(66.0, 19.0, 1.0), (66.0, 25.0, 1.0), (66.0, 19.0, 1.0)], id="one-peak"),
        # 0.06 s of processor time in a 10 s window is 0.6% of one core.
        pytest.param([(66.0, 19.0, 1.0), (66.0, 19.0, 1.0), (66.0, 19.0, 1.06)], id="processor"),
    ],
)
def test_one_broken_budget_fails(
    budget: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    samples: list[tuple[float, float, float]],
) -> None:
    code, child, _ = _run(budget, monkeypatch, samples)
    assert code == 1
    assert "FAIL" in capsys.readouterr().out
    assert child.terminated


@pytest.mark.parametrize("alive_polls", [0, 1])
def test_a_tray_that_ends_early_is_never_a_pass(
    budget: ModuleType, monkeypatch: pytest.MonkeyPatch, alive_polls: int
) -> None:
    code, _, _ = _run(budget, monkeypatch, [(66.0, 19.0, 1.0)] * 3, alive_polls)
    assert code == 2


def test_private_memory_follows_what_this_process_takes(budget: ModuleType) -> None:
    before = budget.sample(os.getpid())
    block = bytearray(64 * _MB)
    after = budget.sample(os.getpid())
    grown = after[1] - before[1]
    assert 48 < grown < 96, f"private memory moved by {grown:.1f} MB for a block of 64 MB"
    assert after[2] >= before[2] > 0
    del block
