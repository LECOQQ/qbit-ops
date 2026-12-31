"""The journal of applied changes, in `$XDG_STATE_HOME/qbit-ops/changes/`.

One owner-only file per change, so that two qbit-ops writing at once lose
nothing. Bounded in number and size. A file that is damaged or from a
later version is listed as unreadable, never guessed at.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import stat
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from qbit_core.errors import InvalidInputError, QbitAuthenticationError
from qbit_core.features.link_filter import NoFileFoundError
from qbit_core.features.status import shown_host
from qbit_core.features.torrents import LinksChangedError
from qbit_core.features.undo import (
    VALUE_KINDS,
    ChangeRecord,
    RecordedTorrent,
    UndoPlan,
    ValueChange,
    describe_change,
    foretold_notes,
    forget_uncreated,
    irreversible_reason,
    is_recordable_text,
    is_recordable_tracker,
    keep_applied,
    shown_name,
    with_outcome,
)
from qbit_core.instances import validate_instance_name
from qbit_core.qbit.client import send_once, went_unanswered
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.private_file import close_to_others, write_private_text
from qbit_ops.config import (
    address_spellings,
    named_instance,
    xdg_base_directory,
)

__all__ = [
    "NOT_RECORDED",
    "NOT_TRIMMED",
    "NOT_UPDATED",
    "MAY_BE_TOO_LARGE",
    "TOO_LARGE",
    "JournalEntry",
    "address_keys",
    "changes_directory",
    "foretold",
    "foretold_too_large",
    "instance_keys",
    "mark_if_back",
    "mark_undone",
    "read_journal",
    "record_and_apply",
    "refusal",
    "reread",
]

FORMAT_VERSION = 1
MAX_ENTRIES = 200
# 10 000 torrents with every value a restore records fit, without names.
MAX_ENTRY_BYTES = 8 * 1024 * 1024
MAX_JOURNAL_BYTES = 2 * MAX_ENTRY_BYTES

NOT_RECORDED = "This change was not recorded: undo will not know it."
NOT_UPDATED = (
    "The change journal could not be updated: undo may list this change "
    "as interrupted."
)
NOT_TRIMMED = (
    "The change journal could not be trimmed: it may grow past its bound."
)
TOO_LARGE = "Too many torrents to record: undo will not restore this change."
# Before applying, from the plan alone: it counts values already in place.
MAY_BE_TOO_LARGE = (
    "This change may be too large to record: undo would not restore it."
)
_SOME_LEFT = "Some torrents were left as they were."

_FILE_NAME = re.compile(r"(?P<at>[0-9]{19})-(?P<id>[0-9a-f]{8})\.json")
# A torrent hash, never "all", a list or an address.
_HASH = re.compile(r"[0-9a-fA-F]{1,64}")
_MAX_COUNT = 10**9
_MAX_LIMIT = 2**63 - 1  # what qBittorrent reads a limit into
_STATES = ("applying", "applied", "partial", "unconfirmed")


@dataclass(frozen=True)
class JournalEntry:
    """One change. `record` is `None` when the file cannot be read."""

    id: str
    at: str
    path: Path
    instance: str = ""
    state: str = ""
    record: ChangeRecord | None = None
    undone_at: str | None = None
    name: str = ""  # of the instance, when the configuration lists some


def changes_directory() -> Path:
    base = xdg_base_directory("XDG_STATE_HOME", ".local/state")
    return base / "qbit-ops" / "changes"


def instance_keys(client: Any) -> tuple[str, ...]:
    """Name the instance a client talks to, without keeping its address.

    The first key is the one written, the others are those that earlier
    versions wrote. One empty key when the address cannot be read safely.
    """
    return address_keys(str(getattr(client, "host", "")))


def address_keys(host: str) -> tuple[str, ...]:
    """The `instance_keys` of a client of `host`.

    The user the address names counts, its password never: a proxy may
    reach one server per user.
    """
    shown = shown_host(host)
    if shown is None:
        return ("",)
    try:
        parts = urlsplit(host if "://" in host else f"//{host.lstrip('/')}")
    except ValueError:
        return ("",)
    user = unquote(parts.username or "")
    named = (
        f"{user}@{address}"
        for address in (*address_spellings(host), shown.rstrip("/"))
    )
    return tuple(dict.fromkeys(map(_digest, named)))


def _digest(named: str) -> str:
    return hashlib.sha256(named.encode("utf-8", "replace")).hexdigest()[:16]


def record_and_apply(
    client: Any,
    operation: MutationOperation,
    plan: Any,
    apply_fn: Callable[[], object],
    *,
    warn: Callable[[str], None],
    incomplete: Callable[[], bool] | None = None,
    unanswered: Callable[[], bool] | None = None,
    still_wanted: Callable[[], bool] = lambda: True,
    name: str | None = None,
    recorded: Callable[[JournalEntry], None] = lambda entry: None,
) -> bool:
    """Apply a change and keep what it altered.

    The values are read and written down before `apply_fn` runs, so that
    a killed process leaves them. A refused change keeps only what it did
    alter (see `_settle`); one with a call left unanswered is kept whole.
    A change that fails without raising says so through `incomplete`, and
    through `unanswered` whether a call was left so. A journal that cannot
    be written is said through `warn`, and never stops the change.

    `still_wanted` is asked again once the values are read, however long
    that took: on no, nothing is sent or kept, and the result is `False`.

    `name` is that of the instance `client` reaches, when it is not the one
    selected. Without a list of instances, none is kept.

    `recorded` is given the entry as kept, whether the change was carried
    out whole or not.

    Every change `apply_fn` sends goes out once (`send_once`): sent again,
    one that was carried out could be refused, and read as not made.
    """
    entry = _open_entry(client, operation, plan, warn, name)
    if not still_wanted():
        if entry is not None:
            _drop_entry(entry, warn)
        return False
    try:
        with send_once(client, reads=False):
            applied = apply_fn()
    except BaseException as error:
        if entry is None:
            raise
        stopped = (LinksChangedError, NoFileFoundError)
        if isinstance(error, stopped) or isinstance(error.__context__, stopped):
            # Raised before anything was sent, or by what stops on that.
            _drop_entry(entry, warn)
            raise
        # A call cut by Ctrl-C may still be carried out, as an unanswered
        # one. Reading again after a refused login would send one more
        # request with the credentials qBittorrent just refused.
        if (
            not isinstance(error, Exception)
            or went_unanswered(error)
            or isinstance(error.__cause__, QbitAuthenticationError)
        ):
            kept = _close_entry(replace(entry, state="unconfirmed"), warn)
        else:
            kept = _settle(client, entry, warn)
        if kept is not None:
            recorded(kept)
        raise
    if entry is None:
        return True
    if unanswered is not None and unanswered():
        kept = _close_entry(replace(entry, state="unconfirmed"), warn)
    elif incomplete is not None and incomplete():
        kept = _settle(client, entry, warn)
    else:
        assert entry.record is not None
        # A removal judges shared files again as it applies, and an import
        # says only then how its torrents went in.
        record = with_outcome(entry.record, applied)
        closed = replace(entry, state="applied", record=record)
        kept = _close_entry(closed, warn)
    if kept is not None:
        recorded(kept)
    return True


def foretold(operation: MutationOperation, plan: Any) -> tuple[str, ...]:
    """What a preview says of the record of `plan`, before the change is
    confirmed: what undo will not restore."""
    notes = foretold_notes(operation, plan)
    if foretold_too_large(operation, plan):
        return (*notes, MAY_BE_TOO_LARGE)
    return notes


def foretold_too_large(operation: MutationOperation, plan: Any) -> bool:
    """Whether the record of `plan` would be too large to keep, sized from
    the plan alone, before the change is confirmed."""
    if irreversible_reason(operation) is not None:
        return False
    try:
        record = describe_change(None, operation, plan)
        if record is None:
            return False
        entry = JournalEntry(
            id="0" * 8,
            at=_utc(0),
            path=Path(),
            instance="0" * 16,
            state="unconfirmed",
        )
        return _fit(entry, record)[1]
    except Exception:
        # Only an early warning is at stake: the write says it again.
        return False


def _open_entry(
    client: Any,
    operation: MutationOperation,
    plan: Any,
    warn: Callable[[str], None],
    name: str | None,
) -> JournalEntry | None:
    try:
        record = describe_change(client, operation, plan)
        if record is None:
            return None
        listed = named_instance()
        stamp = time.time_ns()
        identifier = secrets.token_hex(4)
        entry = JournalEntry(
            id=identifier,
            at=_utc(stamp),
            path=changes_directory() / f"{stamp:019d}-{identifier}.json",
            instance=instance_keys(client)[0],
            name="" if listed is None else name or listed,
            state="applying",
            record=record,
        )
        too_large = _write(entry)
    except Exception:
        # The error can quote an address: only the fact is said.
        warn(NOT_RECORDED)
        return None
    if too_large and irreversible_reason(operation) is None:
        warn(TOO_LARGE)
    try:
        _prune(keep=entry.path)
    except OSError:
        warn(NOT_TRIMMED)
    return entry


def _settle(
    client: Any, entry: JournalEntry, warn: Callable[[str], None]
) -> JournalEntry | None:
    """Keep what a refused change altered, and give the entry kept.

    An entry that shows nothing altered is kept whole when the change can
    be undone and has a note: what it names may stay, and no value shows
    it.
    """
    assert entry.record is not None
    try:
        noted = forget_uncreated(client, entry.record)
        record = keep_applied(client, noted)
    except Exception:
        return _close_entry(replace(entry, state="unconfirmed"), warn)
    if record is None:
        final = irreversible_reason(MutationOperation(noted.action))
        if noted.kept and final is None:
            return _close_entry(replace(entry, state="unconfirmed"), warn)
        _drop_entry(entry, warn)
        return None
    state = "partial" if record.torrents else "unconfirmed"
    return _close_entry(replace(entry, state=state, record=record), warn)


def _drop_entry(entry: JournalEntry, warn: Callable[[str], None]) -> None:
    try:
        entry.path.unlink(missing_ok=True)
    except OSError:
        warn(NOT_UPDATED)


def _close_entry(
    entry: JournalEntry, warn: Callable[[str], None]
) -> JournalEntry:
    try:
        _write(entry)
    except Exception:
        warn(NOT_UPDATED)
    return entry


def refusal(entry: JournalEntry, instance: tuple[str, ...]) -> str | None:
    """Why `entry` cannot be undone from the instance of these keys, `None`
    if it can be planned."""
    if entry.record is None:
        return "This entry cannot be read."
    if not entry.instance or entry.instance not in instance:
        return "This change was applied to another instance."
    return irreversible_reason(MutationOperation(entry.record.action))


def mark_undone(
    entry: JournalEntry,
    warn: Callable[[str], None],
    *,
    some_left: bool = False,
) -> None:
    """Note that `entry` was undone, and whether part of it stayed."""
    record = entry.record
    assert record is not None
    if some_left:
        record = replace(record, kept=(*record.kept, _SOME_LEFT))
    undone_at = _utc(time.time_ns())
    _close_entry(replace(entry, record=record, undone_at=undone_at), warn)


def mark_if_back(
    entry: JournalEntry, plan: UndoPlan, warn: Callable[[str], None]
) -> bool:
    """Mark `entry` undone when `plan`, just read, finds nothing to put
    back: after an undo sent and never answered, it would be offered for
    ever. Not a change which did not finish: it may still be carried out,
    and what it left behind is said in its notes."""
    # Nothing was read back of an entry which kept no torrent.
    finished = entry.state in ("applied", "partial")
    if not (finished and plan.scanned and not plan.changes):
        return False
    mark_undone(entry, warn, some_left=bool(plan.left or plan.gone))
    return True


def reread(entry: JournalEntry) -> JournalEntry:
    """`entry` as its file holds it now."""
    return _read_entry(entry.path, entry.id, entry.at)


def _utc(stamp: int) -> str:
    moment = datetime.fromtimestamp(stamp // 1_000_000_000, UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _write(entry: JournalEntry) -> bool:
    """Write `entry`. True when its torrents did not fit."""
    assert entry.record is not None
    text, too_large = _fit(entry, entry.record)
    entry.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    close_to_others(entry.path.parent)
    write_private_text(entry.path, text, temp_prefix=".change-")
    return too_large


def _fit(entry: JournalEntry, record: ChangeRecord) -> tuple[str, bool]:
    """The text of an entry within its bound. Names go first, which the
    library gives back, then the torrents: True when they went."""
    text = _dumps(entry, record)
    if len(text) <= MAX_ENTRY_BYTES:
        return text, False
    record = replace(
        record,
        torrents=tuple(replace(item, name="") for item in record.torrents),
    )
    text = _dumps(entry, record)
    if len(text) <= MAX_ENTRY_BYTES:
        return text, False
    record = replace(record, torrents=(), kept=(*record.kept, TOO_LARGE))
    return _dumps(entry, record), True


def _dumps(entry: JournalEntry, record: ChangeRecord) -> str:
    payload = {
        "version": FORMAT_VERSION,
        "id": entry.id,
        "at": entry.at,
        "instance": entry.instance,
        "state": entry.state,
        "undone_at": entry.undone_at,
        "action": record.action,
        "count": record.count,
        "kept": list(record.kept),
        "torrents": [asdict(torrent) for torrent in record.torrents],
    }
    if entry.name:
        payload["name"] = entry.name
    # Added keys, written only when they say something: an earlier
    # qbit-ops reads the keys it knows and skips these.
    if record.files:
        payload["files"] = record.files
    if record.freed_bytes is not None:
        payload["freed_bytes"] = record.freed_bytes
    if record.shared:
        payload["shared"] = record.shared
    if record.size_bytes is not None:
        payload["size_bytes"] = record.size_bytes
    if record.stopped:
        payload["stopped"] = True
    return json.dumps(payload, separators=(",", ":")) + "\n"


def _files() -> list[tuple[Path, re.Match[str]]]:
    """The entry files, newest first."""
    directory = changes_directory()
    close_to_others(directory)
    try:
        found = list(directory.iterdir())
    except OSError:
        return []
    named = [(path, _FILE_NAME.fullmatch(path.name)) for path in found]
    return sorted(
        ((path, match) for path, match in named if match is not None),
        key=lambda item: item[0].name,
        reverse=True,
    )


def _prune(*, keep: Path) -> None:
    total = 0
    for index, (path, _) in enumerate(_files()):
        try:
            total += path.stat().st_size
            over = index >= MAX_ENTRIES or total > MAX_JOURNAL_BYTES
            if over and path != keep:
                path.unlink()
        except FileNotFoundError:
            continue


def read_journal() -> list[JournalEntry]:
    """Every entry, newest first. Never raises for what a file holds."""
    return [
        _read_entry(path, match["id"], _utc(int(match["at"])))
        for path, match in _files()
    ]


def _read_entry(path: Path, identifier: str, at: str) -> JournalEntry:
    unreadable = JournalEntry(id=identifier, at=at, path=path)
    try:
        status = path.stat()
        # A pipe or a device never ends, whatever size it says.
        if not stat.S_ISREG(status.st_mode):
            return unreadable
        if status.st_size > 2 * MAX_ENTRY_BYTES:
            return unreadable
        found = json.loads(path.read_text(encoding="utf-8"))
        return _parse(found, unreadable)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return unreadable


def _parse(found: Any, unreadable: JournalEntry) -> JournalEntry:
    """Raise `ValueError`, `TypeError` or `KeyError` for another shape."""
    _expect(isinstance(found, Mapping))
    version = found["version"]
    _expect(type(version) is int and version == FORMAT_VERSION)
    _expect(found["state"] in _STATES)
    undone_at = found["undone_at"]
    _expect(undone_at is None or isinstance(undone_at, str))
    count = found["count"]
    _expect(type(count) is int and 0 <= count <= _MAX_COUNT)
    torrents = tuple(_torrent(item) for item in _list(found["torrents"]))
    kept = tuple(_recordable(note) for note in _list(found["kept"]))
    left_out = sum(len(item["changes"]) for item in found["torrents"]) - sum(
        len(torrent.changes) for torrent in torrents
    )
    if left_out:
        kept = (
            *kept,
            f"{left_out} value(s) that look like an address or a secret are "
            "left out: undo will not restore them.",
        )
    record = ChangeRecord(
        # An action this version does not know is not guessed at.
        action=MutationOperation(found["action"]).value,
        torrents=torrents,
        count=count,
        kept=kept,
        files=_files_said(found.get("files", "")),
        freed_bytes=_size(found.get("freed_bytes")),
        shared=_counted(found.get("shared", 0)),
        size_bytes=_size(found.get("size_bytes")),
        stopped=_flag(found.get("stopped", False)),
    )
    return replace(
        unreadable,
        instance=_text(found["instance"]),
        state=found["state"],
        record=record,
        undone_at=undone_at,
        name=_instance_name(found.get("name", "")),
    )


def _files_said(found: Any) -> str:
    _expect(found in ("", "deleted", "kept"))
    return str(found)


def _size(found: Any) -> int | None:
    if found is None:
        return None
    _expect(type(found) is int and 0 <= found <= _MAX_LIMIT)
    return int(found)


def _counted(found: Any) -> int:
    _expect(type(found) is int and 0 <= found <= _MAX_COUNT)
    return int(found)


def _flag(found: Any) -> bool:
    _expect(type(found) is bool)
    return bool(found)


def _instance_name(found: Any) -> str:
    """The recorded name, empty when it is none: a file changed by hand may
    hold anything, and the name is shown."""
    try:
        return validate_instance_name(_text(found))
    except InvalidInputError:
        return ""


def _torrent(found: Any) -> RecordedTorrent:
    torrent_hash = _text(found["hash"])
    # Shown and sent back: qBittorrent reads "all" and a "|" as more than
    # one torrent.
    _expect(_HASH.fullmatch(torrent_hash) is not None)
    return RecordedTorrent(
        hash=torrent_hash,
        name=shown_name(_text(found["name"])),
        changes=tuple(
            change
            for item in _list(found["changes"])
            if (change := _change(item)) is not None
        ),
    )


def _change(found: Any) -> ValueChange | None:
    """`None` for a text that an earlier version wrote and this one would
    not: the rest of the entry can still be undone."""
    kind = found["kind"]
    _expect(kind in VALUE_KINDS)
    before, after = found["before"], found["after"]
    for value in (before, after):
        match kind:
            case "run":
                _expect(value in ("stopped", "forced", "running"))
            case "category":
                _expect(isinstance(value, str))
            case "download_limit" | "upload_limit":
                _expect(type(value) is int and 0 <= value <= _MAX_LIMIT)
            case _:
                _expect(type(value) is bool)
    tier = found["tier"]
    _expect(type(tier) is int and 0 <= tier < 1000)
    key, into = _text(found["key"]), _text(found["into"])
    # Only a URL qbit-ops would have written is ever sent back, and only
    # a text it would have written is ever shown.
    if kind == "tracker":
        _expect(is_recordable_tracker(key))
        _expect(not into or is_recordable_tracker(into))
    elif not all(
        is_recordable_text(value)
        for value in (before, after, key, into)
        if isinstance(value, str)
    ):
        return None
    return ValueChange(
        kind=kind,
        before=before,
        after=after,
        key=key,
        tier=tier,
        into=into,
    )


def _text(value: Any) -> str:
    _expect(isinstance(value, str))
    return value


def _recordable(value: Any) -> str:
    text = _text(value)
    _expect(is_recordable_text(text))
    return text


def _list(value: Any) -> list[Any]:
    _expect(isinstance(value, list))
    return value


def _expect(condition: bool) -> None:
    if not condition:
        raise ValueError("not a journal entry")
