from __future__ import annotations

# A test build of the installer must not reach one entry of the installed app. On 1 Jan 2027 one
# did: it had its own AppId and folder, but Windows knows the sign-in entry, the links, the
# shortcuts, the tasks and the tray by the product's NAME, and the name was still the real one.
# Now everything follows from the name (identity.py), a test build asks for its account, and the
# compiler refuses a mix, a test build that does not ask, and the real app outside a release build.
import hashlib
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from reclaim.identity import CURRENT, TEST_ACCOUNT, Identity, installer_defines

_ROOT = Path(__file__).parent.parent
_ISCC = Path(r"C:\Program Files\Inno Setup 7\ISCC.exe")
_TEST_NAMES = ("Codename", "Later")
# What a test build may share with the product: both are names of files in the build folder.
_BUILD_FILES = {"OutputBaseFilename=reclaim-setup", "SetupIconFile=reclaim.ico"}
# Files inside a copy's own folder.
_OWN_FILES = re.compile(r"logs\\reclaim\.log|reclaim_index\.sqlite3")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _seen_by_the_compiler(identity: Identity) -> list[str]:
    """The script's lines without comments, with every value of identity.iss filled in."""
    defines = installer_defines(identity)
    values = dict(re.findall(r'^#define (\w+) "([^"]*)"$', defines, re.MULTILINE))
    text = (_ROOT / "packaging" / "reclaim.iss").read_text("utf-8")
    text = text.replace('#include "identity.iss"', defines)
    assert text.count("#include") == text.count('#include "which_product.iss"') == 2
    for key, value in values.items():
        text = text.replace("{#" + key + "}", value)
    lines = [ln.strip() for ln in text.splitlines()]
    return [ln for ln in lines if ln and not ln.startswith((";", "//", "#"))]


def _entries(identity: Identity) -> set[str]:
    """Everything the installer addresses outside its own folder, in lower case as Windows does."""
    found: set[str] = set()
    for line in _seen_by_the_compiler(identity):
        if line.startswith("Root:"):
            key, name = (
                re.search(r'Subkey: "([^"]*)"', line),
                re.search(r'ValueName: "([^"]*)"', line),
            )
            assert key is not None and name is not None, line
            found.add(f"value {key[1]} :: {name[1]}")
        elif line.startswith("Name: ") and "Filename:" in line:
            found.add("shortcut " + line.split('"')[1])
        elif line.startswith(("AppId=", "AppName=", "DefaultGroupName=")):
            found.add(line)
        found |= {
            f"task {t}" for t in re.findall(r"'([^']*(?:Check|Auto-Clean|Snapshot)[^']*)'", line)
        }
        found |= {f"window {w}" for w in re.findall(r"FindWindowByClassName\('([^']*)'\)", line)}
        found |= {f"program {p}" for p in re.findall(r"/IM ([^ ']+)", line)}
        # Not one that ends in `\`: the name or the AppId is put behind it, and the script does not
        # spell either out (the test after the next one).
        found |= {f"key {k}" for k in re.findall(r"'(Software\\[^']*[^'\\])'", line)}
        found |= {f"folder {f}" for f in re.findall(r"\{autopf\}\\([^'\"]+)", line)}
    return {entry.lower() for entry in found}


def test_the_list_of_entries_covers_the_five_that_were_overwritten() -> None:
    """Otherwise the comparison below could pass because it looks at nothing."""
    real = _entries(CURRENT)
    assert len(real) >= 20
    for entry in (
        r"value software\microsoft\windows\currentversion\run :: reclaim",
        r"value software\classes\reclaim-notify\shell\open\command :: ",
        r"value software\classes\reclaim-digest\shell\open\command :: ",
        r"shortcut {group}\reclaim",
        r"shortcut {group}\uninstall reclaim",
        "appid={{b6c1b6c7-6b6a-4e3b-9b7b-2b7e1e7c6a21}",
        "window diskspacetraywindow",
        "program reclaim.exe",
        "task reclaim disk space check",
    ):
        assert entry in real, entry


@pytest.mark.parametrize("name", _TEST_NAMES)
def test_a_test_build_shares_no_entry_with_the_installed_app(name: str) -> None:
    shared = _entries(CURRENT) & _entries(Identity(name))
    assert shared == set()


@pytest.mark.parametrize("name", _TEST_NAMES)
def test_nothing_of_the_real_app_is_left_in_a_test_build(name: str) -> None:
    """Also for entries the list above has no pattern for, as far as they spell the name out."""
    traces = re.compile(r"reclaim|DiskSpaceTray|B6C1B6C7", re.IGNORECASE)
    lines = [ln for ln in _seen_by_the_compiler(Identity(name)) if ln not in _BUILD_FILES]
    left = [_OWN_FILES.sub("", ln.replace(TEST_ACCOUNT, "")) for ln in lines]
    assert [ln for ln in left if traces.search(ln)] == []


_ASK_THE_APP = """
import json
from reclaim import autoclean_schedule, cli, growth_schedule, identity, notifications
from reclaim import task_health, tray, tray_win32
from reclaim.api import app
print(json.dumps([
    autoclean_schedule.task_name(), growth_schedule.task_name(),
    task_health.DISK_CHECK_TASK_PREFIX, notifications.TOAST_AUMID, notifications.DIGEST_SCHEME,
    notifications.SNOOZE_LAUNCH_URI, tray_win32.WINDOW_CLASS, tray_win32.MUTEX_NAME,
    autoclean_schedule.EXE_NAME, tray.DASHBOARD_PORT, cli._DEFAULT_PORT, app._DEFAULT_PORT,
]))
"""


def _names_in_the_app(tmp_path: Path, name: str) -> list[object]:
    """A copy of the program with one line changed, the way a test build is made."""
    src = tmp_path / name / "src"
    shutil.copytree(
        _ROOT / "src" / "reclaim",
        src / "reclaim",
        ignore=shutil.ignore_patterns("__pycache__", "models", "static"),
    )
    branding = src / "reclaim" / "branding.py"
    text, changed = re.subn(
        r'^PRODUCT_NAME = ".*"$',
        f'PRODUCT_NAME = "{name}"',
        branding.read_text("utf-8"),
        flags=re.M,
    )
    assert changed == 1
    branding.write_text(text, "utf-8")
    done = subprocess.run(  # noqa: S603 -- this Python, our own text
        [sys.executable, "-B", "-c", _ASK_THE_APP],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(src)},
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    answer: list[object] = json.loads(done.stdout.splitlines()[-1])
    return answer


def test_a_test_build_of_the_app_shares_no_name_either(tmp_path: Path) -> None:
    real = _names_in_the_app(tmp_path, CURRENT.name)
    test = _names_in_the_app(tmp_path, "Codename")
    assert [(a, b) for a, b in zip(real, test, strict=True) if a == b] == []
    assert real[6:8] == ["DiskSpaceTrayWindow", "Local\\DiskSpaceTraySingleton"]
    assert real[9:] == [8420, 8420, 8420]


def test_the_real_values_are_the_ones_installed_copies_use() -> None:
    """Another AppId: an update would become a second copy. Another window: it stays open."""
    real = Identity("Reclaim")
    assert real.app_id == "B6C1B6C7-6B6A-4E3B-9B7B-2B7E1E7C6A21"
    assert real.tray_window_class == "DiskSpaceTrayWindow"
    assert "[Code]" not in installer_defines(real)
    ids = {Identity(name).app_id for name in (*_TEST_NAMES, "Another", "Reclaim2")}
    assert len(ids) == 4 and real.app_id not in ids


def test_the_script_asks_twice_which_product_it_is_for() -> None:
    """Text only, so it also runs where Inno Setup is missing (CI)."""
    script = (_ROOT / "packaging" / "reclaim.iss").read_text("utf-8")
    parts = script.split('#include "which_product.iss"')
    assert len(parts) == 3
    # After the entries of [Setup]: before them there is nothing to read back.
    assert "\nAppId=" in parts[0] and "\nAppName=" in parts[0]
    assert parts[1].strip().startswith("[Languages]")
    assert parts[1].endswith("\n[Setup]\n")  # its comments would be read as Pascal
    assert parts[2].strip() == ""  # nothing behind the last one can change an answer
    check = (_ROOT / "packaging" / "which_product.iss").read_text("utf-8")
    real = Identity("Reclaim")
    values = {
        "RealName": ("MyAppName", real.name),
        "RealTitle": ('SetupSetting("AppName")', real.name),
        "RealSlug": ("MyAppSlug", real.slug),
        "RealExe": ("MyAppExeName", real.exe_name),
        "RealAppId": ('SetupSetting("AppId")', f"{{{{{real.app_id}}}"),
        "RealWindow": ("MyTrayWindowClass", real.tray_window_class),
        "RealPort": ("MyDashboardPort", "8420"),
    }
    directives = [ln.strip() for ln in check.splitlines() if not ln.lstrip().startswith(";")]
    assert [d.split(" ")[0] if "#error" in d else d for d in directives] == [
        "#define Plain(str S) Lowercase(Trim(StringChange(S, '\"', '')))",
        *(
            f'#define {key} GetSHA256OfString(Plain({asked})) == "{_sha256(value.lower())}"'
            for key, (asked, value) in values.items()
        ),
        "#define OfTheRealApp RealName + RealTitle + RealSlug + RealExe + RealAppId + RealWindow"
        " + RealPort",
        '#if Plain(SetupSetting("AppId")) == ""',
        "#error",
        "#elif OfTheRealApp == 7",
        "#ifndef TheInstalledProduct",
        "#error",
        "#endif",
        "#elif OfTheRealApp != 0",
        "#error",
        "#elif !defined(AsksForTheTestAccount)",
        "#error",
        "#endif",
    ]


def test_only_the_release_build_may_make_the_installer_of_the_real_app() -> None:
    build = (_ROOT / "packaging" / "build_installer.ps1").read_text("utf-8")
    line = (
        '& $InnoSetupCompiler "/DTheInstalledProduct" "/F$setupName" "$PSScriptRoot\\reclaim.iss"'
    )
    assert build.splitlines().count(line) == 1
    assert "#define TheInstalledProduct" not in installer_defines(CURRENT)
    assert "#define AsksForTheTestAccount" in installer_defines(Identity("Codename"))


_ASKED = "# --- Which product"


@pytest.mark.parametrize(
    ("name", "generated_for", "switch", "answer"),
    [
        ("Reclaim", "Reclaim", "$false", "reclaim-setup"),
        ("Codename", "Codename", "$true", "testbuild-setup"),
        ("Reclaim", "Reclaim", "$true", None),
        ("Codename", "Codename", "$false", None),
        ("Codename", "Reclaim", "$true", None),
        ("Later", "Codename", "$true", None),
        ("Reclaim", "Codename", "$false", None),
        ("Reclaim", "", "$false", None),
    ],
)
def test_the_release_script_stops_before_it_removes_or_builds_anything(
    tmp_path: Path, name: str, generated_for: str, switch: str, answer: str | None
) -> None:
    """A new name without the rest of a rename is a test build, and so is a names file that was not
    generated again: say so before hours of building, and before the last build is removed."""
    build = (_ROOT / "packaging" / "build_installer.ps1").read_text("utf-8")
    before, block, after = build.split(_ASKED)
    assert "Remove-Item" not in before
    assert "Remove-Item" in after
    for folder in ("packaging", "src/reclaim"):
        (tmp_path / folder).mkdir(parents=True)
    if generated_for:
        names = installer_defines(Identity(generated_for))
        (tmp_path / "packaging" / "identity.iss").write_text(names, "utf-8")
    (tmp_path / "src/reclaim/branding.py").write_text(f'PRODUCT_NAME = "{name}"\n', "utf-8")
    script = tmp_path / "packaging" / "asked.ps1"
    script.write_text(
        f'$ErrorActionPreference = "Stop"\n$TestBuild = {switch}\n{_ASKED}{block}\n'
        'Write-Output "went on: $productName $exeName $setupName"\n',
        "utf-8",
    )
    done = subprocess.run(  # noqa: S603 -- a fixed command on a script written above
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if answer is None:
        assert done.returncode != 0
        assert "went on" not in done.stdout
    else:
        assert done.stdout.strip() == f"went on: {name} {name.lower()}.exe {answer}", done.stderr


@pytest.mark.parametrize("switch", ["$false", "$true"])
def test_the_release_script_refuses_the_other_ones_port(tmp_path: Path, switch: str) -> None:
    """A names file where somebody changed only the port."""
    build = (_ROOT / "packaging" / "build_installer.ps1").read_text("utf-8")
    block = build.split(_ASKED)[1]
    name = "Codename" if switch == "$true" else "Reclaim"
    own, other = Identity(name).dashboard_port, 8420 if name == "Codename" else 8430
    for folder in ("packaging", "src/reclaim"):
        (tmp_path / folder).mkdir(parents=True)
    names = installer_defines(Identity(name))
    assert names.count(f'#define MyDashboardPort "{own}"') == 1
    (tmp_path / "packaging/identity.iss").write_text(
        names.replace(f'Port "{own}"', f'Port "{other}"'), "utf-8"
    )
    (tmp_path / "src/reclaim/branding.py").write_text(f'PRODUCT_NAME = "{name}"\n', "utf-8")
    script = tmp_path / "packaging" / "asked.ps1"
    script.write_text(
        f'$ErrorActionPreference = "Stop"\n$TestBuild = {switch}\n{_ASKED}{block}\n'
        'Write-Output "went on"\n',
        "utf-8",
    )
    done = subprocess.run(  # noqa: S603 -- a fixed command on a script written above
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode != 0 and "went on" not in done.stdout
    assert "8420 belongs to the installed app" in " ".join(done.stderr.split())


def test_a_test_build_has_a_port_of_its_own() -> None:
    real = Identity("Reclaim")
    assert real.dashboard_port == 8420 and real.may_listen_on(8420) and real.may_listen_on(9000)
    ports = {name: Identity(name).dashboard_port for name in (*_TEST_NAMES, "Another", "Reclaim2")}
    assert all(8430 <= port < 8530 for port in ports.values())
    assert len(set(ports.values())) > 1  # from the name, not one for all of them
    assert ports == {name: Identity(name.upper()).dashboard_port for name in ports}
    assert not Identity("Codename").may_listen_on(8420)
    assert Identity("Codename").may_listen_on(ports["Codename"])


def test_no_name_gives_a_test_build_the_installed_apps_port_or_its_neighbours() -> None:
    """rev-ex10 B3: a few sample names could miss a range that starts at 8420; 5,000 cannot."""
    ports = {Identity(f"Testbuild{i}").dashboard_port for i in range(5000)}
    assert min(ports) >= 8430 and max(ports) < 8530
    assert len(ports) == 100  # the whole range is used, so its ends are really tested


_LISTENING = """
import socket, sys, threading, time
import uvicorn
from reclaim import cli, tray
real_run = uvicorn.run
def run(app, host, port):
    def ask():
        for _ in range(100):
            try:
                socket.create_connection((host, port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        print("LISTENS", port, "ITS TRAY FINDS", tray.DASHBOARD_PORT, flush=True)
        server.should_exit = True
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="error"))
    threading.Thread(target=ask, daemon=True).start()
    server.run()
uvicorn.run = run
tray.DefaultActions.dashboard_is_up = staticmethod(lambda *_a: print("ASKED", flush=True))
tray._open_browser = lambda url: print("ASKED", url, flush=True)
sys.exit(cli.main(sys.argv[1:]))
"""


def _served(tmp_path: Path, name: str, *more: str) -> subprocess.CompletedProcess[str]:
    return _ran(tmp_path, name, "serve", *more)


def _ran(tmp_path: Path, name: str, *more: str) -> subprocess.CompletedProcess[str]:
    _names_in_the_app(tmp_path, name)  # makes the copy of the program
    here = tmp_path / name
    (here / "src" / "reclaim" / "api" / "static").mkdir(parents=True, exist_ok=True)
    command, *more = more
    arguments = [command, "--db", str(here / "i.sqlite3"), "--config", str(here / "config.toml")]
    arguments += ["--vault-dir", str(here / "vault"), "--manifest", str(here / "m.jsonl")]
    return subprocess.run(  # noqa: S603 -- this Python, our own text
        [sys.executable, "-B", "-c", _LISTENING, *arguments, *more],
        cwd=here,
        env={**os.environ, "PYTHONPATH": str(here / "src")},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_a_running_test_build_is_not_where_the_installed_app_looks(tmp_path: Path) -> None:
    """The program itself, started: where it listens, and where its tray would look."""
    own = Identity("Codename").dashboard_port
    done = _served(tmp_path, "Codename")
    assert f"LISTENS {own} ITS TRAY FINDS {own}" in done.stdout, done.stderr[-2000:]
    assert own != 8420


def test_a_test_build_told_to_use_the_installed_apps_port_does_not_start(tmp_path: Path) -> None:
    done = _served(tmp_path, "Codename", "--port", "8420")
    assert done.returncode == 1 and "LISTENS" not in done.stdout
    assert "port 8420 belongs to the installed app" in done.stderr


def test_the_login_check_runs_only_in_the_test_account_and_on_a_free_port(tmp_path: Path) -> None:
    """It cleans through port 8420. Here it stops at its first line; the rest is not started."""
    source = _ROOT / "packaging" / "smoke" / "ac3_login_diagnostic.ps1"
    text = source.read_text("utf-8-sig")
    first = text.index("if ([Environment]::UserName -ne 'ReclaimSmokeTest') { throw")
    port = text.index("if (Get-NetTCPConnection -LocalPort 8420 -State Listen")
    assert first < port < text.index("function Get-OwnApp") < text.index("Assert-NotExcluded $")
    acts = re.compile(r"Stop-Process|Invoke-RestMethod|Start-Process|New-Item")
    assert acts.search(re.sub(r"<#.*?#>", "", text[:port], flags=re.S)) is None
    assert text.count("Get-Process -Name 'reclaim'") == 1  # in Get-OwnApp
    script = tmp_path / "start.ps1"
    script.write_text(text[: text.index("# Exclusions fail closed")] + "Write-Output 'went on'\n")
    done = subprocess.run(  # noqa: S603 -- a fixed command on a script written above
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],  # noqa: S607
        env={**os.environ, "USERNAME": "ReclaimSmokeTest"},  # a variable anyone can set
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode != 0 and "went on" not in done.stdout


# This account's program folder as Windows knows it; the script does not read $env:LOCALAPPDATA.
_KNOWN = "$([Environment]::GetFolderPath('LocalApplicationData'))"
# Who runs which process, as Windows would say: 3 and 4 are this account's, 5 is another's.
_OWNERS = """function Get-ProcessOwnerSid([int]$Id) {
        if ($Id -in 3, 4) { [Security.Principal.WindowsIdentity]::GetCurrent().User.Value }
        elseif ($Id -eq 5) { 'S-1-5-21-1-2-3-1001' }
    }"""


def _login_check(tmp_path: Path, fakes: str, start: str, end: str, then: str) -> str:
    """Runs one piece of the script, `start` up to `end`, behind made-up Windows answers."""
    text = (_ROOT / "packaging" / "smoke" / "ac3_login_diagnostic.ps1").read_text("utf-8-sig")
    script = tmp_path / "piece.ps1"
    script.write_text(fakes + text[text.index(start) : text.index(end)] + then, encoding="utf-8")
    done = subprocess.run(  # noqa: S603 -- a fixed command on a script written above
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return " ".join((done.stdout + done.stderr).split())


@pytest.mark.parametrize("busy", [True, False])
def test_the_login_check_does_not_start_on_a_port_in_use(tmp_path: Path, busy: bool) -> None:
    fake = f"function Get-NetTCPConnection {{ {'[pscustomobject]@{OwningProcess=9}' * busy} }}\n"
    said = _login_check(
        tmp_path,
        fake,
        "if (Get-NetTCPConnection -LocalPort 8420",
        "function Get-OwnApp",
        "Write-Output 'went on'\n",
    )
    assert ("went on" in said) is not busy and ("Port 8420 is in use" in said) is busy


@pytest.mark.parametrize(
    ("owners", "sent"), [((3,), True), ((1,), False), ((3, 1), False), ((), False)]
)
def test_the_login_check_sends_nothing_to_another_accounts_app(
    tmp_path: Path, owners: tuple[int, ...], sent: bool
) -> None:
    """Another account can open its dashboard while the script runs."""
    got: list[tuple[str, str, bytes]] = []

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            got.append((self.path, self.headers["X-Mark"], body))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"answer": "yes"}')

        def log_message(self, *_args: object) -> None: ...

    listening = " ".join(f"[pscustomobject]@{{ OwningProcess = {n} }};" for n in owners)
    fakes = f"""function Get-NetTCPConnection {{ {listening} }}
    function Get-Process {{
        [pscustomobject]@{{ Id = 1; Path = $null }}
        [pscustomobject]@{{ Id = 3; Path = "{_KNOWN}\\Programs\\x\\reclaim.exe" }}
    }}
    {_OWNERS}
    """
    with http.server.HTTPServer(("127.0.0.1", 0), Answer) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        ask = (
            f'(Invoke-RestMethod -Uri "http://127.0.0.1:{server.server_port}/api/apply" '
            "-Method Post -ContentType 'application/json' -Headers @{'X-Mark' = 'm'} "
            "-Body '{}' -TimeoutSec 10 -ErrorAction Stop).answer\n"
        )
        end = "# Exclusions fail closed"
        said = _login_check(tmp_path, fakes, "function Get-OwnApp", end, ask)
        server.shutdown()
    assert got == ([("/api/apply", "m", b"{}")] if sent else []), said
    assert said == "yes" if sent else "Nothing was sent." in said


def test_every_request_of_the_login_check_goes_through_that_question() -> None:
    text = (_ROOT / "packaging" / "smoke" / "ac3_login_diagnostic.ps1").read_text("utf-8-sig")
    code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    assert code.count("function Invoke-RestMethod {") == 1
    assert code.count("\\Invoke-RestMethod") == 1  # the cmdlet itself, inside that function
    assert code.index("function Invoke-RestMethod {") < code.index("Invoke-RestMethod -Uri")
    other = r"Invoke-WebRequest|\birm\b|\biwr\b|\bcurl\b|WebClient|HttpClient|TcpClient|WebRequest"
    assert re.findall(other, code) == []


def test_a_test_build_does_not_open_the_installed_apps_page(tmp_path: Path) -> None:
    """`dashboard --open-digest` asks the port whether a dashboard is up, then opens the page."""
    done = _ran(tmp_path, "Codename", "dashboard", "--open-digest", "--port", "8420")
    assert done.returncode == 1 and "LISTENS" not in done.stdout and "ASKED" not in done.stdout
    assert "port 8420 belongs to the installed app" in done.stderr


def test_the_sign_in_script_ends_only_its_own_accounts_app(tmp_path: Path) -> None:
    text = (_ROOT / "packaging" / "smoke" / "ac3_login_diagnostic.ps1").read_text("utf-8-sig")
    own = text[text.index("function Get-OwnApp") : text.index("# Exclusions fail closed")]
    ends = [line.strip() for line in text.splitlines() if re.search(r"Stop-Process -Id", line)]
    guarded = ("if ($ownPid -in (Get-OwnApp).Id) {", "Get-OwnApp | ForEach-Object {")
    from_own = "$staleProcs = @(Get-OwnApp)"
    assert from_own in text and text.count("$staleProcs =") == 1
    for line in ends:
        assert any(g in line for g in guarded) or line.startswith("Stop-Process -Id $p.Id"), line
    code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in code if "taskkill" in line.lower()]
    # Another account's process: no path. Another program of this account: another folder.
    fakes = f"""function Get-Process {{
        [pscustomobject]@{{ Id = 1; Path = $null }}
        [pscustomobject]@{{ Id = 2; Path = 'C:\\Users\\other\\AppData\\Local\\x\\reclaim.exe' }}
        [pscustomobject]@{{ Id = 3; Path = "{_KNOWN}\\Programs\\x\\reclaim.exe" }}
        [pscustomobject]@{{ Id = 4; Path = "{_KNOWN}-2\\x\\reclaim.exe" }}
        [pscustomobject]@{{ Id = 5; Path = "{_KNOWN}\\Programs\\y\\reclaim.exe" }}
    }}
    {_OWNERS}
    """
    script = tmp_path / "own.ps1"
    script.write_text(fakes + own + "(Get-OwnApp).Id\n", encoding="utf-8")
    done = subprocess.run(  # noqa: S603 -- a fixed command on a script written above
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.stdout.split() == ["3"], done.stderr  # 4: another folder, 5: another account


@pytest.mark.parametrize("name", ["reclaim", "RECLAIM", "Reclaim ", "Re claim", "", "A-b"])
def test_a_name_windows_could_take_for_the_real_one_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="not a usable product name"):
        Identity(name)


def test_an_entry_of_a_new_kind_is_noticed() -> None:
    """The comparison above reads these places only. Another one needs a pattern in `_entries`."""
    lines = _seen_by_the_compiler(CURRENT)
    sections = {ln for ln in lines if re.fullmatch(r"\[\w+\]", ln)}
    assert sections == {
        *("[Setup]", "[Languages]", "[Tasks]", "[Files]", "[Registry]", "[Icons]", "[Run]"),
        "[Code]",
    }
    writes = re.compile(r"(?:Reg(?:Write|Delete)\w+|SetIniString|CreateShellLink)\([^;]*")
    assert sorted({m[0] for ln in lines for m in writes.finditer(ln)}) == [
        "RegDeleteKeyIfEmpty(HKEY_CURRENT_USER, 'Software\\' + Name)",
        "RegDeleteKeyIfEmpty(HKEY_CURRENT_USER, 'Software\\Reclaim')",
        "RegDeleteValue(HKEY_CURRENT_USER, 'Software\\' + Name, 'KeptFolder')",
        "RegDeleteValue(HKEY_CURRENT_USER, 'Software\\Reclaim', 'KeptFolder')",
        "RegWriteStringValue(HKEY_CURRENT_USER, 'Software\\Reclaim', 'KeptFolder', Folder) then",
    ]


# Spelled out, also the account: with the constant from identity.py any other account would pass.
_ACCOUNT_QUESTION = """
[Code]
<event('InitializeSetup')>
function TestBuildIsInItsAccount(): Boolean;
begin
  Result := CompareText(GetUserNameString, 'ReclaimSmokeTest') = 0;
  if Result then Exit;
  Log('This is a test build, and this is not its Windows account. Nothing was changed.');
  if not WizardSilent then
    MsgBox('This is a test build. It installs only in the Windows account ' +
      'ReclaimSmokeTest. Nothing was changed.', mbCriticalError, MB_OK);
end;

[Setup]
#define AsksForTheTestAccount
"""


def test_the_generated_file_holds_the_names_and_for_a_test_build_the_question() -> None:
    """The file is part of the installer script: a section in it would run on every user's PC."""
    line = re.compile(r'#define My\w+ "[^"]+"')
    real = installer_defines(CURRENT).splitlines()
    assert real[0].startswith("; Generated by")
    assert len(real) == 7 and all(line.fullmatch(ln) for ln in real[1:])
    test = installer_defines(Identity("Codename"))
    names, question = test[: test.index("\n[Code]")], test[test.index("\n[Code]") :]
    assert all(line.fullmatch(ln) for ln in names.splitlines()[1:])
    assert question == _ACCOUNT_QUESTION


def _compile(
    tmp_path: Path, script: str, generated: str, *switches: str
) -> subprocess.CompletedProcess[str]:
    """Compiles without writing an installer (`/O-`), and runs nothing."""
    packaging = tmp_path / "packaging"
    dist = packaging / "build" / "entry_point.dist"
    dist.mkdir(parents=True)
    (dist / "placeholder.txt").write_text("x", "utf-8")
    for source in (_ROOT / "packaging").iterdir():
        if source.is_file():
            shutil.copy(source, packaging / source.name)
    for name in ("LICENSE", "NOTICE", "NOTICES.md"):
        shutil.copy(_ROOT / name, tmp_path / name)
    (packaging / "reclaim.iss").write_text(script, "utf-8")
    (packaging / "identity.iss").write_text(generated, "utf-8")
    return subprocess.run(  # noqa: S603 -- a fixed program, our own file
        [str(_ISCC), "/O-", "/Q", *switches, str(packaging / "reclaim.iss")],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


_TOGETHER, _RELEASE, _ACCOUNT = "do not belong together", "installer of the real app", "has to ask"


@pytest.mark.skipif(not _ISCC.is_file(), reason="Inno Setup 7 is not installed here")
@pytest.mark.parametrize(
    ("case", "refused"),
    [
        ("release build", None),
        ("test build", None),
        ("real app, not the release build", _RELEASE),
        ("1 January: own id in the script", _TOGETHER),
        ("1 January: own id in the generated file", _TOGETHER),
        ("the same tool today: nothing was replaced", _RELEASE),
        ("other name, real id", _TOGETHER),
        ("other name and id, real program", _TOGETHER),
        ("other window only", _TOGETHER),
        ("real id in quotes", _TOGETHER),
        ("real id in a second [Setup]", "no AppId"),
        ("no id at all", "no AppId"),
        ("real name as the title", _TOGETHER),
        ("real name defined later", _TOGETHER),
        ("real name with a space behind it", _TOGETHER),
        ("test build without its account", _ACCOUNT),
        ("test build on the real port", _TOGETHER),
        ("real app on another port", _TOGETHER),
    ],
)
def test_the_compiler_refuses_what_could_reach_the_installed_app(
    tmp_path: Path, case: str, refused: str | None
) -> None:
    script = (_ROOT / "packaging" / "reclaim.iss").read_text("utf-8")
    real, codename = CURRENT, Identity("Codename")
    generated, test = installer_defines(real), installer_defines(codename)
    switches: list[str] = []
    if case == "release build":
        switches = ["/DTheInstalledProduct"]
    elif case == "test build":
        generated = test
    elif case == "1 January: own id in the script":
        script = script.replace("AppId={#MyAppId}", f"AppId={{{{{codename.app_id}}}")
    elif case == "1 January: own id in the generated file":
        generated = generated.replace(real.app_id, codename.app_id)
    elif case == "the same tool today: nothing was replaced":
        script = script.replace(real.app_id, codename.app_id).replace("Reclaim", "Codename")
    elif case == "other name, real id":
        generated = test.replace(codename.app_id, real.app_id)
    elif case == "other name and id, real program":
        generated = generated.replace(real.app_id, codename.app_id)
        generated = generated.replace('MyAppName "Reclaim"', 'MyAppName "Codename"')
    elif case == "other window only":
        generated = generated.replace("DiskSpaceTrayWindow", "AnotherWindow")
        switches = ["/DTheInstalledProduct"]
    elif case == "test build on the real port":
        generated = test.replace(f'Port "{codename.dashboard_port}"', 'Port "8420"')
        assert generated != test
    elif case == "real app on another port":
        generated = generated.replace('Port "8420"', 'Port "8430"')
        switches = ["/DTheInstalledProduct"]
    elif case == "real id in quotes":
        generated = test
        script = script.replace("AppId={#MyAppId}", f'AppId="{{{{{real.app_id}}}"')
    elif case == "real id in a second [Setup]":
        generated = test
        script = script.replace("AppId={#MyAppId}\n", "")
        script = script.replace(
            "\n[Languages]", f"\n[Setup]\nAppId={{{{{real.app_id}}}\n\n[Languages]"
        )
    elif case == "no id at all":
        generated, script = test, script.replace("AppId={#MyAppId}\n", "")
    elif case == "real name as the title":
        generated, script = test, script.replace("AppName={#MyAppName}", "AppName=Reclaim")
    elif case == "real name defined later":
        generated = test
        script = script.replace("\n[Languages]", '\n#define MyAppName "Reclaim"\n[Languages]')
    elif case == "real name with a space behind it":
        generated = test.replace('MyAppName "Codename"', 'MyAppName "Reclaim "')
    elif case == "test build without its account":
        generated = test[: test.index("[Code]")]
    done = _compile(tmp_path, script, generated, *switches)
    output = done.stdout + done.stderr
    assert (done.returncode == 0) is (refused is None), output
    assert refused is None or refused in output, output


def test_the_login_check_sends_nothing_when_the_program_folder_variable_is_set_to_another_account(
    tmp_path: Path,
) -> None:
    """rev-ex10 M2: elevated, Windows gives the path of another account's process, and
    LOCALAPPDATA is a variable anyone can set. Neither makes that app this account's own."""
    got: list[str] = []

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            got.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"answer": "yes"}')

        def log_message(self, *_args: object) -> None: ...

    other = "C:\\Users\\SomeoneElse\\AppData\\Local"
    fakes = f"""$env:LOCALAPPDATA = '{other}'
    function Get-NetTCPConnection {{ [pscustomobject]@{{ OwningProcess = 7 }} }}
    function Get-Process {{
        [pscustomobject]@{{ Id = 7; Path = '{other}\\Programs\\x\\reclaim.exe' }}
    }}
    {_OWNERS}
    """
    with http.server.HTTPServer(("127.0.0.1", 0), Answer) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        ask = (
            f'(Invoke-RestMethod -Uri "http://127.0.0.1:{server.server_port}/api/apply" '
            "-Method Post -ContentType 'application/json' -Body '{}' -TimeoutSec 10 "
            "-ErrorAction Stop).answer\n"
        )
        said = _login_check(tmp_path, fakes, "function Get-OwnApp", "# Exclusions fail closed", ask)
        server.shutdown()
    assert got == [] and "Nothing was sent." in said, said


def test_the_login_check_refuses_administrator_rights_before_it_asks_about_any_app() -> None:
    text = (_ROOT / "packaging" / "smoke" / "ac3_login_diagnostic.ps1").read_text("utf-8-sig")
    refusal = text.index('throw "Run this without administrator rights. Nothing was changed."')
    port = text.index("if (Get-NetTCPConnection -LocalPort 8420 -State Listen")
    assert port < refusal < text.index("function Get-OwnApp") < text.index("Assert-NotExcluded $")
    assert "IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)" in text[port:refusal]


def test_the_task_the_login_check_starts_is_named_after_the_account_windows_says(
    tmp_path: Path,
) -> None:
    """rev-ex10 L3: not after $env:USERNAME."""
    text = (_ROOT / "packaging" / "smoke" / "ac3_login_diagnostic.ps1").read_text("utf-8-sig")
    code = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    assert not [ln for ln in code if "$env:USERNAME" in ln]
    start = text.index("$taskName = ")
    line = text[start : text.index("\n", start)]
    script = tmp_path / "task.ps1"
    script.write_text(line + "\nWrite-Output $taskName\n", encoding="utf-8")
    done = subprocess.run(  # noqa: S603 -- a fixed command on a script written above
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],  # noqa: S607
        env={**os.environ, "USERNAME": "SomeoneElse"},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert "SomeoneElse" not in done.stdout and done.stdout.startswith(
        "Reclaim Disk Space Check ("
    ), done.stderr
