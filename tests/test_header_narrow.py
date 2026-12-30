from __future__ import annotations

# The header's one row needs 657 px (measured in Chrome, 30 Dec 2026). It made the whole page that
# wide in a narrower window. CI has no browser, so this only holds the rule that lets it wrap.
import re
from pathlib import Path

CSS = Path(__file__).resolve().parents[1] / "src/reclaim/api/static/styles.css"


def test_the_header_wraps_before_it_is_too_wide() -> None:
    css = CSS.read_text("utf-8")
    rules = re.findall(r"@media \(max-width: (\d+)px\) \{\n  \.rc-header \{([^}]*)\}", css)
    assert [int(width) for width, body in rules if "flex-wrap: wrap;" in body] == [700]
    assert css.index("@media (max-width: 700px)") > css.index("\n.rc-header {"), "it must win"
