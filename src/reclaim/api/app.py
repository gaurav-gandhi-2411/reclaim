from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response
from starlette.types import Scope

from reclaim import feature_use
from reclaim.ai.category_explainer import DEFAULT_CACHE_DIR as DEFAULT_AI_EXPLANATION_CACHE_DIR
from reclaim.anthropic_key_store import DEFAULT_KEY_PATH as DEFAULT_ANTHROPIC_KEY_PATH
from reclaim.api import exclusions, service
from reclaim.api.approval_routes import router as approval_router
from reclaim.api.assistant_routes import router as assistant_router
from reclaim.api.relocate_routes import router as relocate_router
from reclaim.api.routes import router
from reclaim.api.security import LocalOriginPolicy, generate_csrf_token, local_origin_violation
from reclaim.api.state import AppState
from reclaim.app_paths import data_root
from reclaim.approvals import channel_file_path, remove_channel_file, write_channel_file
from reclaim.branding import COMMAND_NAME, PRODUCT_NAME
from reclaim.config import Config, config_signature
from reclaim.first_run import DEFAULT_FIRST_RUN_STATE_PATH
from reclaim.identity import CURRENT
from reclaim.logging_config import DEFAULT_LOG_PATH, configure_logging
from reclaim.mode import DEFAULT_MODE_LOG_PATH
from reclaim.safety import SafetyValidator
from reclaim.safety_env import assert_not_real_profile_under_pytest

logger = structlog.get_logger(__name__)

_PACKAGE_DIR = Path(__file__).parent
_STATIC_DIR = _PACKAGE_DIR / "static"
_TEMPLATES_DIR = _PACKAGE_DIR / "templates"

# Anchored via reclaim.app_paths.data_root (see PR #51 for the original confirmed-live crash
# this class of bug caused elsewhere): CWD-independent when compiled -- the frozen build now
# anchors to the real exe's directory instead of an arbitrary launch CWD. Dev/test resolution is
# deliberately UNCHANGED (still lazily CWD-relative, exactly like the original bare
# `Path("data/...")` literal -- data_root()'s own docstring explains why eager `Path.cwd()`
# capture would silently break `monkeypatch.chdir(tmp_path)`-based test isolation). Not yet
# reachable from any working-directory-less invocation today, but "not reachable today" is a
# property of today's call sites, not of the code.
_DEFAULT_VAULT_DIR = data_root() / "data" / "quarantine"
_DEFAULT_MANIFEST_PATH = _DEFAULT_VAULT_DIR / "manifest.jsonl"
_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = CURRENT.dashboard_port

_templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))


_DEFAULT_CONFIG_PATH = Path("config.toml")


class _AskedAgainFiles(StaticFiles):
    """Without this header a browser goes on with the script of the version before an update for
    days, beside the new page. It still keeps the files and only asks whether they changed."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(
    *,
    db_path: Path,
    config: Config,
    config_path: Path | None = None,
    vault_dir: Path | None = None,
    manifest_path: Path | None = None,
    mode_log_path: Path | None = None,
    first_run_state_path: Path | None = None,
    log_path: Path | None = None,
    anthropic_key_path: Path | None = None,
    ai_explanation_cache_dir: Path | None = None,
    growth_db_path: Path | None = None,
    loaded_signature: tuple[int, int, int] | None = None,
    host: str = _DEFAULT_HOST,
    port: int = _DEFAULT_PORT,
) -> FastAPI:
    """Builds one self-contained Reclaim dashboard app instance.

    `config` is a fully-built, RAW `Config` (exactly `reclaim.config.load_config`'s output — no
    safe-mode category override baked in), not a path — callers (the `reclaim serve` CLI
    command, or a test) are responsible for calling `load_config` themselves first, which keeps
    this factory pure and trivially testable with hand-built `Config` objects (no need to write
    a temp `config.toml` per test). The live mode (and, when SAFE, the category override) is
    resolved fresh on every request via `AppState.effective_config` — see its docstring for why
    `config` must stay raw here rather than pre-resolved once at startup.

    `config_path` (P0-2 fix, 2026-08 audit) is separate from `config` itself: the on-disk file
    `POST /api/settings/categories/{group}` persists a category toggle to, so a change survives
    past this process's lifetime the same way `config` was originally loaded. Defaults to the
    same `config.toml` the CLI itself defaults to when not given explicitly.

    `host`/`port` must be the exact loopback address this process will actually be bound to
    (`cli.py::_run_serve` passes its already-`_loopback_host`-validated `args.host`/`args.port`
    straight through) — every `/api/*` request's `Host`/`Origin` headers are checked against
    this exact authority by the middleware registered below (see `reclaim.api.security`), so a
    mismatch here would silently make that DNS-rebinding guard check the wrong thing.

    State lives on `app.state.reclaim` (an `AppState`), never a module-level global — see
    `AppState`'s docstring for why that's the right call for this single-user, localhost tool.

    G25: `configure_logging` is called here too (not only in `cli.main()`) so any caller that
    constructs a FastAPI app without going through the CLI first (a test, a future embedder)
    still gets a persistent log file — cheap and idempotent when `log_path` matches whatever a
    prior call already configured (see `logging_config.configure_logging`'s docstring).
    """
    resolved_log_path = log_path if log_path is not None else DEFAULT_LOG_PATH
    configure_logging(resolved_log_path)

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        # ADR-0040: warm a cold candidates cache shortly after start (delayed so startup is not
        # slowed), and on shutdown cancel a running warm-up so the process exits promptly.
        reclaim_state: AppState = app.state.reclaim
        service.schedule_startup_warm(reclaim_state)
        # Publish how the MCP server can reach this window (assistant deletes need a click here).
        channel_path = channel_file_path(reclaim_state.db_path)
        try:
            write_channel_file(
                channel_path, port=reclaim_state.port, token=reclaim_state.mcp_channel_token
            )
        except OSError:
            logger.warning("api.mcp_channel_file_failed", path=str(channel_path), exc_info=True)
        try:
            yield
        finally:
            remove_channel_file(channel_path, token=reclaim_state.mcp_channel_token)
            service.shutdown_candidates_warm(reclaim_state)

    app = FastAPI(title=PRODUCT_NAME, version=service.installed_version(), lifespan=_lifespan)
    # Created eagerly (not lazily inside a route) so every read-only endpoint (summary,
    # treemap, candidates) can open `ScanIndex(db_path)` even before the first scan has run —
    # `sqlite3.connect` fails outright if the parent directory doesn't exist yet.
    assert_not_real_profile_under_pytest(db_path, operation="create the index directory")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    app.state.reclaim = AppState(
        db_path=db_path,
        config=config,
        config_path=config_path if config_path is not None else _DEFAULT_CONFIG_PATH,
        vault_dir=vault_dir if vault_dir is not None else _DEFAULT_VAULT_DIR,
        manifest_path=manifest_path if manifest_path is not None else _DEFAULT_MANIFEST_PATH,
        safety=SafetyValidator(config),
        csrf_token=generate_csrf_token(),
        mcp_channel_token=generate_csrf_token(),  # same generator: 256-bit urlsafe, per process
        host=host,
        port=port,
        mode_log_path=mode_log_path if mode_log_path is not None else DEFAULT_MODE_LOG_PATH,
        first_run_state_path=(
            first_run_state_path
            if first_run_state_path is not None
            else DEFAULT_FIRST_RUN_STATE_PATH
        ),
        log_path=resolved_log_path,
        anthropic_key_path=(
            anthropic_key_path if anthropic_key_path is not None else DEFAULT_ANTHROPIC_KEY_PATH
        ),
        ai_explanation_cache_dir=(
            ai_explanation_cache_dir
            if ai_explanation_cache_dir is not None
            else DEFAULT_AI_EXPLANATION_CACHE_DIR
        ),
        growth_db_path=growth_db_path,
    )
    # What `config` was read from. A caller that read the file itself passes the signature it had
    # before reading, so that a write in between is not missed.
    exclusions.restore_collapse_pending(app.state.reclaim)
    app.state.reclaim.config_signature = (
        loaded_signature
        if loaded_signature is not None
        else config_signature(app.state.reclaim.config_path)
    )
    app.mount("/static", _AskedAgainFiles(directory=str(_STATIC_DIR)), name="static")
    app.include_router(router)
    app.include_router(approval_router)
    app.include_router(relocate_router)
    app.include_router(assistant_router)

    @app.middleware("http")
    async def _count_features(request: Request, call_next: RequestResponseEndpoint) -> Response:
        # Inside the origin guard below (the last one added runs first): what that refuses is
        # not counted.
        response = await call_next(request)
        route = getattr(request.scope.get("route"), "path", "")
        preview = getattr(request.state, "preview", False)  # set by the route that knows
        feature = feature_use.of_request(
            request.method, route, response.status_code, preview=preview
        )
        if feature is not None:
            # After the answer is out, so a slow disk never keeps the user waiting. Beside the log:
            # `data/logs` in an installed app, a test's own folder in a test.
            response.background = BackgroundTask(
                feature_use.record, resolved_log_path.parent, feature
            )
        return response

    @app.middleware("http")
    async def _current_config(request: Request, call_next: RequestResponseEndpoint) -> Response:
        # ADR-0059: before each request the config file is read again if another program (the
        # tray, an editor) wrote it. Inside the origin guard: the last one added runs first.
        path = request.url.path
        if path.startswith("/api"):
            reclaim_state: AppState = app.state.reclaim
            refusal = exclusions.kind_of_request(request.method, path)
            if not exclusions.is_current(reclaim_state) or (
                refusal is not None and exclusions.problem_for(reclaim_state, refusal)
            ):
                problem = await run_in_threadpool(
                    exclusions.refresh_and_check, reclaim_state, refusal
                )
                if problem is not None:
                    return JSONResponse(status_code=409, content={"detail": problem})
        return await call_next(request)

    policy = LocalOriginPolicy(host=host, port=port)

    @app.middleware("http")
    async def _local_origin_guard(request: Request, call_next: RequestResponseEndpoint) -> Response:
        # Scoped to /api — the DNS-rebinding/CSRF threat this guards against is "a remote page
        # reads or mutates real scan/quarantine data through the API", not "a remote page can
        # fetch the static HTML/JS/CSS shell", which carries no per-user data and is identical
        # for anyone who requests it.
        if request.url.path.startswith("/api"):
            violation = local_origin_violation(request, policy)
            if violation is not None:
                return JSONResponse(status_code=403, content={"detail": violation})
        return await call_next(request)

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index(request: Request) -> HTMLResponse:
        # Another website can load this address as a picture, and a browser can fetch it ahead.
        # Neither is the user opening it.
        request.state.preview = (
            request.headers.get("sec-fetch-dest", "document") != "document"
            or "sec-purpose" in request.headers
        )
        return _templates.TemplateResponse(
            request,
            "index.html",
            {
                "csrf_token": app.state.reclaim.csrf_token,
                "reclaim_version": service.installed_version(),
                "product_name": PRODUCT_NAME,
                "command_name": COMMAND_NAME,
            },
        )

    @app.get("/LICENSE", include_in_schema=False)
    def license_text() -> Response:
        # Repo-root LICENSE, read fresh on every request (this file never changes at runtime,
        # but there's no reason to cache it either) — the first-run screen's "License &
        # no-warranty terms" link. 404s gracefully rather than crashing if the file is missing
        # (e.g. a dev checkout mid-Stage-2, before the license lands).
        license_path = data_root() / "LICENSE"
        if not license_path.exists():
            return JSONResponse(status_code=404, content={"detail": "LICENSE file not found"})
        text = license_path.read_text(encoding="utf-8")
        # ADR-0049: LICENSE is the verbatim Apache-2.0 text; the data-deletion notice the link
        # promises ("no-warranty terms") lives in NOTICE, so it is served first when present.
        notice_path = data_root() / "NOTICE"
        if notice_path.exists():
            text = notice_path.read_text(encoding="utf-8") + "\n" + "=" * 78 + "\n\n" + text
        return Response(content=text, media_type="text/plain")

    @app.get("/NOTICES", include_in_schema=False)
    def notices_text() -> Response:
        # Repo-root NOTICES.md (installer copies it to {app}\NOTICES.md — see reclaim.iss), read
        # fresh on every request, same 404-gracefully posture as license_text() above. Linked
        # from the dashboard footer's "Third-party notices" link.
        # `data_root()`: the toast button starts the dashboard with no working directory.
        notices_path = data_root() / "NOTICES.md"
        if not notices_path.exists():
            return JSONResponse(status_code=404, content={"detail": "NOTICES.md file not found"})
        return Response(content=notices_path.read_text(encoding="utf-8"), media_type="text/plain")

    return app
