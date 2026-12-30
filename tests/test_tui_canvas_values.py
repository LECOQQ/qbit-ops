"""What is written of a value: a bound out of range, a long name, a size, the
figures of an instance."""

from __future__ import annotations

import importlib
import pkgutil
import re

import pytest

from qbit_core.shared import parsers
from qbit_ops.cli import rendering
from qbit_ops.tui import canvas
from qbit_ops.tui.canvas.shell import Shell
from tests.canvas_app import SIZE, app_on, screen_of, settled, until
from tests.canvas_library import (
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui

_LONG_NAME = (
    "Some.Extremely.Long.Release.Name.With.No.Spaces.At.All.2024."
    "MULTi.1080p.BluRay.x265-EXAMPLE"
)


def _press(shell: Shell, *keys: str) -> None:
    for key in keys:
        shell.press_key(key)
        wait(shell, 0.3)
        screen(shell)


def _two() -> FakeQbitClient:
    return library_client(torrents=[torrent(1), torrent(2)])


@pytest.mark.parametrize(
    "typed",
    [
        "added:>999999999d",
        "added:<999999999d",
        "active:>99999999999999d",
        f"size:>{'9' * 400}TB",
        f"ratio:>{'9' * 400}",
    ],
    ids=["added-before", "added-since", "active", "size", "ratio"],
)
def test_a_bound_out_of_range_is_said_and_not_applied(typed: str) -> None:
    shell = shell_on(_two())

    _press(shell, "2", "/", *typed, "enter")

    said = screen(shell)
    assert "! Not understood: " in said
    assert "example-1.iso" in said
    assert "example-2.iso" in said


def test_the_filters_say_a_figure_out_of_range_and_leave_it_out() -> None:
    shell = shell_on(_two())

    # The fourth section holds the dates, its first field what was added.
    _press(shell, "2", "f", "tab", "tab", "tab", *"99999999d")

    said = screen(shell)
    # Inside the sheet: the list behind it says the same on its own rule.
    assert re.search(r"│ +! Not understood: added:<99999999 ", said)
    assert "2 of 2 torrents" in said


def test_a_long_name_is_read_whole_beside_the_list() -> None:
    name = "Some.Very.Long.Release.Name.2024.1080p.BluRay.x265-EXAMPLE"
    shell = shell_on(library_client(torrents=[torrent(1) | {"name": name}]))

    _press(shell, "2", "enter")

    beside = [
        line.split("│")[1].strip()
        for line in screen(shell).splitlines()
        if line.count("│") > 1
    ]
    assert "".join(beside[:2]) == name


def test_a_wide_window_writes_a_very_long_name_whole() -> None:
    client = library_client(torrents=[torrent(1) | {"name": _LONG_NAME}])
    shell = shell_on(client)

    _press(shell, "2")

    assert _LONG_NAME in screen(shell, 160, 45)


def test_an_instance_alone_shows_its_totals_since_the_start() -> None:
    client = library_client(
        all_time_downloaded=1024**3,
        all_time_uploaded=2 * 1024**3,
        global_ratio="1.75",
    )
    shell = shell_on(client)

    _press(shell, "i")

    said = screen(shell)
    assert re.search(r"Uploaded +2\.0 GiB", said)
    assert re.search(r"Downloaded +1\.0 GiB", said)
    assert re.search(r"Ratio +1\.75", said)


async def test_an_instance_alone_shows_its_peers_and_nodes() -> None:
    client = library_client(connected_peers=9, dht_nodes=387)
    app = app_on(client)

    async with app.run_test(size=SIZE) as pilot:
        await settled(pilot, app)
        await pilot.press("o", "o")
        await until(pilot, lambda: "DHT Nodes" in screen_of(app))

        assert re.search(r"Peers +9\b", screen_of(app))
        assert re.search(r"DHT Nodes +387\b", screen_of(app))


def test_a_torrent_without_category_comes_first_in_that_order() -> None:
    shell = shell_on(
        library_client(
            torrents=[
                torrent(1, category="zeta") | {"name": "abc.iso"},
                torrent(2) | {"name": "mid.iso"},
                torrent(3, category="alpha") | {"name": "zed.iso"},
            ]
        )
    )

    # From the column of the activity, three to the left is the category.
    _press(shell, "2", "left", "left", "left")

    lines = [line.lstrip(" ▎") for line in screen(shell).splitlines()]
    rows = {
        name: next(n for n, line in enumerate(lines) if line.startswith(name))
        for name in ("abc.iso", "mid.iso", "zed.iso")
    }
    assert sorted(rows, key=rows.__getitem__) == [
        "mid.iso",
        "zed.iso",
        "abc.iso",
    ]


@pytest.mark.parametrize("writer", ["format_bytes", "format_byte_rate"])
def test_the_screens_and_the_command_line_write_a_size_alike(
    writer: str,
) -> None:
    found = pkgutil.walk_packages(canvas.__path__, f"{canvas.__name__}.")
    modules = [importlib.import_module(each.name) for each in found]
    writing = [each for each in modules if hasattr(each, writer)]

    assert writing
    assert all(
        getattr(each, writer) is getattr(parsers, writer)
        for each in (rendering, *writing)
    )
