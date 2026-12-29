from __future__ import annotations

from collections.abc import Sequence

import pytest

from qbit_ops.tui.canvas import figures
from qbit_ops.tui.canvas.colours import contrast
from qbit_ops.tui.canvas.frame import (
    Frame,
    Span,
    changes,
    clipped,
    width_of,
)
from qbit_ops.tui.canvas.palettes import DEFAULT_PALETTE, PALETTES
from qbit_ops.tui.canvas.strokes import bar, wave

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
