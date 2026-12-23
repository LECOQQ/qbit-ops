"""Non-Textual tests for the TUI's pure state/refresh controller.

These exercise `qbit_ops.tui.state.TuiController` directly against
`tests.support.FakeQbitClient` -- no terminal, no Textual `App`, no
event loop. Interface-level (Pilot) tests live in `tests/test_tui_app.py`.
"""

from __future__ import annotations

import contextlib
import dataclasses
from typing import Any, cast

import pytest
import qbittorrentapi

from qbit_core.errors import (
    ErrorCategory,
    QbitAuthenticationError,
    QbitBannedError,
    QbitConnectionError,
)
from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    BulkTorrentChange,
    build_torrent_filter,
)
from qbit_core.shared.execution import MutationStatus
from qbit_core.shared.selection import TorrentFilter
from qbit_core.shared.torrent_states import (
    TorrentSnapshot,
    build_torrent_snapshot,
)
from qbit_ops.config import ConfigError
from qbit_ops.tui.state import (
    ConnectionState,
    TuiBulkAction,
    TuiController,
    Workspace,
)
from tests.support import (
    MALFORMED_DELTAS,
    FakeQbitClient,
    MalformedDeltaClient,
    make_torrent,
)


class FlakyQbitClient(FakeQbitClient):
    """A `FakeQbitClient` whose `sync_maindata()` can be made to fail once.

    Used to simulate a temporary connection drop *during* the TUI's
    periodic refresh, then a recovery on the next tick.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.next_refresh_error: Exception | None = None

    def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
        if self.next_refresh_error is not None:
            error = self.next_refresh_error
            self.next_refresh_error = None
            raise error
        return super().sync_maindata(rid)


def _controller(client: FakeQbitClient) -> TuiController:
    return TuiController(client_factory=lambda: client, host="http://x")


def _aim(
    controller: TuiController,
    action: TuiBulkAction,
    hashes: tuple[str, ...],
    **values: Any,
) -> BulkTorrentActionPlan:
    """A preview's two steps: the fresh read, then the plan built from it."""
    return controller.build_bulk_plan(
        action, hashes, read=controller.collect_aim_read(), **values
    )


def test_refresh_performs_exactly_one_torrents_info_call() -> None:
    client = FakeQbitClient(torrents=[make_torrent()])
    controller = _controller(client)

    controller.refresh()

    assert client.torrents_info_calls == 1


def test_a_refresh_builds_each_snapshot_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[str] = []

    def counting(torrent: Any) -> TorrentSnapshot:
        built.append(torrent["hash"])
        return build_torrent_snapshot(torrent)

    for module in (
        "qbit_core.features.status",
        "qbit_core.shared.selection",
        "qbit_ops.app_services",
        "qbit_ops.tui.state",
    ):
        monkeypatch.setattr(
            f"{module}.build_torrent_snapshot", counting, raising=False
        )
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, category="one"),
            make_torrent(hash="b" * 40, category="two"),
        ]
    )
    controller = _controller(client)

    controller.refresh()
    controller.set_filters(build_torrent_filter(categories=["two"]))

    assert sorted(built) == ["a" * 40, "b" * 40]
    visible = controller.state.visible
    assert visible is not None
    assert [torrent.hash for torrent in visible.matched] == ["b" * 40]


def test_first_refresh_uses_the_documented_five_call_budget() -> None:
    """The first refresh on a fresh connection has no cache to draw on:
    every one of the five calls the docstring names actually happens."""
    client = FakeQbitClient(
        torrents=[make_torrent(), make_torrent(hash="b" * 40)]
    )
    controller = _controller(client)

    controller.refresh()

    assert client.app_version_calls == 1
    assert client.app_web_api_version_calls == 1
    assert client.transfer_info_calls == 1
    assert client.torrents_info_calls == 1
    assert client.sync_maindata_calls == 1
    assert client.torrents_trackers_calls == 0


def test_second_refresh_reuses_cached_version_and_a_sync_maindata_delta() -> (
    None
):
    """The call-budget guard-fou: a second refresh on the same
    connection must not repeat `app_version`/`app_web_api_version`, and
    `sync_maindata` must echo back the `rid` the first refresh received
    rather than requesting a full snapshot again. Counted, not assumed --
    reintroducing the old unconditional five-call cycle turns this red
    (see the builder report for the pasted failure)."""
    client = FakeQbitClient(
        torrents=[make_torrent(), make_torrent(hash="b" * 40)]
    )
    controller = _controller(client)

    controller.refresh()
    first_response_rid = client._maindata_rid
    controller.refresh()

    assert client.app_version_calls == 1
    assert client.app_web_api_version_calls == 1
    assert client.transfer_info_calls == 2
    assert client.torrents_info_calls == 1
    assert client.sync_maindata_calls == 2
    assert client.calls[-1] == (
        "sync_maindata",
        (),
        {"rid": first_response_rid},
    )
    assert first_response_rid != 0
    # Two five-call cycles would be 10; the second one skips the two
    # version calls and the library read.
    assert len(client.calls) == 7


def test_second_refresh_still_reports_every_instance_stats_field() -> None:
    """A `sync_maindata` delta only carries changed keys -- the merge in
    `collect_instance_stats_delta` must still leave every field correct
    on the second cycle, including one that never changes."""
    client = FakeQbitClient(
        torrents=[make_torrent()],
        all_time_downloaded=10,
        connected_peers=7,
    )
    controller = _controller(client)
    controller.refresh()

    client.connected_peers = 9  # only this field changes between cycles
    controller.refresh()

    stats = controller.state.instance_stats
    assert stats is not None
    assert stats.connected_peers == 9
    assert stats.all_time_downloaded_bytes == 10


@pytest.mark.parametrize("server_state", [None, [], 5])
def test_a_server_state_of_the_wrong_shape_keeps_the_known_one(
    server_state: object,
) -> None:
    client = FakeQbitClient(torrents=[make_torrent()], connected_peers=7)
    controller = _controller(client)
    controller.refresh()
    client.sync_maindata = lambda rid=0: {
        "rid": 2,
        "server_state": server_state,
    }

    controller.refresh()

    assert controller.state.connection is ConnectionState.CONNECTED
    stats = controller.state.instance_stats
    assert stats is not None
    assert stats.connected_peers == 7


def test_refresh_populates_status_and_torrent_data_from_one_fetch() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(name="Alpha"),
            make_torrent(hash="b" * 40, name="Beta"),
        ]
    )
    controller = _controller(client)

    controller.refresh()

    assert controller.state.status is not None
    assert controller.state.status.counts.total == 2
    assert controller.state.total_torrents == 2
    assert controller.state.visible is not None
    assert len(controller.state.visible.matched) == 2
    assert controller.state.connection is ConnectionState.CONNECTED
    assert controller.state.stale is False


def test_filter_change_performs_zero_api_calls() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(name="Alpha", category="sonarr"),
            make_torrent(hash="b" * 40, name="Beta", category="radarr"),
        ]
    )
    controller = _controller(client)
    controller.refresh()
    calls_before = len(client.calls)

    controller.set_filters(build_torrent_filter(categories=["sonarr"]))

    assert len(client.calls) == calls_before
    assert controller.state.visible is not None
    assert [t.name for t in controller.state.visible.matched] == ["Alpha"]


def test_filter_handles_uncategorized_token_against_cached_raw_items() -> None:
    """Re-filtering resolves the `uncategorized` token against raw
    categories. Once a regression risk (matching ran against
    display-formatted values); now structurally impossible, since
    selections carry raw `TorrentSnapshot.category`. Kept as the
    behavioural guarantee, independent of how it is achieved.
    """
    client = FakeQbitClient(torrents=[make_torrent(name="Alpha", category="")])
    controller = _controller(client)
    controller.refresh()

    controller.set_filters(build_torrent_filter(categories=["uncategorized"]))

    assert controller.state.visible is not None
    assert [t.name for t in controller.state.visible.matched] == ["Alpha"]


def test_search_change_performs_zero_api_calls() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(name="Debian ISO"),
            make_torrent(hash="b" * 40, name="Ubuntu ISO"),
        ]
    )
    controller = _controller(client)
    controller.refresh()
    calls_before = len(client.calls)

    controller.set_search("debian")

    assert len(client.calls) == calls_before
    assert controller.state.visible is not None
    assert [t.name for t in controller.state.visible.matched] == ["Debian ISO"]


def test_focus_change_performs_exactly_one_tracker_call() -> None:
    torrent_hash = "a" * 40
    client = FakeQbitClient(
        torrents=[make_torrent(hash=torrent_hash, name="Alpha")],
        trackers_by_hash={
            torrent_hash: [
                {"url": "https://tracker.example/announce/SECRET", "status": 2}
            ]
        },
    )
    controller = _controller(client)
    controller.refresh()

    controller.set_focus(torrent_hash)

    assert client.torrents_trackers_calls == 1
    assert controller.state.focused_tracker_details is not None
    assert controller.state.focused_details_fetched_at is not None


def test_unchanged_focus_performs_no_additional_tracker_call() -> None:
    torrent_hash = "a" * 40
    client = FakeQbitClient(
        torrents=[make_torrent(hash=torrent_hash)],
        trackers_by_hash={torrent_hash: []},
    )
    controller = _controller(client)
    controller.refresh()
    controller.set_focus(torrent_hash)
    assert client.torrents_trackers_calls == 1

    controller.set_focus(torrent_hash)

    assert client.torrents_trackers_calls == 1


def test_periodic_refresh_performs_zero_tracker_calls_even_with_focus() -> None:
    torrent_hash = "a" * 40
    client = FakeQbitClient(
        torrents=[make_torrent(hash=torrent_hash)],
        trackers_by_hash={torrent_hash: []},
    )
    controller = _controller(client)
    controller.refresh()
    controller.set_focus(torrent_hash)
    assert client.torrents_trackers_calls == 1

    controller.refresh()

    assert client.torrents_trackers_calls == 1


def test_failed_refresh_preserves_last_good_data_and_marks_stale() -> None:
    client = FlakyQbitClient(torrents=[make_torrent(name="Alpha")])
    controller = _controller(client)
    controller.refresh()
    good_status = controller.state.status
    good_total = controller.state.total_torrents
    good_visible = controller.state.visible

    client.next_refresh_error = QbitConnectionError("connection lost")
    controller.refresh()

    assert controller.state.status is good_status
    assert controller.state.total_torrents == good_total
    assert controller.state.visible is good_visible
    assert controller.state.stale is True
    assert controller.state.connection is ConnectionState.RECONNECTING
    assert controller.state.last_error is not None
    assert controller.state.last_error.category is ErrorCategory.UNAVAILABLE


def test_recovery_clears_stale() -> None:
    client = FlakyQbitClient(torrents=[make_torrent(name="Alpha")])
    controller = _controller(client)
    controller.refresh()
    client.next_refresh_error = QbitConnectionError("connection lost")
    controller.refresh()
    assert controller.state.stale is True

    controller.refresh()

    assert controller.state.stale is False
    assert controller.state.connection is ConnectionState.CONNECTED
    assert controller.state.last_error is None


def test_recoverable_failure_clears_the_refresh_cache() -> None:
    """A recoverable failure drops `_client` to force a fresh login on
    the next attempt -- the cached version strings and `sync_maindata`
    rid must not survive it either, since the next connection may not
    even be the same instance (see the comment on `reset_connection`
    and `apply_refresh_failure`). Without this, recovery would keep
    reporting the version fetched before the failure."""
    client = FlakyQbitClient(torrents=[make_torrent(name="Alpha")])
    controller = _controller(client)
    controller.refresh()
    assert client.app_version_calls == 1
    assert client.app_web_api_version_calls == 1

    client.next_refresh_error = QbitConnectionError("connection lost")
    controller.refresh()  # fails on sync_maindata

    controller.refresh()  # recovery

    assert client.app_version_calls == 2
    assert client.app_web_api_version_calls == 2
    assert client.torrents_info_calls == 2


def test_the_refresh_after_a_mutation_reads_the_library_again() -> None:
    client = FakeQbitClient(torrents=[make_torrent(state="downloading")])
    controller = _controller(client)
    controller.refresh()
    plan = _aim(controller, "pause", (client.torrents[0]["hash"],))
    assert controller.apply_bulk_plan(plan)
    reads = client.torrents_info_calls

    controller.refresh()
    controller.refresh()

    assert client.torrents_info_calls == reads + 1


@pytest.mark.parametrize(
    "malformed", MALFORMED_DELTAS.values(), ids=MALFORMED_DELTAS.keys()
)
def test_a_malformed_delta_reads_the_library_again(
    malformed: dict[str, Any],
) -> None:
    client = MalformedDeltaClient(
        malformed=malformed, torrents=[make_torrent(name="Alpha")]
    )
    controller = _controller(client)
    controller.refresh()
    client.torrents = [make_torrent(name="Beta")]

    controller.refresh()

    assert controller.state.connection is ConnectionState.CONNECTED
    assert controller.state.visible is not None
    assert [t.name for t in controller.state.visible.matched] == ["Beta"]
    assert client.torrents_info_calls == 2


def test_reset_connection_clears_the_refresh_cache() -> None:
    """The trap this guards: a version cache surviving a reconfigure
    would show the TUI the instance it just left, not the new one.
    `reset_connection` must force a real version/`sync_maindata` fetch
    against whatever client the factory hands out next."""
    old_client = FakeQbitClient(
        torrents=[make_torrent()], qbittorrent_version="5.0.0"
    )
    new_client = FakeQbitClient(
        torrents=[make_torrent()], qbittorrent_version="5.9.9"
    )
    remaining = iter([old_client, new_client])
    controller = TuiController(
        client_factory=lambda: next(remaining), host="http://old"
    )

    controller.refresh()
    assert old_client.app_version_calls == 1
    assert controller.state.status is not None
    assert controller.state.status.qbittorrent_version == "5.0.0"

    controller.reset_connection("http://new")
    controller.refresh()

    assert new_client.app_version_calls == 1
    assert controller.state.status is not None
    assert controller.state.status.qbittorrent_version == "5.9.9"


def test_reset_connection_drops_the_old_instance_tracker_details() -> None:
    torrent_hash = "a" * 40
    client = FakeQbitClient(
        torrents=[make_torrent(hash=torrent_hash)],
        trackers_by_hash={
            torrent_hash: [{"url": "https://old.example/x", "status": 2}]
        },
    )
    controller = _controller(client)
    controller.refresh()
    controller.set_focus(torrent_hash)
    assert controller.state.focused_tracker_details is not None

    controller.reset_connection("http://new")

    assert controller.state.focused_hash == torrent_hash
    assert controller.state.focused_tracker_details is None
    assert controller.state.focused_details_fetched_at is None


def test_reset_connection_drops_the_old_instance_categories_and_tags() -> None:
    controller = _controller(FakeQbitClient())
    controller.apply_instance_lists_success(("linux",), ("keep",))

    controller.reset_connection("http://new")

    assert controller.state.categories_available == ()
    assert controller.state.tags_available == ()


class _OvertakenController(TuiController):
    """`reset_connection` lands after a login ends, as it is being kept."""

    overtake = False

    def __setattr__(self, name: str, value: Any) -> None:
        kept = name in ("_client", "_login_refusal") and value is not None
        if kept and self.overtake:
            self.overtake = False
            self.reset_connection("http://new")
        super().__setattr__(name, value)


@pytest.mark.parametrize("refused", [False, True], ids=["client", "refusal"])
def test_a_login_overtaken_by_a_new_configuration_is_not_reused(
    refused: bool,
) -> None:
    logins: list[None] = []

    def factory() -> FakeQbitClient:
        logins.append(None)
        if refused and len(logins) == 1:
            raise QbitAuthenticationError("refused")
        return FakeQbitClient(torrents=[make_torrent()])

    controller = _OvertakenController(client_factory=factory, host="http://x")
    controller.overtake = True
    with contextlib.suppress(QbitAuthenticationError):
        controller.collect_refresh()

    controller.apply_refresh_success(controller.collect_refresh())

    assert len(logins) == 2

    # The new session ends: an old refusal does not take its login away.
    controller.apply_refresh_failure(QbitAuthenticationError("ended"))
    assert controller.login_owed
    controller.collect_refresh()
    assert len(logins) == 3


def test_authentication_failure_becomes_blocking() -> None:
    client = FlakyQbitClient(torrents=[make_torrent()])
    controller = _controller(client)
    controller.refresh()

    client.next_refresh_error = QbitAuthenticationError("bad credentials")
    controller.refresh()

    assert controller.state.connection is ConnectionState.AUTH_FAILED
    assert controller.state.last_error is not None
    assert controller.state.last_error.category is ErrorCategory.AUTHENTICATION


@pytest.mark.parametrize("status", [401, 403])
def test_a_key_refused_on_an_open_session_is_a_refusal_not_an_outage(
    status: int,
) -> None:
    """A key revoked mid-session answers a read 401 or 403, with no login
    to refuse: it must stop the refresh, not read as an unreachable host
    retried for ever."""
    server_text = "the server's own words"
    refused = {
        401: qbittorrentapi.HTTP401Error,
        403: qbittorrentapi.HTTP403Error,
    }[status](server_text)
    client = FlakyQbitClient(torrents=[make_torrent()])
    logins = 0

    def factory() -> Any:
        nonlocal logins
        logins += 1
        return client

    controller = TuiController(client_factory=factory)
    controller.refresh()
    client.next_refresh_error = refused

    controller.refresh()
    controller.refresh()

    assert controller.state.connection is ConnectionState.AUTH_FAILED
    assert controller.state.last_error is not None
    assert controller.state.last_error.category is ErrorCategory.AUTHENTICATION
    assert "QBIT_API_KEY" in controller.state.last_error.message
    assert server_text not in controller.state.last_error.message
    assert logins == 1


def test_authentication_failure_on_first_refresh_also_blocks() -> None:
    def _raise_auth() -> Any:
        raise QbitAuthenticationError("bad credentials")

    controller = TuiController(client_factory=_raise_auth)

    controller.refresh()

    assert controller.state.connection is ConnectionState.AUTH_FAILED
    assert controller.state.status is None


class _CountingLogin:
    """A client factory that counts logins and refuses every one."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.logins = 0

    def __call__(self) -> Any:
        self.logins += 1
        raise self.error


def _every_remote_path(controller: TuiController) -> None:
    """Each blocking entry point, as the real TUI's workers call them."""
    planner = _controller(
        FakeQbitClient(torrents=[make_torrent(hash="a" * 40)])
    )
    planner.refresh()
    plan = _aim(planner, "pause", ("a" * 40,))
    for call in (
        controller.collect_aim_read,
        controller.collect_refresh,
        controller.collect_transfer_rates,
        controller.collect_instance_lists,
        lambda: controller.collect_tracker_details("a" * 40),
        lambda: controller.apply_bulk_plan(plan),
    ):
        with pytest.raises(QbitAuthenticationError):
            call()


@pytest.mark.parametrize(
    "error",
    [QbitAuthenticationError("refused"), QbitBannedError("banned")],
    ids=["credentials", "banned"],
)
def test_a_refused_login_is_never_sent_again_by_any_remote_path(
    error: Exception,
) -> None:
    factory = _CountingLogin(error)
    controller = TuiController(client_factory=factory)

    with pytest.raises(QbitAuthenticationError):
        controller.collect_refresh()
    _every_remote_path(controller)

    assert factory.logins == 1


def test_an_unreachable_host_is_retried_by_every_remote_path() -> None:
    factory = _CountingLogin(QbitConnectionError("unreachable"))
    controller = TuiController(client_factory=factory)

    for _ in range(3):
        with pytest.raises(QbitConnectionError):
            controller.collect_refresh()

    assert factory.logins == 3


def test_reconfiguring_the_connection_allows_one_new_login() -> None:
    factory = _CountingLogin(QbitAuthenticationError("refused"))
    controller = TuiController(client_factory=factory)
    with pytest.raises(QbitAuthenticationError):
        controller.collect_refresh()

    controller.reset_connection("http://other")
    with pytest.raises(QbitAuthenticationError):
        controller.collect_refresh()
    with pytest.raises(QbitAuthenticationError):
        controller.collect_refresh()

    assert factory.logins == 2


@pytest.mark.parametrize("refused", [False, True], ids=["accepted", "refused"])
def test_a_login_that_ends_after_a_reconfigure_leaves_nothing_behind(
    refused: bool,
) -> None:
    """The reconfigure lands while the first login is in flight: its
    outcome (a client, or a refusal) belongs to the old configuration and
    must not be the state the new one starts from."""
    logins = 0

    def factory() -> FakeQbitClient:
        nonlocal logins
        logins += 1
        if logins == 1:
            controller.reset_connection("http://other")
            if refused:
                raise QbitAuthenticationError("refused")
        return FakeQbitClient()

    controller = TuiController(client_factory=factory)

    if refused:
        with pytest.raises(QbitAuthenticationError):
            controller.collect_refresh()
    else:
        controller.collect_refresh()
    controller.collect_refresh()

    assert logins == 2


def test_internal_error_is_not_converted_to_unavailable() -> None:
    client = FlakyQbitClient(torrents=[make_torrent()])
    controller = _controller(client)
    controller.refresh()

    client.next_refresh_error = TypeError("a real programming defect")

    with pytest.raises(TypeError):
        controller.refresh()

    # A real bug must not be silently relabelled as a degraded snapshot.
    assert controller.state.connection is ConnectionState.CONNECTED


def test_focused_torrent_disappearing_clears_focus_and_details() -> None:
    torrent_hash = "a" * 40
    client = FakeQbitClient(
        torrents=[make_torrent(hash=torrent_hash, name="Alpha")],
        trackers_by_hash={torrent_hash: []},
    )
    controller = _controller(client)
    controller.refresh()
    controller.set_focus(torrent_hash)
    assert controller.state.focused_hash == torrent_hash

    client.torrents = []
    controller.refresh()

    assert controller.state.focused_hash is None
    assert controller.state.focused_tracker_details is None
    assert controller.state.focused_details_fetched_at is None


def test_failed_tracker_fetch_does_not_stay_stuck_loading_forever() -> None:
    torrent_hash = "a" * 40
    client = FakeQbitClient(
        torrents=[make_torrent(hash=torrent_hash, name="Alpha")],
        trackers_by_hash={torrent_hash: []},
    )
    controller = _controller(client)
    controller.refresh()
    request_id = controller.begin_focus_change(torrent_hash)
    assert request_id is not None
    assert controller.state.focused_tracker_details is None
    assert controller.state.focused_tracker_fetch_failed is False

    controller.apply_tracker_details_failure(
        request_id, QbitConnectionError("connection lost")
    )

    assert controller.state.focused_tracker_details is None
    assert controller.state.focused_tracker_fetch_failed is True

    # A later successful fetch clears the failure flag again.
    controller.apply_tracker_details_success(request_id, torrent_hash, [])
    assert controller.state.focused_tracker_fetch_failed is False


def test_new_focus_change_clears_a_prior_fetch_failure() -> None:
    hash_a, hash_b = "a" * 40, "b" * 40
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=hash_a, name="Alpha"),
            make_torrent(hash=hash_b, name="Beta"),
        ],
        trackers_by_hash={hash_a: [], hash_b: []},
    )
    controller = _controller(client)
    controller.refresh()
    request_id = controller.begin_focus_change(hash_a)
    assert request_id is not None
    controller.apply_tracker_details_failure(
        request_id, QbitConnectionError("connection lost")
    )
    assert controller.state.focused_tracker_fetch_failed is True

    controller.begin_focus_change(hash_b)

    assert controller.state.focused_tracker_fetch_failed is False


def test_focus_hidden_by_filter_change_is_cleared() -> None:
    torrent_hash = "a" * 40
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=torrent_hash, name="Alpha", category="sonarr")
        ],
        trackers_by_hash={torrent_hash: []},
    )
    controller = _controller(client)
    controller.refresh()
    controller.set_focus(torrent_hash)

    controller.set_filters(build_torrent_filter(categories=["radarr"]))

    assert controller.state.focused_hash is None
    assert controller.state.focused_tracker_details is None


def test_search_matches_full_hash_case_insensitively() -> None:
    torrent_hash = "a" * 40
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=torrent_hash, name="Debian ISO"),
            make_torrent(hash="b" * 40, name="Ubuntu ISO"),
        ]
    )
    controller = _controller(client)
    controller.refresh()

    controller.set_search(torrent_hash.upper())

    assert controller.state.visible is not None
    assert [t.name for t in controller.state.visible.matched] == ["Debian ISO"]


def test_search_matches_leading_hash_prefix_only() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="deadbeef" + "0" * 32, name="Debian ISO"),
            make_torrent(hash="b" * 40, name="Ubuntu ISO"),
        ]
    )
    controller = _controller(client)
    controller.refresh()

    controller.set_search("DEADBEEF")
    assert controller.state.visible is not None
    assert [t.name for t in controller.state.visible.matched] == ["Debian ISO"]

    controller.set_search("eadbeef")  # not a leading prefix
    assert controller.state.visible is not None
    assert controller.state.visible.matched == ()


def test_search_is_tolerant_of_accents_punctuation_and_word_order() -> None:
    """The shared engine's `tokens` ladder (S7) replaces the old raw
    substring match -- accents, punctuation, and word order are now
    handled, unlike before."""
    client = FakeQbitClient(torrents=[make_torrent(name="L'Ubuntu LTS Pré")])
    controller = _controller(client)
    controller.refresh()

    controller.set_search("pre ubuntu")

    assert controller.state.visible is not None
    assert [t.name for t in controller.state.visible.matched] == [
        "L'Ubuntu LTS Pré"
    ]


def test_clearing_search_restores_the_full_corpus() -> None:
    """Piège 2: the engine itself returns zero hits for a blank query
    (correct in the CLI). The `/` must keep its current guard -- an
    empty search skips the engine entirely -- or clearing the search box
    would empty the table instead of showing everything."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Debian ISO"),
            make_torrent(hash="b" * 40, name="Ubuntu ISO"),
        ]
    )
    controller = _controller(client)
    controller.refresh()

    controller.set_search("debian")
    assert controller.state.visible is not None
    assert [t.name for t in controller.state.visible.matched] == ["Debian ISO"]

    controller.set_search("")

    assert controller.state.visible is not None
    assert sorted(t.name for t in controller.state.visible.matched) == [
        "Debian ISO",
        "Ubuntu ISO",
    ]


def test_search_narrows_the_corpus_but_operator_sort_still_wins() -> None:
    """The engine's own ranking (here: prefix tier before substring
    tier, so "Iso Zulu" would rank ahead of "Alpha Iso") must never
    reach the table -- the operator's chosen sort always does."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Iso Zulu"),
            make_torrent(hash="b" * 40, name="Alpha Iso"),
        ]
    )
    controller = _controller(client)
    controller.refresh()

    controller.set_search("iso")

    assert controller.state.visible is not None
    assert [t.name for t in controller.state.visible.matched] == [
        "Alpha Iso",
        "Iso Zulu",
    ]


def test_search_hash_prefix_needs_only_one_character() -> None:
    """`hash_min_length=1` in the TUI (8 in the CLI): a single hex
    character is enough to trigger tier 0, unlike the CLI's anti-noise
    threshold."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="d" + "0" * 39, name="Zeta"),
            make_torrent(hash="e" + "1" * 39, name="Omega"),
        ]
    )
    controller = _controller(client)
    controller.refresh()

    controller.set_search("d")

    assert controller.state.visible is not None
    assert [t.name for t in controller.state.visible.matched] == ["Zeta"]


def test_focus_hidden_by_search_is_cleared() -> None:
    torrent_hash = "a" * 40
    client = FakeQbitClient(
        torrents=[make_torrent(hash=torrent_hash, name="Debian ISO")],
        trackers_by_hash={torrent_hash: []},
    )
    controller = _controller(client)
    controller.refresh()
    controller.set_focus(torrent_hash)

    controller.set_search("ubuntu")

    assert controller.state.focused_hash is None


def test_safe_tracker_details_contain_no_secrets() -> None:
    torrent_hash = "a" * 40
    secret_url = "https://tracker.example/announce/TOPSECRETPASSKEY?passkey=abc"
    client = FakeQbitClient(
        torrents=[make_torrent(hash=torrent_hash)],
        trackers_by_hash={torrent_hash: [{"url": secret_url, "status": 2}]},
    )
    controller = _controller(client)
    controller.refresh()

    controller.set_focus(torrent_hash)

    details = controller.state.focused_tracker_details
    assert details is not None
    rendered = repr(details)
    assert "TOPSECRETPASSKEY" not in rendered
    assert "passkey=abc" not in rendered
    assert secret_url not in rendered


def test_manual_refresh_focused_details_refetches() -> None:
    torrent_hash = "a" * 40
    client = FakeQbitClient(
        torrents=[make_torrent(hash=torrent_hash)],
        trackers_by_hash={torrent_hash: []},
    )
    controller = _controller(client)
    controller.refresh()
    controller.set_focus(torrent_hash)
    assert client.torrents_trackers_calls == 1

    controller.refresh_focused_details()

    assert client.torrents_trackers_calls == 2


def test_refresh_focused_details_noop_without_focus() -> None:
    client = FakeQbitClient(torrents=[make_torrent()])
    controller = _controller(client)
    controller.refresh()

    controller.refresh_focused_details()

    assert client.torrents_trackers_calls == 0


def test_configuration_failure_becomes_blocking() -> None:
    def _raise_config() -> Any:
        raise ConfigError("QBIT_HOST is not set")

    controller = TuiController(client_factory=_raise_config)

    controller.refresh()

    assert controller.state.connection is ConnectionState.CONFIG_FAILED
    assert controller.state.last_error is not None
    assert controller.state.last_error.category is ErrorCategory.CONFIGURATION


def test_blocking_states_never_retry() -> None:
    calls = {"count": 0}

    def _raise_config() -> Any:
        calls["count"] += 1
        raise ConfigError("QBIT_HOST is not set")

    controller = TuiController(client_factory=_raise_config)

    controller.refresh()
    controller.refresh()
    controller.refresh()

    assert calls["count"] == 1


def test_auth_failure_never_retries() -> None:
    client = FlakyQbitClient(torrents=[make_torrent()])
    controller = _controller(client)
    controller.refresh()
    client.next_refresh_error = QbitAuthenticationError("bad creds")
    controller.refresh()
    calls_before = len(client.calls)

    controller.refresh()

    assert controller.state.connection is ConnectionState.AUTH_FAILED
    assert len(client.calls) == calls_before


def test_default_workspace_is_overview() -> None:
    client = FakeQbitClient(torrents=[make_torrent()])
    controller = _controller(client)

    assert controller.state.workspace is Workspace.OVERVIEW


def test_set_workspace_performs_zero_api_calls_and_preserves_state() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, name="Alpha")],
        trackers_by_hash={"a" * 40: []},
    )
    controller = _controller(client)
    controller.refresh()
    controller.set_search("alpha")
    controller.set_focus("a" * 40)
    calls_before = len(client.calls)

    controller.set_workspace(Workspace.TORRENTS)

    assert controller.state.workspace is Workspace.TORRENTS
    assert controller.state.search == "alpha"
    assert controller.state.focused_hash == "a" * 40
    assert len(client.calls) == calls_before

    controller.set_workspace(Workspace.OVERVIEW)

    assert controller.state.workspace is Workspace.OVERVIEW
    assert controller.state.search == "alpha"
    assert controller.state.focused_hash == "a" * 40
    assert len(client.calls) == calls_before


def test_stopped_count_reflects_paused_and_stopped_torrents() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha", state="pausedUP"),
            make_torrent(hash="b" * 40, name="Beta", state="stoppedDL"),
            make_torrent(hash="c" * 40, name="Gamma", state="downloading"),
        ]
    )
    controller = _controller(client)

    controller.refresh()

    assert controller.state.stopped_count == 2


def test_build_explanation_zero_api_calls_when_details_loaded() -> None:
    torrent_hash = "a" * 40
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=torrent_hash, name="Alpha", state="uploading")
        ],
        trackers_by_hash={torrent_hash: []},
    )
    controller = _controller(client)
    controller.refresh()
    controller.set_focus(torrent_hash)
    calls_before = len(client.calls)

    report = controller.build_explanation()

    assert report is not None
    assert report.target_identity == torrent_hash
    assert len(client.calls) == calls_before


def test_build_explanation_none_when_nothing_focused() -> None:
    client = FakeQbitClient(torrents=[make_torrent()])
    controller = _controller(client)
    controller.refresh()

    assert controller.build_explanation() is None


def test_build_explanation_none_when_torrent_disappeared() -> None:
    torrent_hash = "a" * 40
    client = FakeQbitClient(
        torrents=[make_torrent(hash=torrent_hash, name="Alpha")],
        trackers_by_hash={torrent_hash: []},
    )
    controller = _controller(client)
    controller.refresh()
    controller.set_focus(torrent_hash)
    # Simulate the torrent vanishing from the raw snapshot without going
    # through a full refresh (defensive edge case).
    controller._raw_torrents = []

    assert controller.build_explanation() is None


def test_detail_request_id_bumps_on_focus_change() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha"),
            make_torrent(hash="b" * 40, name="Beta"),
        ],
        trackers_by_hash={"a" * 40: [], "b" * 40: []},
    )
    controller = _controller(client)
    controller.refresh()

    before = controller.detail_request_id
    controller.begin_focus_change("b" * 40)

    assert controller.detail_request_id == before + 1


def test_raw_torrent_by_hash_is_case_insensitive() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, name="Alpha")]
    )
    controller = _controller(client)
    controller.refresh()

    found = controller.raw_torrent_by_hash("A" * 40)

    assert found is not None


# --- TUI 2: explicit multi-selection + LOW-risk bulk actions ------------------


def test_focusing_a_torrent_does_not_select_it() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, name="Alpha")]
    )
    controller = _controller(client)
    controller.refresh()

    controller.set_focus("a" * 40)

    assert controller.state.selected_hashes == set()


def test_toggle_selection_toggles_exactly_one_hash() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha"),
            make_torrent(hash="b" * 40, name="Beta"),
        ]
    )
    controller = _controller(client)
    controller.refresh()

    controller.toggle_selection("a" * 40)
    assert controller.state.selected_hashes == {"a" * 40}

    controller.toggle_selection("b" * 40)
    assert controller.state.selected_hashes == {"a" * 40, "b" * 40}

    controller.toggle_selection("a" * 40)
    assert controller.state.selected_hashes == {"b" * 40}


def test_select_all_visible_selects_only_visible_hashes() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha", category="films"),
            make_torrent(hash="b" * 40, name="Beta", category="tv"),
        ]
    )
    controller = _controller(client)
    controller.refresh()
    controller.set_filters(build_torrent_filter(categories=["films"]))

    controller.select_all_visible()

    assert controller.state.selected_hashes == {"a" * 40}


def test_zero_selection_never_implies_all() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha"),
            make_torrent(hash="b" * 40, name="Beta"),
        ]
    )
    controller = _controller(client)
    controller.refresh()

    assert controller.state.selected_hashes == set()
    plan = _aim(controller, "pause", tuple(controller.state.selected_hashes))
    assert plan.changes == ()
    assert plan.matched == 0


def test_filter_change_does_not_auto_reconcile_selection() -> None:
    """`set_filters` deliberately does not reconcile the selection by
    itself: the Filters modal applies live, on every keystroke, and a
    category filter is exact-match -- typing "films" one letter at a
    time would otherwise transiently wipe a selection before the user
    finishes typing the very filter that keeps it visible. The caller
    (`qbit_ops.tui.app`) reconciles once, explicitly, at each real commit
    point (Apply/Clear/Cancel) via `reconcile_selection()` -- see
    `test_reconcile_selection_removes_hidden_hashes_on_demand`.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha", category="films"),
            make_torrent(hash="b" * 40, name="Beta", category="tv"),
        ]
    )
    controller = _controller(client)
    controller.refresh()
    controller.toggle_selection("a" * 40)
    controller.toggle_selection("b" * 40)

    controller.set_filters(build_torrent_filter(categories=["films"]))

    assert controller.state.selected_hashes == {"a" * 40, "b" * 40}


def test_reconcile_selection_removes_hidden_hashes_on_demand() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha", category="films"),
            make_torrent(hash="b" * 40, name="Beta", category="tv"),
        ]
    )
    controller = _controller(client)
    controller.refresh()
    controller.toggle_selection("a" * 40)
    controller.toggle_selection("b" * 40)
    controller.set_filters(build_torrent_filter(categories=["films"]))

    removed = controller.reconcile_selection()

    assert removed == 1
    assert controller.state.selected_hashes == {"a" * 40}


def test_search_change_removes_hidden_selections() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha"),
            make_torrent(hash="b" * 40, name="Beta"),
        ]
    )
    controller = _controller(client)
    controller.refresh()
    controller.toggle_selection("a" * 40)
    controller.toggle_selection("b" * 40)

    removed = controller.set_search("alpha")

    assert removed == 1
    assert controller.state.selected_hashes == {"a" * 40}


def test_periodic_refresh_removes_missing_selections() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha"),
            make_torrent(hash="b" * 40, name="Beta"),
        ]
    )
    controller = _controller(client)
    controller.refresh()
    controller.toggle_selection("a" * 40)
    controller.toggle_selection("b" * 40)

    client.torrents = [make_torrent(hash="a" * 40, name="Alpha")]
    controller.refresh()

    assert controller.state.selected_hashes == {"a" * 40}


def test_build_bulk_plan_freezes_a_sorted_hash_tuple() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="b" * 40, name="Beta"),
            make_torrent(hash="a" * 40, name="Alpha"),
        ]
    )
    controller = _controller(client)
    controller.refresh()
    controller.toggle_selection("b" * 40)
    controller.toggle_selection("a" * 40)

    snapshot = tuple(sorted(controller.state.selected_hashes))
    plan = _aim(controller, "pause", snapshot)

    assert [c.hash for c in plan.changes] == ["a" * 40, "b" * 40]


def test_plan_is_frozen_against_later_selection_changes() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha"),
            make_torrent(hash="b" * 40, name="Beta"),
        ]
    )
    controller = _controller(client)
    controller.refresh()
    controller.toggle_selection("a" * 40)
    snapshot = tuple(sorted(controller.state.selected_hashes))

    plan = _aim(controller, "pause", snapshot)

    controller.toggle_selection("b" * 40)
    controller.clear_selection()

    assert [c.hash for c in plan.changes] == ["a" * 40]


def test_build_bulk_plan_performs_zero_api_calls() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha", state="downloading")
        ]
    )
    controller = _controller(client)
    controller.refresh()
    read = controller.collect_aim_read()
    calls_before = len(client.calls)

    controller.build_bulk_plan("pause", ("a" * 40,), read=read)

    assert len(client.calls) == calls_before


def test_build_bulk_plan_refuses_a_delete_action_smuggled_past_typing() -> None:
    """`build_bulk_plan` is typed `TuiBulkAction`, which excludes
    `"delete"` -- Pyright refuses `build_bulk_plan("delete", ...)`
    outright at every real call site. `cast` here models a caller that
    defeats that static typing (a bug, a future widening); the runtime
    guard this test pins is the only thing left standing at that point,
    since nothing else downstream of this method checks `action` again
    before `client.torrents_delete`.
    """
    client = FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, name="Alpha")]
    )
    controller = _controller(client)
    controller.refresh()
    smuggled_action = cast(TuiBulkAction, "delete")
    read = controller.collect_aim_read()
    calls_before = len(client.calls)

    with pytest.raises(ValueError, match="delete"):
        controller.build_bulk_plan(smuggled_action, ("a" * 40,), read=read)

    assert len(client.calls) == calls_before


def test_apply_bulk_plan_refuses_a_hand_built_delete_plan() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, name="Alpha")]
    )
    controller = _controller(client)
    controller.refresh()
    plan = BulkTorrentActionPlan(
        action="delete",
        torrent_hash=None,
        select_all=True,
        filters=TorrentFilter(),
        scanned=1,
        matched=1,
        changes=(BulkTorrentChange(hash="a" * 40, name="Alpha"),),
        skipped=(),
        delete_files=True,
    )
    calls_before = len(client.calls)

    with pytest.raises(ValueError, match="delete"):
        controller.apply_bulk_plan(plan)

    assert len(client.calls) == calls_before
    assert not any(name == "torrents_delete" for name, _, _ in client.calls)


def test_apply_bulk_plan_mutates_exactly_the_plan_hashes() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha", state="downloading"),
            make_torrent(hash="b" * 40, name="Beta", state="downloading"),
        ]
    )
    controller = _controller(client)
    controller.refresh()
    plan = _aim(controller, "pause", ("a" * 40,))

    controller.apply_bulk_plan(plan)

    assert client.paused_hashes == [["a" * 40]]


def test_pause_plan_skips_already_stopped_torrents() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha", state="downloading"),
            make_torrent(hash="b" * 40, name="Beta", state="pausedDL"),
        ]
    )
    controller = _controller(client)
    controller.refresh()

    plan = _aim(controller, "pause", ("a" * 40, "b" * 40))

    assert [c.hash for c in plan.changes] == ["a" * 40]
    assert plan.skipped[0].reason == "already_stopped"


def test_resume_plan_skips_already_running_torrents() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha", state="pausedDL"),
            make_torrent(hash="b" * 40, name="Beta", state="downloading"),
        ]
    )
    controller = _controller(client)
    controller.refresh()

    plan = _aim(controller, "resume", ("a" * 40, "b" * 40))

    assert [c.hash for c in plan.changes] == ["a" * 40]
    assert plan.skipped[0].reason == "already_running"


def test_reannounce_plan_uses_exact_selected_hashes() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha", state="downloading"),
            make_torrent(hash="b" * 40, name="Beta", state="pausedDL"),
        ]
    )
    controller = _controller(client)
    controller.refresh()

    plan = _aim(controller, "reannounce", ("a" * 40, "b" * 40))
    controller.apply_bulk_plan(plan)

    assert sorted(client.reannounced_hashes[0]) == ["a" * 40, "b" * 40]


def test_classify_plan_status_no_match_is_truthful() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, name="Alpha")]
    )
    controller = _controller(client)
    controller.refresh()

    plan = _aim(controller, "pause", ())

    assert controller.classify_plan_status(plan) is MutationStatus.NO_MATCH


def test_classify_plan_status_no_changes_is_truthful() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, name="Alpha", state="pausedDL")]
    )
    controller = _controller(client)
    controller.refresh()

    plan = _aim(controller, "pause", ("a" * 40,))

    assert controller.classify_plan_status(plan) is MutationStatus.NO_CHANGES


def test_apply_bulk_plan_propagates_failure_untruthfully_unclaimed() -> None:
    """A failed apply must never be silently swallowed -- the caller
    (qbit_ops.tui.app) needs the exception to classify and report failure
    truthfully instead of assuming success."""

    class _FailingClient(FakeQbitClient):
        def torrents_pause(self, torrent_hashes):  # type: ignore[override]
            raise ConnectionError("boom")

    client = _FailingClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha", state="downloading")
        ]
    )
    controller = _controller(client)
    controller.refresh()
    plan = _aim(controller, "pause", ("a" * 40,))

    with pytest.raises(RuntimeError):
        controller.apply_bulk_plan(plan)


def test_clear_selection_for_only_removes_given_hashes() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, name="Alpha"),
            make_torrent(hash="b" * 40, name="Beta"),
        ]
    )
    controller = _controller(client)
    controller.refresh()
    controller.toggle_selection("a" * 40)
    controller.toggle_selection("b" * 40)

    controller.clear_selection_for(["a" * 40])

    assert controller.state.selected_hashes == {"b" * 40}


def test_refresh_does_not_materialize_an_unfiltered_selection() -> None:
    """The refresh cycle carries raw items plus a count, not a full
    `Selection` over every torrent: rebuilding one snapshot per torrent
    on every tick, for a number and a null check, is work nobody reads.
    """
    from qbit_ops.app_services import TuiRefreshResult

    fields = {f.name for f in dataclasses.fields(TuiRefreshResult)}

    assert "total_torrents" in fields
    assert "raw_torrents" in fields
    assert "torrents" not in fields


def test_re_filtering_refuses_a_filter_it_cannot_evaluate() -> None:
    """Re-filtering works from cached raw items and never calls
    qBittorrent, so a tracker-host criterion is unevaluable here. It
    must fail loudly rather than be silently ignored, which would show
    a wider selection than the operator asked for.
    """
    client = FakeQbitClient(torrents=[make_torrent(name="Alpha")])
    controller = _controller(client)
    controller.refresh()
    calls_before = len(client.calls)

    with pytest.raises(ValueError):
        controller.set_filters(TorrentFilter(trackers=("tracker.example",)))

    assert len(client.calls) == calls_before
