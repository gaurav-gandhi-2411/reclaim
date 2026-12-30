from __future__ import annotations

import pytest

from reclaim import cli, notifications, tray
from reclaim.elevation import ElevatedProcessError

# The weekly toast's "See your week" button: toast -> reclaim-digest: -> `dashboard --open-digest`
# -> the page at #digest. Nothing here starts a server, a browser or a real toast.
from reclaim.identity import CURRENT
from tests.test_notifications import _install_fake_windows_toasts


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[object]]:
    seen: dict[str, list[object]] = {"served": [], "opened": []}
    monkeypatch.setattr(cli, "_run_serve", lambda _a, **kw: (seen["served"].append(kw), 0)[1])
    monkeypatch.setattr(tray, "_open_browser", seen["opened"].append)
    monkeypatch.setattr(cli, "assert_not_elevated", lambda: None)
    return seen


def _up(monkeypatch: pytest.MonkeyPatch, up: bool) -> None:
    monkeypatch.setattr(tray.DefaultActions, "dashboard_is_up", staticmethod(lambda *_a: up))


def test_the_button_starts_the_dashboard_at_the_digest(
    world: dict[str, list[object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _up(monkeypatch, False)
    assert cli.main(["dashboard", "--open-digest"]) == 0
    assert world == {"served": [{"open_browser": True, "fragment": "/#digest"}], "opened": []}


def test_a_running_dashboard_is_used_instead_of_a_second_one(
    world: dict[str, list[object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _up(monkeypatch, True)
    assert cli.main(["dashboard", "--open-digest"]) == 0
    assert world == {"served": [], "opened": ["http://127.0.0.1:8420/#digest"]}


def test_an_elevated_run_opens_no_browser(
    world: dict[str, list[object]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse() -> None:
        raise ElevatedProcessError("no")

    _up(monkeypatch, True)
    monkeypatch.setattr(cli, "assert_not_elevated", refuse)
    assert cli.main(["dashboard", "--open-digest"]) == 1
    assert world["opened"] == [] and "no" in capsys.readouterr().err


def test_a_plain_dashboard_start_is_unchanged(
    world: dict[str, list[object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _up(monkeypatch, True)
    assert cli.main(["dashboard"]) == 0
    assert world == {"served": [{"open_browser": True}], "opened": []}


@pytest.mark.parametrize("registered", [True, False])
def test_the_button_is_there_only_when_the_installer_registered_the_link(
    monkeypatch: pytest.MonkeyPatch, registered: bool
) -> None:
    recorder = _install_fake_windows_toasts(monkeypatch)
    monkeypatch.setattr(notifications, "digest_link_registered", lambda: registered)
    assert notifications.send_autoclean_toast(1024, 50.0, 0) is True
    buttons = [(b.content, b.launch) for b in recorder.shown_toasts[0].actions]
    assert buttons == ([("See your week", f"{CURRENT.digest_scheme}:open")] if registered else [])
