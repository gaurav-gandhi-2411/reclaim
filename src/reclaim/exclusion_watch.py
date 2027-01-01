from __future__ import annotations

# ADR-0059 decision 6: a clean that is running looks at config.toml between two files. It stops when
# a folder was added to the exclusions since it started, or the file can no longer be used.
import time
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
from reclaim.preflight import PreflightSkipReason
from reclaim.safety import SafetyValidator

logger = structlog.get_logger(__name__)

StopReason = Literal["added", "unreadable"]

# A program saving the file can hold it for a moment.
_READ_WAITS_S = (0.05, 0.2, 0.5)


class ExclusionWatch:
    """`config` is what the clean started with and `signature` the file's signature from before it
    was read. A look costs one `stat`, so it is taken at every file: a once-a-second look would let
    a clean go on deleting in a folder for a second after it was excluded."""

    def __init__(self, config_path: Path, config: Config, signature: Signature) -> None:
        self._path = config_path
        self._baseline = frozenset(written_exclusion_patterns(config))
        self._signature = signature
        self._newer: SafetyValidator | None = None
        self._stopped: StopReason | None = None

    def stop_reason(self) -> StopReason | None:
        """Why the clean must not go on; None while it may. Once stopped, stays stopped."""
        if self._stopped is not None:
            return self._stopped
        signature = config_signature(self._path)
        if signature == self._signature:
            return None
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
                    return self._stopped
                time.sleep(wait)
                signature = config_signature(self._path)
        if frozenset(written_exclusion_patterns(config)) - self._baseline:
            self._newer = validator
            self._stopped = "added"
        else:
            self._signature = signature
        return self._stopped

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
