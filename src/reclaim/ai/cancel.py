from __future__ import annotations

# ADR-0059: an analysis in progress stops before its next file when the excluded folders grow. The
# readers below `ai/` call `stop_if_asked`; outside `cancelled_by` it does nothing.
import contextlib
import contextvars
import threading
from collections.abc import Iterator

_event: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar(
    "reclaim_ai_cancel", default=None
)


class AnalysisCancelled(BaseException):
    """Not an `Exception`: a reader or pipeline that skips a bad file must not swallow it."""


@contextlib.contextmanager
def cancelled_by(event: threading.Event) -> Iterator[None]:
    token = _event.set(event)
    try:
        yield
    finally:
        _event.reset(token)


def stop_if_asked() -> None:
    event = _event.get()
    if event is not None and event.is_set():
        raise AnalysisCancelled
