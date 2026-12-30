from __future__ import annotations

# The header's one row needs 681 px (measured in Chrome, 31 Dec 2026). It made the whole page that
# wide in a narrower window. CI has no browser, so this only holds the rules that let it wrap.
import re
from pathlib import Path

CSS = Path(__file__).resolve().parents[1] / "src/reclaim/api/static/styles.css"


def test_the_header_wraps_before_it_is_too_wide() -> None:
    css = re.sub(r"/\*.*?\*/", "", CSS.read_text("utf-8"), flags=re.DOTALL)
    (block,) = re.findall(r"@media \(max-width: 800px\) \{\n(.*?)\n\}", css, re.DOTALL)
    rules = dict(re.findall(r"  (\.[\w-]+) \{\n([^}]*)\}", block))
    assert "flex-wrap: wrap;" in rules[".rc-header"]
    assert "position: static;" in rules[".rc-header"], "it scrolls away"
    assert "display" not in rules[".rc-header"]
    assert "flex-basis: 100%;" in rules[".rc-tagline"], "a row of its own"
    # It must win: no plain rule for the header after it.
    assert not re.search(r"^\.rc-(?:header|tagline) \{", css.split(block, 1)[1], re.MULTILINE)
