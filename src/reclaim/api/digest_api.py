from __future__ import annotations

# GET /api/digest (ADR-0053): the weekly digest page's data. Read-only, local, assembled on request
# from the clean audit log and the growth store; it lists no folder and writes nothing.
import time
from datetime import UTC, datetime
from pathlib import Path

from reclaim import digest, growth, growth_alerts, regenerable
from reclaim.api import growth_api
from reclaim.api.schemas import (
    DigestCleanedOut,
    DigestResponse,
    DigestReviewOut,
    DigestSkippedOut,
)
from reclaim.api.state import AppState
from reclaim.config import exclusion_patterns

MAX_REVIEW = 3
# No forecaster has passed the ship gate in evals/forecast, so the digest says so instead of
# printing a date. Replace this only together with a forecaster that has.
FORECAST_NOTE = "No forecast yet: this feature is still being tested."


def build_digest(
    state: AppState, now: float | None = None, *, audit_log: Path | None = None
) -> DigestResponse:
    now = time.time() if now is None else now
    log = audit_log if audit_log is not None else regenerable.DEFAULT_AUDIT_LOG_PATH
    done = digest.clean_digest(log, now)
    store = state.growth_db_path or growth_api.default_store_path()
    volume = growth_alerts.system_volume()
    patterns = exclusion_patterns(state.config)
    grown = growth_api.build_growth_response(state, "7d", volume, now)
    return DigestResponse(
        generated_at=datetime.fromtimestamp(now, UTC).isoformat(),
        runs=done.runs,
        last_run_at=(
            None
            if done.last_run_at is None
            else datetime.fromtimestamp(done.last_run_at, UTC).isoformat()
        ),
        bytes_removed=done.bytes_removed,
        files_in_use=done.files_in_use,
        entries_failed=done.entries_failed,
        unfinished=done.unfinished,
        stopped_for_exclusions=done.stopped_for_exclusions,
        excluded_entries=done.excluded_entries,
        cleaned=[
            DigestCleanedOut(label=c.label, bytes_removed=c.bytes_removed) for c in done.cleaned
        ],
        skipped=[DigestSkippedOut(label=s.label, reason=s.reason) for s in done.skipped],
        growth=growth_alerts.recent_growth_line(
            state.config,
            store,
            now,
            volume,
            window_h=digest.WINDOW_H,
            max_end_age_h=state.config.growth.view_max_end_age_h,
        ),
        growth_as_of=next((v.as_of for v in grown.volumes), None),
        forecast=FORECAST_NOTE,
        review=[
            DigestReviewOut(label=r.label, growth_bytes=r.growth_bytes, review_link=r.review_link)
            for r in grown.rows
            if r.review_link is not None
            # `hide_excluded` already dropped these: a second look, because this list is shown
            and not growth.names_excluded(
                growth.Root(r.path, r.kind, r.label, r.project, r.session), patterns
            )
        ][:MAX_REVIEW],
    )
