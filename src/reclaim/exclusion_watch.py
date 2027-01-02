from __future__ import annotations

# ADR-0059 decision 6: a run that is under way looks at config.toml between two files. It stops
# when a folder was added to the exclusions since it started, or the file can no longer be used.
# A link on the list that leads somewhere else since then counts as a folder added.
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import structlog

from reclaim.config import (
    Config,
    Signature,
    config_signature,
    load_config,
    written_exclusion_patterns,
)
from reclaim.dedup import DedupStopped
from reclaim.excluded_rows import collapse_excluded_rows
from reclaim.exclusion_locations import CurrentPatterns
from reclaim.index import ScanIndex
from reclaim.preflight import PreflightSkipReason
from reclaim.safety import SafetyValidator
from reclaim.scanner import LookingEvent

logger = structlog.get_logger(__name__)

StopReason = Literal["added", "unreadable"]

STOP_DETAIL: dict[str, str] = {
    "added": "stopped because the excluded folders changed",
    "unreadable": "stopped because the settings file could not be read",
}

# A program saving the file can hold it for a moment.
_READ_WAITS_S = (0.05, 0.2, 0.5)


class ExclusionStopError(Exception):
    """Nothing more may be removed or moved. Not an `OSError`: no handler may take it for one file
    that would not go."""

    def __init__(self, reason: StopReason) -> None:
        super().__init__(STOP_DETAIL[reason])
        self.reason: StopReason = reason


class ExclusionWatch:
    """`config` is what the run took its patterns from and `signature` the file's signature from
    before that was read. A look costs one `stat`, so it is taken at every file: a once-a-second
    look would let a clean go on deleting in a folder for a second after it was excluded."""

    def __init__(self, config_path: Path, config: Config, signature: Signature) -> None:
        self.config = config
        self._path = config_path
        self._baseline = frozenset(written_exclusion_patterns(config))
        self._latest = config
        self._places = CurrentPatterns(written_exclusion_patterns(config))
        self._led_to = frozenset(p.casefold() for p in self._places.fresh())
        self._signature = signature
        self._newer: SafetyValidator | None = None
        self._stopped: StopReason | None = None
        self._lock = threading.Lock()  # a scan looks from several threads

    def stop_reason(self) -> StopReason | None:
        """Why the run must not go on; None while it may. A stop stays, and the file is still
        looked at: a later exclusion counts too, and "unreadable" is final."""
        with self._lock:
            if self._stopped != "unreadable":
                self._look()
            return self._stopped

    def _look(self) -> None:
        self._look_where_links_lead()
        signature = config_signature(self._path)
        if signature == self._signature:
            return
        for wait in (*_READ_WAITS_S, None):
            try:
                if signature is None:
                    raise FileNotFoundError("the file was not found")  # noqa: TRY301
                config = load_config(self._path)
                validator = SafetyValidator(config)  # refuses a file without a list
                break
            except Exception as exc:  # whatever is wrong with it, nothing more may be removed
                if wait is None:
                    logger.warning("clean.settings_unreadable", error_type=type(exc).__name__)
                    self._stopped = "unreadable"
                    return
                time.sleep(wait)
                signature = config_signature(self._path)
        added = frozenset(written_exclusion_patterns(config)) - self._baseline
        if added or self._newer is not None:
            self._newer = validator  # always the newest list
        if added:
            self._stopped = "added"
        self._signature = signature
        self._latest = config

    def _look_where_links_lead(self) -> None:
        """Not at every file, as it opens each listed folder: `CurrentPatterns.recent` spends a
        small share of the time on it. So what a link leads to can be up to a second old, or older
        where a lookup itself takes over a second."""
        current = self._places.recent()
        if self._newer is None and any(p.casefold() not in self._led_to for p in current):
            self._newer = SafetyValidator(self._latest)
            self._stopped = "added"

    def check(self) -> None:
        """Raises `ExclusionStopError` when the run must stop."""
        reason = self.stop_reason()
        if reason is not None:
            raise ExclusionStopError(reason)

    @property
    def newer_list(self) -> object:
        """Changes identity whenever a newer list was read."""
        return self._newer

    @property
    def newer_patterns(self) -> tuple[str, ...] | None:
        """The newest list that could be read, once folders were added; else None."""
        return None if self._newer is None else self._newer.exclusion_patterns

    def skip_reason(self, path: Path, *, is_dir: bool) -> PreflightSkipReason | None:
        """For a move to the vault or the Recycle Bin: why this one item must stay."""
        reason = self.stop_reason()
        if reason == "unreadable":
            return "settings_file_unreadable"
        if self._newer is not None and (
            self._newer.exclusion_match(path, is_dir=is_dir, removes_links=True) is not None
        ):
            return "excluded_during_this_run"
        return None


class ScanStop(LookingEvent):
    """The cancel event of a scan: set when `also` (the user's Cancel) is, or once a look finds
    that `watch` says stop."""

    def __init__(self, watch: ExclusionWatch, also: threading.Event | None = None) -> None:
        super().__init__()
        self._watch = watch
        self._also = also

    def look(self) -> None:
        if self._watch.stop_reason() is not None:
            self.set()

    def is_set(self) -> bool:
        return super().is_set() or (self._also is not None and self._also.is_set())


def watch_loaded(config_path: Path, config: Config) -> ExclusionWatch:
    """For a config that was loaded before anyone took the file's signature: the first look
    reads the file again. No file is only right when the config holds no list either."""
    never_was = not written_exclusion_patterns(config) and config_signature(config_path) is None
    unseen = None if never_was else (-1, -1, -1)
    return ExclusionWatch(config_path, config, unseen)


def stop_duplicate_check(
    watch: ExclusionWatch, also: Callable[[], None] | None = None
) -> Callable[[], None]:
    """A `checkpoint` for the duplicate check: after `also`, raises once the run must stop."""

    def checkpoint() -> None:
        if also is not None:
            also()
        reason = watch.stop_reason()
        if reason is not None:
            raise DedupStopped(
                f"The duplicate check {STOP_DETAIL[reason]} while it ran. Run it again."
            )

    return checkpoint


def scan_stopped_message(reason: StopReason) -> str:
    return f"The scan {STOP_DETAIL[reason]} while it ran. Run the scan again."


def collapse_newly_excluded(db_path: Path, watch: ExclusionWatch) -> bool:
    """For a scan that is ending: it may have written rows inside a folder excluded while it ran,
    also after the server had tidied the index. False when that could not be put right."""
    watch.stop_reason()
    patterns = watch.newer_patterns
    if patterns is None:
        return True
    try:
        with ScanIndex(db_path) as index:
            collapse_excluded_rows(index, patterns)
    except Exception:  # a locked or broken index must not hide how the scan ended
        logger.warning("scan.exclusion_collapse_failed", exc_info=True)
        return False
    return True
