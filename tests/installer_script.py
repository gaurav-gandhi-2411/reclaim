from __future__ import annotations

# packaging/reclaim.iss with the product's name filled in, as Inno Setup's preprocessor does it
# (test_identity.py checks that the script takes the names from identity.iss and nowhere else).
# `{#MyAppExeName}` stays: the tests check that no command spells the exe out.
import re
from pathlib import Path

_PACKAGING = Path(__file__).parent.parent / "packaging"


def installer_script() -> str:
    names = dict(
        re.findall(
            r'^#define (\w+) "([^"]*)"$',
            (_PACKAGING / "identity.iss").read_text(encoding="utf-8"),
            re.MULTILINE,
        )
    )
    text = (_PACKAGING / "reclaim.iss").read_text(encoding="utf-8")
    for key, value in names.items():
        if key != "MyAppExeName":
            text = text.replace("{#" + key + "}", value)
    return text
