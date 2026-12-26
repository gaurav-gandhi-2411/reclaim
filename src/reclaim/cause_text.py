from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from reclaim import growth

# Cause-named alerts (ADR-0050): the sentence that says what a volume's growth was made of. Pure
# text and classification, no IO: callers pass the growth rows already stripped of every
# excluded path (`growth.hide_excluded`), so this module cannot name an excluded project.

MAJORITY_SHARE = 0.5  # "mostly X": X explains MORE than half of the share base
NAMED_SHARE = 0.5  # a short list of names is honest only if together they explain >= half
MIN_ITEM_BYTES = growth.GIB  # a contributor under 1 GiB does not explain an alert
MAX_NAMED = 3
# Folder sizes and the drive's own figure are measured minutes apart, so a small difference
# between their sums is not a finding.
OFFSET_MARGIN_SHARE = 0.05


def _offset_margin(net: float) -> float:
    return max(float(MIN_ITEM_BYTES), OFFSET_MARGIN_SHARE * net)


CauseKind = Literal["majority", "named", "spread", "none"]


@dataclass(frozen=True)
class Cause:
    """`kind`: "majority" (one item > half of the base), "named" (1-3 items that together explain
    >= half), "spread" (growth is there but no few folders explain it), "none" (no folder-level
    attribution at all). `items` are the folders to name, largest first. `offset`: the folders
    that grew gained clearly more than the volume did; `shrank`: a recorded folder that shrank
    accounts for it (without one, the text does not claim it)."""

    kind: CauseKind
    items: tuple[growth.GrowthRow, ...] = ()
    offset: bool = False
    shrank: bool = False


def classify(
    total: int,
    contributors: Sequence[growth.GrowthRow],
    positive: int | None = None,
    *,
    excluded: int = 0,
    unplaced: int = 0,
    shrunk: int = 0,
) -> Cause:
    """The honest cause of the volume's NET growth `total` from the drilled, non-overlapping
    `contributors`. `positive` is the sum of every growing folder (default: the contributors').

    The share base is `max(total, positive)`: with `total` alone, folders that grew 30 GiB while
    others shrank 20 GiB (net +6) would read "mostly alpha" of a 6 GiB growth, which is false. When
    `positive > total` the result is flagged `offset` and a "majority" is reported as "named" (with
    the sizes), because "mostly" of a net figure that others cancelled is not a true sentence.
    A `total` that is zero, negative or NaN contributes nothing to the base.

    `excluded` is what excluded projects on this volume grew: it counts as growth, so a folder is
    never "mostly" the cause when they grew more. `unplaced` is excluded growth that may be on
    another volume: it can only turn "mostly X" into X with its size. `shrunk` is what the folders
    that shrank gave back. "Spread" needs the recorded folders to explain at least half of the
    growth together; below that the cause is not known and is not described."""
    big = sorted((c for c in contributors if c.growth >= MIN_ITEM_BYTES), key=lambda c: -c.growth)
    pos = positive if positive is not None else sum(c.growth for c in contributors if c.growth > 0)
    net = total if total > 0 else 0  # NaN and negatives are not a base
    base = max(net, pos + excluded)
    offset = pos + excluded > net + _offset_margin(net)
    shrank = offset and shrunk >= MIN_ITEM_BYTES
    if not big:  # many small folders can still explain it together
        thin = pos >= MIN_ITEM_BYTES and pos >= NAMED_SHARE * base
        return Cause("spread", (), offset, shrank) if thin else Cause("none")
    top = tuple(big[:MAX_NAMED])
    if big[0].growth > MAJORITY_SHARE * base:
        if offset or big[0].growth <= MAJORITY_SHARE * (base + unplaced):
            return Cause("named", top, offset, shrank)
        return Cause("majority", top[:1])
    if sum(c.growth for c in top) + excluded >= NAMED_SHARE * base:
        return Cause("named", top, offset, shrank)  # includes a single item at exactly half
    if pos + excluded >= NAMED_SHARE * base:
        return Cause("spread", (), offset, shrank)
    return Cause("none")


def item_name(row: growth.GrowthRow) -> str:
    """The folder as growth attribution labels it. Only the labels attribution already gives are
    used: a scratch session is "agent scratch for <project>"; every other kind keeps its own
    label (a cache's name, a top-level folder, an opaque root's folder name)."""
    if row.kind == "scratch" and row.project:
        return f"{row.session or row.label} (agent scratch for {row.project})"
    return row.label


def _span(days: float) -> str:
    return f"{days:g} day" if days == 1 else f"{days:g} days"


def describe(volume: str, total: int, days: float, cause: Cause, excluded_growth: int = 0) -> str:
    """`C: grew 18.0 GiB in 3 days, mostly <folder> (agent scratch for <project>)` and its
    honest variants. `excluded_growth` (the single "Excluded projects" aggregate, already scoped
    to this volume by the caller) adds ONE sentence with a size and no name; below 1 GiB it is
    not mentioned."""
    when = _span(days)
    show_excluded = excluded_growth >= MIN_ITEM_BYTES
    excluded_gib = growth.fmt_gib(excluded_growth)
    if not cause.offset:
        head = f"{volume} grew {growth.fmt_gib(total)} in {when}"
    elif total > 0:
        head = f"{volume} grew {growth.fmt_gib(total)} net in {when}"
    else:
        # `+ 0.0` turns a rounded -0.0 into +0.0
        head = f"{volume} changed {round(total / growth.GIB, 1) + 0.0:+.1f} GiB net in {when}"
    if cause.kind == "majority":
        text = f"{head}, mostly {item_name(cause.items[0])}"
    elif cause.kind == "named":
        sign = "+" if cause.offset else ""
        parts = ", ".join(f"{item_name(c)} {sign}{growth.fmt_gib(c.growth)}" for c in cause.items)
        text = f"{head}: {parts}"
    elif cause.kind == "spread":
        text = f"{head}, spread across many folders"
    elif total > 0 and show_excluded and excluded_growth > MAJORITY_SHARE * total:
        return f"{head}, mostly in excluded projects (+{excluded_gib}, not itemised)"
    else:
        text = f"{head}, cause not attributed (the recorded folders do not explain it)"
    if cause.offset and not cause.shrank:
        text += ", which is more than the drive itself grew"
    elif cause.offset:
        text += (
            ", partly offset by other folders shrinking"
            if total > 0
            else ", offset by other folders shrinking"
        )
    if show_excluded:
        text += f". Excluded projects: +{excluded_gib} (not itemised)"
    return text
