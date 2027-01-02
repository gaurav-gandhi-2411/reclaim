from __future__ import annotations

# Until 30 Dec 2026 an eval denied its own user everything on a folder (`icacls /deny ...:(F)`).
# That also denies changing the permissions back: neither the test, nor pytest, nor the user could
# remove it, and 44 such trees had piled up in %TEMP%. Denying reading is what a scan runs into.
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_DENY = re.compile(r"""["'\s]/deny["'\s,]+(?P<who>[^,\]\n]*)""")
_INHERIT = {"OI", "CI", "IO", "NP"}


def _rights_denied(code: str) -> list[set[str]]:
    """What each `/deny` takes away, apart from who it is for and how it is inherited."""
    found = []
    for match in _DENY.finditer(code):
        groups = re.findall(r"\(([A-Z,]+)\)", match["who"])
        short = re.findall(r":([A-Z]+)\b", match["who"])
        found.append({r for group in [*groups, *short] for r in group.split(",")} - _INHERIT)
    return found


def test_no_test_locks_a_folder_for_good() -> None:
    files = [
        p
        for folder in ("tests", "evals", "scripts", "packaging/smoke")
        for p in (_ROOT / folder).rglob("*")
        if p.suffix in {".py", ".ps1", ".sh"} and p != Path(__file__).resolve()
    ]
    denied = {p.name: _rights_denied(p.read_text("utf-8", errors="replace")) for p in files}
    denied = {name: rights for name, rights in denied.items() if rights}
    assert {"build_scale_tree.py", "test_relocate.py", "test_scan_excluded_folders.py"} <= set(
        denied
    )
    assert {name: r for name, r in denied.items() if any(one != {"RD"} for one in r)} == {}


@pytest.mark.parametrize(
    "line",
    [
        '["icacls", str(path), "/deny", f"{username}:(OI)(CI)(F)"]',
        '["icacls", p, "/deny", "*S-1-1-0:F"]',
        '["icacls", p, "/deny", f"{u}:(RD,WDAC)"]',
        "icacls $path /deny Everyone:(OI)(CI)(DE)",
        '["icacls", p, "/deny", rights]',
    ],
)
def test_the_check_sees_every_way_to_write_it(line: str) -> None:
    (rights,) = _rights_denied(line)
    assert rights != {"RD"}
