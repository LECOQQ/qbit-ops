"""Classify raw qBittorrent torrent states; expose `TorrentSnapshot`, the
qbittorrent-api-independent torrent model built from that classification.

A shared module, so that `features` modules need not import each other to
read it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Literal

from qbit_core.qbit.fields import (
    UNSET_NUMERIC,
    UNSET_TIMESTAMP,
    get_field_as_float,
    get_field_as_int,
    get_field_as_string,
    get_field_as_tag_list,
    get_optional_bool,
    get_optional_field,
    get_optional_int,
)

__all__ = [
    "TorrentSnapshot",
    "TorrentVerdict",
    "build_torrent_snapshot",
    "classify_torrent_state",
    "describe_torrent_state_label",
    "is_stopped_state",
    "judge_torrent",
    "lacks_a_seed",
]

TorrentStateGroup = Literal[
    "downloading",
    "seeding",
    "stalled",
    "checking",
    "errored",
    "stopped",
    "unknown",
]

# States that are unambiguous regardless of qBittorrent 4 vs 5 naming.
_ERRORED_STATES = {"error", "missingFiles"}
_CHECKING_STATES = {
    "checkingDL",
    "checkingUP",
    "checkingResumeData",
    "allocating",
    "moving",
}
_STALLED_STATES = {"stalledDL", "stalledUP"}
_SEEDING_ACTIVE_STATES = {"uploading", "forcedUP", "queuedUP"}
_DOWNLOADING_ACTIVE_STATES = {
    "downloading",
    "metaDL",
    "forcedMetaDL",
    "forcedDL",
    "queuedDL",
}


def is_stopped_state(state: str) -> bool:
    """Return whether qBittorrent reports a torrent as stopped.

    qBittorrent 5 renamed pause/resume to stop/start, and its states
    from `pausedDL`/`pausedUP` to `stoppedDL`/`stoppedUP`; both prefixes
    must be treated as "stopped" to behave correctly on either version.
    """
    normalized_state = state.casefold()
    return normalized_state.startswith("paused") or normalized_state.startswith(
        "stopped"
    )


def is_completed_torrent(torrent: Any) -> bool:
    """Return whether qBittorrent reports a torrent as completed."""
    return get_field_as_float(torrent, "progress") >= 1.0


def classify_torrent_state(
    state: str, download_rate: int | None = None
) -> TorrentStateGroup:
    """Classify a raw qBittorrent torrent state into a status group.

    A stopped torrent is `stopped`, never `seeding` or `downloading`. A
    forced download is `stalled` when `download_rate` is 0: qBittorrent
    never lists a forced torrent as stalled.
    Handles the qBittorrent 4 (`paused*`) vs 5 (`stopped*`) naming split
    by reusing `is_stopped_state` instead of re-deriving that rule.
    """
    if state in _ERRORED_STATES:
        return "errored"
    if state in _CHECKING_STATES:
        return "checking"
    if state in _STALLED_STATES or (state == "forcedDL" and download_rate == 0):
        return "stalled"
    if state in _SEEDING_ACTIVE_STATES:
        return "seeding"
    if state in _DOWNLOADING_ACTIVE_STATES:
        return "downloading"

    if is_stopped_state(state) and state.endswith(("UP", "DL")):
        return "stopped"

    return "unknown"


def classify_torrent_direction(
    state: str, download_rate: int | None = None
) -> TorrentStateGroup:
    """`classify_torrent_state`, with a stopped torrent under the
    direction it was going: what the status counters and
    `--exclude-state` read."""
    group = classify_torrent_state(state, download_rate)
    if group != "stopped":
        return group
    return "seeding" if state.endswith("UP") else "downloading"


def get_torrent_state_group(torrent: Any) -> TorrentStateGroup:
    """Read a torrent's raw `state` field and classify it in one step."""
    return classify_torrent_state(get_field_as_string(torrent, "state"))


def is_errored_state(state: str) -> bool:
    return state in _ERRORED_STATES


def is_checking_state(state: str) -> bool:
    return state in _CHECKING_STATES


def is_actively_downloading_state(state: str) -> bool:
    """True for a downloading state, queued ones included; never for a
    stopped or stalled one."""
    return state in _DOWNLOADING_ACTIVE_STATES


def is_actively_uploading_state(state: str) -> bool:
    """See `is_actively_downloading_state`; same narrowing for uploads."""
    return state in _SEEDING_ACTIVE_STATES


@dataclass(frozen=True)
class TorrentSnapshot:
    """Stable, qbittorrent-api-independent representation of one torrent.

    `category` is the raw value (`""` when uncategorized); the
    `(uncategorized)` display label is applied at render time by
    `qbit_core.shared.selection.format_category_label`, never stored here.

    The canonical representation of a torrent's individual measures: any
    consumer -- an aggregate report, tomorrow a policy engine -- reads
    them here rather than off a raw API object, so two callers can never
    disagree about the same torrent. `ratio` is qBittorrent's own value,
    never derived from `downloaded`/`uploaded`, so a rule built on it
    always designates the same torrents as the ratio filters.

    `download_limit`/`upload_limit` are the torrent's own rate caps in
    bytes per second, and are plain `int` rather than optional: `0` is
    qBittorrent's encoding for "no limit", a real value rather than a
    missing one, so there is no unknown to distinguish here.

    `tags` is the raw membership list, so a caller that already holds a
    snapshot (a bulk-action plan, a periodic refresh) never needs a
    second `torrents_info()` just to read it.

    An optional measure is `None` when qBittorrent reported nothing
    usable -- absent, null, or one of its "unset" markers (see
    `qbit_core.qbit.fields.UNSET_NUMERIC`/`UNSET_TIMESTAMP`). Never `0`
    and never the epoch: `0` is a legitimate byte count or duration, so
    the unknown needs a value of its own -- and a marker read as a
    number would not merely inflate an aggregate, it would *subtract*
    from one.

    The fields from `content_path` on are also `None` when empty or sent
    with an unexpected type. Markers that carry a meaning are kept:

    - `queue_position`: `0` or less means outside the queue.
    - `ratio_limit`, `*_time_limit_minutes`: the torrent's own setting,
      `-2` for the global one, `-1` for no limit.
    - `max_*`: the limit qBittorrent reports in force, `-1` for none.
    - `never_seen_complete`: `True` when qBittorrent reports a date of
      `0` or less; `seen_complete_at` is then `None`.

    A swarm count of `0` does not prove an empty swarm: qBittorrent falls
    back on the peers it knows when no tracker gave a figure.

    `content_path`, `save_path` and `download_path` (the folder of an
    unfinished torrent, when it has one of its own) are third-party text,
    kept out of `repr`.
    """

    hash: str
    name: str
    category: str
    state: str
    state_group: TorrentStateGroup
    size: int
    progress: float
    ratio: float
    download_rate: int
    upload_rate: int
    download_limit: int
    upload_limit: int
    tags: tuple[str, ...]
    downloaded: int | None
    uploaded: int | None
    seeding_time: int | None
    added_at: datetime | None
    completed_at: datetime | None
    last_activity_at: datetime | None
    content_path: str | None = field(default=None, repr=False)
    save_path: str | None = field(default=None, repr=False)
    download_path: str | None = field(default=None, repr=False)
    auto_tmm: bool | None = None
    has_metadata: bool | None = None
    connected_seeds: int | None = None
    connected_leechers: int | None = None
    swarm_seeds: int | None = None
    swarm_leechers: int | None = None
    queue_position: int | None = None
    seen_complete_at: datetime | None = None
    never_seen_complete: bool | None = None
    ratio_limit: float | None = None
    seeding_time_limit_minutes: int | None = None
    inactive_seeding_time_limit_minutes: int | None = None
    max_ratio: float | None = None
    max_seeding_time_minutes: int | None = None
    max_inactive_seeding_time_minutes: int | None = None
    availability: float | None = None
    wasted: int | None = None

    @property
    def is_paused(self) -> bool:
        return is_stopped_state(self.state)

    @property
    def is_active(self) -> bool:
        """Matches the CLI's `torrents list --active` semantics."""
        return not self.is_paused

    @property
    def is_downloading(self) -> bool:
        return is_actively_downloading_state(self.state)

    @property
    def is_uploading(self) -> bool:
        return is_actively_uploading_state(self.state)

    @property
    def is_checking(self) -> bool:
        return is_checking_state(self.state)

    @property
    def has_error(self) -> bool:
        return is_errored_state(self.state)


def _text(torrent: Any, field_name: str) -> str | None:
    value = get_optional_field(torrent, field_name)
    return value if isinstance(value, str) and value else None


def _integer(torrent: Any, field_name: str) -> int | None:
    value = get_optional_field(torrent, field_name)
    # `type`, not `isinstance`: a boolean is not a number here.
    if type(value) is int and -(2**63) <= value < 2**63:
        return value
    return None


def _count(torrent: Any, field_name: str) -> int | None:
    value = _integer(torrent, field_name)
    return None if value is None or value < 0 else value


def listed_seed_count(torrent: Any) -> int | None:
    """Read `num_complete` as listed, seeders seen among peers included."""
    return _count(torrent, "num_complete")


def swarm_seed_count(torrent: Any) -> int | None:
    """Read the listed seeder count, or `None` when no tracker is configured.

    The list never sends `-1`: without a tracker report, `num_complete`
    holds the seeders seen among peers, often 0. A seeder bound confirms
    the report from the torrent's trackers.
    """
    if _integer(torrent, "trackers_count") == 0:
        return None
    return listed_seed_count(torrent)


def wasted_byte_count(torrent: Any) -> int | None:
    """Read `total_wasted`, listed from qBittorrent 5.2, or `None`."""
    return _count(torrent, "total_wasted")


def _ratio(torrent: Any, field_name: str) -> float | None:
    value: Any = get_optional_field(torrent, field_name)
    # The bounds also refuse NaN, the infinities and oversized integers.
    if type(value) in (int, float) and -(2**63) <= value < 2**63:
        return float(value)
    return None


def _availability(torrent: Any) -> float | None:
    """Copies of the file among the connected peers, this client included;
    qBittorrent sends a negative value when it does not track them."""
    value = _ratio(torrent, "availability")
    return None if value is None or value < 0 else value


def _seen_complete(torrent: Any) -> tuple[datetime | None, bool | None]:
    """`(seen_complete_at, never_seen_complete)`."""
    seconds = _integer(torrent, "seen_complete")
    if seconds is None:
        return None, None
    if seconds <= 0:
        return None, True
    moment = timestamp_field(torrent, "seen_complete")
    return moment, None if moment is None else False


def build_torrent_snapshot(torrent: Any) -> TorrentSnapshot:
    state = get_field_as_string(torrent, "state")
    download_rate = get_field_as_int(torrent, "dlspeed")
    seen_complete_at, never_seen_complete = _seen_complete(torrent)
    return TorrentSnapshot(
        hash=get_field_as_string(torrent, "hash"),
        name=get_field_as_string(torrent, "name"),
        category=get_field_as_string(torrent, "category"),
        state=state,
        state_group=classify_torrent_state(state, download_rate),
        size=get_field_as_int(torrent, "size"),
        progress=get_field_as_float(torrent, "progress"),
        ratio=get_field_as_float(torrent, "ratio"),
        download_rate=download_rate,
        upload_rate=get_field_as_int(torrent, "upspeed"),
        download_limit=get_field_as_int(torrent, "dl_limit"),
        upload_limit=get_field_as_int(torrent, "up_limit"),
        tags=tuple(get_field_as_tag_list(torrent)),
        downloaded=get_optional_int(
            torrent, "downloaded", sentinels=UNSET_NUMERIC
        ),
        uploaded=get_optional_int(torrent, "uploaded", sentinels=UNSET_NUMERIC),
        seeding_time=get_optional_int(
            torrent, "seeding_time", sentinels=UNSET_NUMERIC
        ),
        added_at=timestamp_field(torrent, "added_on"),
        completed_at=timestamp_field(torrent, "completion_on"),
        last_activity_at=timestamp_field(torrent, "last_activity"),
        content_path=_text(torrent, "content_path"),
        save_path=_text(torrent, "save_path"),
        download_path=_text(torrent, "download_path"),
        auto_tmm=get_optional_bool(torrent, "auto_tmm"),
        has_metadata=get_optional_bool(torrent, "has_metadata"),
        connected_seeds=_count(torrent, "num_seeds"),
        connected_leechers=_count(torrent, "num_leechs"),
        swarm_seeds=swarm_seed_count(torrent),
        swarm_leechers=_count(torrent, "num_incomplete"),
        queue_position=_integer(torrent, "priority"),
        seen_complete_at=seen_complete_at,
        never_seen_complete=never_seen_complete,
        ratio_limit=_ratio(torrent, "ratio_limit"),
        seeding_time_limit_minutes=_integer(torrent, "seeding_time_limit"),
        inactive_seeding_time_limit_minutes=_integer(
            torrent, "inactive_seeding_time_limit"
        ),
        max_ratio=_ratio(torrent, "max_ratio"),
        max_seeding_time_minutes=_integer(torrent, "max_seeding_time"),
        max_inactive_seeding_time_minutes=_integer(
            torrent, "max_inactive_seeding_time"
        ),
        availability=_availability(torrent),
        wasted=wasted_byte_count(torrent),
    )


class TorrentVerdict(Enum):
    """How a torrent is doing: the code `explain` gives it, and how much it
    matters."""

    ERROR = ("TORRENT_ERROR_STATE", "critical")
    CHECKING = ("TORRENT_CHECKING", "info")
    STOPPED = ("TORRENT_STOPPED", "info")
    UNKNOWN = ("TORRENT_UNKNOWN_STATE", "unknown")
    QUEUED = ("TORRENT_QUEUED", "info")
    UNREGISTERED = ("TORRENT_UNREGISTERED", "warning")
    FETCHING_METADATA = ("TORRENT_FETCHING_METADATA", "info")
    STALLED = ("TORRENT_STALLED_DL", "warning")
    DOWNLOADING = ("TORRENT_HEALTHY_DOWNLOADING", "info")
    #: Of a seed only: a download shows by itself whether it moves.
    TRACKERS_FAILING = ("TORRENT_TRACKERS_FAILING", "warning")
    #: Whole, and nobody asks for it: not a problem.
    IDLE = ("TORRENT_STALLED_UP", "info")
    SEEDING = ("TORRENT_HEALTHY_SEEDING", "info")

    def __init__(
        self,
        code: str,
        severity: Literal["info", "warning", "critical", "unknown"],
    ) -> None:
        self.code = code
        self.severity = severity

    @property
    def needs_a_look(self) -> bool:
        return self.severity != "info"


def judge_torrent(
    torrent: TorrentSnapshot,
    *,
    failing: bool = False,
    unregistered: bool = False,
) -> TorrentVerdict:
    """The one answer to how `torrent` is doing: the first rule that holds.

    `failing` says that every tracker it uses fails, `unregistered` that they
    all answer that it is not registered. Neither hides an error of the
    torrent itself, nor says anything of one that does not announce.
    """
    state, group = torrent.state, torrent.state_group
    if group == "errored":
        return TorrentVerdict.ERROR
    if group == "checking":
        return TorrentVerdict.CHECKING
    if group == "stopped":
        return TorrentVerdict.STOPPED
    if group == "unknown":
        return TorrentVerdict.UNKNOWN
    if state in ("queuedDL", "queuedUP"):
        return TorrentVerdict.QUEUED
    if unregistered:
        return TorrentVerdict.UNREGISTERED
    if state in ("metaDL", "forcedMetaDL"):
        return TorrentVerdict.FETCHING_METADATA
    if group == "stalled" and state != "stalledUP":
        return TorrentVerdict.STALLED
    if group == "downloading":
        return TorrentVerdict.DOWNLOADING
    if failing:
        return TorrentVerdict.TRACKERS_FAILING
    return (
        TorrentVerdict.SEEDING if torrent.upload_rate else TorrentVerdict.IDLE
    )


def lacks_a_seed(
    torrent: TorrentSnapshot, *, heard: bool, connection_status: str | None
) -> bool:
    """Whether the peers it reaches lack a part of it, and none is a seed.

    An absent figure proves nothing: both seed counts must be reported as
    zero, by a client that is not cut off and that has heard a peer or a
    tracker. `heard` says that one of its trackers works.
    """
    return (
        torrent.availability is not None
        and torrent.availability < 1
        and torrent.connected_seeds == 0
        and torrent.swarm_seeds == 0
        and (heard or bool(torrent.connected_leechers))
        and (connection_status or "").lower() != "disconnected"
    )


def timestamp_field(torrent: Any, field_name: str) -> datetime | None:
    """Read one epoch-second field as an aware UTC instant, or `None`.

    The one reading the model and the date filters share, so a moment the
    model reports is exactly a moment a bounded filter can match.
    """
    seconds = get_optional_int(torrent, field_name, sentinels=UNSET_TIMESTAMP)
    if seconds is None:
        return None
    try:
        return datetime.fromtimestamp(seconds, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


_STATE_LABELS: dict[TorrentStateGroup, str] = {
    "downloading": "Downloading",
    "seeding": "Seeding",
    "stalled": "Stalled",
    "checking": "Checking",
    "errored": "Error",
    "stopped": "Stopped",
    "unknown": "Unknown",
}


def describe_torrent_state_label(state: str) -> str:
    """Classify a raw qBittorrent state into one human-readable label.

    Checks `is_stopped_state` first, so a stopped state with no known
    direction still reads as stopped, then `classify_torrent_state` for
    every other group. The one classifier both a table cell and the
    local sort engine (`qbit_core.shared.sorting`) read, so the two can
    never disagree about the same torrent.
    """
    if is_stopped_state(state):
        return "Stopped"
    return _STATE_LABELS[classify_torrent_state(state)]
