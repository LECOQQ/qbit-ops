from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from math import hypot

import pytest
from textual.geometry import Size

from qbit_ops.tui.canvas import figures
from qbit_ops.tui.canvas import frame as canvas_frame
from qbit_ops.tui.canvas.colours import Colour, contrast, mix
from qbit_ops.tui.canvas.frame import (
    Cell,
    Frame,
    Span,
    changes,
    clipped,
    width_of,
)
from qbit_ops.tui.canvas.pages.welcome import WelcomePage
from qbit_ops.tui.canvas.palettes import DEFAULT_PALETTE, PALETTES
from qbit_ops.tui.canvas.screen import CanvasScreen
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import MOVING
from qbit_ops.tui.canvas.strokes import bar, wave
from qbit_ops.tui.canvas.window import Window
from tests.canvas_library import library_client, shell_on, torrent, wait

pytestmark = pytest.mark.tui

PALETTE = PALETTES[DEFAULT_PALETTE]


def _frame(width: int = 20, height: int = 3) -> Frame:
    return Frame(width, height, PALETTE)


# -- text in cells -----------------------------------------------------------


@pytest.mark.parametrize("text", ["plain", "日本語のファイル", "aé日🙂b", ""])
@pytest.mark.parametrize("width", range(0, 9))
def test_clipped_text_never_overflows(text: str, width: int) -> None:
    said = clipped(text, width)

    assert width_of(said) <= width
    assert said == text or said == "" or said.endswith("…")


def test_a_wide_character_takes_two_cells() -> None:
    frame = _frame(6)

    assert frame.write(0, 0, "a日b") == 4
    assert [cell.glyph for cell in frame.rows[0]] == [*"a日", "", "b", " ", " "]


def test_what_falls_outside_is_dropped() -> None:
    frame = _frame(4, 1)

    frame.write(-2, 0, "abcdefgh")
    frame.write(0, 5, "below")
    frame.put(9, 0, "x", PALETTE.text)

    assert frame.text() == "cdef"


@pytest.mark.parametrize("row", [-1, 1, 5])
def test_a_row_painted_outside_is_dropped(row: int) -> None:
    frame = _frame(4, 1)

    frame.paint(0, row, 4, PALETTE.text)

    assert {cell.paper for cell in frame.rows[0]} == {PALETTE.background}


@pytest.mark.parametrize("column", [1, 2])
def test_a_wide_character_cut_in_half_leaves_no_half(column: int) -> None:
    frame = _frame(6, 1)
    frame.write(1, 0, "日")

    frame.put(column, 0, "x", PALETTE.text)
    frame.close()

    assert sum(width_of(cell.glyph) for cell in frame.rows[0]) == 6


# -- what is sent again ------------------------------------------------------


def test_the_same_image_sends_nothing() -> None:
    before, after = _frame(), _frame()
    before.write(2, 1, "same")
    after.write(2, 1, "same")

    assert changes(before, after) == []


def test_only_the_cells_that_changed_are_sent() -> None:
    before, after = _frame(), _frame()
    before.write(2, 1, "12.3 MiB/s")
    after.write(2, 1, "12.4 MiB/s")

    assert changes(before, after) == [Span(1, 5, 6)]


@pytest.mark.parametrize("texts", ["日本", "日x", "x日"])
def test_a_wide_character_is_sent_whole(texts: str) -> None:
    before, after = _frame(), _frame()
    before.write(4, 0, texts[0])
    after.write(4, 0, texts[1])

    assert changes(before, after) == [Span(0, 4, 6)]


def test_another_size_sends_everything() -> None:
    spans = changes(_frame(20, 3), _frame(10, 2))

    assert spans == [Span(0, 0, 10), Span(1, 0, 10)]


# -- fading ------------------------------------------------------------------


def test_a_block_appears_from_the_background() -> None:
    hidden, whole = _frame(), _frame()
    for frame, part in ((hidden, 0.0), (whole, 1.0)):
        frame.write(0, 0, "text")
        frame.appear(0, 0, 20, 1, part)

    assert hidden.rows[0][0].ink == PALETTE.background
    assert whole.rows[0][0].ink == PALETTE.text


# -- graphs ------------------------------------------------------------------


def _inked(frame: Frame, row: int) -> int:
    return sum(cell.glyph != " " for cell in frame.rows[row])


def _wave(rates: Sequence[tuple[float, float] | None]) -> Frame:
    frame = _frame(10, 4)
    wave(frame, 0, 0, 10, rates, above=2, below=2, floor=1000)
    return frame


def test_a_second_at_rest_is_not_drawn_as_one_nobody_measured() -> None:
    rest, unknown = (0.0, 0.0), None

    row = _wave([rest] * 6 + [unknown] * 4 + [rest] * 10).rows[1]

    drawn = [cell.glyph != " " for cell in row]
    assert drawn == [True] * 3 + [False] * 2 + [True] * 5
    assert {cell.ink for cell in row if cell.glyph != " "} == {PALETTE.line}
    assert _wave([rest]).text().strip() == _wave([unknown, rest]).text().strip()


def test_a_wave_nobody_measured_is_blank() -> None:
    assert _wave([None] * 20).text().strip() == ""


def test_the_smallest_traffic_shows() -> None:
    sending = _wave([(1, 0)] * 20)
    assert _inked(sending, 1) == 10
    assert _inked(sending, 2) == 0

    receiving = _wave([(0, 1)] * 20)
    assert {cell.ink for cell in receiving.rows[1]} == {PALETTE.line}
    assert _inked(receiving, 2) == 10


def test_a_wave_on_one_side_has_no_room_for_the_other() -> None:
    for above, rates in ((1, (9, 0)), (0, (0, 9))):
        frame = _frame(10, 3)
        wave(
            frame, 0, 1, 10, [rates] * 20, above=above, below=1 - above, floor=1
        )
        assert [_inked(frame, row) for row in range(3)] == [0, 10, 0]


def test_a_quiet_graph_is_not_blown_up_to_full_height() -> None:
    assert _inked(_wave([(100, 0)] * 20), 0) == 0
    assert _inked(_wave([(1000, 0)] * 20), 0) == 10


def test_a_bar_grows_with_its_part() -> None:
    def bright(part: float) -> int:
        frame = _frame(20, 1)
        bar(frame, 0, 0, 20, part, PALETTE.download)
        return sum(cell.ink != PALETTE.line for cell in frame.rows[0])

    lengths = [bright(part / 10) for part in range(11)]

    assert lengths == sorted(lengths)
    assert lengths[0] < lengths[5] < lengths[10]


# -- figures -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("rate", "said"),
    [
        (0, ""),
        (0.4, ""),
        (1, "1K"),
        (38 * 1024, "38K"),
        (999 * 1024, "999K"),
        (1023 * 1024, "1.0M"),
        (5.1 * 1024**2, "5.1M"),
        (9.96 * 1024**2, "10M"),
        (120 * 1024**2, "120M"),
    ],
)
def test_a_short_rate_fits_its_column(rate: float, said: str) -> None:
    assert figures.short_rate(rate) == said
    assert len(said) <= 4


@pytest.mark.parametrize(
    ("measure", "said"),
    [
        ("863.9 KiB", "864 KiB"),
        ("99.9 MiB", "99.9 MiB"),
        ("1.5 GiB", "1.5 GiB"),
        ("512 B", "512 B"),
        ("unknown", "unknown"),
    ],
)
def test_a_long_measure_loses_its_decimals(measure: str, said: str) -> None:
    assert figures.rounded(measure) == said


@pytest.mark.parametrize(
    ("seconds", "said"),
    [
        (0, "0 s"),
        (59, "59 s"),
        (60, "1 min"),
        (90 * 60, "90 min"),
        (3 * 3600, "3 h"),
        (86400 * 2, "2 days"),
    ],
)
def test_time_left_uses_one_unit(seconds: float, said: str) -> None:
    assert figures.time_left(seconds) == said


# -- palettes ----------------------------------------------------------------


@pytest.mark.parametrize("name", PALETTES)
def test_every_theme_can_be_read(name: str) -> None:
    palette = PALETTES[name]
    paper = palette.background

    assert contrast(palette.text, paper) >= 7
    assert contrast(palette.soft, paper) >= 4.5
    assert contrast(palette.faint, paper) >= 3
    assert contrast(palette.text, palette.hover) >= 4.5
    for ink in (
        palette.upload[1],
        palette.download[1],
        palette.ok,
        palette.warning,
        palette.error,
    ):
        assert contrast(ink, paper) >= 3


# -- the page fades around a window -------------------------------------------

_WRITTEN = Cell("x", PALETTE.text, False, PALETTE.hover)


def _written(width: int, height: int) -> Frame:
    frame = _frame(width, height)
    frame.rows = [[_WRITTEN] * width for _ in range(height)]
    return frame


@pytest.mark.parametrize(
    ("x", "y"),
    [(0, 4), (32, 4), (16, 0), (16, 8), (16, 4)],
    ids=["left", "right", "top", "bottom", "middle"],
)
def test_a_box_fades_only_what_is_near_it(x: int, y: int) -> None:
    frame = _written(40, 14)
    right, bottom = x + 7, y + 3

    frame.shade(x, y, 8, 4)

    assert [len(row) for row in frame.rows] == [40] * 14
    for number, row in enumerate(frame.rows):
        away = max(y - number, number - bottom, 0)
        for column, cell in enumerate(row):
            across = max(x - column, column - right, 0)
            apart = hypot(across, 2.4 * away)
            # The box covers its own cells, the footer has the last lines.
            if not apart or apart >= 7.2 or number >= 12:
                assert cell == _WRITTEN, (column, number)
            elif across + away == 1:
                assert cell != _WRITTEN, (column, number)


#: What opens each kind of window from the Torrents page.
_ABOVE_THE_PAGE = {
    "help": ["?"],
    "menu": ["a"],
    "sort": ["s"],
    "theme": ["t"],
    "settings": [","],
    "instances": ["o"],
}


def _mixes(monkeypatch: pytest.MonkeyPatch) -> list[Colour]:
    """The colours mixed from now on to push cells back."""
    mixed: list[Colour] = []

    def seen(start: Colour, end: Colour, part: float) -> Colour:
        mixed.append(start)
        return mix(start, end, part)

    monkeypatch.setattr(canvas_frame, "mix", seen)
    return mixed


@pytest.mark.parametrize("lit", [(), (3, 9)], ids=["none lit", "two lit"])
def test_a_page_which_steps_back_mixes_each_cell_once(
    lit: tuple[int, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    window = Window(shell_on(library_client()).stage)
    monkeypatch.setattr(window, "lit", lambda: lit)
    window.stage.now += 1
    frame = _written(120, 36)
    for number in range(36):
        frame.write(0, number, "example", PALETTE.soft)
    different = {cell for row in frame.rows for cell in row}
    mixed = _mixes(monkeypatch)

    window.step_back(frame, 0)

    # The ink and the paper of each.
    assert len(mixed) == 2 * len(different)
    stay = [n for n, row in enumerate(frame.rows) if row[-1] == _WRITTEN]
    assert stay == [*lit, 34, 35]


def test_the_page_near_a_window_mixes_each_cell_once_by_distance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = _written(120, 36)
    mixed = _mixes(monkeypatch)

    frame.shade(30, 8, 60, 20)

    # No distance is mixed for more than the ink and the paper of a cell.
    assert 0 < len(mixed) <= 2 * 17


def _opened(keys: Sequence[str]) -> Shell:
    found = [torrent(number, category="films") for number in range(1, 40)]
    shell = shell_on(library_client(torrents=found))
    for key in ("2", *keys):
        shell.press_key(key)
    wait(shell, 1)
    return shell


def _shaded_boxes(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[int, int, int, int]]:
    boxes: list[tuple[int, int, int, int]] = []
    shade = Frame.shade

    def seen(frame: Frame, x: int, y: int, width: int, height: int) -> None:
        boxes.append((x, y, width, height))
        shade(frame, x, y, width, height)

    monkeypatch.setattr(Frame, "shade", seen)
    return boxes


@pytest.mark.parametrize("keys", _ABOVE_THE_PAGE.values(), ids=_ABOVE_THE_PAGE)
def test_the_page_fades_as_it_nears_a_window(
    keys: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = _opened(keys)
    window = shell.stage.window
    assert window is not None
    boxes = _shaded_boxes(monkeypatch)

    frame = shell.draw(120, 36)
    window.shades = False
    plain = shell.draw(120, 36)

    ((x, y, width, height),) = boxes
    right, bottom = x + width - 1, y + height - 1
    # The box is the one drawn.
    assert frame.rows[y][x].glyph == "╭"
    assert frame.rows[bottom][right].glyph == "╯"
    ground = frame.palette.background
    for number in range(y, min(bottom + 1, 34)):
        for column in (x - 1, right + 1):
            was, now = plain.rows[number][column], frame.rows[number][column]
            ink = was.ink
            if was.glyph != " ":
                ink = mix(was.ink, ground, 15 / 16)
            assert now == Cell(
                was.glyph, ink, was.bold, mix(was.paper, ground, 15 / 16)
            )
    both = zip(frame.rows, plain.rows, strict=True)
    for number, (row, before) in enumerate(both):
        away = max(y - number, number - bottom, 0)
        for column, (cell, was) in enumerate(zip(row, before, strict=True)):
            across = max(x - column, column - right, 0)
            if number >= 34 or hypot(across, 2.4 * away) >= 7.2:
                assert cell == was, (column, number)
    assert frame.rows != plain.rows


@pytest.mark.parametrize(
    ("keys", "shown"),
    [(["enter"], "Last Active"), ([*"/category:"], "│▎ films")],
    ids=["detail", "suggestions"],
)
def test_nothing_fades_around_a_part_of_the_page(
    keys: list[str], shown: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    boxes = _shaded_boxes(monkeypatch)

    said = _opened(keys).draw(120, 36).text()

    assert shown in said
    assert boxes == []


def test_the_sort_menu_leaves_the_far_page_as_it_will_be() -> None:
    page = _opened([]).draw(120, 36)

    frame = _opened(["s"]).draw(120, 36)

    assert any("Sort By" in "".join(c.glyph for c in r) for r in frame.rows)
    # Left of the menu's reach, and above the footer it rewrites.
    assert [r[:60] for r in frame.rows[:34]] == [r[:60] for r in page.rows[:34]]


def test_the_detail_panel_is_framed_like_a_window() -> None:
    frame = _opened(["enter"]).draw(120, 36)

    corner = next(c for c in reversed(frame.rows[3]) if c.glyph == "╭")

    assert corner.ink == frame.palette.border


# -- when an image is drawn ----------------------------------------------------


def _images(
    monkeypatch: pytest.MonkeyPatch, shell: Shell, seconds: float
) -> list[tuple[float, Frame]]:
    """What the timer draws in so many seconds, and when. A timer is never
    exact: one turn in two comes a little late."""
    start = now = shell.stage.now
    canvas = CanvasScreen(shell, lambda: now)
    images: list[tuple[float, Frame]] = []
    draw = shell.draw

    def noted(width: int, height: int) -> Frame:
        images.append((now - start, draw(width, height)))
        return images[-1][1]

    monkeypatch.setattr(CanvasScreen, "size", Size(120, 36))
    monkeypatch.setattr(canvas, "refresh", lambda *regions: None)
    monkeypatch.setattr(shell, "draw", noted)
    for turn in range(round(seconds / MOVING)):
        now = start + turn * MOVING + turn % 2 * 0.004
        canvas.tick()
    return images


@pytest.mark.parametrize("turns", [1, 2])
def test_what_moves_is_drawn_at_each_turn_of_its_pace(
    monkeypatch: pytest.MonkeyPatch, turns: int
) -> None:
    shell = shell_on(library_client())
    monkeypatch.setattr(shell, "pace", lambda: turns * MOVING)

    assert len(_images(monkeypatch, shell, 1.0)) == 20 / turns


def test_what_waits_for_a_change_is_drawn_once_it_is_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = shell_on(library_client())
    monkeypatch.setattr(shell, "pace", lambda: 0.51)

    drawn = [at for at, _ in _images(monkeypatch, shell, 1.5)]

    assert drawn == pytest.approx([0.0, 0.554, 1.1], abs=0.001)


@pytest.mark.parametrize("welcome", [False, True])
def test_the_globe_at_rest_is_drawn_as_it_drifts_and_no_more(
    monkeypatch: pytest.MonkeyPatch, welcome: bool
) -> None:
    shell = shell_on(
        library_client(download_speed=0, upload_speed=0, torrents=[torrent(5)])
    )
    if welcome:
        shell.welcome = WelcomePage(shell.stage)
    wait(shell, 20)

    images = [frame.rows for _, frame in _images(monkeypatch, shell, 20)]

    changed = sum(was != now for was, now in pairwise(images))
    assert 80 < len(images) <= 200
    assert changed > 0.8 * len(images)
