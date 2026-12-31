"""Every text the server supplies is painted as written by the canvas.

The values are written as escapes: a control character followed by a
bracket and a digit, a closing tag, a value that ends with a backslash, and
two controls of the writing direction.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from qbit_core.errors import QbitAuthenticationError, QbitConnectionError
from qbit_core.features.trackers import (
    describe_tracker_url,
    make_control_characters_visible,
)
from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    CONNECTION_VARIABLES,
    ConfigError,
    _forget_project_env_history,
    load_qbit_config,
)
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.shell import Shell
from tests.canvas_app import screen_of, until
from tests.canvas_library import (
    HOST,
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.support import FakeQbitClient, make_torrent
from tests.test_tui_canvas_actions import _keys
from tests.test_tui_canvas_trackers import read_trackers

VALUES = {
    "control_then_bracket": "\x1b[2J9",
    "closing_tag": "[/bold]",
    "trailing_backslash": "tail\\",
    "direction_override": "\u202ez",
    "direction_isolate": "\u2066z",
}
_CONTROL = re.compile(  # the rows are joined by "\n", left out
    r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)


def _shown(text: str) -> str:
    return make_control_characters_visible(text)


def _drawn(shell: Shell, *keys: str) -> str:
    _keys(shell, *keys)
    wait(shell, 1.2)
    return screen(shell, 160, 45)


def _library(value: str) -> FakeQbitClient:
    one = torrent(
        1,
        state="uploading",
        category="C" + value,
        tags="T" + value,
        auto_tmm=True,
        save_path="/data",
        tracker="http://TRK" + value.replace("[", "") + "/announce",
    )
    client = library_client(
        torrents=[one | {"name": "N" + value}],
        trackers_by_hash={
            f"{1:040x}": [{"url": one["tracker"], "status": 4, "msg": ""}]
        },
        categories={
            "C" + value: {"savePath": ""},
            "L" + value: {"savePath": "/data/D" + value},
        },
        tags=["T" + value, "G" + value],
        add_tags_error=RuntimeError("E" + value),
    )
    client.preferences.update(
        save_path="/data", torrent_changed_tmm_enabled=True
    )
    return client


@pytest.mark.parametrize("kind", sorted(VALUES))
def test_every_server_text_is_painted_as_written(kind: str) -> None:
    value = VALUES[kind]
    shell = shell_on(_library(value))
    seen = {
        "table": _drawn(shell, "2"),
        "details": _drawn(shell, "enter"),
        "categories": _drawn(shell, "escape", "a", "c"),
        "move": _drawn(shell, "down"),
        "tags": _drawn(shell, "escape", "escape", "a", "t"),
        "refused": _drawn(shell, "space", "enter"),
        "toast": _drawn(shell, "escape", "escape", "a", "p", "enter"),
    }
    _keys(shell, "escape", "3")
    read_trackers(shell)
    seen["trackers"] = screen(shell, 160, 45)

    shows = {
        "table": ("N", "T"),
        "details": ("N", "C", "T"),
        "categories": ("N", "C", "L"),
        "move": ("/data/D",),
        "tags": ("N", "G"),
        "refused": ("E",),
        "toast": ("Paused N",),
    }
    assert not [
        (name, prefix)
        for name, each in shows.items()
        for prefix in each
        if _shown(prefix + value) not in seen[name]
    ]
    url = "http://TRK" + value.replace("[", "") + "/announce"
    assert _shown(describe_tracker_url(url).identity) in seen["trackers"]
    assert not [name for name, text in seen.items() if _CONTROL.search(text)]


@pytest.mark.parametrize(
    "url",
    [
        "udp://:UNMISTAKABLE-PORT/a",
        "udp://:99999/a",
        "http://[UNMISTAKABLE-HOST/a",
    ],
    ids=["hostless", "out-of-range", "open-bracket"],
)
def test_an_unreadable_tracker_address_closes_no_screen(url: str) -> None:
    client = library_client(
        torrents=[torrent(1, state="uploading", tracker=url)],
        trackers_by_hash={f"{1:040x}": [{"url": url, "status": 4}]},
    )
    shell = shell_on(client)
    seen = [
        _drawn(shell, "1"),
        _drawn(shell, "2"),
        _drawn(shell, "enter"),
        _drawn(shell, "escape", "a"),
        _drawn(shell, "escape", "i"),
    ]
    _keys(shell, "escape", "3")
    read_trackers(shell)
    seen.append(screen(shell, 160, 45))

    assert not [text for text in seen if "UNMISTAKABLE" in text]


def test_a_tracker_answer_is_cleaned_and_kept_short_in_the_detail() -> None:
    url = "http://tracker.example/announce"
    # Shaped like a key, and in no address: only the painter can know it.
    key = "0f1e2d3c" * 4
    message = f"\x1b[2J9 [/bold] {key} " + "overflow " * 2000
    client = library_client(
        torrents=[torrent(1, state="stalledUP", tracker=url)],
        trackers_by_hash={
            f"{1:040x}": [{"url": url, "status": 4, "msg": message}]
        },
    )

    drawn = _drawn(shell_on(client), "2", "enter")

    assert _shown("\x1b[2J9") + " [/bold] <key>" in drawn
    assert key not in drawn
    assert not _CONTROL.search(drawn)
    answered = [line for line in drawn.splitlines() if "overflow" in line]
    assert len(answered) == 1
    assert "…”" in answered[0]


@pytest.mark.parametrize("kind", sorted(VALUES))
def test_the_typed_search_is_painted_as_written(kind: str) -> None:
    value = VALUES[kind]
    shell = shell_on(library_client())
    _keys(shell, "2", "/")
    shell.paste("S" + value)
    wait(shell, 1)

    painted = screen(shell, 160, 45)

    assert _shown("S" + value) in painted
    assert not _CONTROL.search(painted)


@pytest.mark.parametrize("kind", sorted(VALUES))
def test_a_filter_error_is_painted_as_written(kind: str) -> None:
    """The error names the value that was typed."""
    text = "R" + VALUES[kind]
    shell = shell_on(library_client())
    _keys(shell, "2", "/")
    shell.paste("ratio:>=" + text)
    wait(shell, 1)

    painted = screen(shell, 160, 45)

    assert f"Not understood: ratio:>={_shown(text)}" in painted
    assert not _CONTROL.search(painted)


async def _banner(factory: Any, reached: str) -> str:
    app = CanvasApp(client_factory=factory, host=HOST, refresh_interval=3600)
    async with app.run_test(size=(300, 40)) as pilot:
        await until(pilot, lambda: reached in screen_of(app))
        return screen_of(app)


@pytest.mark.parametrize(
    "error_type", [QbitConnectionError, QbitAuthenticationError]
)
@pytest.mark.parametrize("kind", sorted(VALUES))
async def test_both_banners_are_painted_as_written(
    kind: str, error_type: type[Exception]
) -> None:
    text = "ERR" + VALUES[kind]

    def refuse() -> Any:
        raise error_type(text)

    painted = await _banner(refuse, "ERR")

    assert _shown(text) in painted
    assert not _CONTROL.search(painted)


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No connection from outside this test, and none left behind."""
    for variable in CONNECTION_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    with mock.patch.dict("os.environ"):
        _forget_project_env_history()
        yield
        _forget_project_env_history()


async def test_the_banner_says_what_the_command_line_says_of_a_broken_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: None
) -> None:
    env_file = tmp_path / "broken\x1b.env"
    env_file.write_bytes(b"\xff")
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(env_file))
    with pytest.raises(ConfigError) as refused:
        load_qbit_config()
    said = _shown(str(refused.value))

    painted = await _banner(load_qbit_config, "broken")

    assert said in painted
    assert not _CONTROL.search(painted)


_HUGE: Any = 10**400


def _client_of(value: Any) -> FakeQbitClient:
    """A library where every figure the server sends is `value`."""
    one = make_torrent(
        size=value,
        uploaded=value,
        downloaded=value,
        ratio=value,
        progress=value,
        dlspeed=value,
        upspeed=value,
        dl_limit=value,
        up_limit=value,
        seeding_time=value,
        added_on=value,
        completion_on=value,
        last_activity=value,
        trackers_count=value,
    )
    tracker = {"url": "https://tracker.example/announce", "status": value}
    return FakeQbitClient(
        torrents=[one],
        trackers_by_hash={one["hash"]: [tracker]},
        global_ratio=str(value),
        download_speed=value,
        upload_speed=value,
        all_time_downloaded=value,
        all_time_uploaded=value,
        session_downloaded=value,
        session_uploaded=value,
        free_space=value,
        dht_nodes=value,
        download_rate_limit=value,
        upload_rate_limit=value,
        connected_peers=value,
    )


@pytest.mark.parametrize("size", [(120, 36), (80, 24)], ids=["wide", "small"])
@pytest.mark.parametrize(
    "value",
    [_HUGE, -_HUGE, float("inf"), float("-inf"), float("nan")],
    ids=["huge", "-huge", "inf", "-inf", "nan"],
)
def test_no_figure_of_the_server_closes_a_screen(
    value: Any, size: tuple[int, int]
) -> None:
    shell = shell_on(_client_of(value))

    for keys in (
        ("1",),
        ("2",),
        ("enter",),
        ("escape", "a"),
        ("c",),
        ("escape", "escape", "a", "l"),
        ("escape", "escape", "f"),
        ("escape", "s"),
        ("escape", "i"),
        ("escape", "o"),
        ("escape", "4"),
        ("5",),
        ("3",),
    ):
        _keys(shell, *keys)
        wait(shell, 0.5)
        screen(shell, *size)
    read_trackers(shell)

    assert screen(shell, *size).strip()


_KEY = "0a1b2c3d" * 4


@pytest.mark.parametrize("size", [(160, 45), (80, 24)], ids=["wide", "small"])
@pytest.mark.parametrize(
    ("name", "host"),
    [
        (f"https://tracker.example/{_KEY}/announce", "alpha.example"),
        (f"One apikey={_KEY}", "alpha.example"),
        ("One", f"{_KEY}.alpha.example"),
    ],
    ids=["address", "named key", "host"],
)
def test_no_page_shows_an_announce_key(
    name: str, host: str, size: tuple[int, int]
) -> None:
    url = f"https://{host}/announce"
    library = [
        torrent(1, state="uploading", upspeed=900_000, tracker=url),
        torrent(2, state="downloading", progress=0.5, dlspeed=900_000),
        torrent(3, state="stalledDL", progress=0.2, tracker=url),
    ]
    client = library_client(
        torrents=[
            one | {"name": name, "save_path": "/data"} for one in library
        ],
        trackers_by_hash={
            one["hash"]: [{"url": url, "status": 4, "msg": "down"}]
            for one in library
        },
    )
    client.peers_by_hash[f"{1:040x}"] = [
        {"country_code": "us", "up_speed": 900_000, "dl_speed": 0}
    ]
    shell = shell_on(client)
    read_trackers(shell)

    drawn = []
    for keys in (
        ("1",),
        ("down",),
        ("enter",),
        ("escape", "2"),
        ("enter",),
        ("escape", "a"),
        ("c",),
        ("escape", "escape", "a", "d"),
        ("escape", "escape", "a", "p", "enter"),
        ("escape", "p"),
        ("escape", "f"),
        ("escape", "/", *"tracker:"),
        ("tab",),
        ("escape", "escape", "3"),
        ("enter",),
        ("escape", "a"),
        ("r",),
    ):
        _keys(shell, *keys)
        wait(shell, 1.2)
        drawn.append((keys, screen(shell, *size)))

    assert [keys for keys, text in drawn if _KEY[:8] in text] == []
    hidden = "<key>.alpha" if host != "alpha.example" else "<redacted>"
    assert hidden in "".join(text for _, text in drawn[:5])


def test_a_pasted_host_that_holds_a_key_is_left_out_of_the_search() -> None:
    shell = shell_on(library_client())
    _keys(shell, "2", "/")
    shell.paste(f"tracker:https://{_KEY}.alpha.example/announce")
    wait(shell, 1)

    assert _KEY[:8] not in screen(shell, 160, 45)
