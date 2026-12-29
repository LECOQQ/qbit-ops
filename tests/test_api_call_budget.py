"""Hold every bulk action to a declared qBittorrent API call budget.

A planning pass that quietly costs a second library scan is invisible:
nothing fails, nothing slows down enough to notice, and the extra
round-trip only shows up on someone else's instance. `throttle` shipped
that way and was found by accident days later, while reading unrelated
code -- so the count is asserted here rather than left to whoever
happens to look.

Two properties, and the second is the one that matters:

- the **budget** each action declares, so a change to it is a decision
  rather than a drift;
- **independence from library size** -- the same count on 3 torrents and
  on 60. A per-torrent call is the failure mode that actually hurts,
  and it is the one a fixed-size fixture can never catch.

Counts calls, never durations: this is a hermetic fake, so a timing
here would measure the test machine, not the instance.
"""

import ast
import json
import os
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, get_args

import pytest
from textual.pilot import Pilot
from typer.testing import CliRunner

from qbit_core.config import QbitConfig
from qbit_core.features import status as status_features
from qbit_core.features.backup import (
    apply_backup_restore,
    export_instance_state,
    plan_backup_restore,
)
from qbit_core.features.explain import explain_torrent
from qbit_core.features.peers import MAX_PEER_LOOKUPS
from qbit_core.features.shared_files import (
    MAX_FILE_LIST_READS,
    estimate_freed_bytes,
)
from qbit_core.features.space import MAX_FREE_SPACE_READS
from qbit_core.features.stats import collect_torrent_stats
from qbit_core.features.torrents import (
    TorrentBulkAction,
    apply_bulk_torrent_action,
    inspect_filtered_torrents,
    inspect_torrent,
    plan_bulk_torrent_action,
    select_torrents,
)
from qbit_core.features.tracker_status import collect_tracker_status
from qbit_core.features.transfer import (
    SpeedLimits,
    TransferChanges,
    TransferSettings,
    restore_transfer_settings,
)
from qbit_core.features.undo import describe_change, plan_undo
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.selection import (
    Range,
    SelectionRequest,
    TorrentFilter,
)
from qbit_ops import app_services
from qbit_ops.cli import error_boundary
from qbit_ops.cli.app import app
from qbit_ops.cli.commands.status import (
    _collect_status_snapshot_for_watch,
    _WatchClient,
)
from qbit_ops.cli.completion_live import complete_live_choices
from qbit_ops.mcp import actions as mcp_actions
from qbit_ops.mcp import tools as mcp_tools
from qbit_ops.mcp import tracker_change as mcp_tracker_change
from qbit_ops.tui.app import QbitOpsTuiApp
from qbit_ops.tui.canvas import app as canvas_app
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.state import TuiController
from tests.support import (
    FakeQbitClient,
    declared_client_methods,
    make_config,
    make_torrent,
)

# Library scans (`torrents_info`) one planning pass is allowed.
#
# `1` is the norm: SELECT already fetches every torrent, and the plan is
# built from the `TorrentSnapshot`s it produced. A `2` must carry the
# reason it cannot read what SELECT already holds.
PLANNING_SCAN_BUDGET: dict[TorrentBulkAction, int] = {
    "pause": 1,
    "resume": 1,
    "start": 1,
    "reannounce": 1,
    "delete": 1,
    "category_set": 1,
    "category_clear": 1,
    "tag_add": 1,
    "tag_remove": 1,
    "throttle": 1,
}

# Mutation calls applying a plan is allowed, whatever the selection size.
# Every action batches: qBittorrent takes a hash list, so a torrent count
# must never reach these numbers.
APPLY_CALL_BUDGET: dict[TorrentBulkAction, int] = {
    "pause": 1,
    "resume": 1,
    "start": 1,
    "reannounce": 1,
    "delete": 1,
    "category_set": 1,
    "category_clear": 1,
    "tag_add": 1,
    "tag_remove": 1,
    # 2: one call per direction, and only for a direction that was named.
    "throttle": 2,
}

# What each action needs to produce a real change: a torrent it applies
# to, and the plan arguments that make it non-empty.
_Fixture = tuple[dict[str, Any], dict[str, Any]]

ACTION_FIXTURE: dict[TorrentBulkAction, _Fixture] = {
    "pause": ({"state": "uploading"}, {}),
    "resume": ({"state": "stoppedUP"}, {}),
    "start": ({"state": "stoppedUP"}, {}),
    "reannounce": ({}, {}),
    "delete": ({}, {}),
    "category_set": ({"category": ""}, {"category": "movies"}),
    "category_clear": ({"category": "movies"}, {}),
    "tag_add": ({"tags": ""}, {"tags": ["fresh"]}),
    "tag_remove": ({"tags": "stale"}, {"tags": ["stale"]}),
    "throttle": (
        {"dl_limit": 0, "up_limit": 0},
        {"download_limit": 500_000, "upload_limit": 1_000_000},
    ),
}

ALL_ACTIONS: tuple[TorrentBulkAction, ...] = get_args(TorrentBulkAction)

# Read-only calls a plan may legitimately make; everything else recorded
# during `apply` is a mutation and counts against the apply budget.
_READ_ONLY_METHODS = frozenset(
    {"torrents_info", "torrents_categories", "torrents_trackers"}
)


def _client(action: TorrentBulkAction, *, torrents: int) -> FakeQbitClient:
    overrides, _ = ACTION_FIXTURE[action]
    return FakeQbitClient(
        torrents=[
            make_torrent(hash=f"{index:040x}", name=f"T{index}", **overrides)
            for index in range(torrents)
        ]
    )


def _plan(client: FakeQbitClient, action: TorrentBulkAction) -> Any:
    _, plan_kwargs = ACTION_FIXTURE[action]
    return plan_bulk_torrent_action(
        client=client, action=action, select_all=True, **plan_kwargs
    )


# --- The table is exhaustive, or the gate is decorative -------------------


@pytest.mark.parametrize(
    "budget", [PLANNING_SCAN_BUDGET, APPLY_CALL_BUDGET, ACTION_FIXTURE]
)
def test_every_bulk_action_declares_a_budget(budget: dict[Any, Any]) -> None:
    """A new action must state its cost. Without this, the gate silently
    stops covering whatever ships next."""
    assert set(budget) == set(ALL_ACTIONS)


# --- Reports --------------------------------------------------------------


@pytest.mark.parametrize("torrents", [3, 60])
@pytest.mark.parametrize(
    ("request_", "expected"),
    [
        (SelectionRequest(), ["sync_maindata"]),
        (SelectionRequest(select_all=True), ["torrents_info"]),
    ],
    ids=["unfiltered", "all"],
)
def test_torrent_stats_reads_the_library_once(
    request_: SelectionRequest, expected: list[str], torrents: int
) -> None:
    """Unfiltered, the counters and the torrents come from one response."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=f"{index:040x}") for index in range(torrents)
        ]
    )

    report = collect_torrent_stats(client, request_)

    assert report.library.torrents == torrents
    assert [name for name, _, _ in client.calls] == expected


# --- Planning -------------------------------------------------------------


@pytest.mark.parametrize("action", ALL_ACTIONS)
def test_planning_stays_within_its_declared_scan_budget(
    action: TorrentBulkAction,
) -> None:
    client = _client(action, torrents=3)

    _plan(client, action)

    assert client.torrents_info_calls == PLANNING_SCAN_BUDGET[action]


@pytest.mark.parametrize("action", ALL_ACTIONS)
def test_planning_cost_does_not_grow_with_the_library(
    action: TorrentBulkAction,
) -> None:
    """The property a fixed-size fixture cannot express: twenty times the
    torrents must not mean twenty times the calls."""
    small = _client(action, torrents=3)
    large = _client(action, torrents=60)

    _plan(small, action)
    _plan(large, action)

    assert large.torrents_info_calls == small.torrents_info_calls


@pytest.mark.parametrize("torrents", [3, 60])
@pytest.mark.parametrize(
    ("action", "auto_tmm", "expected"),
    [
        (
            "category_set",
            True,
            ["torrents_info", "app_preferences", "torrents_categories"],
        ),
        ("category_clear", True, ["torrents_info", "app_preferences"]),
        ("category_set", False, ["torrents_info"]),
        ("category_clear", False, ["torrents_info"]),
    ],
)
def test_category_planning_reads_settings_once_and_only_when_managed(
    action: TorrentBulkAction,
    auto_tmm: bool,
    expected: list[str],
    torrents: int,
) -> None:
    overrides, _ = ACTION_FIXTURE[action]
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=f"{index:040x}", auto_tmm=auto_tmm, **overrides)
            for index in range(torrents)
        ]
    )

    _plan(client, action)

    assert [name for name, _, _ in client.calls] == expected


# --- Applying -------------------------------------------------------------


@pytest.mark.parametrize("action", ALL_ACTIONS)
def test_applying_stays_within_its_declared_mutation_budget(
    action: TorrentBulkAction,
) -> None:
    client = _client(action, torrents=3)
    plan = _plan(client, action)
    assert plan.changes, f"{action}: fixture produced no change to apply"

    before = len(client.calls)
    apply_bulk_torrent_action(client, plan)
    mutations = [
        name
        for name, _, _ in client.calls[before:]
        if name not in _READ_ONLY_METHODS
    ]

    assert len(mutations) == APPLY_CALL_BUDGET[action], mutations


@pytest.mark.parametrize("torrents", [1, 60])
@pytest.mark.parametrize("action", ALL_ACTIONS)
def test_recording_a_change_costs_at_most_one_library_read(
    action: TorrentBulkAction, torrents: int
) -> None:
    client = _client(action, torrents=torrents)
    plan = _plan(client, action)
    client.calls.clear()

    describe_change(client, MutationOperation(f"torrents_{action}"), plan)

    unread = ("reannounce", "delete")
    assert [name for name, _, _ in client.calls] == (
        [] if action in unread else ["torrents_info"]
    )


@pytest.mark.parametrize("torrents", [1, 60])
def test_undoing_reads_the_library_and_categories_once(torrents: int) -> None:
    client = _client("category_clear", torrents=torrents)
    plan = _plan(client, "category_clear")
    record = describe_change(
        client, MutationOperation.TORRENTS_CATEGORY_CLEAR, plan
    )
    assert record is not None
    apply_bulk_torrent_action(client, plan)
    client.calls.clear()

    plan_undo(client, record)

    assert [name for name, _, _ in client.calls] == [
        "torrents_info",
        "torrents_categories",
    ]


def test_an_applied_undo_reads_the_library_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once for the preview, once after the question, so that nothing
    changed in between is overwritten."""
    client = _client("category_clear", torrents=60)
    client.host = "http://localhost:8080"  # type: ignore[attr-defined]
    # The category to restore has to exist.
    before = client.torrents[0]["category"]
    client.categories = {before: {"name": before}}
    monkeypatch.setattr(
        error_boundary, "create_qbit_client", lambda **_: client
    )
    runner = CliRunner()
    applied = runner.invoke(
        app, ["torrents", "category", "clear", "--all", "--no-dry-run"]
    )
    assert applied.exit_code == 0, applied.output
    # The fake records a mutation without carrying it out.
    for torrent in client.torrents:
        torrent["category"] = ""
    client.calls.clear()

    undone = runner.invoke(app, ["undo", "--yes", "--no-dry-run"])

    assert undone.exit_code == 0, undone.output
    reads = [name for name, _, _ in client.calls if name in _READ_ONLY_METHODS]
    assert reads == ["torrents_info", "torrents_categories"] * 2


@pytest.mark.parametrize("action", ALL_ACTIONS)
def test_applying_batches_rather_than_calling_once_per_torrent(
    action: TorrentBulkAction,
) -> None:
    """qBittorrent takes a hash list. An implementation looping over the
    selection would work, pass every behavioural test, and hammer the
    instance."""
    client = _client(action, torrents=60)
    plan = _plan(client, action)
    assert len(plan.changes) == 60

    before = len(client.calls)
    apply_bulk_torrent_action(client, plan)
    mutations = [
        name
        for name, _, _ in client.calls[before:]
        if name not in _READ_ONLY_METHODS
    ]

    assert len(mutations) == APPLY_CALL_BUDGET[action], mutations


# --- Several instances ----------------------------------------------------

_HOSTS = ("http://main:1", "http://box:2")


@pytest.mark.parametrize("torrents", [1, 60])
@pytest.mark.parametrize(
    "command",
    [
        ["torrents", "list"],
        ["torrents", "search", "T0"],
        ["torrents", "categories"],
        ["torrents", "stats", "--all"],
        ["trackers", "list"],
        ["trackers", "status"],
        ["status"],
        ["peers"],
        ["torrents", "pause", "--all"],
        ["torrents", "pause", "--all", "--no-dry-run", "--yes"],
        ["torrents", "delete", "--all", "--no-dry-run", "--yes"],
    ],
    ids=" ".join,
)
def test_each_of_several_instances_is_asked_what_one_is(
    command: list[str],
    torrents: int,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for name in list(os.environ):
        if name.startswith("QBIT_"):
            monkeypatch.delenv(name)
    for name in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.chdir(tmp_path)
    user_file = tmp_path / "XDG_CONFIG_HOME" / "qbit-ops" / ".env"
    user_file.parent.mkdir(parents=True)
    user_file.write_text(
        'QBIT_INSTANCES="main,box"\n'
        + "".join(
            f"QBIT_{name}_HOST={host}\nQBIT_{name}_USER=u\n"
            f"QBIT_{name}_PASSWORD=p\n"
            for name, host in zip(("MAIN", "BOX"), _HOSTS, strict=True)
        )
    )

    def calls_of(instance: str) -> dict[str, list[str]]:
        clients = {host: _client("pause", torrents=torrents) for host in _HOSTS}
        for host, client in clients.items():
            client.host = host  # type: ignore[attr-defined]
        monkeypatch.setattr(
            app_services,
            "_create_qbit_client",
            lambda config, **_: clients[config.host],
        )
        result = CliRunner().invoke(app, [*command, "--instance", instance])
        assert result.exit_code == 0, result.output
        return {
            host: [name for name, _, _ in client.calls]
            for host, client in clients.items()
        }

    alone = calls_of("box")["http://box:2"]

    assert alone
    assert calls_of("all") == dict.fromkeys(_HOSTS, alone)


@pytest.mark.parametrize("override", [False, True])
@pytest.mark.parametrize("torrents", [3, 60])
def test_a_delete_with_data_reads_the_library_once_per_step(
    torrents: int,
    override: bool,
) -> None:
    """Judging shared files costs no listing at preview and one at apply,
    with no file list when every torrent has a root folder."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=f"{index:040x}",
                save_path="/data",
                content_path=f"/data/{index}",
            )
            for index in range(torrents)
        ]
    )

    plan = plan_bulk_torrent_action(
        client,
        "delete",
        torrent_hash=f"{0:040x}",
        delete_files=True,
        delete_shared_files=override,
    )
    assert [name for name, _, _ in client.calls] == ["torrents_info"]

    client.calls.clear()
    apply_bulk_torrent_action(client, plan)
    assert [name for name, _, _ in client.calls] == [
        "torrents_info",
        "torrents_delete",
    ]


@pytest.mark.parametrize("torrents", [3, 120])
def test_a_delete_with_data_bounds_its_file_list_reads(torrents: int) -> None:
    """Torrents without a root folder are read one by one, up to
    `MAX_FILE_LIST_READS`."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=f"{index:040x}",
                save_path="/data",
                content_path="/data",
            )
            for index in range(torrents)
        ]
    )

    plan_bulk_torrent_action(
        client, "delete", torrent_hash=f"{0:040x}", delete_files=True
    )

    reads = [name for name, _, _ in client.calls].count("torrents_files")
    assert reads == min(torrents, MAX_FILE_LIST_READS)


@pytest.mark.parametrize("torrents", [3, 120])
def test_estimating_freed_space_reads_the_library_once(torrents: int) -> None:
    """One listing, then at most `MAX_FILE_LIST_READS` file lists."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=f"{index:040x}",
                save_path="/data",
                content_path="/data",
            )
            for index in range(torrents)
        ]
    )

    estimate_freed_bytes(client)

    assert [name for name, _, _ in client.calls] == [
        "torrents_info",
        *["torrents_files"] * min(torrents, MAX_FILE_LIST_READS),
    ]


# --- Tracker reads --------------------------------------------------------

_ANNOUNCE = "https://tracker.example/announce"
_BY_TRACKER = TorrentFilter(trackers=("tracker.example",))


def _export_file(client: FakeQbitClient, *, trackers: bool) -> dict[str, Any]:
    """A backup of the client's own torrents, with or without trackers."""
    wanted = [{"url": _ANNOUNCE, "disabled": False}] if trackers else []
    return {
        "torrents": [
            {"hash": torrent["hash"], "trackers": wanted}
            for torrent in client.torrents
        ]
    }


# Every path that needs the trackers of many torrents.
TRACKER_READS: dict[str, Callable[[FakeQbitClient], Any]] = {
    "backup export": lambda client: export_instance_state(
        client, QbitConfig(host="http://localhost:8080"), "0", "0", "0"
    ),
    "backup restore": lambda client: plan_backup_restore(
        client, _export_file(client, trackers=True)
    ),
    "torrents inspect": lambda client: inspect_filtered_torrents(
        client, TorrentFilter()
    ),
    "torrents list --tracker": lambda client: select_torrents(
        client, _BY_TRACKER
    ),
    "torrents list --unregistered": lambda client: select_torrents(
        client, TorrentFilter(unregistered=True)
    ),
    "trackers list and status": lambda client: collect_tracker_status(
        client, TorrentFilter()
    ),
    "mcp tracker change": lambda client: mcp_tracker_change.prepare(
        client, "tracker.example"
    ),
}


def _library(*, torrents: int, embeds_trackers: bool) -> FakeQbitClient:
    hashes = [f"{index:040x}" for index in range(torrents)]
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=value, name=value, private=False)
            for value in hashes
        ],
        trackers_by_hash={
            value: [{"url": _ANNOUNCE, "status": 2}] for value in hashes
        },
        include_trackers_supported=embeds_trackers,
    )
    client.preferences.update({"dht": True, "pex": True, "lsd": True})
    return client


# Paths reporting DHT/PeX/LSD, which the listing does not carry: they read
# the preferences once. The others never ask.
_PREFERENCE_PATHS = frozenset({"backup export", "torrents inspect"})


def _preference_reads(client: FakeQbitClient) -> int:
    return sum(1 for name, _, _ in client.calls if name == "app_preferences")


@pytest.mark.parametrize("path", TRACKER_READS)
@pytest.mark.parametrize("torrents", [3, 60])
def test_a_tracker_path_reads_the_library_once(
    path: str, torrents: int
) -> None:
    client = _library(torrents=torrents, embeds_trackers=True)

    TRACKER_READS[path](client)

    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == 0
    assert _preference_reads(client) == (path in _PREFERENCE_PATHS)


@pytest.mark.parametrize("path", TRACKER_READS)
def test_a_server_embedding_no_tracker_is_asked_once_per_torrent(
    path: str,
) -> None:
    client = _library(torrents=60, embeds_trackers=False)

    TRACKER_READS[path](client)

    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == 60
    assert _preference_reads(client) == 0


def test_the_tracker_report_of_a_large_library_is_one_call() -> None:
    client = _library(torrents=1000, embeds_trackers=True)

    report = collect_tracker_status(client, TorrentFilter())

    assert [name for name, _, _ in client.calls] == ["torrents_info"]
    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == 0
    assert (report.matched_torrents, report.unread_torrents) == (1000, 0)


def test_the_tracker_report_bounds_the_per_torrent_reads() -> None:
    client = _library(torrents=1000, embeds_trackers=False)

    report = collect_tracker_status(client, TorrentFilter())

    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == 500
    assert (report.matched_torrents, report.unread_torrents) == (500, 500)


_RARE = TorrentFilter(swarm_seeds=Range(max=3))

SEEDER_BOUND_READS: dict[str, Callable[[FakeQbitClient], Any]] = {
    "torrents list": lambda client: select_torrents(client, _RARE),
    "torrents inspect": lambda client: inspect_filtered_torrents(client, _RARE),
    "trackers list and status": lambda client: collect_tracker_status(
        client, _RARE
    ),
}


@pytest.mark.parametrize("path", SEEDER_BOUND_READS)
@pytest.mark.parametrize("embeds", [True, False])
def test_a_seeder_bound_reads_trackers_for_listing_survivors_only(
    path: str, embeds: bool
) -> None:
    """60 torrents: 3 within the bound, the rest above it or untracked."""
    client = _library(torrents=60, embeds_trackers=embeds)
    for index, torrent in enumerate(client.torrents):
        torrent["num_complete"] = 1 if index < 3 else 40 * (index % 2)
        torrent["trackers_count"] = 1 if index < 3 else index % 2

    SEEDER_BOUND_READS[path](client)

    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == (0 if embeds else 3)


def test_a_restore_asking_for_no_tracker_reads_none() -> None:
    client = _library(torrents=60, embeds_trackers=False)

    plan_backup_restore(client, _export_file(client, trackers=False))

    assert client.torrents_trackers_calls == 0
    assert _preference_reads(client) == 0
    assert not any(
        kwargs.get("include_trackers") for _, _, kwargs in client.calls
    )


def test_inspecting_one_torrent_costs_one_lookup() -> None:
    client = _library(torrents=60, embeds_trackers=True)

    inspect_torrent(client, f"{1:040x}")

    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == 1
    assert _preference_reads(client) == 0


@pytest.mark.parametrize("torrents", [3, 60])
def test_an_mcp_change_reads_once_to_preview_and_twice_to_apply(
    torrents: int,
) -> None:
    client = _library(torrents=torrents, embeds_trackers=True)
    wanted = {"name_contains": "0"}
    request = mcp_actions.check_request(
        "pause",
        mcp_tools.torrent_filter(**wanted),
        wanted,
        None,
        None,
        None,
    )

    _, planned = mcp_actions.plan(client, request)
    preview_calls = [name for name, _, _ in client.calls]
    client.calls.clear()
    mcp_actions.count_listed(client, planned)
    refusals: list[object] = []
    mcp_actions.apply(client, planned, refusals.append)

    assert len(planned.changes) == torrents
    assert preview_calls == ["torrents_info"]
    # One read says what is still listed; one keeps the values `undo` puts
    # back, as in the CLI.
    assert [name for name, _, _ in client.calls] == [
        "torrents_info",
        "torrents_info",
        "torrents_pause",
    ]


# --- Refreshing surfaces --------------------------------------------------

# The TUI reads the library (`torrents_info`) on the first cycle, on a
# reread cycle and for a preview, never on a cycle that changed nothing.
TUI_FIRST_CYCLE = [
    "app_version",
    "app_web_api_version",
    "transfer_info",
    "sync_maindata",
    "torrents_info",
]
TUI_NEXT_CYCLE = ["transfer_info", "sync_maindata"]
TUI_REREAD_CYCLE = [*TUI_NEXT_CYCLE, "torrents_info"]
TUI_PREVIEW = ["torrents_info"]
# Read after the first cycle of each connection, never again on it.
TUI_INSTANCE_LISTS = ["torrents_categories", "torrents_tags"]
# `status --watch` reads the versions every cycle and never `torrents_info`
# unless its session is shared: its reread is a `sync_maindata(rid=0)`.
# Before Web API 2.15.2, free space costs the default save path alone.
WATCH_CYCLE = [
    "app_version",
    "app_web_api_version",
    *TUI_NEXT_CYCLE,
    "app_default_save_path",
]
# Once the session proved shared: the listing replaces the sync data.
WATCH_SHARED_CYCLE = [
    "app_version",
    "app_web_api_version",
    "transfer_info",
    "torrents_info",
    "app_default_save_path",
]


def _calls_of(client: FakeQbitClient, step: Callable[[], Any]) -> list[str]:
    client.calls.clear()
    step()
    return [name for name, _, _ in client.calls]


@pytest.mark.parametrize("torrents", [3, 60])
def test_a_status_line_costs_one_read(torrents: int) -> None:
    client = _library(torrents=torrents, embeds_trackers=True)

    calls = _calls_of(
        client, lambda: status_features.read_status_glance(client)
    )

    assert calls == ["sync_maindata"]


def test_giving_back_every_setting_costs_two_reads_and_two_writes() -> None:
    client = FakeQbitClient(alt_speed_limits=True, global_limits=(2048, 2048))
    before = TransferSettings(False, SpeedLimits(0, 0), SpeedLimits(0, 0))
    written = TransferChanges(
        True, SpeedLimits(2048, 2048), SpeedLimits(10240, 10240)
    )

    calls = _calls_of(
        client,
        lambda: restore_transfer_settings(
            client, before=before, written=written
        ),
    )

    assert calls == [
        "transfer_speed_limits_mode",
        "transfer_set_speed_limits_mode",
        "app_preferences",
        "app_set_preferences",
    ]


@pytest.mark.parametrize("torrents", [3, 60])
def test_the_tui_stays_within_its_refresh_budget(torrents: int) -> None:
    client = _library(torrents=torrents, embeds_trackers=True)
    controller = TuiController(client_factory=lambda: client)

    assert _calls_of(client, controller.refresh) == TUI_FIRST_CYCLE
    assert _calls_of(client, controller.refresh) == TUI_NEXT_CYCLE
    assert _calls_of(client, controller.refresh) == TUI_NEXT_CYCLE
    assert _calls_of(client, controller.collect_aim_read) == TUI_PREVIEW


async def _canvas_idle(app: CanvasApp, pilot: Pilot[None]) -> None:
    await pilot.pause()
    while any(not worker.is_finished for worker in app.workers):
        await app.workers.wait_for_complete()
        await pilot.pause()


async def _canvas_calls(client: FakeQbitClient) -> Counter[str]:
    """Twenty minutes of an idle canvas TUI after its first reads, on the
    test's clock: one sample and one refresh every thirty seconds, which
    both cadences of the data reads divide."""
    now = [0.0]
    app = CanvasApp(
        client_factory=lambda: client,
        host="http://budget.invalid:8080",
        refresh_interval=3600.0,
        clock=lambda: now[0],
    )
    async with app.run_test(size=(120, 36)) as pilot:
        await _canvas_idle(app, pilot)
        client.calls.clear()
        for second in range(30, 1230, 30):
            now[0] = float(second)
            app._sample_rates()
            app._refresh_library()
            await _canvas_idle(app, pilot)
    app.close_history()
    return Counter(name for name, _, _ in client.calls)


@pytest.mark.tui
@pytest.mark.parametrize("embeds_trackers", [True, False])
async def test_the_canvas_tui_adds_known_reads_to_its_steady_state(
    embeds_trackers: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(canvas_app, "SAMPLE_SECONDS", 3600.0)

    def instance() -> FakeQbitClient:
        client = _library(torrents=60, embeds_trackers=embeds_trackers)
        client.api_version = "2.16.0"
        return client

    with monkeypatch.context() as without:
        without.setattr(CanvasApp, "_read_data", lambda self, controller: None)
        before = await _canvas_calls(instance())
    after = await _canvas_calls(instance())

    assert before == {"sync_maindata": 40, "transfer_info": 80}
    # Trackers every four minutes, free space every five.
    assert after - before == {
        "torrents_info": 5,
        **({} if embeds_trackers else {"torrents_trackers": 5 * 60}),
        "app_default_save_path": 4,
        "app_get_free_space_at_path": 4,
    }
    assert not before - after


async def test_a_tui_reconnection_rereads_the_instance_lists_once() -> None:
    """A new connection may reach another instance under the same host
    label: its categories and tags are read with its first cycle, once."""

    class _Losable(FakeQbitClient):
        lost = False

        def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
            if self.lost:
                raise OSError("connection lost")
            return super().sync_maindata(rid)

    first = _Losable(
        torrents=[make_torrent()],
        categories={"one": {}},
        tags={"old"},
    )
    second = FakeQbitClient(
        torrents=[make_torrent()], categories={"two": {}}, tags={"new"}
    )
    instance = first
    tui = QbitOpsTuiApp(
        client_factory=lambda: instance,
        host="http://fake:8080",
        refresh_interval=3600.0,
        system_clipboard_copy=lambda _text: True,
    )

    async with tui.run_test() as pilot:

        async def cycle() -> list[str]:
            second.calls.clear()
            tui._start_periodic_refresh()
            # The refresh, then the worker its handler may start.
            for _ in range(2):
                await tui.workers.wait_for_complete()
                await pilot.pause()
            # The graph samples `transfer_info` on its own clock.
            return [
                name for name, _, _ in second.calls if name != "transfer_info"
            ]

        await cycle()
        assert tui.controller.state.categories_available == ("one",)

        first.lost, instance = True, second
        await cycle()

        reconnection = [n for n in TUI_FIRST_CYCLE if n != "transfer_info"]
        assert await cycle() == reconnection + TUI_INSTANCE_LISTS
        assert tui.controller.state.categories_available == ("two",)
        assert tui.controller.state.tags_available == ("new",)
        assert await cycle() == ["sync_maindata"]


def _watched(monkeypatch: pytest.MonkeyPatch, client: Any) -> _WatchClient:
    """`status --watch`'s kept connection, built from a fake `client`."""
    monkeypatch.setattr(error_boundary, "load_qbit_config", make_config)
    monkeypatch.setattr(
        error_boundary, "create_qbit_client", lambda config: client
    )
    return _WatchClient("http://fake")


@pytest.mark.parametrize("torrents", [3, 60])
def test_status_watch_stays_within_its_refresh_budget(
    torrents: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _library(torrents=torrents, embeds_trackers=True)
    watched = _watched(monkeypatch, client)

    def cycle() -> None:
        _collect_status_snapshot_for_watch(watched)

    for _ in range(3):
        assert _calls_of(client, cycle) == WATCH_CYCLE


@pytest.mark.parametrize("torrents", [3, 60])
def test_a_long_interval_watch_reads_the_list_alone(
    torrents: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _library(torrents=torrents, embeds_trackers=True)
    watched = _watched(monkeypatch, client)

    def cycle() -> None:
        _collect_status_snapshot_for_watch(watched, list_alone=True)

    for _ in range(3):
        assert _calls_of(client, cycle) == WATCH_SHARED_CYCLE


class _Clock:
    now = 0.0

    def monotonic(self) -> float:
        return self.now


@pytest.mark.parametrize("torrents", [3, 60])
def test_a_reread_cycle_stays_within_its_budget(
    torrents: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock()
    monkeypatch.setattr(status_features, "time", clock)
    tui_client = _library(torrents=torrents, embeds_trackers=True)
    controller = TuiController(client_factory=lambda: tui_client)
    watch_client = _library(torrents=torrents, embeds_trackers=True)
    watched = _watched(monkeypatch, watch_client)

    def cycle() -> None:
        _collect_status_snapshot_for_watch(watched)

    controller.refresh()
    cycle()
    clock.now = status_features.LIBRARY_REREAD_SECONDS

    assert _calls_of(tui_client, controller.refresh) == TUI_REREAD_CYCLE
    assert _calls_of(watch_client, cycle) == WATCH_CYCLE
    assert [
        kwargs["rid"]
        for name, _, kwargs in watch_client.calls
        if name == "sync_maindata"
    ] == [0]


class _CountingClient(FakeQbitClient):
    """Counts the bytes of each library answer, whole."""

    library_bytes = 0

    def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
        response = super().sync_maindata(rid)
        self.library_bytes += len(json.dumps(response))
        return response

    def torrents_info(self, *args: Any, **kwargs: Any) -> Any:
        torrents = super().torrents_info(*args, **kwargs)
        self.library_bytes += len(json.dumps(torrents))
        return torrents


def _shared_client(*, torrents: int) -> _CountingClient:
    library = _library(torrents=torrents, embeds_trackers=True)
    client = _CountingClient(
        torrents=library.torrents, trackers_by_hash=library.trackers_by_hash
    )
    client.shared_session = True
    return client


def _library_bytes(client: _CountingClient, step: Callable[[], Any]) -> int:
    client.calls.clear()
    client.library_bytes = 0
    step()
    return client.library_bytes


@pytest.mark.parametrize("torrents", [3, 60])
def test_a_shared_session_is_watched_at_the_cost_of_the_listing(
    torrents: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock()
    monkeypatch.setattr(status_features, "time", clock)
    client = _shared_client(torrents=torrents)
    listing = _library_bytes(client, client.torrents_info)
    # A full answer also lists trackers, so it is the heavier read.
    assert _library_bytes(client, client.sync_maindata) > listing
    watched = _watched(monkeypatch, client)

    def cycle() -> None:
        _collect_status_snapshot_for_watch(watched)

    for reread_at in (0.0, status_features.LIBRARY_REREAD_SECONDS):
        clock.now = reread_at
        # The reread, then the full answer nobody asked for.
        for _ in range(2):
            assert _library_bytes(client, cycle) > listing
            assert [n for n, _, _ in client.calls] == WATCH_CYCLE
        for _ in range(3):
            assert _library_bytes(client, cycle) == listing
            assert [n for n, _, _ in client.calls] == WATCH_SHARED_CYCLE


def test_a_shared_session_tui_cycle_rereads_the_library() -> None:
    client = _shared_client(torrents=60)
    controller = TuiController(client_factory=lambda: client)
    controller.refresh()

    # A full sync and one `torrents_info`: the TUI shows names, limits and
    # trackers.
    for _ in range(2):
        assert _calls_of(client, controller.refresh) == TUI_REREAD_CYCLE


# --- What each surface's own reads cost ------------------------------------

_ONE = f"{1:040x}"


_MCP_SELECTING = {
    "find_torrents": mcp_tools.find_torrents,
    "aggregate_stats": mcp_tools.aggregate_stats,
    "aggregate_peers": mcp_tools.aggregate_peers,
}


@pytest.mark.parametrize("tool", _MCP_SELECTING)
@pytest.mark.parametrize(
    ("filters", "lookups"),
    [
        ({"size_min": "1B", "wasted_min": "0B"}, 0),
        ({"category": "rare", "tracker": "t.example"}, 3),
        ({"category": "rare", "unregistered": True}, 3),
        ({"unregistered": True}, 60),
    ],
)
def test_an_mcp_selection_reads_trackers_after_the_cheap_filters(
    tool: str, filters: dict[str, Any], lookups: int
) -> None:
    client = _library(torrents=60, embeds_trackers=False)
    for torrent in client.torrents[:3]:
        torrent["category"] = "rare"

    _MCP_SELECTING[tool](client, **filters)

    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == lookups


@pytest.mark.parametrize(
    "sort", [None, "size", "freed"], ids=["unsorted", "size", "freed"]
)
def test_an_mcp_sort_reads_file_lists_for_freed_space_only(
    sort: str | None,
) -> None:
    client = _library(torrents=120, embeds_trackers=True)

    mcp_tools.find_torrents(client, sort=sort)

    listings = [call for call in client.calls if call[0] == "torrents_info"]
    files = [call for call in client.calls if call[0] == "torrents_files"]
    assert len(listings) == (2 if sort == "freed" else 1)
    assert len(files) <= (MAX_FILE_LIST_READS if sort == "freed" else 0)
    assert client.torrents_trackers_calls == 0


def _peers_command(client: FakeQbitClient) -> None:
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            error_boundary, "create_qbit_client", lambda: client
        )
        result = CliRunner().invoke(app, ["peers", "--format", "json"])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    "read", [_peers_command, mcp_tools.aggregate_peers], ids=["cli", "mcp"]
)
@pytest.mark.parametrize(
    ("torrents", "exchanging", "peer_reads"),
    [(3, 2, 2), (60, 2, 2), (600, 600, MAX_PEER_LOOKUPS)],
)
def test_peers_are_read_for_the_torrents_exchanging_alone(
    read: Callable[[FakeQbitClient], Any],
    torrents: int,
    exchanging: int,
    peer_reads: int,
) -> None:
    client = _library(torrents=torrents, embeds_trackers=True)
    for torrent in client.torrents[:exchanging]:
        torrent["upspeed"] = 1

    read(client)

    assert [name for name, *_ in client.calls] == [
        "torrents_info",
        *["sync_torrent_peers"] * peer_reads,
    ]


def _controller(client: FakeQbitClient) -> TuiController:
    return TuiController(client_factory=lambda: client)


SURFACE_READS: dict[str, tuple[Callable[[FakeQbitClient], Any], list[str]]] = {
    "mcp explain": (
        lambda client: mcp_tools.explain(client, _ONE),
        ["torrents_info", "torrents_trackers"],
    ),
    "mcp explain, blank hash": (
        lambda client: mcp_tools.explain(client, " "),
        [],
    ),
    "tui instance lists": (
        lambda client: _controller(client).collect_instance_lists(),
        ["torrents_categories", "torrents_tags"],
    ),
    "tui transfer rates": (
        lambda client: _controller(client).collect_transfer_rates(),
        ["transfer_info"],
    ),
    "tui tracker details": (
        lambda client: _controller(client).collect_tracker_details(_ONE),
        ["torrents_trackers"],
    ),
}


@pytest.mark.parametrize("surface", SURFACE_READS)
def test_a_surface_read_costs_what_it_declares(surface: str) -> None:
    client = _library(torrents=60, embeds_trackers=True)
    step, calls = SURFACE_READS[surface]

    assert _calls_of(client, lambda: step(client)) == calls


@pytest.mark.parametrize(
    ("state", "extra"),
    [
        ("queuedDL", ["app_preferences"]),
        ("stalledDL", ["transfer_info"]),
        ("downloading", []),
    ],
)
def test_explaining_a_torrent_reads_at_most_one_more_thing(
    state: str, extra: list[str]
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=_ONE, state=state, progress=0.5)],
        trackers_by_hash={_ONE: []},
    )

    assert _calls_of(client, lambda: explain_torrent(client, _ONE)) == [
        "torrents_info",
        "torrents_trackers",
        *extra,
    ]


def test_a_backup_export_command_asks_each_version_once(
    configure_qbit_backend,
) -> None:
    client = _library(torrents=60, embeds_trackers=True)
    configure_qbit_backend(client=client)

    result = CliRunner().invoke(app, ["backup", "export", "--format", "json"])

    assert result.exit_code == 0
    assert [name for name, _, _ in client.calls] == [
        "app_version",
        "app_web_api_version",
        "torrents_info",
        "app_preferences",
        "rss_rules",
    ]


def test_a_restore_reads_the_rules_once_per_step_and_writes_each() -> None:
    client = FakeQbitClient(torrents=[], rss_rules={})
    export = {"torrents": [], "rss_rules": {"a": {}, "b": {}, "c": {}}}

    preview = _calls_of(client, lambda: plan_backup_restore(client, export))
    plan = plan_backup_restore(client, export)
    applied = _calls_of(client, lambda: apply_backup_restore(client, plan))

    assert [c for c in preview if c.startswith("rss")] == ["rss_rules"]
    assert applied == ["rss_rules", *["rss_set_rule"] * 3]


@pytest.mark.parametrize("torrents", [3, 60])
def test_a_one_shot_status_asks_no_more_as_the_library_grows(
    configure_qbit_backend, torrents: int
) -> None:
    """The synced library replaces the listing: it alone has the session."""
    client = _library(torrents=torrents, embeds_trackers=True)
    configure_qbit_backend(client=client)

    result = CliRunner().invoke(app, ["status", "--format", "json"])

    assert "total_wasted_session" in json.loads(result.stdout)["session"]
    assert [name for name, _, _ in client.calls] == [
        "app_version",
        "app_web_api_version",
        "transfer_info",
        "sync_maindata",
        "app_default_save_path",
    ]


@pytest.mark.parametrize("torrents", [3, 60])
@pytest.mark.parametrize(
    ("save_paths", "reads"),
    [(2, 3), (60, MAX_FREE_SPACE_READS)],
    ids=["two-paths", "a-path-per-torrent"],
)
def test_status_reads_free_space_once_per_path_and_bounded(
    configure_qbit_backend, torrents: int, save_paths: int, reads: int
) -> None:
    client = _library(torrents=torrents, embeds_trackers=True)
    client.api_version = "2.15.2"
    for index, torrent in enumerate(client.torrents):
        torrent["save_path"] = f"/downloads/{index % save_paths}"
    configure_qbit_backend(client=client)

    CliRunner().invoke(app, ["status", "--format", "json"])

    asked = [
        kwargs["path"]
        for name, _, kwargs in client.calls
        if name == "app_get_free_space_at_path"
    ]
    # The default path, then each path in use, within the bound.
    assert len(asked) == len(set(asked)) == min(reads, torrents + 1)


@pytest.mark.parametrize("torrents", [3, 60])
@pytest.mark.parametrize(
    ("api_version", "load_reads"), [("2.15.2", 0), ("2.16.0", 1)]
)
def test_doctor_reads_the_engine_load_once_from_web_api_2_16(
    configure_qbit_backend,
    api_version: str,
    load_reads: int,
    torrents: int,
) -> None:
    client = _library(torrents=torrents, embeds_trackers=True)
    client.api_version = api_version
    configure_qbit_backend(client=client)

    calls = _calls_of(client, lambda: CliRunner().invoke(app, ["doctor"]))

    assert sorted(calls) == sorted(
        [
            "app_version",
            "app_web_api_version",
            "torrents_info",
            "transfer_info",
        ]
        + ["sync_maindata"] * load_reads
    )


@pytest.mark.parametrize("torrents", [3, 60])
def test_an_add_reads_three_times_and_sends_one_call_per_source(
    configure_qbit_backend, torrents: int
) -> None:
    client = _library(torrents=torrents, embeds_trackers=True)
    configure_qbit_backend(client=client)
    magnets = [f"magnet:?xt=urn:btih:{digit * 40}" for digit in "de"]
    options = ["--category", "linux", "--no-dry-run", "--yes"]

    result = CliRunner().invoke(app, ["torrents", "add", *magnets, *options])

    assert result.exit_code == 0
    assert [name for name, _, _ in client.calls] == [
        "torrents_info",
        "torrents_categories",
        "app_preferences",
        "torrents_add",
        "torrents_add",
    ]


def test_a_completion_probe_costs_two_calls(configure_qbit_backend) -> None:
    client = _library(torrents=60, embeds_trackers=True)
    configure_qbit_backend(
        client=client, config=make_config(host="http://qbit.example:8080")
    )

    complete_live_choices("categories")("")

    assert [name for name, _, _ in client.calls] == [
        "torrents_categories",
        "torrents_tags",
    ]


# --- Where the client is called --------------------------------------------

_SOURCES = Path(__file__).resolve().parent.parent / "src"
_INSPECTION = "qbit_core/shared/inspection.py"
# The one module of a surface that calls the client itself.
_APP_SERVICES = "qbit_ops/app_services.py"

# The raw read and the feature function that is nothing but it.
_PER_TORRENT_NAMES = {"torrents_trackers", "read_torrent_trackers"}

# Every other place naming one of them, as (file, function).
PER_TORRENT_READS: dict[tuple[str, str], str] = {
    ("qbit_core/features/torrents.py", "inspect_torrent"): (
        "one torrent, resolved from a prefix"
    ),
    ("qbit_core/features/torrents.py", "read_torrent_trackers"): (
        "one torrent, named by its hash"
    ),
    ("qbit_core/features/explain.py", "_explain_listed_torrent"): (
        "one torrent, already resolved"
    ),
    ("qbit_ops/tui/state.py", "TuiController.collect_tracker_details"): (
        "the one torrent whose details are open"
    ),
    ("qbit_core/features/undo.py", "_read_trackers"): (
        "each torrent a change removes a tracker from, or restores one to"
    ),
    (
        "qbit_core/features/tracker_status.py",
        "LentTrackerReads.torrents_trackers",
    ): ("the lookups of `shared/inspection.py`, on a client lent per call"),
}


def _names_a_method(node: ast.AST, names: set[str]) -> bool:
    """Whether `node` is `x.name`, a bare `name`, or a call handing a
    client and `"name"` to `getattr` or to a helper doing it."""
    if isinstance(node, ast.Attribute):
        return node.attr in names
    if isinstance(node, ast.Name):
        return node.id in names
    if not isinstance(node, ast.Call):
        return False
    arguments = [ast.unparse(argument) for argument in node.args]
    reaches_an_object = (
        isinstance(node.func, ast.Name) and node.func.id == "getattr"
    ) or any("client" in argument for argument in arguments)
    return reaches_an_object and any(
        isinstance(argument, ast.Constant) and argument.value in names
        for argument in node.args
    )


def _functions_naming(
    node: ast.AST, names: set[str], scope: tuple[str, ...] = ()
) -> set[str]:
    """Name each function of `node` naming one of `names`."""
    found: set[str] = set()
    for child in ast.iter_child_nodes(node):
        if _names_a_method(child, names):
            found.add(".".join(scope))
        is_scope = isinstance(
            child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
        )
        found |= _functions_naming(
            child, names, (*scope, child.name) if is_scope else scope
        )
    return found


def _sites_naming(names: set[str]) -> set[tuple[str, str]]:
    return {
        (path.relative_to(_SOURCES).as_posix(), function)
        for path in _SOURCES.rglob("*.py")
        for function in _functions_naming(
            ast.parse(path.read_text(encoding="utf-8")), names
        )
    }


def test_torrents_trackers_is_only_read_where_listed() -> None:
    """A per-torrent read belongs to `shared/inspection.py`, which skips
    it when the library read already carried the trackers. A new site
    fails here, and so does an entry that no longer reads."""
    found = {
        site
        for site in _sites_naming(_PER_TORRENT_NAMES)
        if site[0] != _INSPECTION
    }

    assert found - set(PER_TORRENT_READS) == set(), "new per-torrent read"
    assert set(PER_TORRENT_READS) - found == set(), "exception to remove"


def test_a_surface_reaches_the_client_only_through_a_feature() -> None:
    """A call to the client from `qbit_ops` belongs to
    `app_services.py`; anything else goes through `features/`."""
    found = {
        site
        for site in _sites_naming(declared_client_methods())
        if site[0].startswith("qbit_ops/") and site[0] != _APP_SERVICES
    }

    assert found == set(), "call the client from features/"


@pytest.mark.parametrize(
    "source",
    [
        "client.torrents_info()",
        "read = client.app_version",
        'getattr(source, "transfer_info")',
        'optional_value(client, "app_web_api_version")',
    ],
)
def test_the_client_call_guard_sees_a_call(source: str) -> None:
    assert _functions_naming(ast.parse(source), declared_client_methods())


@pytest.mark.parametrize(
    "source",
    [
        'validate_format_support("torrents_categories", output_format)',
        'FORMATS = {"torrents_categories": 1}',
        "list_torrent_snapshots(client)",
    ],
)
def test_the_client_call_guard_ignores_what_calls_nothing(
    source: str,
) -> None:
    assert not _functions_naming(ast.parse(source), declared_client_methods())
