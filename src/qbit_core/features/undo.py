"""Describe what a change altered, and plan how to put it back.

A record holds, per torrent, each value before and after the change.
Undoing swaps the two, only where the current value is still `after`.
A tracker URL is recorded only in the bare form that cannot carry a
passkey (see `is_recordable_tracker`).
"""

import ipaddress
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol

from qbit_core.features.trackers import sanitize_tracker_text
from qbit_core.qbit.client import failure_text
from qbit_core.qbit.fields import get_active_tracker_urls, get_field
from qbit_core.qbit.protocols import (
    QbitForceStartMutator,
    QbitTorrentMutator,
    QbitTrackerMutator,
)
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.torrent_states import (
    build_torrent_snapshot,
    is_stopped_state,
)

__all__ = [
    "VALUE_KINDS",
    "ChangeRecord",
    "LeftUnchanged",
    "RecordedTorrent",
    "UndoPlan",
    "ValueChange",
    "apply_undo",
    "describe_change",
    "describe_undo",
    "foretold_notes",
    "forget_uncreated",
    "irreversible_reason",
    "is_recordable_text",
    "is_recordable_tracker",
    "keep_applied",
    "plan_undo",
    "shown_name",
    "with_outcome",
]

ValueKind = Literal[
    "run",
    "category",
    "tag",
    "download_limit",
    "upload_limit",
    "tracker",
    "present",
]
VALUE_KINDS: tuple[ValueKind, ...] = (
    "run",
    "category",
    "tag",
    "download_limit",
    "upload_limit",
    "tracker",
    "present",
)

_IRREVERSIBLE: dict[MutationOperation, str] = {
    MutationOperation.TORRENTS_DELETE: "A deletion can't be undone.",
    MutationOperation.TORRENTS_ADD: "Adding torrents can't be undone.",
    MutationOperation.TORRENTS_IMPORT: "An import can't be undone.",
    MutationOperation.TRACKERS_REPLACE_PASSKEY: (
        "A passkey rotation can't be undone."
    ),
    MutationOperation.UNDO: "An undo can't be undone.",
}
_CATEGORY_STAYS = "The category the change creates stays."

# The only tracker URL written to disk: no userinfo, no query, no
# fragment and no path but the announce one, so no room for a passkey.
_BARE_ANNOUNCE = re.compile(
    r"(?:https?|udp|wss?)://"
    r"(?P<host>\[[0-9a-fA-F:.]+\]|[A-Za-z0-9._-]+)"
    r"(?::[0-9]{1,5})?"
    r"(?:/|/announce|/announce\.php)?"
)


@dataclass(frozen=True)
class ValueChange:
    """One value of one torrent, before and after a change.

    `key` is the tag of a `"tag"` change and the URL of a `"tracker"`
    one; `tier` is that tracker's tier, and `into` the URL it was
    rewritten to, when the change edited it in place.
    """

    kind: ValueKind
    before: str | int | bool
    after: str | int | bool
    key: str = field(default="", repr=False)
    tier: int = 0
    into: str = field(default="", repr=False)


@dataclass(frozen=True)
class RecordedTorrent:
    hash: str
    name: str
    changes: tuple[ValueChange, ...] = ()


@dataclass(frozen=True)
class ChangeRecord:
    """What one mutation changed.

    `count` is the number of torrents, which `torrents` may not list (an
    addition by URL has no hash yet). `kept` says what undoing will not
    bring back.

    For a removal, `files` is `"deleted"` or `"kept"`, `freed_bytes` the
    size the preview said it frees and `shared` how many torrents keep
    files others use. For an import, `size_bytes` is the size of its
    torrents and `stopped` says they were added stopped. Each is `""`,
    `None`, `0` or `False` when nothing says.
    """

    action: str
    torrents: tuple[RecordedTorrent, ...]
    count: int
    kept: tuple[str, ...] = ()
    files: str = ""
    freed_bytes: int | None = None
    shared: int = 0
    size_bytes: int | None = None
    stopped: bool = False


@dataclass(frozen=True)
class LeftUnchanged:
    """A value that undoing leaves alone, and why."""

    hash: str
    name: str
    reason: str


@dataclass(frozen=True)
class UndoPlan:
    """What undoing a record would do, frozen at preview.

    `changes` holds only the torrents with something to restore, each
    value as current (`before`) and restored (`after`). `left` changed
    since the change, `gone` are no longer there, `already` counts the
    values that are back without help.
    """

    changes: tuple[RecordedTorrent, ...]
    left: tuple[LeftUnchanged, ...] = ()
    gone: tuple[RecordedTorrent, ...] = ()
    already: int = 0
    scanned: int = 0


class QbitUndoClient(
    QbitTorrentMutator, QbitForceStartMutator, QbitTrackerMutator, Protocol
):
    """Everything restoring a value may call."""


def is_recordable_tracker(url: str) -> bool:
    """Say whether `url` may be written to disk.

    Anything but the bare announce form is refused, and so is a host
    with a label that could be a key.
    """
    match = _BARE_ANNOUNCE.fullmatch(url)
    if match is None:
        return False
    host = match["host"]
    if host.startswith("["):
        try:
            ipaddress.IPv6Address(host[1:-1])
        except ValueError:
            return False
        return True
    for label in host.split("."):
        word = label.replace("-", "").replace("_", "")
        mixed = any(map(str.isdigit, word)) and any(map(str.isalpha, word))
        if len(word) >= 24 or (mixed and len(word) >= 12):
            return False
    return True


def is_recordable_text(text: str) -> bool:
    """Whether `text` reads as neither an address nor a secret."""
    return sanitize_tracker_text(text) == text.strip()


def shown_name(name: str) -> str:
    """A torrent name as the journal holds and shows it."""
    return name if is_recordable_text(name) else "<redacted>"


def irreversible_reason(operation: MutationOperation) -> str | None:
    return _IRREVERSIBLE.get(operation)


def foretold_notes(operation: MutationOperation, plan: Any) -> tuple[str, ...]:
    """What a preview has to warn about before anything is applied: a
    deletion, or a tracker URL that will not be recorded.

    Reads the plan only, never qBittorrent.
    """
    if operation is MutationOperation.TORRENTS_DELETE:
        return (_IRREVERSIBLE[operation],)
    urls: list[str] = []
    halved = 0
    match operation:
        case MutationOperation.TRACKERS_ADD_IF_PRESENT:
            urls = [plan.target_tracker] if plan.changes else []
        case MutationOperation.TRACKERS_REMOVE:
            urls = [url for change in plan.changes for url in change.urls]
        case MutationOperation.TRACKERS_REPLACE:
            for change in plan.changes:
                if _replacement(plan, change) is None:
                    halved += 1
                elif change.replace_url is None:
                    urls.extend(change.remove_urls)
        case MutationOperation.BACKUP_RESTORE:
            urls = [
                url
                for change in plan.tracker_changes
                for url in change.added_trackers
            ]
        case _:
            return ()
    notes: list[str] = []
    if halved:
        notes.append(
            f"{halved} torrent(s): a tracker URL of the replacement may hold "
            "a passkey, so it is not recorded and undo will leave their "
            "trackers as they are."
        )
    if not all(map(is_recordable_tracker, urls)):
        notes.append(
            "A tracker URL that may hold a passkey is not recorded: undo "
            "will not restore that change."
        )
    return tuple(notes)


def _replacement(plan: Any, change: Any) -> list[tuple[str, str]] | None:
    """The URLs a replacement takes off a torrent, each with the URL put in
    its place.

    `None` when the new tracker goes in and one of the URLs would not be
    written: half a record would bring the old one back and keep the new.
    """
    removed = [(url, "") for url in change.remove_urls]
    if change.replace_url is None:
        return removed
    urls = (change.replace_url, plan.target_tracker, *change.remove_urls)
    if not all(map(is_recordable_tracker, urls)):
        return None
    return [(change.replace_url, plan.target_tracker), *removed]


@dataclass(frozen=True)
class _Live:
    """A torrent's values as read now."""

    run: str
    category: str
    tags: frozenset[str]
    download_limit: int
    upload_limit: int
    # Comparison key to the URL as qBittorrent writes it, and its tier.
    trackers: dict[str, tuple[str, int]] = field(repr=False)
    name: str = ""


# Stands for a torrent not read yet, when a record is only foretold.
_UNREAD = _Live("stopped", "", frozenset(), 0, 0, {})


def _tracker_key(url: str) -> str:
    scheme, separator, rest = url.strip().partition("://")
    host, slash, path = rest.partition("/")
    return f"{scheme.lower()}{separator}{host.lower()}{slash}{path}"


def _read_trackers(client: Any, torrent_hash: str) -> dict[str, Any]:
    entries = list(client.torrents_trackers(torrent_hash))
    tiers = {
        str(get_field(entry, "url", "")): get_field(entry, "tier", 0)
        for entry in entries
    }
    found: dict[str, tuple[str, int]] = {}
    for url in get_active_tracker_urls(entries):
        tier = tiers.get(url, 0)
        found[_tracker_key(url)] = (url, tier if isinstance(tier, int) else 0)
    return found


def _read(
    client: Any, hashes: Sequence[str], trackers_of: Iterable[str] = ()
) -> dict[str, _Live]:
    """Read `hashes` in one call, and the trackers of `trackers_of`."""
    if client is None:
        return dict.fromkeys(hashes, _UNREAD)
    # An empty list would read the whole library.
    if not hashes:
        return {}
    wanted = set(trackers_of)
    live: dict[str, _Live] = {}
    for torrent in client.torrents_info(torrent_hashes=list(hashes)):
        snapshot = build_torrent_snapshot(torrent)
        state = snapshot.state
        if is_stopped_state(state):
            run = "stopped"
        elif state.startswith("forced") or get_field(
            torrent, "force_start", False
        ):
            run = "forced"
        else:
            run = "running"
        live[snapshot.hash] = _Live(
            run=run,
            category=snapshot.category,
            tags=frozenset(snapshot.tags),
            download_limit=max(0, snapshot.download_limit),
            upload_limit=max(0, snapshot.upload_limit),
            trackers=(
                _read_trackers(client, snapshot.hash)
                if snapshot.hash in wanted
                else {}
            ),
            name=snapshot.name,
        )
    return live


def _current(live: _Live, change: ValueChange) -> str | int | bool:
    match change.kind:
        case "run":
            return live.run
        case "category":
            return live.category
        case "tag":
            return change.key in live.tags
        case "download_limit":
            return live.download_limit
        case "upload_limit":
            return live.upload_limit
        case "tracker":
            return _tracker_key(change.key) in live.trackers
        case "present":
            return True


class _Recorder:
    """Collects the values of a plan, leaving out what may be secret."""

    def __init__(self, *, unread: bool = False) -> None:
        self.torrents: dict[str, tuple[str, list[ValueChange]]] = {}
        self.unwritten_values = 0
        self.unread = unread

    def torrent(self, torrent_hash: str, name: str) -> list[ValueChange]:
        return self.torrents.setdefault(torrent_hash, (shown_name(name), []))[1]

    def add(self, torrent_hash: str, name: str, change: ValueChange) -> None:
        changes = self.torrent(torrent_hash, name)
        # An unread value cannot be said to stay as it is.
        if change.before == change.after and not self.unread:
            return
        if change.kind == "tracker":
            urls = (change.key, change.into or change.key)
            if not all(map(is_recordable_tracker, urls)):
                return
        elif not all(
            is_recordable_text(value)
            for value in (change.before, change.after, change.key)
            if isinstance(value, str)
        ):
            self.unwritten_values += 1
            return
        changes.append(change)

    def record(
        self, action: str, kept: tuple[str, ...], count: int | None = None
    ) -> ChangeRecord:
        torrents = tuple(
            RecordedTorrent(hash=key, name=name, changes=tuple(changes))
            for key, (name, changes) in self.torrents.items()
        )
        if self.unwritten_values:
            kept = (
                *kept,
                f"{self.unwritten_values} value(s) that look like an address "
                "or a secret are not recorded: undo will not restore them.",
            )
        return ChangeRecord(
            action=action,
            torrents=torrents,
            count=len(torrents) if count is None else count,
            kept=kept,
        )


def describe_change(
    client: Any, operation: MutationOperation, plan: Any
) -> ChangeRecord | None:
    """Read the values `plan` is about to alter. Call before applying it.

    `None` for a reannounce, which alters no value. A bulk action or a
    restore costs one `torrents_info` call for its torrents; a tracker
    removal or replacement adds one `torrents_trackers` call each; the
    rest reads nothing.

    A `client` of `None` reads nothing and foretells the record from the
    plan alone, to size it: the same torrents and keys, with stand-ins
    for the values in place.
    """
    action = operation.value
    reason = irreversible_reason(operation)
    notes = (reason,) if reason else foretold_notes(operation, plan)
    recorder = _Recorder(unread=client is None)
    match operation:
        case MutationOperation.TORRENTS_REANNOUNCE:
            return None
        case MutationOperation.UNDO:
            return describe_undo(plan)
        case MutationOperation.TORRENTS_DELETE:
            for change in plan.changes:
                recorder.add(
                    change.hash,
                    change.name,
                    ValueChange("present", True, False),
                )
        case MutationOperation.TORRENTS_ADD:
            return recorder.record(action, notes, count=len(plan.sources))
        case MutationOperation.TORRENTS_IMPORT:
            for candidate in plan.ready:
                recorder.torrent(
                    candidate.info_hash,
                    candidate.display_name or candidate.source_name,
                )
        case MutationOperation.TRACKERS_REPLACE_PASSKEY:
            for change in plan.changes:
                recorder.torrent(change.hash, change.name)
        case MutationOperation.TRACKERS_ADD_IF_PRESENT:
            for change in plan.changes:
                recorder.add(
                    change.hash,
                    change.name,
                    ValueChange(
                        "tracker", False, True, key=plan.target_tracker
                    ),
                )
        case (
            MutationOperation.TRACKERS_REMOVE
            | MutationOperation.TRACKERS_REPLACE
        ):
            _record_tracker_removals(client, operation, plan, recorder)
        case MutationOperation.BACKUP_RESTORE:
            _record_restore(client, plan, recorder)
        case _:
            _record_bulk_action(client, operation, plan, recorder)
    record = recorder.record(
        action, (*notes, *_creation_notes(operation, plan))
    )
    return with_outcome(record, plan)


def _creation_notes(operation: MutationOperation, plan: Any) -> tuple[str, ...]:
    """What the change creates, which `undo` leaves."""
    match operation:
        case MutationOperation.TORRENTS_CATEGORY_SET:
            if plan.category_needs_creation:
                return (_CATEGORY_STAYS,)
        case MutationOperation.BACKUP_RESTORE:
            if plan.categories_to_create or plan.rule_changes:
                return (
                    "Categories and download rules that the restore creates "
                    "stay.",
                )
    return ()


def _record_bulk_action(
    client: Any,
    operation: MutationOperation,
    plan: Any,
    recorder: _Recorder,
) -> None:
    live = _read(client, [change.hash for change in plan.changes])
    for change in plan.changes:
        recorder.torrent(change.hash, change.name)
        now = live.get(change.hash)
        if now is None:
            continue
        values: list[ValueChange] = []
        match operation:
            case MutationOperation.TORRENTS_PAUSE:
                values = [ValueChange("run", now.run, "stopped")]
            case (
                MutationOperation.TORRENTS_RESUME
                | MutationOperation.TORRENTS_START
            ):
                values = [ValueChange("run", now.run, "running")]
            case (
                MutationOperation.TORRENTS_CATEGORY_SET
                | MutationOperation.TORRENTS_CATEGORY_CLEAR
            ):
                target = plan.category or ""
                values = [ValueChange("category", now.category, target)]
            case (
                MutationOperation.TORRENTS_TAG_ADD
                | MutationOperation.TORRENTS_TAG_REMOVE
            ):
                added = operation is MutationOperation.TORRENTS_TAG_ADD
                values = [
                    ValueChange("tag", tag in now.tags, added, key=tag)
                    for tag in plan.tags
                ]
            case MutationOperation.TORRENTS_THROTTLE:
                if plan.download_limit is not None:
                    values.append(
                        ValueChange(
                            "download_limit",
                            now.download_limit,
                            plan.download_limit,
                        )
                    )
                if plan.upload_limit is not None:
                    values.append(
                        ValueChange(
                            "upload_limit",
                            now.upload_limit,
                            plan.upload_limit,
                        )
                    )
            case _:
                raise ValueError(f"no record for {operation.value!r}")
        for value in values:
            recorder.add(change.hash, change.name, value)


def _record_tracker_removals(
    client: Any,
    operation: MutationOperation,
    plan: Any,
    recorder: _Recorder,
) -> None:
    replacing = operation is MutationOperation.TRACKERS_REPLACE
    for change in plan.changes:
        recorder.torrent(change.hash, change.name)
        if replacing:
            removed = _replacement(plan, change)
        else:
            removed = [(url, "") for url in change.urls]
        if removed is None:
            continue
        now = {} if client is None else _read_trackers(client, change.hash)
        for url, into in removed:
            written, tier = now.get(_tracker_key(url), (url, 0))
            recorder.add(
                change.hash,
                change.name,
                ValueChange(
                    "tracker", True, False, key=written, tier=tier, into=into
                ),
            )


def _record_restore(client: Any, plan: Any, recorder: _Recorder) -> None:
    changes = (*plan.category_changes, *plan.tag_changes)
    live = _read(client, list({change.hash for change in changes}))
    for change in plan.category_changes:
        now = live.get(change.hash)
        if now is not None:
            recorder.add(
                change.hash,
                change.name,
                ValueChange("category", now.category, change.category),
            )
    for change in plan.tag_changes:
        now = live.get(change.hash)
        if now is not None:
            for tag in change.added_tags:
                recorder.add(
                    change.hash,
                    change.name,
                    ValueChange("tag", tag in now.tags, True, key=tag),
                )
    for change in plan.tracker_changes:
        for url in change.added_trackers:
            recorder.add(
                change.hash,
                change.name,
                ValueChange("tracker", False, True, key=url),
            )


def forget_uncreated(client: Any, record: ChangeRecord) -> ChangeRecord:
    """Drop the note of a category the change was to create and did not."""
    if _CATEGORY_STAYS not in record.kept:
        return record
    wanted = {
        value.after
        for torrent in record.torrents
        for value in torrent.changes
        if value.kind == "category"
    }
    if not wanted or wanted & set(client.torrents_categories()):
        return record
    kept = tuple(note for note in record.kept if note != _CATEGORY_STAYS)
    return replace(record, kept=kept)


def keep_applied(client: Any, record: ChangeRecord) -> ChangeRecord | None:
    """Keep what a failed or interrupted change did alter.

    Reads the torrents again. `None` when nothing changed. A torrent
    whose record holds no value cannot be checked, and is kept.
    """
    checked = [torrent for torrent in record.torrents if torrent.changes]
    live = _read(
        client,
        [torrent.hash for torrent in checked],
        _with_trackers(checked),
    )
    kept: list[RecordedTorrent] = []
    for torrent in record.torrents:
        if not torrent.changes:
            kept.append(torrent)
            continue
        now = live.get(torrent.hash)
        applied = tuple(
            change
            for change in torrent.changes
            if (
                now is None
                if change.kind == "present"
                else now is None or _current(now, change) != change.before
            )
        )
        if applied:
            kept.append(replace(torrent, changes=applied))
    if not kept and record.torrents:
        return None
    return replace(
        record,
        torrents=tuple(kept),
        count=len(kept) if record.torrents else record.count,
        # Said of the whole change, not of the part that went.
        files="",
        freed_bytes=None,
        shared=0,
        size_bytes=None,
        stopped=False,
    )


def with_outcome(record: ChangeRecord, outcome: object) -> ChangeRecord:
    """`record` with what a plan, or what applying it returned, says of a
    removal or an import. Unchanged for anything else."""
    match record.action:
        case MutationOperation.TORRENTS_DELETE.value:
            return _with_removal(record, outcome)
        case MutationOperation.TORRENTS_IMPORT.value:
            return _with_import(record, outcome)
    return record


def _with_import(record: ChangeRecord, outcome: object) -> ChangeRecord:
    ready = getattr(outcome, "ready", None)
    if ready is not None:
        sizes = [candidate.size for candidate in ready]
        # One unknown size leaves the total unknown, never counted as none.
        total = None if None in sizes else sum(sizes)
        if total is not None and total < 2**63:
            record = replace(record, size_bytes=total)
    if getattr(outcome, "paused", False):
        record = replace(record, stopped=True)
    return record


def _with_removal(record: ChangeRecord, plan: object) -> ChangeRecord:
    delete_files = getattr(plan, "delete_files", None)
    if delete_files is None:
        return record
    # Written down before applying, then left in the library: not removed.
    left = {
        change.hash.lower() for change in getattr(plan, "left_out_by_links", ())
    }
    if left:
        torrents = tuple(
            t for t in record.torrents if t.hash.lower() not in left
        )
        record = replace(record, torrents=torrents, count=len(torrents))
    if not delete_files:
        return replace(record, files="kept")
    report = getattr(plan, "files", None)
    if report is None:
        return record
    staying: set[str] = set()
    if not getattr(plan, "delete_shared_files", False):
        staying = {entry.hash.lower() for entry in report.shared}
    shared = sum(torrent.hash.lower() in staying for torrent in record.torrents)
    if shared == len(record.torrents):
        return replace(record, files="kept", freed_bytes=None, shared=shared)
    return replace(
        record,
        files="deleted",
        freed_bytes=None if report.freed_is_minimum else report.freed_bytes,
        shared=shared,
    )


def _with_trackers(torrents: Iterable[RecordedTorrent]) -> list[str]:
    return [
        torrent.hash
        for torrent in torrents
        if any(change.kind == "tracker" for change in torrent.changes)
    ]


def _label(change: ValueChange) -> str:
    match change.kind:
        case "run":
            return "paused or started since"
        case "category":
            return "category changed since"
        case "tag":
            return f"tag '{change.key}' changed since"
        case "download_limit":
            return "download limit changed since"
        case "upload_limit":
            return "upload limit changed since"
        case "tracker":
            return "trackers changed since"
        case "present":
            return "changed since"


def _inverse(now: _Live, change: ValueChange) -> ValueChange | str | None:
    """The change that restores `change.before`, `None` if already there,
    or the reason to leave the value alone."""
    current = _current(now, change)
    if change.kind == "tracker" and change.into:
        target = now.trackers.get(_tracker_key(change.into))
        if not current and target is not None:
            return replace(change, before=False, after=True, into=target[0])
        if current and target is None:
            return None
        return _label(change)
    if current == change.after:
        key = change.key
        if change.kind == "tracker" and current:
            key = now.trackers[_tracker_key(key)][0]
        return replace(
            change, before=change.after, after=change.before, key=key
        )
    if current == change.before:
        return None
    return _label(change)


def plan_undo(client: Any, record: ChangeRecord) -> UndoPlan:
    """Judge a record against the torrents as they are now.

    One `torrents_info` call, one `torrents_trackers` call per torrent
    with a tracker to restore, and `torrents_categories` once when a
    category is to be restored.
    """
    recorded = [torrent for torrent in record.torrents if torrent.changes]
    live = _read(
        client,
        [torrent.hash for torrent in recorded],
        _with_trackers(recorded),
    )
    categories: set[str] = set()
    if any(
        change.kind == "category" and change.before
        for torrent in recorded
        for change in torrent.changes
    ):
        categories = set(client.torrents_categories())

    changes: list[RecordedTorrent] = []
    left: list[LeftUnchanged] = []
    gone: list[RecordedTorrent] = []
    already = 0
    for torrent in recorded:
        now = live.get(torrent.hash)
        if now is None:
            gone.append(replace(torrent, changes=()))
            continue
        # A large record drops the names: the library gives them back.
        if not torrent.name:
            torrent = replace(torrent, name=shown_name(now.name))
        restores: list[ValueChange] = []
        for change in torrent.changes:
            outcome = _inverse(now, change)
            if (
                isinstance(outcome, ValueChange)
                and outcome.kind == "category"
                and outcome.after
                and outcome.after not in categories
            ):
                outcome = f"category '{outcome.after}' no longer exists"
            if outcome is None:
                already += 1
            elif isinstance(outcome, str):
                left.append(LeftUnchanged(torrent.hash, torrent.name, outcome))
            else:
                restores.append(outcome)
        if restores:
            changes.append(replace(torrent, changes=tuple(restores)))
    return UndoPlan(
        changes=tuple(changes),
        left=tuple(left),
        gone=tuple(gone),
        already=already,
        scanned=len(recorded),
    )


def describe_undo(plan: UndoPlan) -> ChangeRecord:
    """The record of the undo itself, which cannot be undone."""
    reason = irreversible_reason(MutationOperation.UNDO)
    return ChangeRecord(
        action=MutationOperation.UNDO.value,
        torrents=plan.changes,
        count=len(plan.changes),
        kept=(reason,) if reason else (),
    )


def apply_undo(client: QbitUndoClient, plan: UndoPlan) -> None:
    """Restore exactly `plan.changes`, one call per distinct value.

    Stops at the first failure with a `RuntimeError`; running the same
    undo again restores the rest.
    """
    groups: dict[tuple[str, str, str | int | bool], list[str]] = {}
    for torrent in plan.changes:
        for change in torrent.changes:
            if change.kind != "tracker":
                group = (change.kind, change.key, change.after)
                groups.setdefault(group, []).append(torrent.hash)
    failure: str | None = None
    try:
        for (kind, key, value), hashes in groups.items():
            _restore_value(client, kind, key, value, hashes)
        for torrent in plan.changes:
            _restore_trackers(client, torrent)
    except Exception as error:
        failure = sanitize_tracker_text(failure_text(error)).rstrip(".")
    # Raised out of the handler: the library's own error can quote a URL.
    if failure is not None:
        raise RuntimeError(
            f"Failed to undo: {failure}. Run the same undo again to "
            "restore the rest."
        )


def _restore_value(
    client: QbitUndoClient,
    kind: str,
    key: str,
    value: str | int | bool,
    hashes: list[str],
) -> None:
    if kind == "run":
        if value == "stopped":
            client.torrents_pause(torrent_hashes=hashes)
        elif value == "forced":
            client.torrents_set_force_start(torrent_hashes=hashes, enable=True)
        else:
            client.torrents_start(torrent_hashes=hashes)
    elif kind == "category":
        client.torrents_set_category(torrent_hashes=hashes, category=str(value))
    elif kind == "tag":
        if value:
            client.torrents_add_tags(torrent_hashes=hashes, tags=[key])
        else:
            client.torrents_remove_tags(torrent_hashes=hashes, tags=[key])
    elif kind == "download_limit":
        client.torrents_set_download_limit(
            torrent_hashes=hashes, limit=int(value)
        )
    elif kind == "upload_limit":
        client.torrents_set_upload_limit(
            torrent_hashes=hashes, limit=int(value)
        )
    else:
        raise ValueError(f"{kind!r} cannot be restored")


def _restore_trackers(client: QbitUndoClient, torrent: RecordedTorrent) -> None:
    trackers = [c for c in torrent.changes if c.kind == "tracker"]
    # Additions first, so that the torrent is never left without a tracker.
    for change in trackers:
        if not change.after:
            continue
        if change.into:
            client.torrents_edit_tracker(
                torrent_hash=torrent.hash,
                original_url=change.into,
                new_url=change.key,
            )
        else:
            # qBittorrent reads each empty line as one tier further.
            client.torrents_add_trackers(
                torrent_hash=torrent.hash,
                urls="\n" * change.tier + change.key,
            )
    removed = [change.key for change in trackers if not change.after]
    if removed:
        client.torrents_remove_trackers(torrent_hash=torrent.hash, urls=removed)
