from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from reclaim import growth

# Cause-named alerts (ADR-0050): the sentence that says what a volume's growth was made of. Pure
# text and classification, no IO: callers pass the growth rows already stripped of every
# excluded path (`growth.hide_excluded`), so this module cannot name an excluded project.

MAJORITY_SHARE = 0.5  # "mostly X": X explains MORE than half of the volume's growth
NAMED_SHARE = 0.5  # a short list of names is honest only if together they explain >= half
MIN_ITEM_BYTES = growth.GIB  # a contributor under 1 GiB does not explain an alert
MAX_NAMED = 3

CauseKind = Literal["majority", "named", "spread", "none"]


@dataclass(frozen=True)
class Cause:
    """`kind`: "majority" (one item > half), "named" (2-3 items that together explain >= half,
    none alone a majority), "spread" (growth is there but no few folders explain it), "none" (no
    folder-level attribution at all). `items` are the folders to name, largest first."""

    kind: CauseKind
    items: tuple[growth.GrowthRow, ...] = ()


def classify(total: int, contributors: Sequence[growth.GrowthRow]) -> Cause:
    """The honest cause of `total` bytes of volume growth from the drilled, non-overlapping
    `contributors`. A share is always taken of `total` (the volume's own growth), never of the
    attributed part: a folder that is 90% of what could be attributed but 20% of the growth is
    not "mostly" the cause."""
    big = [c for c in contributors if c.growth >= MIN_ITEM_BYTES]
    big.sort(key=lambda c: -c.growth)
    if total <= 0 or not big:
        return Cause("none")
    if big[0].growth > MAJORITY_SHARE * total:
        return Cause("majority", (big[0],))
    top = tuple(big[:MAX_NAMED])
    if len(top) >= 2 and sum(c.growth for c in top) >= NAMED_SHARE * total:
        return Cause("named", top)
    return Cause("spread")


def item_name(row: growth.GrowthRow) -> str:
    """The folder as growth attribution labels it. Only the labels attribution already gives are
    used: a scratch session is "agent scratch for <project>"; every other kind keeps its own
    label (a cache's name, a top-level folder, an opaque root's folder name)."""
    if row.kind == "scratch" and row.project:
        return f"{row.session or row.label} (agent scratch for {row.project})"
    return row.label


def describe(volume: str, total: int, days: float, cause: Cause, excluded_growth: int = 0) -> str:
    """`C: grew 18.0 GiB in 3 days, mostly <folder> (agent scratch for <project>)` and its
    honest variants. `excluded_growth` (the single "Excluded projects" aggregate) adds ONE
    sentence with a size and no name; below 1 GiB it is not mentioned."""
    head = f"{volume} grew {growth.fmt_gib(total)} in {days:g} days"
    if cause.kind == "majority":
        text = f"{head}, mostly {item_name(cause.items[0])}"
    elif cause.kind == "named":
        parts = ", ".join(f"{item_name(c)} {growth.fmt_gib(c.growth)}" for c in cause.items)
        text = f"{head}: {parts}"
    elif cause.kind == "spread":
        text = f"{head}, spread across many folders"
    else:
        text = f"{head}, cause not attributed (no recent folder history)"
    if excluded_growth >= MIN_ITEM_BYTES:
        text += f". Excluded projects: +{growth.fmt_gib(excluded_growth)} (not itemised)"
    return text
