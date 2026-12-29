from __future__ import annotations

# Drives packaging/uv_sync_retry.ps1 (the build's uv-sync retry helpers) through a tiny PowerShell
# harness with FAKE uv output. Never runs uv or a build; the only process started is powershell.
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).parent.parent
_HELPER = _REPO_ROOT / "packaging" / "uv_sync_retry.ps1"
_PS = shutil.which("powershell") or shutil.which("pwsh")

pytestmark = pytest.mark.skipif(_PS is None, reason="PowerShell not available")

_PE_ERROR = (
    "error: Failed to update Windows PE resources: D:\\x\\.tmpAB\\uv-trampoline-25460.exe",
    "  Caused by: The system cannot open the device or file specified. (os error -2147024786)",
)
_OTHER_ERROR = ("error: No solution found when resolving dependencies",)


def _run(tmp_path: Path, body: str) -> dict[str, object]:
    """Run `body` after dot-sourcing the helper; the body must end by emitting JSON via $out."""
    harness = tmp_path / "harness.ps1"
    harness.write_text(
        f'. "{_HELPER}"\n{body}\n$out | ConvertTo-Json -Compress -Depth 5\n', encoding="utf-8"
    )
    assert _PS is not None
    proc = subprocess.run(  # noqa: S603 -- fixed args, hermetic harness in tmp_path
        [_PS, "-NoProfile", "-NonInteractive", "-File", str(harness)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])  # type: ignore[no-any-return]


def _ps_lines(lines: tuple[str, ...]) -> str:
    return "@(" + ",".join("'" + s.replace("'", "''") + "'" for s in lines) + ")"


def _retry_body(outcomes: list[tuple[int, tuple[str, ...]]], env: str = "no such folder") -> str:
    """PowerShell that feeds `outcomes` (exit, output) to the retry loop with a recording sleep."""
    queue = ",".join(f"@{{ExitCode={code}; Output={_ps_lines(out)}}}" for code, out in outcomes)
    return (
        f"$script:q = @({queue}); $script:i = 0; $script:sleeps = @(); $script:log = @()\n"
        f"$r = Invoke-UvSyncWithRetry -EnvironmentPath '{env}' "
        "-Invoke { $x = $script:q[$script:i]; $script:i++; "
        "$script:log += 'sync'; "
        "[pscustomobject]$x } -Sleep { param($s) $script:sleeps += $s } "
        "-RemoveEnvironment { $script:log += 'remove'; 'busy, retrying' }\n"
        "if (@($r).Count -ne 1) { throw 'text in the result' }\n"
        "$out = @{exit=$r.ExitCode; calls=$script:i; sleeps=@($script:sleeps); "
        "log=$script:log -join ' '}\n"
    )


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (_PE_ERROR, True),
        (("Failed to update Windows PE resources",), True),
        (("Caused by: ... (os error -2147024786)",), True),
        (_OTHER_ERROR, False),
        (("error: network unreachable (os error 10060)",), False),
        ((), False),
    ],
)
def test_transient_classification(tmp_path: Path, lines: tuple[str, ...], expected: bool) -> None:
    body = f"$out = @{{t = [bool](Test-TransientUvPeError -OutputLines {_ps_lines(lines)})}}"
    assert _run(tmp_path, body)["t"] is expected


def test_retries_twice_then_succeeds_with_backoff(tmp_path: Path) -> None:
    out = _run(
        tmp_path, _retry_body([(2, _PE_ERROR), (2, _PE_ERROR), (0, ("Installed 1 package",))])
    )
    assert out == {
        "exit": 0,
        "calls": 3,
        "sleeps": [5, 15],
        "log": "sync remove sync remove sync",
    }


def test_gives_up_after_three_attempts(tmp_path: Path) -> None:
    out = _run(tmp_path, _retry_body([(2, _PE_ERROR)] * 3))
    assert out["exit"] == 2
    assert out["log"] == "sync remove sync remove sync"


def test_other_failure_is_not_retried(tmp_path: Path) -> None:
    out = _run(tmp_path, _retry_body([(2, _OTHER_ERROR), (0, ())]))
    assert out == {"exit": 2, "calls": 1, "sleeps": [], "log": "sync"}


def test_success_first_try_never_sleeps(tmp_path: Path) -> None:
    out = _run(tmp_path, _retry_body([(0, ())]))
    assert out == {"exit": 0, "calls": 1, "sleeps": [], "log": "sync"}


@pytest.mark.parametrize("complete", [True, False])
def test_a_half_made_environment_is_refused(tmp_path: Path, complete: bool) -> None:
    """Its python.exe is uv's shared Python: build 20 filled that with 77 packages."""
    env = tmp_path / "an env"
    (env / "Scripts").mkdir(parents=True)
    (env / "Scripts" / "python.exe").write_bytes(b"")
    if complete:
        (env / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
    body = (
        f"$m = ''; try {{ Assert-OwnEnvironment -Path '{env}' }} catch {{ $m = \"$_\" }}\n"
        "$out = @{m = $m}"
    )
    message = str(_run(tmp_path, body)["m"])
    assert (message == "") is complete
    assert complete or "shared Python" in message


@pytest.mark.parametrize("folder", ["an env", "b[1]"])
def test_no_sync_starts_on_a_half_made_environment(tmp_path: Path, folder: str) -> None:
    """Also when a removal did nothing: checking after the sync is too late."""
    env = tmp_path / folder
    env.mkdir()
    body = _retry_body([(0, ())], str(env)).replace("$r = ", "$m = ''; try { $r = ", 1)
    body = body.replace("}\nif (@($r)", "} } catch { $m = \"$_\" }\nif ($m -eq '' -and @($r)", 1)
    body = body.replace("$out = @{", "$out = @{m=$m; ", 1)
    out = _run(tmp_path, body)
    assert "shared Python" in str(out["m"])
    assert out["calls"] == 0
    (env / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
    assert _run(tmp_path, body)["calls"] == 1


def test_a_retry_whose_removal_did_nothing_is_refused(tmp_path: Path) -> None:
    env = tmp_path / "env"
    body = _retry_body([(2, _PE_ERROR), (0, ())], str(env))
    body = body.replace("$script:log += 'sync'; ", f"$null = mkdir '{env}' -Force; ", 1)
    body = body.replace("$r = ", "$m = ''; try { $r = ", 1)
    body = body.replace("}\nif (@($r)", "} } catch { $m = \"$_\" }\nif ($m -eq '' -and @($r)", 1)
    body = body.replace("$out = @{", "$out = @{m=$m; ", 1)
    out = _run(tmp_path, body)
    assert "shared Python" in str(out["m"])
    assert out["calls"] == 1


@pytest.mark.parametrize("neighbour", [True, False])
def test_removal_takes_the_folders_name_literally(tmp_path: Path, neighbour: bool) -> None:
    text = _code(_REPO_ROOT / "packaging" / "build_installer.ps1")
    start = text.index("function Remove-DirectoryWithRetry {")
    function = text[start : text.index("\n}\n", start) + 3]
    (tmp_path / "b[1]").mkdir()
    if neighbour:
        (tmp_path / "b1").mkdir()
    target = str(tmp_path / "b[1]")
    _run(tmp_path, f"{function}\nRemove-DirectoryWithRetry -Path '{target}'\n$out = @{{}}")
    assert not (tmp_path / "b[1]").exists()
    assert (tmp_path / "b1").exists() is neighbour


@pytest.mark.parametrize(
    ("python", "uv", "blamed"),
    [
        ("{env}", "Using Python 3.12.12 environment at: {env}", ""),
        ("{env}", "Using Python 3.12.12 environment at: an env", ""),
        ("C:\\shared", "Using Python 3.12.12 environment at: {env}", "its python.exe says"),
        ("{env}", "Using Python 3.12.12 environment at: C:\\shared", "uv says"),
        ("{env}", "error: something else", "uv says ''"),
        ("", "Using Python 3.12.12 environment at: {env}", "its python.exe says ''"),
    ],
)
def test_the_build_fails_unless_the_target_is_its_environment(
    tmp_path: Path, python: str, uv: str, blamed: str
) -> None:
    env = tmp_path / "an env"
    env.mkdir()
    (env / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
    python, uv = python.format(env=env), uv.format(env=env)
    body = (
        f"Set-Location -LiteralPath '{tmp_path}'; $m = ''\n"
        f"try {{ Assert-InstallTarget -Path '{env}' -AskPython {{ '{python}' }} "
        f"-AskUv {{ '{uv}'; 'Would install 1 package' }} }} catch {{ $m = \"$_\" }}\n"
        "$out = @{m = $m}"
    )
    message = str(_run(tmp_path, body)["m"])
    assert blamed in message
    assert ("would not go into the build environment" in message) is bool(blamed)


def test_only_a_full_build_path_is_accepted(tmp_path: Path) -> None:
    """PowerShell and uv can take any other spelling for two different folders."""
    text = _code(_REPO_ROOT / "packaging" / "build_installer.ps1")
    check = next(ln for ln in text.splitlines() if ln.startswith("if ($BuildVenvPath -notmatch "))
    bad = ("~\\x", "", "  ", "x", ".\\x", "..\\x", "\\x", "/x", "C:x", "C:", " C:\\x")
    good = ("C:\\x", "d:/x y", "\\\\server\\share\\x")
    body = (
        f"$ok = @(); foreach ($BuildVenvPath in {_ps_lines(bad + good)}) "
        f"{{ try {{ {check}; $ok += $BuildVenvPath }} catch {{ }} }}\n$out = @{{ok = $ok}}"
    )
    assert _run(tmp_path, body)["ok"] == list(good)


def _code(script: Path) -> str:
    """The script without its comment lines."""
    lines = script.read_text(encoding="utf-8").splitlines()
    return "\n".join(ln for ln in lines if not ln.lstrip().startswith("#")) + "\n"


def test_build_script_wires_the_helper_and_keeps_flags() -> None:
    text = _code(_REPO_ROOT / "packaging" / "build_installer.ps1")
    assert 'uv_sync_retry.ps1"' in text
    assert "Invoke-UvSyncWithRetry" in text
    assert "Invoke-UvSyncWithRetry -EnvironmentPath $BuildVenvPath -RemoveEnvironment {" in text
    first = text.index("Remove-DirectoryWithRetry -Path $BuildVenvPath")
    assert first < text.index("$env:UV_PROJECT_ENVIRONMENT = $BuildVenvPath")
    removal = text[text.index("-RemoveEnvironment {") :].split("} -Invoke {")[0]
    assert "Remove-DirectoryWithRetry -Path $BuildVenvPath" in removal
    # Without --refresh, uv can still take this path for the shared Python after an accident.
    install = text.index('uv pip install --refresh --python "$BuildVenvPath')
    assert text.count("uv pip install") == 1
    rooted = text.index("if ($BuildVenvPath -notmatch ")
    assert rooted < first
    check = "Assert-InstallTarget -Path $BuildVenvPath\n"
    created = text.index("uv venv $BuildVenvPath }")
    sync = text.index("{ uv sync --extra ai --no-dev }")
    assert created < text.index(check) < sync < text.rindex(check) < install


# Stands in for uv: records each call. `venv` makes a real, empty environment with this Python.
_FAKE_UV = """
$script:calls = @(); $script:venvs = 0
function Start-Sleep { }
function uv {
    $script:calls += ($args -join ' ').Replace($BuildVenvPath, 'ENV')
    $global:LASTEXITCODE = 0
    if ($args[0] -eq 'venv') {
        $script:venvs++
        & '__PYTHON__' -m venv --without-pip $args[1]
        if ('__CASE__' -eq 'transient' -and $script:venvs -eq 1) {
            Remove-Item -LiteralPath (Join-Path $args[1] 'pyvenv.cfg')
            'error: Failed to update Windows PE resources'
            $global:LASTEXITCODE = 2
        }
        if ('__CASE__' -eq 'broken') { Set-Content (Join-Path $args[1] 'pyvenv.cfg') 'x' }
    } elseif ($args[0] -eq 'sync') {
        if ('__CASE__' -eq 'sync fails') { 'error: no'; $global:LASTEXITCODE = 2 }
    } elseif ('__CASE__' -eq 'shared') {
        'Using Python 3.12.12 environment at: C:\\shared'
    } else { "Using Python 3.12.12 environment at: $BuildVenvPath" }
}
"""
_ASK = "pip install --dry-run --refresh --python ENV\\Scripts\\python.exe pip"
_SYNC = "sync --extra ai --no-dev"
_NUITKA = "pip install --refresh --python ENV\\Scripts\\python.exe nuitka==1.0"


@pytest.mark.parametrize(
    ("case", "calls", "error"),
    [
        ("normal", ["venv ENV", _ASK, _SYNC, _ASK, _NUITKA], ""),
        ("transient", ["venv ENV", "venv ENV", _ASK, _SYNC, _ASK, _NUITKA], ""),
        ("shared", ["venv ENV", _ASK], "uv says 'C:\\shared'"),
        ("broken", ["venv ENV", _ASK], "its python.exe says"),
        ("sync fails", ["venv ENV", _ASK, _SYNC], "failed (exit 2)"),
    ],
)
def test_the_whole_step_installs_only_after_its_target_is_known(
    tmp_path: Path, case: str, calls: list[str], error: str
) -> None:
    packaging = _REPO_ROOT / "packaging"
    text = _code(packaging / "build_installer.ps1")
    step = text[text.index("function Remove-DirectoryWithRetry {") :]
    step = step[: step.index("$installedNuitka = ")].replace("$PSScriptRoot", str(packaging))
    fake = _FAKE_UV.replace("__PYTHON__", sys.executable).replace("__CASE__", case)
    body = (
        "$ErrorActionPreference = 'Stop'; $NuitkaVersion = '1.0'\n"
        f"$BuildVenvPath = '{tmp_path / 'an env'}'\n{fake}\n$m = ''\n"
        f'try {{\n{step}\n}} catch {{ $m = "$_" }}\n$out = @{{calls = $script:calls; m = $m}}'
    )
    out = _run(tmp_path, body)
    assert out["calls"] == calls
    assert error in str(out["m"])
    assert bool(out["m"]) is bool(error)
