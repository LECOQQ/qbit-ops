"""One torrent gets one answer, whatever command or page it is asked of."""

from __future__ import annotations

import re
from itertools import product

import pytest

from qbit_core.features.explain import explain_torrent
from qbit_core.features.status import collect_status_snapshot
from qbit_core.shared.selection import TorrentFilter, matches_cheap_filters
from qbit_core.shared.torrent_states import TorrentStateGroup
from qbit_ops.mcp.tools import find_torrents
from qbit_ops.tui.canvas.pages.overview_data import read_overview
from qbit_ops.tui.canvas.shell import Shell
from tests.canvas_library import library_client, screen, shell_on, torrent, wait
from tests.support import FakeQbitClient

_URL = "https://tracker.example/announce"
_ANSWERS = {
    "works": {"status": 2, "msg": "", "num_seeds": 3},
    "fails": {"status": 4, "msg": "timed out", "num_seeds": -1},
    "refuses": {"status": 4, "msg": "Unregistered torrent", "num_seeds": -1},
}
#: The code and the severity of each state, then the sign the pages draw: none
#: for what nobody has to look at.
_ERROR = ("TORRENT_ERROR_STATE", "critical", "×")
_OWN = {
    "error": _ERROR,
    "missingFiles": _ERROR,
    "checkingUP": ("TORRENT_CHECKING", "info", ""),
    "checkingResumeData": ("TORRENT_CHECKING", "info", ""),
    "moving": ("TORRENT_CHECKING", "info", ""),
    "queuedDL": ("TORRENT_QUEUED", "info", ""),
    "queuedUP": ("TORRENT_QUEUED", "info", ""),
    "stoppedDL": ("TORRENT_STOPPED", "info", ""),
    "stoppedUP": ("TORRENT_STOPPED", "info", ""),
    "pausedUP": ("TORRENT_STOPPED", "info", ""),
    "inTheNextVersion": ("TORRENT_UNKNOWN_STATE", "unknown", "!"),
}
_RECEIVES = {
    "metaDL": ("TORRENT_FETCHING_METADATA", "info", ""),
    "forcedMetaDL": ("TORRENT_FETCHING_METADATA", "info", ""),
    "stalledDL": ("TORRENT_STALLED_DL", "warning", "!"),
    "downloading": ("TORRENT_HEALTHY_DOWNLOADING", "info", ""),
    "forcedDL": ("TORRENT_HEALTHY_DOWNLOADING", "info", ""),
}
_SEEDS = {
    "stalledUP": ("TORRENT_STALLED_UP", "info", ""),
    "uploading": ("TORRENT_HEALTHY_SEEDING", "info", ""),
    "forcedUP": ("TORRENT_HEALTHY_SEEDING", "info", ""),
}
_ALONE = _OWN | _RECEIVES | _SEEDS
_HEALTH = {"critical": "critical", "warning": "warning", "unknown": "warning"}


def _expected(state: str, answer: str) -> tuple[str, str, str]:
    if answer == "refuses" and state not in _OWN:
        return "TORRENT_UNREGISTERED", "warning", "!"
    if answer == "fails" and state in _SEEDS:
        return "TORRENT_TRACKERS_FAILING", "warning", "×"
    return _ALONE[state]


def _library(state: str, answer: str) -> FakeQbitClient:
    """The torrent, and a stopped one for which the same tracker works."""
    receives = state in _RECEIVES or state.endswith("DL")
    asked = torrent(
        1,
        state=state,
        progress=0.4 if receives else 1.0,
        dlspeed=5_000 if state in ("downloading", "forcedDL") else 0,
        upspeed=5_000 if state in ("uploading", "forcedUP") else 0,
        save_path="/data",
    )
    beside = torrent(2, state="stoppedUP", save_path="/data")
    return library_client(
        torrents=[asked, beside],
        trackers_by_hash={
            asked["hash"]: [{"url": _URL, **_ANSWERS[answer]}],
            beside["hash"]: [{"url": _URL, **_ANSWERS["works"]}],
        },
    )


def _alarms(shell: Shell, page: str) -> str:
    """The signs of the legend of a page that ask for a look."""
    shell.press_key(page)
    shell.draw(160, 45)
    wait(shell, 0.2)
    found = re.findall(r"([×!]) [FL]\w+", screen(shell, 160, 45))
    return "".join(found)


@pytest.mark.parametrize(
    ("answer", "leechers", "connection_status", "alone"),
    [
        # Heard from its tracker, then from a peer.
        ("works", 0, "connected", True),
        ("works", 2, "connected", True),
        ("fails", 2, "connected", False),
        ("works", 2, "disconnected", False),
    ],
)
def test_the_overview_says_nobody_seeds_it_as_explain_proves_it(
    answer: str, leechers: int, connection_status: str, alone: bool
) -> None:
    asked = torrent(
        1,
        state="stalledDL",
        progress=0.4,
        availability=0.7,
        num_seeds=0,
        num_complete=0,
        num_leechs=leechers,
    )
    client = library_client(
        torrents=[asked],
        trackers_by_hash={asked["hash"]: [{"url": _URL, **_ANSWERS[answer]}]},
        connection_status=connection_status,
    )

    report = explain_torrent(client, asked["hash"])
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.apply_trackers(controller.collect_trackers())
    wait(shell, 0.2)

    assert report is not None
    assert ("no peer it can reach" in report.summary) is alone
    assert ("nobody seeds it" in screen(shell, 160, 45)) is alone


@pytest.mark.parametrize(
    ("rate", "finding", "health", "group"),
    [
        (0, "TORRENT_STALLED_DL", "warning", "stalled"),
        (5_000, "TORRENT_HEALTHY_DOWNLOADING", "healthy", "downloading"),
    ],
)
def test_a_forced_download_is_judged_by_its_rate(
    rate: int, finding: str, health: str, group: TorrentStateGroup
) -> None:
    asked = torrent(1, state="forcedDL", progress=0.4, dlspeed=rate)
    client = library_client(torrents=[asked])
    stalled = group == "stalled"

    report = explain_torrent(client, asked["hash"])
    status = collect_status_snapshot(client)

    assert report is not None and report.findings[0].code == finding
    assert status.health.value == health
    assert (status.counts.stalled, status.counts.downloading) == (
        (1, 0) if stalled else (0, 1)
    )
    assert find_torrents(client)["torrents"][0]["state_group"] == group
    assert bool(find_torrents(client, stalled=True)["torrents"]) is stalled
    assert matches_cheap_filters(asked, TorrentFilter(stalled=True)) is stalled
    assert matches_cheap_filters(asked, TorrentFilter(states=(group,)))


@pytest.mark.parametrize(("state", "answer"), product(_ALONE, _ANSWERS))
def test_every_surface_gives_a_torrent_the_same_answer(
    state: str, answer: str
) -> None:
    client = _library(state, answer)
    code, severity, sign = _expected(state, answer)

    report = explain_torrent(client, f"{1:040x}")
    assert report is not None
    finding = report.findings[0]
    health = collect_status_snapshot(client).health.value
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.apply_space(controller.collect_space())
    controller.apply_trackers(controller.collect_trackers())
    wait(shell, 0.2)
    overview = read_overview(controller.state, controller.library)
    shell.press_key("2")
    wait(shell, 0.2)
    torrents = screen(shell, 160, 45)
    line = next(row for row in torrents.split("\n") if "example-1.iso" in row)

    assert (finding.code, finding.severity.value) == (code, severity)
    # It reads no tracker: it says what the torrent says of itself.
    assert health == _HEALTH.get(_ALONE[state][1], "healthy")
    assert "".join(one.severity.value for one in overview.attention) == sign
    assert "".join(re.findall(r" ([×!]) \w", line)) == sign
    assert ("Needs you 1" in " ".join(torrents.split())) == bool(sign)
    assert _alarms(shell, "4") == sign
    assert _alarms(shell, "3") == sign
