from __future__ import annotations

# GET /api/beta-report (ADR-0057): the text of the beta report. Assembled on request, never written
# or sent by the app: the page shows it and the user saves it.
import time

from reclaim import beta_report, regenerable
from reclaim.api import alerts_api, growth_api
from reclaim.api.schemas import BetaReportResponse
from reclaim.api.service import installed_version
from reclaim.api.state import AppState


def build_beta_report(state: AppState, now: float | None = None) -> BetaReportResponse:
    report = beta_report.build(
        audit_log=regenerable.DEFAULT_AUDIT_LOG_PATH,
        growth_store=state.growth_db_path or growth_api.default_store_path(),
        alerts_dir=alerts_api.directory(state),
        features_dir=state.log_path.parent,
        log_path=state.log_path,
        rules=regenerable.ITEM_KEYS,
        version=installed_version(),
        autoclean_enabled=state.effective_config.autoclean.enabled,
        now=time.time() if now is None else now,
    )
    return BetaReportResponse(
        file_name=f"beta-report-{report['created']}.json", text=beta_report.as_text(report)
    )
