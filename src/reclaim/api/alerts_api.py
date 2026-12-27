from __future__ import annotations

# GET /api/alerts and POST /api/alerts/mark (ADR-0057 item 5): the alerts shown lately, and the
# user's "useful / not useful" on each. Stays on this PC unless the user sends a beta report.
import time
from datetime import UTC, datetime
from pathlib import Path

from reclaim import alert_log
from reclaim.api import growth_api
from reclaim.api.schemas import AlertOut, AlertsResponse
from reclaim.api.state import AppState

DAYS = 30
MAX_SHOWN = 10


def directory(state: AppState) -> Path:
    return (state.growth_db_path or growth_api.default_store_path()).parent


def list_alerts(state: AppState, now: float | None = None) -> AlertsResponse:
    current = time.time() if now is None else now
    since = (current - DAYS * 86400) * 1000
    recent = [a for a in alert_log.load(directory(state), now=current) if a.id >= since]
    return AlertsResponse(
        days=DAYS,
        alerts=[
            AlertOut(
                id=a.id,
                kind=a.kind,
                shown_at=datetime.fromtimestamp(a.id / 1000, UTC).isoformat(),
                useful=a.useful,
            )
            for a in recent[:MAX_SHOWN]
        ],
    )
