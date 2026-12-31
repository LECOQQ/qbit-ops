"""A selection as large as the library, in a window which sends."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from qbit_core.features.hardlinks import LinkState
from qbit_ops.tui.canvas.pages.torrents import TorrentsPage
from qbit_ops.tui.canvas.stage import run_now
from qbit_ops.tui.canvas.windows.change import Target
from tests.canvas_library import library_client, screen, torrent, wait
from tests.test_tui_canvas_together import _Together

pytestmark = pytest.mark.tui


class _Counted(tuple[Any, ...]):
    """The torrents of a target, each read of one counted."""

    reads = 0

    def __iter__(self) -> Iterator[Any]:
        for one in super().__iter__():
            _Counted.reads += 1
            yield one


class _Links(dict[Any, Any]):
    """The links of every torrent, each one looked at counted."""

    looks = 0

    def __missing__(self, key: Any) -> None:
        raise AssertionError(key)

    def get(self, key: Any, default: Any = None) -> Any:
        _Links.looks += 1
        return super().get(key, default)


class _Scan:
    """Links read: every torrent is known, and has none."""

    def __init__(self, names: tuple[str, ...], count: int) -> None:
        known = SimpleNamespace(state=LinkState.NOT_LINKED)
        self.torrents = _Links(
            {
                (name, f"{number:040x}"): known
                for name in names
                for number in range(1, count + 1)
            }
        )

    def freed_bytes(self, deleted: Any) -> int:
        return 0

    def since_moved(self, listed: Any) -> _Scan:
        return self

    def only_a_floor(self, deleted: Any) -> bool:
        return False


def _image(names: tuple[str, ...], key: str, count: int) -> tuple[int, int]:
    """How many torrents, then links, one image of the window reads."""
    both = _Together(
        **{
            name: library_client(
                torrents=[
                    torrent(n, state="stalledUP", size=10**9)
                    for n in range(1, count + 1)
                ],
                categories={"films": {}},
                tags={"kept"},
            )
            for name in names
        }
    )
    scan = _Scan(names if len(names) > 1 else ("",), count)
    both.shell.stage.recount = lambda work, done: run_now(lambda: scan, done)
    both.shell.stage.links = scan  # type: ignore[assignment]
    both.press("2", "ctrl+a", "a", key)
    for _ in range(3):
        wait(both.shell, 1)
        screen(both.shell)

    _Counted.reads = _Links.looks = 0
    both.shell.advance(both.shell.stage.now + 0.05)
    said = screen(both.shell)

    assert f"{count * len(names):,} torrents" in said
    return _Counted.reads, _Links.looks


@pytest.mark.parametrize("names", [("home",), ("home", "attic")])
@pytest.mark.parametrize("key", ["d", "t", "c", "l", "p"])
def test_one_image_reads_a_selection_twice_at_most(
    monkeypatch: pytest.MonkeyPatch, key: str, names: tuple[str, ...]
) -> None:
    aimed = TorrentsPage._target

    def counted(page: TorrentsPage) -> Target:
        target = aimed(page)
        return replace(target, torrents=_Counted(target.torrents))

    monkeypatch.setattr(TorrentsPage, "_target", counted)

    for count in (100, 400):
        reads, looks = _image(names, key, count)
        assert reads <= 2 * count * len(names), count
        assert looks == 0, count
