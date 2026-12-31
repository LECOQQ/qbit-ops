"""What the canvas never repeats of what it was sent: a tracker's key, and a
page put in place of an answer."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from qbit_ops.app_services import create_qbit_client
from qbit_ops.tui.canvas.menu import Menu
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.state import TuiController
from tests.canvas_library import (
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.fake_web_api import BODY_MARKER, FakeWebApi, fake_web_api
from tests.support import make_config

pytestmark = pytest.mark.tui

_KEY = "UNMISTAKABLE-PASSKEY"
_ANNOUNCE = f"https://tracker.example/announce/{_KEY}"


@pytest.fixture(autouse=True)
def journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


@pytest.fixture
def web() -> Iterator[FakeWebApi]:
    with fake_web_api() as served:
        yield served


def _seen(shell: Shell) -> str:
    """The image, left on screen long enough for a confirmation to arm."""
    screen(shell)
    wait(shell, 0.05)
    screen(shell)
    wait(shell, 1.1)
    return screen(shell)


def _press(shell: Shell, *keys: str) -> None:
    for key in keys:
        shell.press_key(key)
        wait(shell, 0.1)


@pytest.mark.parametrize(
    ("entry", "answers"),
    [(entry, "done") for entry in "pnctld"]
    + [(entry, "failed") for entry in "pnd"],
)
def test_no_tracker_key_shows_on_the_way_of_an_action(
    entry: str, answers: str
) -> None:
    client = library_client(
        torrents=[torrent(1, state="downloading", progress=0.5)],
        trackers_by_hash={f"{1:040x}": [{"url": _ANNOUNCE, "status": 2}]},
    )
    if answers == "failed":

        def fail(*args: object, **kwargs: object) -> None:
            raise RuntimeError(f"refused for {_ANNOUNCE}")

        for write in (
            "torrents_pause",
            "torrents_reannounce",
            "torrents_delete",
        ):
            setattr(client, write, fail)
    shell = shell_on(client)
    _press(shell, "2", "enter")
    images = [_seen(shell)]

    _press(shell, "a")
    assert isinstance(shell.stage.window, Menu)
    images.append(_seen(shell))
    _press(shell, entry)
    images.append(_seen(shell))
    if entry == "d":
        # The torrent alone, above the default "Cancel".
        _press(shell, "up", "up")
        _seen(shell)
    _press(shell, "enter")
    images.append(_seen(shell))

    for image in images:
        assert _KEY not in image
        assert "https://" not in image
    if answers == "failed":
        # The failure is on screen, its address taken out.
        assert "<redacted-url>" in images[-1]


def _on_the_page(web: FakeWebApi) -> Shell:
    controller = TuiController(
        client_factory=lambda: create_qbit_client(make_config(host=web.host)),
        host=web.host,
    )
    shell = Shell(controller)
    controller.refresh()
    wait(shell, 6)
    _press(shell, "2")
    return shell


def _sent(web: FakeWebApi) -> list[str]:
    return [path for path in web.asked if path == "torrents/stop"]


def test_a_page_in_place_of_the_preview_read_is_not_quoted(
    web: FakeWebApi,
) -> None:
    shell = _on_the_page(web)
    web.broken = {"torrents/info"}

    _press(shell, "a", "p")
    said = _seen(shell)
    _press(shell, "enter")
    after = _seen(shell)

    assert "torrents/info" in web.asked
    assert shell.stage.window is not None
    assert BODY_MARKER not in said + after
    assert _sent(web) == []


def test_a_page_on_the_version_read_by_a_pause_is_not_quoted(
    web: FakeWebApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As once the version kept is a minute old.
    monkeypatch.setattr("qbit_core.qbit.client._API_VERSION_SECONDS", 0)
    shell = _on_the_page(web)
    _press(shell, "a", "p")
    _seen(shell)
    web.broken = {"app/webapiVersion"}
    web.asked.clear()

    _press(shell, "enter")
    said = _seen(shell)

    assert "app/webapiVersion" in web.asked
    assert shell.stage.window is not None
    assert BODY_MARKER not in said
    assert _sent(web) == []
