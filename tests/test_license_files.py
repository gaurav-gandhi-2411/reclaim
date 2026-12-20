"""ADR-0049: the core is Apache-2.0, with the data-deletion notice in NOTICE.

These pin the parts a later edit could silently break: LICENSE must stay the verbatim license text
(GitHub's detector reported the old MIT-plus-disclaimer file as NOASSERTION), the notice must keep
its warning, and the installer must both show the notice and ship both files for the /LICENSE
route.
"""

from __future__ import annotations

import hashlib
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# SHA-256 of https://www.apache.org/licenses/LICENSE-2.0.txt as fetched on 20 Dec 2026, with line
# endings normalised to LF (a checkout may convert them).
_APACHE_2_0_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"


def _lf_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def test_license_is_the_verbatim_apache_2_0_text() -> None:
    text = _lf_text(ROOT / "LICENSE")
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == _APACHE_2_0_SHA256


def test_notice_keeps_the_data_deletion_warning_and_points_at_the_license() -> None:
    text = _lf_text(ROOT / "NOTICE")
    assert "ADDITIONAL NOTICE — DATA-DELETION SOFTWARE, READ BEFORE USE" in text
    assert "YOU ARE RESPONSIBLE FOR MAINTAINING YOUR OWN BACKUPS" in text
    assert "Apache License, Version 2.0" in text
    assert "MIT License" not in text
    # Every numbered item of the warning, not just one: a verifier deleted item 2 (liability)
    # and only the full-text pin below caught it.
    for item in (
        "1. THE AUTHOR PROVIDES NO WARRANTY",
        "2. THE AUTHOR IS NOT LIABLE FOR ANY DATA LOSS",
        "3. YOU ARE RESPONSIBLE FOR MAINTAINING YOUR OWN BACKUPS",
        "4. This software defaults to a safe mode",
        "sections 7 and 8 of the Apache License, Version 2.0",
    ):
        assert item in text


# The notice is a legal text: any edit must be deliberate, so it is pinned in full (LF endings).
# Changing NOTICE means updating this hash in the same commit, with the reason in its message.
_NOTICE_SHA256 = "635e11e4e40667762e0ab82063da55cc6f4a0028261a48a63c0c0caaf8e9a22b"


def test_notice_text_is_pinned_in_full() -> None:
    text = _lf_text(ROOT / "NOTICE")
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == _NOTICE_SHA256


def test_package_metadata_declares_apache_2_0_and_both_files() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license"] == "Apache-2.0"
    assert project["license-files"] == ["LICENSE", "NOTICE"]


def test_installer_shows_the_notice_and_ships_both_files() -> None:
    lines = [line.strip() for line in _lf_text(ROOT / "packaging" / "reclaim.iss").splitlines()]
    assert r"LicenseFile=..\LICENSE" in lines
    assert r"InfoBeforeFile=..\NOTICE" in lines
    assert r'Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion' in lines
    assert r'Source: "..\NOTICE"; DestDir: "{app}"; Flags: ignoreversion' in lines
