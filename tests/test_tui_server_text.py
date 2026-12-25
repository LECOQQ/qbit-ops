"""Every text the server supplies is painted as written, screen by screen.

Each server-supplied field carries one marked value; the real TUI is
driven through the pilot to every screen that shows it, and what is
*painted* is read back. The values are written as escapes: a control
character followed by a bracket and a digit, a closing tag, a value that
ends with a backslash, and two controls of the writing direction.
"""

from __future__ import annotations

import re
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Input
from textual.widgets._toast import Toast

from qbit_core.errors import QbitAuthenticationError, QbitConnectionError
from qbit_core.features.trackers import (
    describe_tracker_url,
    make_control_characters_visible,
)
from qbit_ops.tui.app import QbitOpsTuiApp
from tests.support import FakeQbitClient, make_torrent
from tests.test_tui_app import (
    WAIT_TIMEOUT,
    _AnotherModal,
    _held_event,
    _press_button,
    _release_held_calls,  # noqa: F401  (autouse: releases every held call)
)
from tests.test_tui_setup import (
    _app as _setup_app,
)
from tests.test_tui_setup import (
    _connection,
    _fill_form,
    _form,
    _press_save,
    _wait_for,
    isolated_target,  # noqa: F401  (a fixture the tests below request)
)

pytestmark = pytest.mark.tui

HASH = "0123456789abcdef0123456789abcdef01234567"
VALUES = {
    "control_then_bracket": "\x1b[2J9",
    "closing_tag": "[/bold]",
    "trailing_backslash": "tail\\",
    "direction_override": "\u202ez",
    "direction_isolate": "\u2066z",
}
_CONTROL = re.compile(  # a strip's own "\n" is left out
    r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)


def _fields(value: str) -> dict[str, str]:
    """One marked server text per field, plus the tracker hosts, which
    only ever carry what a URL parser lets through."""
    host = value.replace("[", "")
    return {
        # Shown shortened: the value opens and closes the 40 characters.
        "hash": value + "0" * (40 - 2 * len(value)) + value,
        "name": "NAME" + value,
        "category": "CAT" + value,
        "tag": "TAGA" + value,
        "state": "stalledDL" + value,
        "version": "VER" + value,
        "api": "API" + value,
        "catlist": "CATLIST" + value,
        "taglist": "TAGLIST" + value,
        "message": "MSG" + value,
        "error": "ERR" + value,
        "tracker_url": "http://TRK" + host + "/announce",
        "details_url": "http://TU" + host + "/announce",
    }


def _expected(fields: dict[str, str]) -> dict[str, str]:
    """The text each field must show: control characters spelled out."""
    shown = {
        name: make_control_characters_visible(text)
        for name, text in fields.items()
    }
    for key in ("tracker_url", "details_url"):
        identity = describe_tracker_url(fields[key]).identity
        shown[key] = make_control_characters_visible(identity)
    full = fields["hash"]
    shown["hash"] = make_control_characters_visible(f"{full[:8]}…{full[-8:]}")
    return shown


def _painted(app: QbitOpsTuiApp, screen: Any = None) -> str:
    strips = (screen or app.screen)._compositor.render_strips()
    lines = ("".join(segment.text for segment in strip) for strip in strips)
    return "\n".join(lines).replace("\u200b", "")


async def _settle(app: QbitOpsTuiApp, pilot: Pilot[Any]) -> None:
    await app.workers.wait_for_complete()
    await pilot.pause()
    await pilot.pause()


def _fake(fields: dict[str, str]) -> FakeQbitClient:
    torrent = make_torrent(
        hash=fields["hash"],
        name=fields["name"],
        category=fields["category"],
        tags=fields["tag"],
        state=fields["state"],
        tracker=fields["tracker_url"],
    )
    return FakeQbitClient(
        torrents=[torrent],
        include_trackers_supported=True,
        trackers_by_hash={
            fields["hash"]: [
                {
                    "url": fields["details_url"],
                    "status": 4,
                    "msg": fields["message"],
                    "num_peers": 0,
                }
            ]
        },
        qbittorrent_version=fields["version"],
        api_version=fields["api"],
        categories={fields["catlist"]: {"savePath": "/x"}},
        tags=[fields["taglist"]],
        add_tags_error=RuntimeError(fields["error"]),
    )


# What each screen must show, by field.
_SHOWS: dict[str, tuple[str, ...]] = {
    "overview": ("category", "tag", "version", "api", "tracker_url"),
    "table": ("name", "category"),
    "details": (
        "name",
        "state",
        "category",
        "details_url",
        "message",
        "hash",
    ),
    "explain": ("name", "state", "category"),
    "actions": ("name",),
    "category-set": ("name", "catlist"),
    "tag-add": ("name", "taglist"),
    "tag-remove": ("name", "tag"),
    "preview": ("name", "hash"),
    "result": ("error",),
}


async def _walk(
    app: QbitOpsTuiApp, pilot: Pilot[Any]
) -> AsyncIterator[tuple[str, str]]:
    """Yield `(screen name, painted text)` for every screen, in order."""
    yield "overview", _painted(app)
    await pilot.press("t")
    await _settle(app, pilot)
    yield "table", _painted(app)
    await pilot.press("enter")
    await _settle(app, pilot)
    yield "details", _painted(app)
    await pilot.press("escape")
    await _settle(app, pilot)
    await pilot.press("e")
    await _settle(app, pilot)
    yield "explain", _painted(app)
    await pilot.press("escape")
    await _settle(app, pilot)
    await pilot.press("space")
    await pilot.press("a")
    await _settle(app, pilot)
    yield "actions", _painted(app)
    for name in ("category-set", "tag-add", "tag-remove"):
        await _press_button(app, pilot, f"#actions-{name}")
        await _settle(app, pilot)
        yield name, _painted(app)
        await pilot.press("escape")
        await _settle(app, pilot)
    await _press_button(app, pilot, "#actions-tag-add")
    await _settle(app, pilot)
    app.screen.query_one("#v-tags", Input).value = "extra"
    await pilot.press("enter")
    await _settle(app, pilot)
    yield "preview", _painted(app)
    app.screen.query_one("#preview-apply", Button).press()
    await _wait_for(pilot, lambda: app._mutation_worker is not None)
    await _settle(app, pilot)
    yield "result", _painted(app)


@pytest.mark.parametrize("kind", sorted(VALUES))
async def test_every_server_text_is_painted_as_written(kind: str) -> None:
    fields = _fields(VALUES[kind])
    expected = _expected(fields)
    app = QbitOpsTuiApp(
        client_factory=lambda: _fake(fields),
        host="http://localhost:8080",
        refresh_interval=999.0,
    )
    problems: list[str] = []

    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(app, pilot)
        screens = _walk(app, pilot)
        async for name, text in screens:
            if _CONTROL.search(text):
                painted = sorted(set(_CONTROL.findall(text)))
                problems.append(f"{name}: control characters {painted!r}")
            problems.extend(
                f"{name}: {field} is not painted as written"
                for field in _SHOWS[name]
                if expected[field] not in text
            )

    assert problems == []


@pytest.mark.parametrize(
    "url",
    [
        "udp://:UNMISTAKABLE-PORT/a",
        "udp://:99999/a",
        "http://[UNMISTAKABLE-HOST/a",
    ],
    ids=["hostless", "out-of-range", "open-bracket"],
)
async def test_an_unreadable_tracker_address_closes_no_screen(
    url: str,
) -> None:
    fields = _fields(VALUES[min(VALUES)]) | {
        "tracker_url": url,
        "details_url": url,
    }
    app = QbitOpsTuiApp(
        client_factory=lambda: _fake(fields),
        host="http://localhost:8080",
        refresh_interval=999.0,
    )

    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(app, pilot)
        screens = [painted async for painted in _walk(app, pilot)]

    assert [name for name, _ in screens] == list(_SHOWS)
    assert not [name for name, text in screens if "UNMISTAKABLE" in text]


@pytest.mark.parametrize("kind", sorted(VALUES))
async def test_the_evidence_of_an_errored_torrent_is_painted_as_written(
    kind: str,
) -> None:
    """The tracker's own message and the tracker it names reach Explain
    only for a torrent in an error state."""
    fields = _fields(VALUES[kind]) | {"state": "error"}
    expected = _expected(fields)
    app = QbitOpsTuiApp(
        client_factory=lambda: _fake(fields),
        host="http://localhost:8080",
        refresh_interval=999.0,
    )

    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(app, pilot)
        await pilot.press("t")
        await _settle(app, pilot)
        await pilot.press("e")
        await _settle(app, pilot)
        painted = _painted(app)

    assert _CONTROL.search(painted) is None
    assert expected["message"] in painted
    assert expected["name"] in painted


@pytest.mark.parametrize("kind", sorted(VALUES))
async def test_a_skipped_torrent_is_painted_as_written(kind: str) -> None:
    """Adding the tag a torrent already carries lists it as skipped."""
    fields = _fields(VALUES[kind])
    expected = _expected(fields)
    app = QbitOpsTuiApp(
        client_factory=lambda: _fake(fields),
        host="http://localhost:8080",
        refresh_interval=999.0,
    )

    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(app, pilot)
        await pilot.press("t")
        await _settle(app, pilot)
        await pilot.press("space")
        await pilot.press("a")
        await _settle(app, pilot)
        app.screen.query_one("#actions-tag-add", Button).press()
        await _settle(app, pilot)
        app.screen.query_one("#v-tags", Input).value = fields["tag"]
        await pilot.press("enter")
        await _settle(app, pilot)
        painted = _painted(app)

    assert "Skipped" in painted
    assert _CONTROL.search(painted) is None
    assert expected["name"] in painted


class _HeldClient(FakeQbitClient):
    """Holds the tag mutation until the test lets it return."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.entered = threading.Event()
        self.release = _held_event()

    def torrents_add_tags(self, *args: Any, **kwargs: Any) -> None:
        self.entered.set()
        assert self.release.wait(timeout=WAIT_TIMEOUT)
        super().torrents_add_tags(*args, **kwargs)


@pytest.mark.parametrize("kind", sorted(VALUES))
async def test_the_notification_of_an_action_is_painted_as_written(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The result goes to a notification when its preview is no longer
    the screen on top."""
    fields = _fields(VALUES[kind])
    client = _HeldClient(
        torrents=[make_torrent(hash=HASH)],
        add_tags_error=RuntimeError(fields["error"]),
    )
    app = QbitOpsTuiApp(
        client_factory=lambda: client,
        host="http://localhost:8080",
        refresh_interval=999.0,
    )
    # The toast is read after it is raised: it must not expire on a busy
    # machine.
    monkeypatch.setattr(app, "NOTIFICATION_TIMEOUT", WAIT_TIMEOUT)

    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(app, pilot)
        await pilot.press("t")
        await _settle(app, pilot)
        await pilot.press("space")
        await pilot.press("a")
        await _settle(app, pilot)
        app.screen.query_one("#actions-tag-add", Button).press()
        await _settle(app, pilot)
        app.screen.query_one("#v-tags", Input).value = "extra"
        await pilot.press("enter")
        await _settle(app, pilot)
        app.screen.query_one("#preview-apply", Button).press()
        while not client.entered.is_set():
            await pilot.pause()
        await app.push_screen(_AnotherModal(), wait_for_dismiss=False)
        client.release.set()
        await _settle(app, pilot)
        # What a toast paints is its own `render`, run on the stored text.
        painted = "\n".join(
            Toast(notification).render().plain
            for notification in app._notifications
        )

    assert _CONTROL.search(painted) is None
    assert make_control_characters_visible(fields["error"]) in painted


async def _banner_text(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str]:
    """The banner as painted, and the error text it must carry."""

    def refuse() -> Any:
        raise error

    app = QbitOpsTuiApp(
        client_factory=refuse,
        host="http://localhost:8080",
        refresh_interval=999.0,
    )
    async with app.run_test(size=(140, 40)) as pilot:
        # Not `wait_for_complete`: it raises on the failed login itself.
        await _wait_for(pilot, lambda: app.controller.state.last_error)
        await pilot.pause()
        last_error = app.controller.state.last_error
        assert last_error is not None
        detail = last_error.message
        return _painted(app, app.screen_stack[0]), detail


@pytest.mark.parametrize(
    "error_type", [QbitConnectionError, QbitAuthenticationError]
)
@pytest.mark.parametrize("kind", sorted(VALUES))
async def test_both_banners_are_painted_as_written(
    kind: str,
    error_type: type[Exception],
    monkeypatch: pytest.MonkeyPatch,
    isolated_target: Path,  # noqa: F811
) -> None:
    text = "ERR" + VALUES[kind]
    painted, detail = await _banner_text(error_type(text), monkeypatch)

    assert _CONTROL.search(painted) is None
    assert make_control_characters_visible(detail) in painted


@pytest.mark.parametrize("kind", sorted(VALUES))
async def test_the_internal_error_banner_is_painted_as_written(
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
    isolated_target: Path,  # noqa: F811
) -> None:
    text = "ERR" + VALUES[kind]

    def refuse() -> Any:
        raise QbitConnectionError("down")

    def fail(error: Exception) -> None:
        raise ValueError(text)

    app = QbitOpsTuiApp(
        client_factory=refuse,
        host="http://localhost:8080",
        refresh_interval=999.0,
    )
    monkeypatch.setattr(app.controller, "apply_refresh_failure", fail)
    async with app.run_test(size=(140, 40)) as pilot:
        await _wait_for(
            pilot,
            lambda: "Internal error" in _painted(app, app.screen_stack[0]),
        )
        painted = _painted(app, app.screen_stack[0])

    assert _CONTROL.search(painted) is None
    assert make_control_characters_visible(text) in painted


@pytest.mark.parametrize("api_key", ["", "qbt_" + "text" + "-test-" + "marker"])
@pytest.mark.parametrize("kind", sorted(VALUES))
async def test_the_connection_form_paints_a_server_reply_as_written(
    kind: str,
    api_key: str,
    monkeypatch: pytest.MonkeyPatch,
    isolated_target: Path,  # noqa: F811
) -> None:
    text = "ERR" + VALUES[kind]
    _connection(monkeypatch, error=QbitConnectionError(text))
    app = _setup_app(needs_setup=True)

    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(app, pilot)
        await _fill_form(app, pilot, api_key=api_key)
        await _press_save(app, pilot)
        painted = _painted(app, _form(app))

    assert _CONTROL.search(painted) is None
    assert make_control_characters_visible(text) in painted


@pytest.mark.parametrize("confirmed", [True, False])
@pytest.mark.parametrize("kind", sorted(VALUES))
async def test_the_copy_notification_paints_the_hash_as_written(
    kind: str, confirmed: bool
) -> None:
    """Shortened when the copy is confirmed, in full when it is not; the
    copied value itself is the hash untouched."""
    fields = _fields(VALUES[kind])
    expected = _expected(fields)
    app = QbitOpsTuiApp(
        client_factory=lambda: _fake(fields),
        host="http://localhost:8080",
        refresh_interval=999.0,
        system_clipboard_copy=lambda _text: confirmed,
    )

    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(app, pilot)
        await pilot.press("t")
        await _settle(app, pilot)
        await pilot.press("c")
        await _settle(app, pilot)
        painted = "\n".join(
            Toast(notification).render().plain
            for notification in app._notifications
        )
        copied = app._clipboard

    assert copied == fields["hash"]
    assert _CONTROL.search(painted) is None
    want = expected["hash"] if confirmed else None
    assert (want or make_control_characters_visible(fields["hash"])) in painted


@pytest.mark.parametrize("kind", sorted(VALUES))
async def test_the_typed_search_is_painted_as_written(kind: str) -> None:
    """The filter summary and the command bar both repeat it."""
    text = "SEARCH" + VALUES[kind]
    app = QbitOpsTuiApp(
        client_factory=lambda: _fake(_fields(VALUES[kind])),
        host="http://localhost:8080",
        refresh_interval=999.0,
    )

    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(app, pilot)
        await pilot.press("t")
        await _settle(app, pilot)
        await pilot.press("slash")
        app.screen.query_one("#search-input", Input).value = text
        await _wait_for(pilot, lambda: app.controller.state.search == text)
        await pilot.pause()
        painted = _painted(app)

    assert _CONTROL.search(painted) is None
    assert (
        painted.count("search: " + make_control_characters_visible(text)) == 2
    )


@pytest.mark.parametrize("kind", sorted(VALUES))
async def test_a_filter_error_is_painted_as_written(kind: str) -> None:
    """The error names the value that was typed."""
    text = "R" + VALUES[kind]
    app = QbitOpsTuiApp(
        client_factory=lambda: _fake(_fields(VALUES[kind])),
        host="http://localhost:8080",
        refresh_interval=999.0,
    )

    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(app, pilot)
        await pilot.press("t")
        await _settle(app, pilot)
        await pilot.press("f")
        await pilot.pause()
        await pilot.press("alt+right", "alt+right")
        await pilot.pause()
        app.screen.query_one("#f-ratio_min", Input).value = text
        await pilot.pause()
        # The field itself paints what was typed, as any input does.
        painted = "\n".join(
            line for line in _painted(app).splitlines() if "✕" in line
        )

    assert _CONTROL.search(painted) is None
    assert (
        "✕ Invalid number '" + make_control_characters_visible(text) in painted
    )
