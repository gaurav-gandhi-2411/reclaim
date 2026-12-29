from __future__ import annotations

# Found 29 Dec 2026 with a test install: a program started by Setup inherits its RedirectionGuard
# and cannot open anything behind a junction that a normal user made.
import re
from pathlib import Path

_ISS = Path(__file__).parent.parent / "packaging" / "reclaim.iss"


def test_programs_started_by_setup_can_follow_the_users_junctions() -> None:
    script = _ISS.read_text(encoding="utf-8")
    assert re.search(r"^RedirectionGuard=no$", script, re.MULTILINE)
    # Only right because Setup never runs with more rights than the user.
    assert re.search(r"^PrivilegesRequired=lowest$", script, re.MULTILINE)
    assert "PrivilegesRequiredOverridesAllowed" not in script
