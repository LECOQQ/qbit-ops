"""Bounded, read-only views over `qbit_core`, shaped for an agent.

See `docs/MCP.md` for why the surface is bounded and drill-down shaped,
and `qbit_ops.mcp` for why it holds no domain logic of its own.

Each step returns just enough to choose the next one. `find_torrents`
returns the handful of fields `_brief` names, not every field
`inspect_torrent` carries through `_full`, because a hash, a name and a
state are what a next step is chosen from.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from qbit_core.features.explain import (
    NextAction,
    NextStep,
    explain_torrent_by_hash,
    shown_report,
)
from qbit_core.features.peers import (
    PeerGrouping,
    collect_peer_breakdown,
    peer_breakdown_to_dict,
)
from qbit_core.features.shared_files import (
    FreedEstimate,
    estimate_freed_bytes,
)
from qbit_core.features.stats import collect_torrent_stats
from qbit_core.features.status import collect_status_snapshot
from qbit_core.features.torrents import (
    build_torrent_filter,
    list_torrent_snapshots,
    select_torrents,
)
from qbit_core.features.trackers import shown_name
from qbit_core.shared.selection import (
    Selection,
    SelectionRequest,
    TorrentFilter,
    parse_selector_ranges,
)
from qbit_core.shared.sorting import (
    SortDirection,
    TorrentSortField,
    parse_torrent_sort_field,
    sort_torrent_snapshots,
)
from qbit_core.shared.torrent_states import TorrentSnapshot

# A hard server-side cap. `DEFAULT_LIMIT` is what an agent gets when it
# does not think about it; `MAX_LIMIT` is what it gets when it asks for
# five thousand. Neither is negotiable from the client side.
DEFAULT_LIMIT = 20
MAX_LIMIT = 50


@dataclass(frozen=True)
class Filters:
    """The filters `find_torrents`, `aggregate_stats` and `aggregate_peers`
    share.

    Each field is a parameter of the three tools. `None` does not restrict.
    """

    state_group: str | None = None
    category: str | None = None
    name_contains: str | None = None
    tag: str | None = None
    tracker: str | None = None
    ratio_min: str | float | None = None
    ratio_max: str | float | None = None
    size_min: str | None = None
    size_max: str | None = None
    older_than: str | None = None
    seeded_for: str | None = None
    wasted_min: str | None = None
    stalled: bool | None = None
    unregistered: bool | None = None


_RATIO_HINT = "a number of 0 or more, such as 1.5"
_SIZE_HINT = "a size such as '500MB' or '20GiB' (a bare 'G' is ambiguous)"
_DURATION_HINT = (
    "a duration such as '12h', '30d' or '47d 7h' (no months or years)"
)
# The textual bounds, and what each takes: a refusal never quotes the value.
_BOUND_HINTS = {
    "ratio_min": _RATIO_HINT,
    "ratio_max": _RATIO_HINT,
    "size_min": _SIZE_HINT,
    "size_max": _SIZE_HINT,
    "older_than": _DURATION_HINT,
    "seeded_for": _DURATION_HINT,
    "wasted_min": _SIZE_HINT,
}


def torrent_filter(**filters: Any) -> TorrentFilter:
    """Build the selection the shared filters ask for, or refuse it.

    Raises `ValueError` before any call, and `TypeError` for an unknown
    name: no filter is ever dropped.
    """
    asked = Filters(**filters)
    bounds: dict[str, str] = {}
    now = datetime.now(tz=UTC)
    for name, hint in _BOUND_HINTS.items():
        value = getattr(asked, name)
        if value is None:
            continue
        bounds[name] = str(value)
        try:
            parse_selector_ranges(**{name: bounds[name]}, now=now)
        except (ValueError, OverflowError):
            raise ValueError(f"Invalid {name}: give {hint}.") from None
    return build_torrent_filter(
        categories=_one(asked.category),
        tags_any=_one(asked.tag),
        name_contains=_one(asked.name_contains),
        states=_one(asked.state_group),
        trackers=_one(asked.tracker),
        unregistered=bool(asked.unregistered),
        stalled=bool(asked.stalled),
        **parse_selector_ranges(**bounds, now=now),
    )


def _one(value: str | None) -> tuple[str, ...]:
    # An empty text stays a value, which the builder refuses.
    return () if value is None else (value,)


def sort_field(sort: str | None, descending: bool) -> TorrentSortField | None:
    """The field `find_torrents` sorts by, or a `ValueError`."""
    if sort is None:
        if descending:
            raise ValueError("descending takes a sort: name the field.")
        return None
    return parse_torrent_sort_field(sort)


def _unknown_values(
    unknown: tuple[tuple[str, int], ...],
) -> dict[str, dict[str, int]]:
    """The field that says what a bound left out, when it left something."""
    return {"unknown_values": dict(unknown)} if unknown else {}


def _bounded(limit: int | None) -> int:
    if limit is None:
        return DEFAULT_LIMIT
    return max(1, min(limit, MAX_LIMIT))


def _brief(snapshot: TorrentSnapshot) -> dict[str, Any]:
    """The fields a next drill-down step is chosen from, and no more."""
    return {
        "hash": snapshot.hash,
        "name": shown_name(snapshot.name),
        "category": shown_name(snapshot.category),
        "state": snapshot.state,
        "state_group": snapshot.state_group,
        "progress": snapshot.progress,
        "ratio": snapshot.ratio,
    }


# The sort fields a brief row does not already show.
_SORT_COLUMNS = {
    TorrentSortField.DOWN: "download_rate",
    TorrentSortField.UP: "upload_rate",
    TorrentSortField.SEEDS: "swarm_seeds",
    TorrentSortField.SIZE: "size",
    TorrentSortField.ADDED_ON: "added_at",
    TorrentSortField.SEEDING_TIME: "seeding_time",
    TorrentSortField.WASTED: "wasted",
}


def _row(
    snapshot: TorrentSnapshot,
    order: TorrentSortField | None,
    freed: FreedEstimate | None,
) -> dict[str, Any]:
    """A brief row, plus the figure it was sorted by."""
    row = _brief(snapshot)
    if freed is not None:
        key = snapshot.hash.lower()
        row["freed"] = freed.freed.get(key)
        if key in freed.at_least:
            row["freed_is_minimum"] = True
    elif order is not None and (column := _SORT_COLUMNS.get(order)):
        value = getattr(snapshot, column)
        row[column] = (
            _isoformat(value) if order is TorrentSortField.ADDED_ON else value
        )
    return row


def library_summary(client: Any) -> dict[str, Any]:
    """Counts and health for the whole library, in a fixed-size answer.

    Fixed-size is the point: this is the one tool that reads everything,
    so it must never grow with the library. It reuses
    `collect_status_snapshot`, which already carries the alert
    vocabulary and the health verdict the CLI shows.
    """
    snapshot = collect_status_snapshot(client)
    by_state = asdict(snapshot.counts)
    total = by_state.pop("total")
    # This tool answers `errored` before `checking`.
    for name in ("checking", "unknown"):
        by_state[name] = by_state.pop(name)
    return {
        "torrents": total,
        "by_state": by_state,
        "health": str(snapshot.health),
        "alerts": [
            {
                "code": alert.code,
                "severity": str(alert.severity),
                "count": alert.count,
            }
            for alert in snapshot.alerts
        ],
    }


@lru_cache(maxsize=1)
def _found(
    client: Any,
    filters: Filters,
    order: TorrentSortField | None,
    descending: bool,
    minute: int,
) -> tuple[Selection, FreedEstimate | None]:
    """All that `find_torrents` pages through, in order. Kept until the next
    list, for the pages asked in the same `minute`."""
    selection, _ = select_torrents(client, torrent_filter(**vars(filters)))
    freed = None
    if order is TorrentSortField.FREED:
        freed = estimate_freed_bytes(client)
    if order is not None:
        matched = sort_torrent_snapshots(
            selection.matched,
            order,
            SortDirection.DESCENDING if descending else SortDirection.ASCENDING,
            freed=None if freed is None else freed.freed,
        )
        selection = replace(selection, matched=matched)
    return selection, freed


def find_torrents(
    client: Any,
    *,
    sort: str | None = None,
    descending: bool = False,
    limit: int | None = None,
    offset: int = 0,
    **filters: Any,
) -> dict[str, Any]:
    """Find torrents, bounded, with just enough to pick one.

    `filters` are the `Filters` fields. The other CLI filters (exclusions,
    save path, tracker health, progress and the rest) stay out: a model
    reads the schema at all times, and these cover what a library holds
    and what it shares back.

    `matched` counts before truncation, so the agent can tell a slice
    from a whole answer -- the same contract `torrents search` has.

    `offset` makes the cap a page size rather than a dead end. Telling a
    caller that 69 matched and then refusing to show 19 of them is half
    an answer; paging keeps every result reachable while each response
    stays bounded. The doctrine holds -- depth is paid in calls, never
    in context.

    Filters go through `torrent_filter` and `select_torrents`, the same
    engine `aggregate_stats` and every CLI selector use, so a first page
    can never diverge from their answer on the same arguments.

    A first page always reads the library. The next ones, in any order, come
    from what it read, for a minute at most.
    """
    order = sort_field(sort, descending)
    bound = _bounded(limit)
    start = max(0, offset)
    if not start:
        _found.cache_clear()
    minute = int(time.monotonic() // 60)
    selection, freed = _found(
        client, Filters(**filters), order, descending, minute
    )
    snapshots = selection.matched
    shown = snapshots[start : start + bound]
    next_offset = start + len(shown)
    if not start and next_offset >= len(snapshots):
        _found.cache_clear()
    return {
        "matched": len(snapshots),
        "returned": len(shown),
        "offset": start,
        # `null` when the collection is exhausted, so an agent knows it
        # has seen everything rather than guessing from a count.
        "next_offset": next_offset if next_offset < len(snapshots) else None,
        "limit": bound,
        **_unknown_values(selection.unknown_figures),
        "torrents": [_row(snapshot, order, freed) for snapshot in shown],
    }


def _request(filters: dict[str, Any]) -> SelectionRequest:
    """The selection a total is taken over: the whole library without a
    filter.
    """
    selector = torrent_filter(**filters)
    # `select_all` means "no filter at all" in the domain, and refuses to
    # combine with one -- so the request carries either the filter or the
    # flag, never both.
    return (
        SelectionRequest(filters=selector)
        if not selector.is_empty
        else SelectionRequest(select_all=True, filters=selector)
    )


def aggregate_peers(
    client: Any,
    *,
    by: str = PeerGrouping.country,
    limit: int | None = None,
    **filters: Any,
) -> dict[str, Any]:
    """The peers of a selection, counted by country, client or source.

    The same report as `qbit-ops peers`, with the groups capped. `filters`
    are the `Filters` fields.
    """
    report = collect_peer_breakdown(client, _request(filters), PeerGrouping(by))
    answer = peer_breakdown_to_dict(report)
    del answer["schema_version"], answer["generated_at"]
    bound = _bounded(limit)
    groups = answer["groups"]
    return {
        **answer,
        "groups": groups[:bound],
        "groups_total": len(groups),
        "limit": bound,
    }


def aggregate_stats(client: Any, **filters: Any) -> dict[str, Any]:
    """Totals over a selection: sizes, transfer, ratio, seeding time.

    Exists so a model never adds bytes by hand. Arithmetic across four
    `uploaded` fields is arithmetic a model will eventually get wrong in
    silence, and nothing downstream would catch it.

    Reuses `collect_torrent_stats`, which is already bounded and already
    computes the aggregate ratio the CLI reports -- so this surface and
    `torrents stats` can never disagree. Fixed size whatever the
    selection. `filters` are the `Filters` fields.
    """
    report = collect_torrent_stats(client, _request(filters))
    library = report.library
    return {
        "torrents": library.torrents,
        "scanned": library.scanned,
        "total_size_bytes": library.total_size_bytes,
        "downloaded_bytes": library.downloaded_bytes,
        "uploaded_bytes": library.uploaded_bytes,
        "aggregate_ratio": library.aggregate_ratio,
        "seeding_time_total_seconds": library.seeding_time_total_seconds,
        "seeding_time_median_seconds": library.seeding_time_median_seconds,
        **_unknown_values(report.unknown_figures),
    }


def _full(snapshot: TorrentSnapshot) -> dict[str, Any]:
    """The `TorrentSnapshot` fields an agent gets, once it has narrowed to
    a single torrent -- `tags` included, the same membership list the
    model itself carries it for: a caller that already holds this
    projection never needs a second call just to read it. What it
    withholds is declared in `tests/test_torrent_snapshot_projection.py`.
    """
    return {
        "hash": snapshot.hash,
        "name": shown_name(snapshot.name),
        "category": shown_name(snapshot.category),
        "state": snapshot.state,
        "state_group": snapshot.state_group,
        "size": snapshot.size,
        "progress": snapshot.progress,
        "ratio": snapshot.ratio,
        "download_rate": snapshot.download_rate,
        "upload_rate": snapshot.upload_rate,
        "download_limit": snapshot.download_limit,
        "upload_limit": snapshot.upload_limit,
        "tags": [shown_name(tag) for tag in snapshot.tags],
        "downloaded": snapshot.downloaded,
        "uploaded": snapshot.uploaded,
        "seeding_time": snapshot.seeding_time,
        "added_at": _isoformat(snapshot.added_at),
        "completed_at": _isoformat(snapshot.completed_at),
        "last_activity_at": _isoformat(snapshot.last_activity_at),
    }


def inspect_torrent(client: Any, torrent_hash: str) -> dict[str, Any] | None:
    """The full projection of one explicitly chosen torrent.

    Unbounded on purpose: one torrent is a bounded answer. This is where
    the wide projection belongs -- see `_full` -- after an agent has
    narrowed to a single item, not before.

    Asks upstream for that hash alone. Fetching the whole library to
    find one torrent kept the *output* bounded while leaving the *input*
    unbounded -- invisible to the model, and very real for the instance.
    """
    wanted = torrent_hash.strip().lower()
    for snapshot in list_torrent_snapshots(client, hashes=[wanted]):
        if snapshot.hash.lower() == wanted:
            return _full(snapshot)
    return None


def explain(client: Any, torrent_hash: str) -> dict[str, Any] | None:
    """Why one torrent is in its current state."""
    report = explain_torrent_by_hash(client, torrent_hash, with_paths=False)
    if report is None:
        return None
    report = shown_report(report)
    return {
        "target": report.target_identity,
        "severity": str(report.overall_severity),
        "summary": report.summary,
        "findings": [
            {
                "code": finding.code,
                "severity": str(finding.severity),
                "title": finding.title,
                "explanation": finding.explanation,
                # `limitations` is the field that stops an agent stating
                # a conclusion more firmly than the engine did: without
                # it the verdict looks unqualified -- on a product whose
                # promise is evidence, never a guess.
                "evidence": [
                    {
                        "code": item.code,
                        "label": item.label,
                        "value": item.value,
                        "source": str(item.source),
                    }
                    for item in finding.evidence
                ],
                "limitations": list(finding.limitations),
                "next_commands": _next_tool_calls(finding.next_steps),
            }
            for finding in report.findings
        ],
    }


def _next_tool_calls(steps: tuple[NextStep, ...]) -> list[str]:
    """The next steps a client of these read-only tools can take.

    Only the inspection has a tool: a step with none is left out rather
    than worded as a command the client cannot run.
    """
    return [
        f'inspect_torrent(torrent_hash="{step.target}")'
        for step in steps
        if step.action is NextAction.INSPECT_TORRENT
    ]


def _isoformat(value: Any) -> str | None:
    return value.isoformat() if value is not None else None
