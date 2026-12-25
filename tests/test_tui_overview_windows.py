"""What the Overview's two windows may and may not put on screen.

The Trackers window shows a *derived* truth -- activity inferred from
torrent rates, never an announce status read from a tracker. These are
the checks that keep it from being mistaken for the real thing, and the
checks that keep the hue meaning one thing everywhere it appears.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from rich.text import Text
from textual.app import App, ComposeResult

from qbit_core.features.doctor import _SMALL_CAPS_TITLES
from qbit_core.shared.small_caps import to_small_caps
from qbit_ops.tui.app import QbitOpsTuiApp
from qbit_ops.tui.formatting import (
    _TRACKER_GLYPHS,
    DOWN_RATE_ACCENT,
    IDLE_RATE_STYLE,
    UP_RATE_ACCENT,
    _fold,
    _format_global_rate,
)
from qbit_ops.tui.state import (
    RateHistory,
    TrackerActivityKind,
    build_tracker_breakdown,
)
from qbit_ops.tui.widgets.overview import OverviewPanel
from qbit_ops.tui.widgets.overview_windows import (
    TRACKER_ACTIVITY_GLYPHS,
    TRACKERS_DISCLAIMER,
    build_trackers_window,
)
from qbit_ops.tui.widgets.rate_graph import build_rate_graph
from tests.support import FakeQbitClient, make_torrent
from tests.test_tui_server_text import _painted, _settle
from tests.test_tui_setup import (
    HOST,
    isolated_target,  # noqa: F401  (a fixture a test below requests)
)

pytestmark = pytest.mark.tui


def _breakdown(*torrents: dict[str, object]):
    return build_tracker_breakdown(list(torrents))


def _window(*torrents: dict[str, object], history: RateHistory | None = None):
    return build_trackers_window(
        _breakdown(*torrents),
        history or RateHistory(),
        width=80,
        height=24,
    )


def _styles_of(text: Text, needle: str) -> set[str]:
    """Every style covering the first occurrence of `needle`."""
    start = text.plain.index(needle)
    return {
        str(span.style) for span in text.spans if span.start <= start < span.end
    }


# --- two alphabets that cannot be confused -------------------------------


def test_the_activity_alphabet_shares_no_glyph_with_tracker_health() -> None:
    """An operator who has learnt one vocabulary must never read a row
    of the other by resemblance."""
    activity = set(TRACKER_ACTIVITY_GLYPHS.values())
    health = set(_TRACKER_GLYPHS.values())

    assert activity, "the activity alphabet must not be empty"
    assert health, "the health alphabet must not be empty"
    assert not activity & health


def test_every_activity_kind_has_a_glyph_of_its_own() -> None:
    glyphs = [TRACKER_ACTIVITY_GLYPHS[kind] for kind in TrackerActivityKind]

    assert len(glyphs) == len(TrackerActivityKind)
    assert len(set(glyphs)) == len(glyphs)


def test_no_tracker_health_glyph_ever_reaches_the_trackers_window() -> None:
    rendered = _window(
        make_torrent(hash="a" * 40, tracker="http://one.tld/a", upspeed=10),
        make_torrent(hash="b" * 40, tracker="http://two.tld/a", state="error"),
        make_torrent(hash="c" * 40, tracker="** [DHT] **"),
        make_torrent(hash="d" * 40, tracker="http://idle.tld/a"),
    ).plain

    for glyph in set(_TRACKER_GLYPHS.values()):
        assert glyph not in rendered, glyph
    # Non-vacuous: the window genuinely drew its own glyphs.
    assert TRACKER_ACTIVITY_GLYPHS[TrackerActivityKind.SEEDING] in rendered


def test_the_window_names_what_it_does_not_read() -> None:
    rendered = _window(
        make_torrent(hash="a" * 40, tracker="http://one.tld/a")
    ).plain

    assert TRACKERS_DISCLAIMER in rendered
    assert "announce status not read here" in rendered
    # Said once, against the data it qualifies -- not again in the
    # border eleven rows above.
    assert rendered.count("announce status not read here") == 1


@pytest.mark.parametrize(
    ("size", "trackers"),
    [((100, 30), 1), ((100, 30), 2), ((100, 30), 12), ((140, 40), 60)],
)
async def test_the_window_shows_what_it_does_not_read_on_screen(
    isolated_target: Path,  # noqa: F811
    size: tuple[int, int],
    trackers: int,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=f"{index:040d}",
                tracker=f"http://tracker{index}.example/a",
                category=f"cat{index}",
            )
            for index in range(trackers)
        ]
    )
    app = QbitOpsTuiApp(client_factory=lambda: client, host=HOST)

    async with app.run_test(size=size) as pilot:
        await _settle(app, pilot)
        region = app.screen.query_one("#trackers-window").region
        painted = _painted(app).splitlines()

    shown = "\n".join(
        line[region.x : region.x + region.width]
        for line in painted[region.y : region.y + region.height]
    )
    assert TRACKERS_DISCLAIMER in shown, shown


# --- the hue names the direction, in all three places --------------------


def test_the_rate_readout_paints_each_direction_in_its_own_hue() -> None:
    both = _format_global_rate(2_000_000, 3_000_000)

    assert _styles_of(both, "↓") == {DOWN_RATE_ACCENT}
    assert _styles_of(both, "↑") == {UP_RATE_ACCENT}


def test_the_graph_paints_each_half_in_its_own_hue() -> None:
    history = RateHistory()
    for _ in range(80):
        history.record_transfer(download=4_000_000, upload=1_000_000)
    graph = build_rate_graph(history, width=76)

    down_half, _, up_half = graph.plain.partition("|now|")
    assert DOWN_RATE_ACCENT in {str(s.style) for s in graph.spans}
    assert UP_RATE_ACCENT in {str(s.style) for s in graph.spans}
    # The two halves are drawn, and drawn apart.
    assert down_half.strip() and up_half.strip()


def test_an_idle_direction_gets_no_hue_rather_than_a_third_one() -> None:
    history = RateHistory()
    for _ in range(80):
        history.record_transfer(download=0, upload=1_000_000)
    graph = build_rate_graph(history, width=76)
    styles = {str(span.style) for span in graph.spans}

    assert UP_RATE_ACCENT in styles
    assert DOWN_RATE_ACCENT not in styles
    assert IDLE_RATE_STYLE in styles


def test_the_tracker_columns_follow_the_same_rule() -> None:
    rendered = _window(
        make_torrent(
            hash="a" * 40,
            tracker="http://one.tld/a",
            upspeed=1_000_000,
            dlspeed=0,
        )
    )

    assert _styles_of(rendered, "976.6 KiB/s") == {UP_RATE_ACCENT}
    idle_zero = rendered.plain.index("0", rendered.plain.index("976.6 KiB/s"))
    covering = {
        str(span.style)
        for span in rendered.spans
        if span.start <= idle_zero < span.end
    }
    assert DOWN_RATE_ACCENT not in covering


# --- the window states its own totals ------------------------------------


def test_rows_beyond_the_height_are_counted_rather_than_dropped() -> None:
    torrents = [
        make_torrent(hash=f"{i:040x}", tracker=f"http://t{i}.tld/a")
        for i in range(20)
    ]
    rendered = build_trackers_window(
        build_tracker_breakdown(torrents),
        RateHistory(),
        width=80,
        height=12,
    ).plain

    shown = rendered.count(".tld")
    assert 0 < shown < 20
    assert f"+ {20 - shown} more" in rendered
    assert "20 trackers" in rendered
    # The count is the whole announcement: there is no Trackers page to
    # send anyone to, and `k` already moves a table cursor.
    assert "for the full list" not in rendered
    assert "(3/k)" not in rendered


def test_the_legend_counts_add_up_to_the_rows_it_describes() -> None:
    breakdown = _breakdown(
        make_torrent(hash="a" * 40, tracker="http://s.tld/a", upspeed=1),
        make_torrent(hash="b" * 40, tracker="http://l.tld/a", dlspeed=1),
        make_torrent(hash="c" * 40, tracker="** [DHT] **"),
    )
    total = sum(breakdown.count_by_kind(kind) for kind in TrackerActivityKind)

    assert total == len(breakdown.rows) == 3


def test_a_window_with_no_refresh_yet_says_so() -> None:
    rendered = build_trackers_window(
        None, RateHistory(), width=80, height=24
    ).plain

    assert "Waiting for the first refresh" in rendered
    assert "0 trackers" not in rendered


# --- one arrow alphabet for one physical fact ----------------------------

_RETIRED_ARROWS = ("▲", "▼", "◆")


def test_the_page_carries_no_second_arrow_alphabet() -> None:
    """Seeding *is* uploading and leeching *is* downloading. Triangles
    beside the graph's own `↑`/`↓` were two shapes for one fact."""
    rendered = _window(
        make_torrent(hash="a" * 40, tracker="http://s.tld/a", upspeed=10),
        make_torrent(hash="b" * 40, tracker="http://l.tld/a", dlspeed=10),
        make_torrent(
            hash="c" * 40, tracker="http://b.tld/a", upspeed=10, dlspeed=10
        ),
    ).plain

    for arrow in _RETIRED_ARROWS:
        assert arrow not in rendered, arrow
    assert "↑" in rendered and "↓" in rendered and "↕" in rendered


def test_the_arrow_carries_direction_and_the_word_carries_state() -> None:
    """`↕` cannot say "both", so the word still has to."""
    rendered = _window(
        make_torrent(hash="a" * 40, tracker="http://s.tld/a", upspeed=10),
        make_torrent(hash="b" * 40, tracker="http://l.tld/a", dlspeed=10),
        make_torrent(
            hash="c" * 40, tracker="http://b.tld/a", upspeed=10, dlspeed=10
        ),
    ).plain

    for word in ("seed", "leech", "both"):
        assert word in rendered, word


def test_the_direction_is_readable_against_the_axis() -> None:
    """The peak labels sit four rows away from the axis. The eye reading
    a bar is at the axis, so the direction has to be legible there."""
    from qbit_ops.tui.state import RateHistory
    from qbit_ops.tui.widgets.rate_graph import build_rate_graph

    history = RateHistory()
    for _ in range(80):
        history.record_transfer(download=4_000_000, upload=1_000_000)
    lines = build_rate_graph(history, width=76).plain.splitlines()

    axis = next(i for i, line in enumerate(lines) if "|now|" in line)
    above, below = lines[axis - 1], lines[axis + 1]

    assert "↓" in above.split("┤")[0]
    assert "↑" in below.split("┤")[0]


# --- the session window's lists are capped, not unbounded ----------------


def _session_with(categories: int, tags: int, width: int = 50) -> str:
    from qbit_core.features.status import (
        build_instance_stats_from_server_state,
        build_status_snapshot_from_data,
    )
    from qbit_ops.tui.state import TuiState, build_library_breakdown
    from qbit_ops.tui.widgets.overview_windows import build_session_window

    torrents = [
        make_torrent(
            hash=f"{i:040x}",
            size=10**9,
            category=f"category-{i % categories:02d}",
            tags=f"tag-{i % tags:02d}",
        )
        for i in range(60)
    ]
    state = TuiState()
    state.status = build_status_snapshot_from_data(
        qbittorrent_version="5.2.3",
        api_version="2.11.4",
        transfer_info_data={"dl_info_speed": 0, "up_info_speed": 0},
        torrents=torrents,
    )
    state.instance_stats = build_instance_stats_from_server_state(
        {
            "alltime_dl": 1,
            "alltime_ul": 1,
            "global_ratio": "1.5",
            "total_peer_connections": 4,
            "dht_nodes": 7,
            "dl_info_data": 5,
            "up_info_data": 6,
            "dl_rate_limit": 0,
            "up_rate_limit": 0,
            "use_alt_speed_limits": False,
            "free_space_on_disk": 1_234_567_890,
            "queueing": True,
            "connection_status": "connected",
        }
    )
    state.library_breakdown = build_library_breakdown(torrents)
    return build_session_window(state, width=width).plain


def test_twenty_categories_never_push_the_last_rows_off_the_window() -> None:
    """The window's content is a fixed height, so an unbounded list does
    not push the rows below it down -- it pushes them out, and the two
    most useful are last."""
    rendered = _session_with(categories=20, tags=20)

    assert "Free space" in rendered
    assert "Queueing" in rendered
    assert "+ " in rendered and " more" in rendered


def test_a_capped_list_counts_exactly_what_it_left_out() -> None:
    """Appending `+ N more` to a finished line displaced entries the
    count then failed to mention."""
    import re

    rendered = _session_with(categories=20, tags=20)
    body = rendered.split("Categories")[1].split("Tags")[0]

    shown = len(re.findall(r"category-\d\d", body))
    more = re.search(r"\+ (\d+) more", body)
    assert more is not None, body
    assert shown + int(more.group(1)) == 20, body


def test_a_short_list_is_never_capped_at_all() -> None:
    rendered = _session_with(categories=2, tags=1)

    assert "more" not in rendered
    assert "category-00" in rendered and "category-01" in rendered
    assert "Free space" in rendered and "Queueing" in rendered


# --- the size row ------------------------------------------------------


def _session_rows(*torrents: dict[str, object]) -> list[list[str]]:
    from qbit_core.features.status import build_status_snapshot_from_data
    from qbit_ops.tui.state import TuiState, build_library_breakdown
    from qbit_ops.tui.widgets.overview_windows import build_session_window

    state = TuiState()
    state.status = build_status_snapshot_from_data(
        qbittorrent_version="5.2.3",
        api_version="2.11.4",
        transfer_info_data={"dl_info_speed": 0, "up_info_speed": 0},
        torrents=list(torrents),
    )
    state.library_breakdown = build_library_breakdown(list(torrents))
    body = build_session_window(state, width=50).plain
    return [line.split() for line in body.splitlines()]


def test_the_size_of_an_unfinished_torrent_is_not_said_to_be_on_disk() -> None:
    rows = _session_rows(
        make_torrent(size=4 * 1024**3, progress=0.25, amount_left=3 * 1024**3)
    )

    assert ["Total", "size", "4.0", "GiB"] in rows


def test_the_size_row_keeps_its_name_before_anything_is_computed() -> None:
    rows = _session_rows()

    assert ["Total", "size", "–"] in rows  # ai-hygiene: allow-em-dash


# --- _fold -------------------------------------------------------------


def test_fold_joins_short_items_onto_one_line() -> None:
    assert _fold(["a 1", "b 2"], budget=40) == ["a 1 · b 2"]


def test_fold_wraps_onto_a_second_line_once_the_budget_is_exceeded() -> None:
    lines = _fold(["a 1", "b 2", "c 3"], budget=9)
    assert lines == ["a 1 · b 2", "c 3"]


def test_fold_returns_none_past_max_lines() -> None:
    assert _fold(["a", "b", "c"], budget=1, max_lines=2) is None


def test_fold_max_lines_is_configurable() -> None:
    """The parameter `tui-filters`'s value-action modals need: a
    one-line scope/source row folds at `max_lines=1`, not the Session
    window's `_MAX_VALUE_LINES` of 2."""
    items = ["a 1", "b 2"]
    assert _fold(items, budget=6, max_lines=1) is None
    assert _fold(items, budget=6, max_lines=2) == ["a 1", "b 2"]


async def test_the_doctor_names_the_window_titles_the_overview_draws() -> None:
    class _Overview(App[None]):
        def compose(self) -> ComposeResult:
            yield OverviewPanel(small_caps=True)

    app = _Overview()
    async with app.run_test():
        drawn = {
            widget.border_title
            for widget in app.query("*")
            if widget.border_title
        }

    assert drawn == {to_small_caps(title) for title in _SMALL_CAPS_TITLES}
