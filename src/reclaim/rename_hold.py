from __future__ import annotations

from collections.abc import Iterator

# ADR-0048. Windows refuses to rename a folder (ERROR_ACCESS_DENIED) or a file
# (ERROR_SHARING_VIOLATION) while another handle is open under it. A virus scanner or indexer opens
# what was just written for a few ms to a few hundred ms; a rename that fails in that window
# succeeds moments later. A rename either happens or changes nothing, so trying it again is safe.
ERROR_ACCESS_DENIED = 5
ERROR_SHARING_VIOLATION = 32
# Seconds of waiting in total, so a program that really holds the folder is still reported.
RENAME_HOLD_WAITS_S = (0.05, 0.1, 0.2, 0.4, 0.8)


class HoldBudget:
    """The waits of one operation over many items: each item gets `RENAME_HOLD_WAITS_S` until
    `seconds` are used up, whether its rename worked in the end or not; after that one try each."""

    def __init__(self, seconds: float) -> None:
        self.left = seconds

    def waits(self) -> Iterator[float]:
        for wait in RENAME_HOLD_WAITS_S:
            if wait > self.left:
                return
            self.left -= wait
            yield wait


def is_hold(exc: OSError) -> bool:
    """A Windows access-denied / sharing-violation: what a brief third-party hold looks like."""
    return getattr(exc, "winerror", None) in (ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION)
