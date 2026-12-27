from __future__ import annotations

# Which alerts were shown and which of them the user called useful (ADR-0057 item 5). One JSON line
# per event in `data/alerts.jsonl`: an alert Windows accepted, or a mark on one. A line holds a
# kind, a time and a flag; never the alert's text, which names folders.
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

import structlog

from reclaim.digest import _rows
from reclaim.safety_env import assert_not_real_profile_under_pytest

logger = structlog.get_logger(__name__)

FILE_NAME = "alerts.jsonl"
KINDS = ("low_space", "growth")
_FUTURE_SKEW_MS = 600_000


@dataclass(frozen=True)
class Alert:
    id: int  # when it was shown, in milliseconds since 1970
    kind: str
    useful: bool | None  # None = not marked


def _append(path: Path, row: dict[str, object]) -> None:
    assert_not_real_profile_under_pytest(path, operation="write the alert record")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab+") as fh:
        # A line cut off by a power loss must not swallow this one as well.
        if fh.seek(0, os.SEEK_END):
            fh.seek(-1, os.SEEK_END)
            if fh.read(1) != b"\n":
                fh.write(b"\n")
        fh.write(json.dumps(row).encode("ascii") + b"\n")


def record_shown(directory: Path, kind: str, *, now: float | None = None) -> None:
    """A lost line must not fail the scheduled check that showed the alert."""
    shown = int((time.time() if now is None else now) * 1000)
    try:
        _append(directory / FILE_NAME, {"shown": shown, "kind": kind})
    except OSError:
        logger.info("alerts.record_failed", exc_info=True)


def load(directory: Path, *, now: float | None = None) -> list[Alert]:
    """Newest first. Lines that are damaged, or dated in the future, are left out."""
    latest = (time.time() if now is None else now) * 1000 + _FUTURE_SKEW_MS
    kinds: dict[int, str] = {}
    marks: dict[int, bool | None] = {}
    for row in _rows(directory / FILE_NAME):
        shown, marked, kind, useful = (row.get(k) for k in ("shown", "marked", "kind", "useful"))
        if type(shown) is int and 0 < shown <= latest and kind in KINDS:
            kinds[shown] = str(kind)
        elif type(marked) is int and (useful is None or isinstance(useful, bool)):
            marks[marked] = useful
    return [Alert(i, kinds[i], marks.get(i)) for i in sorted(kinds, reverse=True)]


def mark(directory: Path, alert_id: int, useful: bool | None) -> bool:
    """False when there is no such alert. The last mark counts; None takes a mark back.
    Raises OSError when the mark is not in the file afterwards."""
    if all(a.id != alert_id for a in load(directory)):
        return False
    _append(directory / FILE_NAME, {"marked": alert_id, "useful": useful})
    if all((a.id, a.useful) != (alert_id, useful) for a in load(directory)):
        raise OSError("the mark is not in the file")
    return True
