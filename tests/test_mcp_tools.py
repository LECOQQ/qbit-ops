"""Bounds, shape and read-only guarantee of the experimental MCP surface.

Written against `qbit_ops.mcp.tools`, which never imports the MCP SDK,
so these run on a normal install. The one test that needs the SDK skips
when the `mcp` extra is absent.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from typing import Any

import pytest

from qbit_core.features.status import (
    TransferCounts,
    collect_status_snapshot,
    snapshot_to_csv_rows,
    snapshot_to_json_dict,
)
from qbit_core.shared.selection import STATE_FILTER_VALUES
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.mcp import tools, tracker_change
from tests.support import FakeQbitClient, make_torrent, mutating_client_methods
from tests.test_torrent_snapshot_projection import FIELD_PROJECTIONS, MCP_FULL

SECRET_PASSKEY = "SUPER_SECRET_PASSKEY_918273"
PASSKEY_URL = f"https://tracker.example/announce/{SECRET_PASSKEY}"
SECRET_SAVE_PATH = "/downloads/secret-project"


def _library(count: int) -> FakeQbitClient:
    return FakeQbitClient(
        torrents=[
            make_torrent(
                hash=f"{index:040x}", name=f"T{index}", state="uploading"
            )
            for index in range(1, count + 1)
        ]
    )


def test_find_caps_a_request_larger_than_the_hard_maximum() -> None:
    """The bound is server-side. An agent that asks for five thousand
    torrents gets `MAX_LIMIT`, because a tool result cannot be piped
    through anything before it reaches the model's context.
    """
    result = tools.find_torrents(_library(120), limit=5000)

    assert result["returned"] == tools.MAX_LIMIT
    assert result["limit"] == tools.MAX_LIMIT
    assert result["matched"] == 120
    assert result["next_offset"] == tools.MAX_LIMIT


def test_find_defaults_to_a_small_page() -> None:
    result = tools.find_torrents(_library(120))

    assert result["returned"] == tools.DEFAULT_LIMIT
    assert result["matched"] == 120


def test_find_returns_only_drill_down_fields() -> None:
    """Seven fields, far fewer than `inspect_torrent` returns: what a
    next step is chosen from. Every extra field is permanent context
    cost, so this pins the set -- adding one is a decision, never a
    drift."""
    result = tools.find_torrents(_library(1))

    assert set(result["torrents"][0]) == {
        "hash",
        "name",
        "category",
        "state",
        "state_group",
        "progress",
        "ratio",
    }


def test_summary_size_does_not_grow_with_the_library() -> None:
    """The only tool that reads everything must answer in fixed size --
    otherwise it reintroduces the problem the surface exists to avoid."""
    small = tools.library_summary(_library(1))
    large = tools.library_summary(_library(500))

    assert set(small) == set(large)
    assert set(small["by_state"]) == set(large["by_state"])
    assert large["torrents"] == 500


def test_empty_library_answers_without_failing() -> None:
    empty = FakeQbitClient(torrents=[])

    assert tools.library_summary(empty)["torrents"] == 0
    assert tools.find_torrents(empty)["matched"] == 0
    assert tools.inspect_torrent(empty, "a" * 40) is None


def test_summary_counters_keep_their_keys_and_order() -> None:
    client = _library(2)
    status = snapshot_to_json_dict(collect_status_snapshot(client))

    assert list(tools.library_summary(client)["by_state"]) == [
        "downloading",
        "seeding",
        "completed",
        "stalled",
        "errored",
        "checking",
        "unknown",
    ]
    assert list(status["transfers"]) == [
        "total",
        "downloading",
        "seeding",
        "completed",
        "stalled",
        "checking",
        "errored",
        "unknown",
    ]


def test_a_new_transfer_counter_reaches_json_csv_and_mcp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @dataclasses.dataclass(frozen=True)
    class MoreCounts(TransferCounts):
        moving: int = 3

    measured = collect_status_snapshot(_library(1))
    snapshot = dataclasses.replace(
        measured, counts=MoreCounts(**dataclasses.asdict(measured.counts))
    )
    monkeypatch.setattr(
        tools, "collect_status_snapshot", lambda client: snapshot
    )

    assert tools.library_summary(_library(1))["by_state"]["moving"] == 3
    assert snapshot_to_json_dict(snapshot)["transfers"]["moving"] == 3
    assert ("transfers", "moving", "3") in snapshot_to_csv_rows(snapshot)


def test_summary_description_tells_its_counters_from_the_state_groups() -> None:
    pytest.importorskip("mcp")
    from qbit_ops.mcp import server

    client = FakeQbitClient(torrents=[make_torrent(state="stoppedUP")])
    by_state = tools.library_summary(client)["by_state"]
    description = next(
        tool.description or ""
        for tool in asyncio.run(server.server.list_tools())
        if tool.name == "library_summary"
    )

    for name in set(by_state) - STATE_FILTER_VALUES:
        assert name in description
    assert by_state["seeding"] == 1
    assert tools.find_torrents(client, state_group="seeding")["matched"] == 0
    assert "stopped" in description


def test_inspect_resolves_a_full_hash_case_insensitively() -> None:
    client = _library(3)
    wanted = f"{2:040x}"

    found = tools.inspect_torrent(client, wanted.upper())

    assert found is not None
    assert found["hash"] == wanted
    assert found["name"] == "T2"


def test_inspect_exposes_exactly_the_snapshot_field_set() -> None:
    """`inspect_torrent` carries every `TorrentSnapshot` field but those
    `FIELD_PROJECTIONS` withholds from it by name -- so the guard compares
    `_full` against the model itself, and a field the model gains is
    either exposed or withheld on purpose.
    """
    client = FakeQbitClient(
        torrents=[make_torrent(hash="f" * 40, name="F", tags="beta, alpha")]
    )

    found = tools.inspect_torrent(client, "f" * 40)

    assert found is not None
    model_fields = {field.name for field in dataclasses.fields(TorrentSnapshot)}
    withheld = {
        name
        for name, projections in FIELD_PROJECTIONS.items()
        if MCP_FULL not in projections
    }
    assert set(found) == model_fields - withheld
    assert found["tags"] == ["alpha", "beta"]


def test_no_mcp_tool_output_leaks_a_save_path_or_a_tracker_passkey() -> None:
    """The security review named `get_safe_tracker_details` and the
    absence of `save_path` as what makes this surface safe by
    construction. Nothing tested either property from the MCP layer
    itself before this -- a serialization change could break both
    without a single test noticing.
    """
    torrent_hash = "e" * 40
    held = f"passkey={SECRET_PASSKEY}"
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=torrent_hash,
                name=f"E {held}",
                state="stalledUP",
                progress=1.0,
                category=f"movies {held}",
                tags=f"seen, {held}",
                save_path=SECRET_SAVE_PATH,
            )
        ],
        trackers_by_hash={torrent_hash: [{"url": PASSKEY_URL, "status": 2}]},
    )

    outputs = [
        tools.library_summary(client),
        tools.find_torrents(client),
        tools.aggregate_stats(client),
        tools.inspect_torrent(client, torrent_hash),
        tools.explain(client, torrent_hash),
    ]

    payload = json.dumps(outputs)
    assert SECRET_SAVE_PATH not in payload
    assert SECRET_PASSKEY not in payload
    assert PASSKEY_URL not in payload
    inspected = tools.inspect_torrent(client, torrent_hash)
    assert inspected is not None
    assert inspected["name"] == inspected["category"] == "<redacted>"
    assert sorted(inspected["tags"]) == ["<redacted>", "seen"]


@pytest.mark.parametrize("progress", [1.0, 0.4])
def test_mcp_explains_lost_files_without_naming_their_folder(
    progress: float,
) -> None:
    torrent_hash = "e" * 40
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=torrent_hash,
                state="missingFiles",
                progress=progress,
                save_path=SECRET_SAVE_PATH,
                content_path=f"{SECRET_SAVE_PATH}/movie.mkv",
                download_path=SECRET_SAVE_PATH,
            )
        ],
        trackers_by_hash={torrent_hash: []},
    )

    answer = tools.explain(client, torrent_hash)

    assert answer is not None
    assert "has lost its files" in answer["summary"]
    assert SECRET_SAVE_PATH not in json.dumps(answer)


def test_no_mcp_tool_can_mutate() -> None:
    """The read-only guarantee, proven against the client protocols that
    define what mutation *is* -- not against a list of method names
    someone has to remember to update.
    """
    mutating = mutating_client_methods()
    assert {"torrents_add", "app_set_preferences"} <= mutating

    source = (tools.__file__, tracker_change.__file__)
    for path in source:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        for method in mutating:
            assert f".{method}(" not in text, (
                f"{path} calls client.{method}() -- what a server without "
                "--allow-changes serves is read-only by construction"
            )


def test_registered_mcp_tools_are_exactly_the_read_only_set() -> None:
    """Read-only is a property of what is *registered*: a mutating tool
    nobody registers cannot be called."""
    pytest.importorskip("mcp")
    import asyncio

    from qbit_ops.mcp.server import server

    names = {tool.name for tool in asyncio.run(server.list_tools())}

    assert names == {
        "library_summary",
        "find_torrents",
        "aggregate_stats",
        "aggregate_peers",
        "inspect_torrent",
        "explain_torrent",
        "prepare_tracker_change",
    }


def test_explain_keeps_evidence_and_limitations() -> None:
    """`limitations` is what stops an agent stating a conclusion more
    firmly than the engine did. Dropping it handed the model a bare
    verdict on a product whose promise is evidence, never a guess --
    found by using the surface, not by reading it.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash="c" * 40, name="Stalled", state="stalledUP", progress=1.0
            )
        ],
        trackers_by_hash={
            "c" * 40: [{"url": "https://tracker.example/announce", "status": 2}]
        },
    )

    report = tools.explain(client, "c" * 40)

    assert report is not None
    finding = report["findings"][0]
    assert finding["evidence"], "a finding without its evidence is a bare claim"
    assert set(finding["evidence"][0]) == {"code", "label", "value", "source"}
    assert "limitations" in finding


def test_explain_asks_upstream_for_one_torrent_not_the_library() -> None:
    """`inspect_torrent`'s own docstring names this defect and fixes it
    for itself; `explain` inherited the same full-library scan from
    `qbit_core.features.explain.explain_torrent`, which exists only to
    resolve a hash *prefix* -- a capability this signature never uses,
    since it always receives a full infohash.
    """
    transferred = 0
    library = [
        make_torrent(hash=f"{index:040x}", name=f"T{index}", state="uploading")
        for index in range(1, 201)
    ]

    class Counting(FakeQbitClient):
        def torrents_info(self, torrent_hashes=None):  # type: ignore[override]
            nonlocal transferred
            result = super().torrents_info(torrent_hashes)
            transferred += len(result)
            return result

    client = Counting(torrents=library)
    tools.explain(client, f"{7:040x}")

    assert transferred == 1, "explaining one torrent must not transfer 200"


def test_explain_resolves_a_full_hash_case_insensitively() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, name="A", state="uploading")]
    )

    report = tools.explain(client, ("A" * 40).upper())

    assert report is not None
    assert report["target"]


def test_explain_returns_none_for_an_unmatched_hash() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, name="A", state="uploading")]
    )

    assert tools.explain(client, "b" * 40) is None


def test_find_returns_category_and_can_filter_on_it() -> None:
    """Category is the one axis the operator defines himself: it is what
    separates a release from a cross-seed link to that same release.
    Without it, four `inspect_torrent` calls were needed to learn one
    field.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=f"{index:040x}",
                name=f"T{index}",
                state="uploading",
                category="cross-seed" if index % 2 else "movies",
            )
            for index in range(1, 11)
        ]
    )

    every = tools.find_torrents(client)
    assert "category" in every["torrents"][0]

    filtered = tools.find_torrents(client, category="cross-seed")
    assert filtered["matched"] == 5
    assert {t["category"] for t in filtered["torrents"]} == {"cross-seed"}


def test_find_pages_through_everything_it_reports_as_matched() -> None:
    """Telling a caller that 69 matched and then refusing to show 19 of
    them is half an answer. The cap is a page size, not a dead end:
    depth is paid in calls, never in context.
    """
    client = _library(69)

    first = tools.find_torrents(client)
    assert first["matched"] == 69
    assert first["next_offset"] == first["returned"]

    seen: list[str] = []
    offset: int | None = 0
    while offset is not None:
        page = tools.find_torrents(client, offset=offset)
        seen.extend(torrent["hash"] for torrent in page["torrents"])
        offset = page["next_offset"]

    assert len(seen) == 69
    assert len(set(seen)) == 69, "paging must not repeat or skip a torrent"


def _listings(client: FakeQbitClient) -> int:
    return sum(1 for call in client.calls if call[0] == "torrents_info")


@pytest.mark.parametrize("count", [200, 800])
def test_the_pages_of_one_list_read_the_library_once(
    count: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time, "monotonic", lambda: 0.0)
    client = _library(count)
    offset: int | None = 0
    while offset is not None:
        page = tools.find_torrents(client, limit=50, offset=offset)
        offset = page["next_offset"]

    assert _listings(client) == 1


def test_pages_in_any_order_neither_skip_nor_repeat_a_torrent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(time, "monotonic", lambda: 0.0)
    client = _library(200)
    seen: list[str] = []
    for offset in (0, 150, 50, 100):
        page = tools.find_torrents(client, limit=50, offset=offset)
        seen += [row["hash"] for row in page["torrents"]]
        # Between two pages, the first ones leave.
        del client.torrents[:2]

    assert len(set(seen)) == len(seen) == 200
    assert _listings(client) == 1


def test_a_page_of_another_list_reads_the_library_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    client, other = _library(120), _library(120)
    tools.find_torrents(client)
    read = [_listings(client)]

    def page(**asked: Any) -> None:
        tools.find_torrents(client, **asked)
        read.append(_listings(client))

    page(offset=20)
    page(offset=20, state_group="seeding")
    page(offset=20, sort="size")
    page(offset=20, sort="size", descending=True)
    page()
    page()
    tools.find_torrents(other, offset=20)
    page(offset=20)
    now[0] = 60.0
    page(offset=20)

    assert read == [1, 1, 2, 3, 4, 5, 6, 7, 8]
    assert _listings(other) == 1


def test_inspect_asks_upstream_for_one_torrent_not_the_library() -> None:
    """The output was bounded while the input was not: every lookup
    fetched the whole library. Invisible to the model, very real for the
    instance.
    """
    transferred = 0
    library = [
        make_torrent(hash=f"{index:040x}", name=f"T{index}", state="uploading")
        for index in range(1, 201)
    ]

    class Counting(FakeQbitClient):
        def torrents_info(self, torrent_hashes=None):  # type: ignore[override]
            nonlocal transferred
            result = super().torrents_info(torrent_hashes)
            transferred += len(result)
            return result

    client = Counting(torrents=library)
    tools.inspect_torrent(client, f"{7:040x}")

    assert transferred == 1, "one lookup must not transfer 200 torrents"


def test_find_and_aggregate_agree_on_a_case_folded_category() -> None:
    """`find_torrents` and `aggregate_stats` are two tools an agent may
    call in the same reasoning about the same arguments; disagreeing on
    a filter is worse than either being wrong alone, because nothing
    tells the caller which answer to trust.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash="a" * 40, name="A", state="uploading", category="Movies"
            )
        ]
    )

    found = tools.find_torrents(client, category="movies")
    aggregated = tools.aggregate_stats(client, category="movies")

    assert found["matched"] == aggregated["torrents"] == 1


def test_find_and_aggregate_agree_on_the_uncategorized_token() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash="a" * 40, name="A", state="uploading", category=""
            ),
            make_torrent(
                hash="b" * 40, name="B", state="uploading", category="movies"
            ),
        ]
    )

    found = tools.find_torrents(client, category="uncategorized")
    aggregated = tools.aggregate_stats(client, category="uncategorized")

    assert found["matched"] == aggregated["torrents"] == 1


def test_find_rejects_an_unknown_state_group_like_aggregate_does() -> None:
    """`find_torrents` used to answer `matched: 0` for a state group that
    does not exist -- indistinguishable from "no torrent is in that
    state". `aggregate_stats` already raised on the same input; both
    must now raise the same way.
    """
    client = _library(1)

    with pytest.raises(ValueError):
        tools.find_torrents(client, state_group="paused")
    with pytest.raises(ValueError):
        tools.aggregate_stats(client, state_group="paused")


def test_aggregate_totals_a_filtered_selection() -> None:
    """A model adding four `uploaded` fields by hand will eventually get
    it wrong in silence. The engine already computes these totals for
    `torrents stats`, so both surfaces answer the same number.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=f"{index:040x}",
                name=f"T{index}",
                state="uploading",
                category="cross-seed" if index % 2 else "movies",
                uploaded=100 * index,
            )
            for index in range(1, 11)
        ]
    )

    everything = tools.aggregate_stats(client)
    cross_seed = tools.aggregate_stats(client, category="cross-seed")

    assert everything["torrents"] == 10
    assert everything["uploaded_bytes"] == sum(100 * n for n in range(1, 11))
    assert cross_seed["torrents"] == 5
    assert cross_seed["uploaded_bytes"] == sum(
        100 * n for n in range(1, 11) if n % 2
    )
