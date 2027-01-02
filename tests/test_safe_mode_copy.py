from __future__ import annotations

# The first-run screen and "How this works" said that in safe mode nothing is ever permanently
# deleted. The one-click cache clean and the weekly clean delete at once in every mode (ADR-0034):
# a move to the Recycle Bin would free no space. Found on 2 Jan 2027 while checking the tester guide.
import re
from pathlib import Path

from reclaim import regenerable

PAGE = Path(__file__).parent.parent / "src" / "reclaim" / "api" / "templates" / "index.html"


def _dialog(text: str, element_id: str) -> str:
    start = text.index(f'id="{element_id}"')
    return text[start : text.index("</div>\n  </div>", start)]


def test_the_page_never_says_that_safe_mode_deletes_nothing_for_good() -> None:
    text = PAGE.read_text(encoding="utf-8")
    for claim in ("never a permanent delete", "Nothing is permanently deleted by default"):
        assert claim not in text
    assert not re.search(r"everything goes to the (Windows )?Recycle Bin\.", text)


def test_both_explanations_name_what_the_cache_clean_deletes_at_once() -> None:
    text = PAGE.read_text(encoding="utf-8")
    days = round(regenerable.DEFAULT_MIN_AGE_SECONDS / 86400)
    for dialog in ("first-run-overlay", "how-it-works-dialog"):
        part = _dialog(text, dialog)
        assert "weekly clean" in part and "at once" in part, dialog
        assert f"unchanged for {days} days" in part, dialog
        assert "crash reports" in part, dialog
