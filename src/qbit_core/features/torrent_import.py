"""Add torrents to qBittorrent: import `.torrent` sources, or add named ones.

Import reads a `.torrent` file, a directory or a `.zip` archive. A `.zip`
failing any structural safety check is rejected whole; a malformed
`.torrent` inside a safe source only invalidates that entry. `add` takes
magnet links, http(s) URLs and `.torrent` files, and one bad source
refuses them all. Links are sent as written: qbit-ops never fetches them.
"""

import base64
import ipaddress
import re
import stat
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, ClassVar
from urllib.parse import parse_qsl, urlsplit

from qbit_core.features.category_moves import category_destinations
from qbit_core.features.trackers import (
    HOST_KEY_LENGTH,
    is_key_shaped,
    safe_server_text,
    sanitize_tracker_text,
)
from qbit_core.qbit.client import (
    failure_text,
    is_failed_login,
    is_refused_login,
    send_once,
    went_unanswered,
)
from qbit_core.qbit.fields import get_field_as_string
from qbit_core.qbit.protocols import QbitTorrentImportMutator
from qbit_core.shared.bencode import (
    BencodeError,
    DecodedTorrent,
    decode_torrent,
)
from qbit_core.shared.execution import MutationOperation

__all__ = [
    "AddOutcome",
    "AddSource",
    "NOT_SENT_MESSAGE",
    "TorrentAddPlan",
    "TorrentImportError",
    "TorrentImportPlan",
    "TorrentImportRead",
    "TorrentImportResult",
    "apply_torrent_add",
    "apply_torrent_import",
    "classify_torrent_import",
    "is_absolute_path",
    "parse_add_source",
    "parse_add_sources",
    "plan_torrent_add",
    "plan_torrent_import",
    "read_torrent_import",
]

MAX_TORRENT_FILE_SIZE = 10 * 1024 * 1024
MAX_ZIP_ENTRIES = 5000
MAX_ZIP_TOTAL_UNCOMPRESSED = 200 * 1024 * 1024
MAX_ZIP_COMPRESSION_RATIO = 100
MAX_ZIP_PATH_DEPTH = 12
IMPORT_BATCH_SIZE = 20
MAX_SERVER_TEXT_LENGTH = 200
#: Why a torrent failed when its batch was given up before its call.
NOT_SENT_MESSAGE = "not sent"

_WINDOWS_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")


class TorrentImportError(ValueError):
    """Report a bad path, a rejected archive, or a bad source of `add`."""


@dataclass(frozen=True)
class TorrentImportCandidate:
    """One parsed `.torrent`, not yet classified against qBittorrent."""

    source_name: str
    # The file's own bytes hold its announce URLs, so they stay out of `repr`.
    torrent_bytes: bytes = field(repr=False)
    info_hash: str
    identities: frozenset[str]
    display_name: str | None
    # The size of its files, `None` when the .torrent does not say it.
    size: int | None = None


@dataclass(frozen=True)
class ImportIssue:
    """One source entry that could not be turned into a candidate."""

    source_name: str
    message: str


@dataclass(frozen=True)
class TorrentImportPlan:
    """A fully classified, side-effect-free import plan.

    `candidates` holds every successfully parsed `.torrent`, in
    deterministic discovery order; `ready` is the subset actually worth
    sending (new, and first occurrence of its infohash). `existing_hashes`
    and `duplicate_hashes` are informational only -- neither is ever sent.
    """

    operation: ClassVar = MutationOperation.TORRENTS_IMPORT

    discovered: int
    candidates: tuple[TorrentImportCandidate, ...]
    ready: tuple[TorrentImportCandidate, ...]
    existing_hashes: tuple[str, ...]
    duplicate_hashes: tuple[str, ...]
    invalid_entries: tuple[ImportIssue, ...]


@dataclass(frozen=True)
class ImportFailure:
    """One torrent qBittorrent did not confirm as added."""

    info_hash: str
    source_name: str
    message: str
    #: The class of the error `message` names, if it names one.
    error_type: str = ""

    @property
    def plain(self) -> str:
        """`message` for a screen: without the class of the error."""
        return _without_type(self.message, self.error_type)


def _without_type(message: str, error_type: str) -> str:
    return message.replace(f" ({error_type})", "") if error_type else message


@dataclass(frozen=True)
class TorrentImportResult:
    """What qBittorrent confirmed: added, refused or not confirmed, and
    accepted but still pending."""

    imported_hashes: tuple[str, ...]
    failed: tuple[ImportFailure, ...]
    pending_hashes: tuple[str, ...] = ()
    # Whether they were added stopped.
    paused: bool = False


@dataclass(frozen=True)
class TorrentImportRead:
    """What a source holds, before qBittorrent is asked about it."""

    discovered: int
    candidates: tuple[TorrentImportCandidate, ...]
    invalid_entries: tuple[ImportIssue, ...]


@dataclass(frozen=True)
class _RawEntry:
    """A discovered source entry, either readable bytes or a reason it isn't."""

    name: str
    data: bytes | None
    error: str | None = None


def _head(path: Path) -> bytes:
    """One byte past the limit is enough to refuse a file of any size."""
    with path.open("rb") as handle:
        return handle.read(MAX_TORRENT_FILE_SIZE + 1)


def _discover_file(source: Path) -> list[_RawEntry]:
    if source.suffix.lower() != ".torrent":
        raise TorrentImportError(f"{source} is not a .torrent file")
    try:
        data = _head(source)
    except OSError as error:
        raise TorrentImportError(f"Unable to read {source}: {error}") from error
    if len(data) > MAX_TORRENT_FILE_SIZE:
        return [
            _RawEntry(
                name=source.name,
                data=None,
                error="file exceeds the maximum torrent size",
            )
        ]
    return [_RawEntry(name=source.name, data=data)]


def _discover_directory(
    source: Path, *, recursive: bool, between_files: Callable[[], object]
) -> list[_RawEntry]:
    paths = source.rglob("*") if recursive else source.iterdir()
    found: list[Path] = []
    for path in paths:
        between_files()
        # The name first: asking what a path is costs a call to the disk.
        if path.suffix.lower() == ".torrent" and path.is_file():
            found.append(path)
    torrent_paths = sorted(found, key=lambda p: p.as_posix())

    entries: list[_RawEntry] = []
    for path in torrent_paths:
        between_files()
        try:
            data = _head(path)
        except OSError as error:
            entries.append(
                _RawEntry(name=path.name, data=None, error=str(error))
            )
            continue
        if len(data) > MAX_TORRENT_FILE_SIZE:
            entries.append(
                _RawEntry(
                    name=path.name,
                    data=None,
                    error="file exceeds the maximum torrent size",
                )
            )
            continue
        entries.append(_RawEntry(name=path.name, data=data))
    return entries


def _is_unsafe_zip_member(name: str) -> bool:
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or _WINDOWS_DRIVE_PATTERN.match(normalized):
        return True
    return ".." in normalized.split("/")


def _is_symlink_or_special_zip_entry(info: zipfile.ZipInfo) -> bool:
    """Reject anything but a regular file or directory, unix-mode-wise."""
    if info.create_system != 3:  # not created on a unix system: no mode bits
        return False
    file_type = (info.external_attr >> 16) & 0o170000
    return file_type not in (0, 0o100000, 0o040000)


def _refuse_unsafe_zip_member(source: Path, info: zipfile.ZipInfo) -> None:
    """Raise `TorrentImportError` for an encrypted, escaping, special or
    too deeply nested archive member."""
    if info.flag_bits & 0x1:
        raise TorrentImportError(f"{source} is encrypted")
    if _is_unsafe_zip_member(info.filename):
        raise TorrentImportError(
            f"{source} contains an unsafe path: {info.filename}"
        )
    if _is_symlink_or_special_zip_entry(info):
        raise TorrentImportError(
            f"{source} contains a symlink or special entry: {info.filename}"
        )
    if info.filename.count("/") > MAX_ZIP_PATH_DEPTH:
        raise TorrentImportError(
            f"{source} contains a path deeper than "
            f"{MAX_ZIP_PATH_DEPTH} levels: {info.filename}"
        )


def _discover_zip(
    source: Path, *, between_files: Callable[[], object]
) -> list[_RawEntry]:
    try:
        archive = zipfile.ZipFile(source)
    # A damaged directory, or one of a later version, raises more than one kind.
    except Exception as error:
        raise TorrentImportError(
            f"Unable to open {source} as a zip archive: {error}"
        ) from error

    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise TorrentImportError(
                f"{source} has more than {MAX_ZIP_ENTRIES} entries"
            )

        torrent_infos: list[zipfile.ZipInfo] = []
        total_uncompressed = 0
        for info in infos:
            if info.is_dir():
                continue
            _refuse_unsafe_zip_member(source, info)

            total_uncompressed += info.file_size
            if total_uncompressed > MAX_ZIP_TOTAL_UNCOMPRESSED:
                raise TorrentImportError(
                    f"{source} exceeds the maximum total decompressed size"
                )
            if (
                info.compress_size > 0
                and info.file_size / info.compress_size
                > MAX_ZIP_COMPRESSION_RATIO
            ):
                raise TorrentImportError(
                    f"{source} has a suspicious compression ratio: "
                    f"{info.filename}"
                )

            if info.filename.lower().endswith(".torrent"):
                torrent_infos.append(info)

        torrent_infos.sort(key=lambda i: i.filename)

        entries: list[_RawEntry] = []
        for info in torrent_infos:
            between_files()
            name = info.filename
            if info.file_size > MAX_TORRENT_FILE_SIZE:
                entries.append(
                    _RawEntry(
                        name=name,
                        data=None,
                        error="file exceeds the maximum torrent size",
                    )
                )
                continue
            try:
                with archive.open(info) as handle:
                    # Bounded whatever size the archive declares: one byte
                    # past the limit is enough to refuse the entry.
                    data = handle.read(MAX_TORRENT_FILE_SIZE + 1)
            # A damaged member raises whatever its decompressor raises.
            except Exception as error:
                entries.append(
                    _RawEntry(name=name, data=None, error=str(error))
                )
                continue
            if len(data) > MAX_TORRENT_FILE_SIZE:
                entries.append(
                    _RawEntry(
                        name=name,
                        data=None,
                        error="file exceeds the maximum torrent size",
                    )
                )
                continue
            entries.append(_RawEntry(name=name, data=data))

    return entries


def _extract_display_name(root: dict[bytes, Any]) -> str | None:
    info = root.get(b"info")
    if not isinstance(info, dict):
        return None
    name = info.get(b"name")
    if not isinstance(name, bytes):
        return None
    return name.decode("utf-8", errors="replace")


def _identities(v1: str | None, v2: str | None) -> frozenset[str]:
    """Every identifier qBittorrent may list a torrent under: v1, v2, and
    v2 cut to the length of v1, its `hash` for a v2 or hybrid torrent."""
    found = {v1} if v1 else set[str]()
    if v2:
        found |= {v2, v2[:40]}
    return frozenset(found)


def _identify(decoded: DecodedTorrent) -> tuple[str, frozenset[str]]:
    """The hash that names a `.torrent`, then all its `_identities`."""
    v2 = decoded.info_hash_v2
    if v2 is not None and b"pieces" not in decoded.root[b"info"]:
        return v2, _identities(None, v2)
    return decoded.info_hash, _identities(decoded.info_hash, v2)


def _fetch_identities(client: Any) -> set[str]:
    """Every identifier of the torrents `client` already has."""
    known = {
        get_field_as_string(torrent, name).lower()
        for torrent in client.torrents_info()
        for name in ("hash", "infohash_v1", "infohash_v2")
    }
    known.discard("")
    return known


def plan_torrent_import(
    client: Any,
    source: Path,
    *,
    recursive: bool = False,
) -> TorrentImportPlan:
    """Discover, validate, and classify `.torrent`s from `source`.

    No mutation.
    """
    read = read_torrent_import(source, recursive=recursive)
    return classify_torrent_import(client, read)


def read_torrent_import(
    source: Path,
    *,
    recursive: bool = False,
    between_files: Callable[[], object] = lambda: None,
) -> TorrentImportRead:
    """The half of `plan_torrent_import` that reads the disk alone.

    `between_files` is called at each name of a folder listed, then before
    each file: raise from it to stop.
    """
    if not source.exists():
        raise TorrentImportError(f"{source} does not exist")
    # Opening a pipe can wait for ever, and reading a device may never end.
    if not (source.is_dir() or source.is_file()):
        raise TorrentImportError(
            f"{source} is neither a regular file nor a directory"
        )

    if source.is_dir():
        raw_entries = _discover_directory(
            source, recursive=recursive, between_files=between_files
        )
    elif source.suffix.lower() == ".zip":
        raw_entries = _discover_zip(source, between_files=between_files)
    elif source.suffix.lower() == ".torrent":
        raw_entries = _discover_file(source)
    else:
        raise TorrentImportError(
            f"{source} is neither a .torrent file, a directory, nor a "
            ".zip archive"
        )

    candidates: list[TorrentImportCandidate] = []
    invalid_entries: list[ImportIssue] = []
    for entry in raw_entries:
        between_files()
        if entry.error is not None:
            invalid_entries.append(
                ImportIssue(source_name=entry.name, message=entry.error)
            )
            continue
        assert entry.data is not None
        try:
            decoded = decode_torrent(entry.data)
        except BencodeError as error:
            invalid_entries.append(
                ImportIssue(source_name=entry.name, message=str(error))
            )
            continue
        info_hash, identities = _identify(decoded)
        candidates.append(
            TorrentImportCandidate(
                source_name=entry.name,
                torrent_bytes=entry.data,
                info_hash=info_hash,
                identities=identities,
                display_name=_extract_display_name(decoded.root),
                size=_content_size(decoded.root[b"info"]),
            )
        )

    return TorrentImportRead(
        len(raw_entries), tuple(candidates), tuple(invalid_entries)
    )


def classify_torrent_import(
    client: Any, read: TorrentImportRead
) -> TorrentImportPlan:
    """The plan of what `read_torrent_import` found, against what `client`
    already has. No mutation."""
    known = _fetch_identities(client)

    ready: list[TorrentImportCandidate] = []
    existing: list[str] = []
    duplicates: list[str] = []
    seen: set[str] = set()
    for candidate in read.candidates:
        if candidate.identities & known:
            existing.append(candidate.info_hash)
        elif candidate.identities & seen:
            duplicates.append(candidate.info_hash)
        else:
            seen |= candidate.identities
            ready.append(candidate)

    return TorrentImportPlan(
        discovered=read.discovered,
        candidates=read.candidates,
        ready=tuple(ready),
        existing_hashes=tuple(existing),
        duplicate_hashes=tuple(duplicates),
        invalid_entries=read.invalid_entries,
    )


def apply_torrent_import(
    client: QbitTorrentImportMutator,
    plan: TorrentImportPlan,
    *,
    save_path: str | None = None,
    category: str | None = None,
    tags: Sequence[str] = (),
    paused: bool = True,
    still_wanted: Callable[[], bool] = lambda: True,
) -> TorrentImportResult:
    """Add `plan.ready` via the WebUI API, chunked into grouped calls.

    The answer of each call is read. A batch that raises, or that
    qBittorrent refuses, marks every torrent in it as failed but never
    aborts the remaining batches. `still_wanted` is asked before each
    call: on no, what is left fails as `NOT_SENT_MESSAGE`. A JSON answer
    (Web API 2.14+) is matched to the torrents by identifier; when its
    counts do not say which torrents were refused, those are failed as
    unconfirmed, never imported.
    "Ok." (older servers) means at least one torrent of the batch was
    added: a partial refusal cannot be seen there. Nothing is read back
    from the instance, since the add is asynchronous.
    """
    imported: list[str] = []
    pending: list[str] = []
    failed: list[ImportFailure] = []

    for start in range(0, len(plan.ready), IMPORT_BATCH_SIZE):
        if not still_wanted():
            failed.extend(_refused(plan.ready[start:], NOT_SENT_MESSAGE))
            break
        batch = plan.ready[start : start + IMPORT_BATCH_SIZE]
        try:
            with send_once(client, reads=False):
                answer = client.torrents_add(
                    torrent_files=[one.torrent_bytes for one in batch],
                    save_path=save_path,
                    category=category,
                    tags=list(tags) or None,
                    is_stopped=paused,
                    use_auto_torrent_management=False,
                )
        except Exception as error:
            why = _error_message(error, len(batch))
            failed.extend(_refused(batch, why, type(error).__name__))
            continue
        batch_imported, batch_pending, batch_failed = _read_answer(
            batch, answer
        )
        imported.extend(batch_imported)
        pending.extend(batch_pending)
        failed.extend(batch_failed)

    return TorrentImportResult(
        imported_hashes=tuple(imported),
        failed=tuple(failed),
        pending_hashes=tuple(pending),
        paused=paused,
    )


def _refused(
    batch: Sequence[TorrentImportCandidate],
    message: str,
    error_type: str = "",
) -> list[ImportFailure]:
    return [
        ImportFailure(
            info_hash=candidate.info_hash,
            source_name=candidate.source_name,
            message=message,
            error_type=error_type,
        )
        for candidate in batch
    ]


def _bounded_server_text(text: str) -> str:
    """Make server text safe first, then cut it: a cut URL would pass."""
    safe = safe_server_text(text)
    if len(safe) > MAX_SERVER_TEXT_LENGTH:
        return safe[: MAX_SERVER_TEXT_LENGTH - 3] + "..."
    return safe


def _named(error: Exception) -> str:
    status = getattr(error, "http_status_code", None)
    return type(error).__name__ if status is None else f"HTTP {status}"


def _signed_out(error: Exception) -> bool:
    """Whether the request was refused for want of a session, and the
    sign-in it then needed failed: nothing was added."""
    return is_failed_login(error) or is_refused_login(error)


def _error_message(error: Exception, batch_size: int) -> str:
    status = getattr(error, "http_status_code", None)
    if went_unanswered(error):
        them = "it" if batch_size == 1 else "the torrents of this batch"
        return (
            f"no answer from qBittorrent ({_named(error)}): {them} may or "
            "may not have been added"
        )
    if status == 409:
        return "qBittorrent added none of the torrents of this batch (409)"
    if isinstance(error, OSError) and status is None:
        # Not sent, or not to qBittorrent. The type only is reported.
        return f"qBittorrent could not be reached ({type(error).__name__})"
    message = _bounded_server_text(failure_text(error)) or (
        f"qBittorrent refused the batch ({type(error).__name__})"
    )
    if batch_size > 1 and not _signed_out(error):
        message = (
            f"{message.rstrip('.')}; torrents before the refused one may "
            "have been added"
        )
    return message


def _count(answer: Mapping[str, Any], key: str) -> int | None:
    value = answer.get(key)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _read_answer(
    batch: Sequence[TorrentImportCandidate], answer: object
) -> tuple[list[str], list[str], list[ImportFailure]]:
    """Classify one batch as (imported, pending, failed) from the answer."""
    hashes = [candidate.info_hash for candidate in batch]
    if isinstance(answer, str):
        text = answer.strip()
        if text == "Ok.":
            return hashes, [], []
        if text == "Fails.":
            message = "qBittorrent refused every torrent of this batch"
        else:
            message = (
                "unexpected answer from qBittorrent: "
                f'"{_bounded_server_text(text)}"'
            )
        return [], [], _refused(batch, message)

    unreadable = "unreadable answer from qBittorrent: not counted as imported"
    if not isinstance(answer, Mapping):
        return [], [], _refused(batch, unreadable)
    success = _count(answer, "success_count")
    failure = _count(answer, "failure_count")
    waiting = _count(answer, "pending_count")
    ids = answer.get("added_torrent_ids")
    if (
        success is None
        or failure is None
        or waiting is None
        or not isinstance(ids, list)
        or not all(isinstance(item, str) for item in ids)
    ):
        return [], [], _refused(batch, unreadable)

    if failure == 0 and waiting == 0 and success == len(batch):
        return hashes, [], []

    added = {item.lower() for item in ids}
    confirmed = [c.info_hash for c in batch if c.identities & added]
    rest = [c for c in batch if not c.identities & added]
    attributable = len(confirmed) == len(added) == success
    if attributable and waiting == 0 and len(rest) == failure:
        return confirmed, [], _refused(rest, "refused by qBittorrent")
    if attributable and failure == 0 and len(rest) == waiting:
        return confirmed, [c.info_hash for c in rest], []
    message = (
        f"qBittorrent added {success}, refused {failure} and holds "
        f"{waiting} pending of {len(batch)} torrents, and cannot say "
        "which: not counted as imported"
    )
    return confirmed, [], _refused(rest, message)


# --- torrents add --------------------------------------------------------

_BTIH_HEX = re.compile(r"[0-9a-fA-F]{40}")
_BTIH_BASE32 = re.compile(r"[A-Za-z2-7]{32}")
# A SHA-256 multihash: code 0x12, length 0x20, then the digest.
_BTMH = re.compile(r"1220([0-9a-fA-F]{64})")
_PERCENT_ESCAPE = re.compile(r"%[0-9a-fA-F]{2}")
_URL_SCHEMES = ("http", "https")


@dataclass(frozen=True)
class AddSource:
    """One checked source of `torrents add`.

    `name` and `host` are filtered before they are kept. `link` and
    `torrent_bytes` hold what is sent to qBittorrent, announce URLs and
    passkeys included, so they stay out of `repr`.
    """

    position: int
    kind: str  # "magnet", "url" or "file"
    name: str | None
    host: str | None = None
    info_hash: str | None = None
    size: int | None = None
    identities: frozenset[str] = frozenset()
    link: str | None = field(default=None, repr=False)
    torrent_bytes: bytes | None = field(default=None, repr=False)


@dataclass(frozen=True)
class TorrentAddPlan:
    """The side-effect-free plan of `torrents add`.

    `present` holds the positions qBittorrent already has: they are never
    sent. A URL's content is unknown until qBittorrent downloads it, so it
    is never counted as present. `save_path` is where the torrents would
    land, `None` when it cannot be told.
    """

    operation: ClassVar = MutationOperation.TORRENTS_ADD

    sources: tuple[AddSource, ...]
    present: frozenset[int]
    category_exists: bool | None
    save_path: str | None
    save_path_from: str

    @property
    def ready(self) -> tuple[AddSource, ...]:
        return tuple(
            source
            for source in self.sources
            if source.position not in self.present
        )


@dataclass(frozen=True)
class AddOutcome:
    """What qBittorrent answered for one source that was sent.

    `status` is "added", "sent" (a URL it accepted and downloads itself),
    "pending" or "failed".
    """

    position: int
    status: str
    message: str = ""
    #: The class of the error `message` names, if it names one.
    error_type: str = ""

    @property
    def plain(self) -> str:
        """`message` for a screen: without the class of the error."""
        return _without_type(self.message, self.error_type)


class _BadSource(ValueError):
    """Why one source is refused, without quoting it."""


def _shown_name(name: str | None) -> str | None:
    """A third-party name, or `None` when it could carry a URL, one of its
    parameters or credentials."""
    if not name or any(mark in name for mark in "/\\=?@"):
        return None
    if _PERCENT_ESCAPE.search(name):
        return None
    return name if sanitize_tracker_text(name) == name.strip() else None


def _refuse_unprintable(value: str) -> None:
    # A line break would slip a second link into the one request.
    if any(char.isspace() or not char.isprintable() for char in value):
        raise _BadSource(
            "holds a space or a control character; percent-encode it"
        )


def _magnet_source(position: int, value: str) -> AddSource:
    _refuse_unprintable(value)
    # qBittorrent reads the prefixes in lower case only.
    if not value.startswith("magnet:?"):
        if value.lower().startswith("magnet:?"):
            raise _BadSource("must start with magnet:? in lower case")
        raise _BadSource("is not a magnet link (magnet:?xt=...)")
    v1: set[str] = set()
    v2: set[str] = set()
    name = None
    for key, urn in parse_qsl(value.partition("?")[2], keep_blank_values=True):
        if key.lower() == "dn":
            name = name or urn
            continue
        if key.lower().partition(".")[0] != "xt":
            continue
        kind, digest = urn[:9].lower(), urn[9:]
        if kind in ("urn:btih:", "urn:btmh:") and not urn.startswith(kind):
            raise _BadSource("must write urn:btih: or urn:btmh: in lower case")
        if kind == "urn:btih:" and _BTIH_HEX.fullmatch(digest):
            v1.add(digest.lower())
        elif kind == "urn:btih:" and _BTIH_BASE32.fullmatch(digest):
            v1.add(base64.b32decode(digest.upper()).hex())
        elif kind == "urn:btmh:" and (match := _BTMH.fullmatch(digest)):
            v2.add(match.group(1).lower())
        elif kind in ("urn:btih:", "urn:btmh:"):
            raise _BadSource("has a malformed info hash")
    if not v1 and not v2:
        raise _BadSource("has no v1 or v2 info hash (xt=urn:btih: or btmh:)")
    if len(v1) > 1 or len(v2) > 1:
        raise _BadSource("has two different info hashes of the same version")
    first, second = next(iter(v1), None), next(iter(v2), None)
    return AddSource(
        position=position,
        kind="magnet",
        name=_shown_name(name),
        info_hash=first or second,
        identities=_identities(first, second),
        link=value,
    )


def _shown_host(host: str) -> str:
    """The host alone, a label that reads as a key masked."""
    if "%" in host:  # an IPv6 zone is free text, so it can hold anything
        raise _BadSource("has a malformed host")
    if ":" in host:
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            raise _BadSource("has a malformed host") from None
        return f"[{host}]"
    if not all(char.isalnum() or char in "._-" for char in host):
        raise _BadSource("has a malformed host")
    return ".".join(
        "***" if is_key_shaped(label, HOST_KEY_LENGTH) else label
        for label in host.split(".")
    )


def _url_source(position: int, value: str) -> AddSource:
    _refuse_unprintable(value)
    try:
        parts = urlsplit(value)
        host = parts.hostname
        _ = parts.port  # raises on a port that is not a number
    except ValueError:  # its message quotes the URL
        raise _BadSource("is not a well-formed URL") from None
    if parts.scheme not in _URL_SCHEMES:
        raise _BadSource("is a URL that is neither http nor https")
    if not host:
        raise _BadSource("is a URL without a host")
    # An unencoded "/" in a password moves the rest of the credentials, and
    # part of them would read as the host.
    if "@" in parts.path + parts.query + parts.fragment:
        raise _BadSource("has an @ after its host; write it %40")
    return AddSource(
        position=position,
        kind="url",
        name=None,
        host=_shown_host(host),
        link=value,
    )


def _content_size(info: Mapping[bytes, Any]) -> int | None:
    """Total size of the files in `info`, or `None` if it cannot be told."""
    sizes: list[Any] = []
    if b"length" in info:
        sizes.append(info[b"length"])
    elif isinstance(files := info.get(b"files"), list):
        for item in files:
            if not isinstance(item, dict):
                return None
            attr = item.get(b"attr")
            if isinstance(attr, bytes) and b"p" in attr:  # BEP 47 padding
                continue
            sizes.append(item.get(b"length"))
    else:
        # BEP 52 file tree: a file is the mapping held under the b"" key.
        nodes: list[Any] = [info.get(b"file tree")]
        while nodes:
            node = nodes.pop()
            if not isinstance(node, dict) or not node:
                return None
            for key, child in node.items():
                if key == b"" and isinstance(child, dict):
                    sizes.append(child.get(b"length"))
                else:
                    nodes.append(child)
    if not all(isinstance(size, int) and size >= 0 for size in sizes):
        return None
    total = sum(sizes)
    # Past a signed 64-bit size the value means nothing, and a long enough
    # one cannot be printed.
    return total if total < 2**63 else None


def _file_source(position: int, value: str) -> AddSource:
    # No message here quotes `value`: a mistyped URL lands in this branch.
    path = Path(value)
    try:
        status = path.stat()
    except (OSError, ValueError):
        raise _BadSource(
            "is not an existing file (a URL starts with http or https, "
            "a magnet link with magnet:?)"
        ) from None
    if not stat.S_ISREG(status.st_mode):
        raise _BadSource("is a directory or a special file, not a .torrent")
    if path.suffix.lower() != ".torrent":
        raise _BadSource("is not a .torrent file")
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_TORRENT_FILE_SIZE + 1)
    except OSError as error:
        raise _BadSource(f"cannot be read ({error.strerror})") from None
    if len(data) > MAX_TORRENT_FILE_SIZE:
        raise _BadSource("exceeds the maximum torrent size")
    try:
        decoded = decode_torrent(data)
    except ValueError:
        raise _BadSource("is not a valid .torrent file") from None
    info_hash, identities = _identify(decoded)
    name = _extract_display_name(decoded.root)
    return AddSource(
        position=position,
        kind="file",
        name=_shown_name(name) or _shown_name(path.name),
        info_hash=info_hash,
        size=_content_size(decoded.root[b"info"]),
        identities=identities,
        torrent_bytes=data,
    )


def _add_source(position: int, value: str) -> AddSource:
    # Magnet first: its unencoded trackers hold "://" too.
    if value.lower().startswith("magnet:"):
        return _magnet_source(position, value)
    if "://" in value:
        return _url_source(position, value)
    return _file_source(position, value)


def parse_add_source(value: str) -> AddSource:
    """Check one source alone, as `parse_add_sources` does for several.

    Raises `TorrentImportError` saying what is wrong, never quoting it.
    """
    try:
        return _add_source(1, value)
    except _BadSource as error:
        raise TorrentImportError(f"It {error}") from None


def parse_add_sources(values: Sequence[str]) -> tuple[AddSource, ...]:
    """Check every source of `torrents add` before any API call.

    Raises `TorrentImportError` naming each bad source by its position,
    never by its text: a bad one may still hold a passkey.
    """
    sources: list[AddSource] = []
    problems: list[str] = []
    seen: dict[str, int] = {}
    for position, value in enumerate(values, start=1):
        try:
            source = _add_source(position, value)
        except _BadSource as error:
            problems.append(f"argument {position} {error}")
            continue
        keys = source.identities or frozenset({source.link or ""})
        first = next((seen[key] for key in keys if key in seen), None)
        if first is not None:
            problems.append(
                f"argument {position} is the same torrent as argument {first}"
            )
            continue
        seen.update(dict.fromkeys(keys, position))
        sources.append(source)
    if problems:
        raise TorrentImportError("Nothing added: " + "; ".join(problems))
    return tuple(sources)


def _text_of(mapping: Any, key: str) -> str | None:
    value = mapping.get(key) if isinstance(mapping, Mapping) else None
    return value if isinstance(value, str) and value else None


def is_absolute_path(path: str) -> bool:
    """Whether `path` is absolute for a qBittorrent on Unix or on Windows."""
    return (
        PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute()
    )


def _resolve_save_path(
    client: Any,
    category: str | None,
    categories: Mapping[str, Any],
) -> tuple[str | None, str]:
    """Where qBittorrent puts a torrent added without a save path, and why."""
    preferences = client.app_preferences()
    automatic = preferences.get("auto_tmm_enabled")
    if not isinstance(automatic, bool):
        return None, "unknown"
    default = _text_of(preferences, "save_path")
    by_category = automatic or (
        preferences.get("use_category_paths_in_manual_mode") is True
    )
    if not category or not by_category:
        return default, (
            "automatic management" if automatic else "default folder"
        )
    folders = category_destinations(category, categories, preferences)
    # Two folders: the version of qBittorrent decides which.
    if len(folders) != 1 or folders[0] is None:
        return None, "unknown"
    return folders[0], "category"


def plan_torrent_add(
    client: Any,
    sources: Sequence[AddSource],
    *,
    category: str | None = None,
    save_path: str | None = None,
) -> TorrentAddPlan:
    """Compare checked `sources` with qBittorrent and tell where they land.

    No mutation. At most three reads: the torrent list, the categories when
    one is asked, the preferences when no save path is given.
    """
    known = _fetch_identities(client)
    categories: Mapping[str, Any] = (
        client.torrents_categories() if category else {}
    )
    if save_path:
        resolved, source_of_path = save_path, "as asked"
    else:
        resolved, source_of_path = _resolve_save_path(
            client, category, categories
        )
    return TorrentAddPlan(
        sources=tuple(sources),
        present=frozenset(
            source.position for source in sources if source.identities & known
        ),
        category_exists=category in categories if category else None,
        save_path=resolved,
        save_path_from=source_of_path,
    )


def _add_error(error: Exception) -> str:
    """Why a source was not added. Never the server's own text: it can quote
    what was sent."""
    if went_unanswered(error):
        return (
            f"no answer from qBittorrent ({_named(error)}): it may or may "
            "not have been added"
        )
    if _signed_out(error):
        return f"not added: could not sign in again ({_named(error)})"
    status = getattr(error, "http_status_code", None)
    if status == 409:
        return "not added (HTTP 409): refused, or already there"
    if isinstance(status, int):
        return f"refused by qBittorrent (HTTP {status})"
    return f"not added ({type(error).__name__})"


def _add_outcome(source: AddSource, answer: object) -> AddOutcome:
    text = answer.strip() if isinstance(answer, str) else None
    if text == "Ok.":
        status = "sent" if source.kind == "url" else "added"
        return AddOutcome(source.position, status)
    refused = AddOutcome(source.position, "failed", "refused by qBittorrent")
    if text == "Fails.":
        return refused
    if isinstance(answer, Mapping):
        counts = tuple(
            _count(answer, f"{key}_count")
            for key in ("success", "pending", "failure")
        )
        if counts == (1, 0, 0):
            return AddOutcome(source.position, "added")
        if counts == (0, 1, 0):
            # A URL is always pending: qBittorrent downloads it afterwards.
            status = "sent" if source.kind == "url" else "pending"
            return AddOutcome(source.position, status)
        if counts == (0, 0, 1):
            return refused
    return AddOutcome(
        source.position,
        "failed",
        "unreadable answer from qBittorrent: not counted as added",
    )


def apply_torrent_add(
    client: QbitTorrentImportMutator,
    plan: TorrentAddPlan,
    *,
    save_path: str | None = None,
    category: str | None = None,
    tags: Sequence[str] = (),
    stopped: bool = False,
) -> tuple[AddOutcome, ...]:
    """Send `plan.ready`, one call per source so each answer has its source.

    `save_path` is the one the user asked for, not `plan.save_path`: given,
    automatic management is turned off so that it wins; absent, neither is
    sent and qBittorrent decides.
    """
    automatic = False if save_path else None
    outcomes: list[AddOutcome] = []
    for source in plan.ready:
        content: dict[str, Any] = (
            {"urls": [source.link]}
            if source.torrent_bytes is None
            else {"torrent_files": [source.torrent_bytes]}
        )
        try:
            with send_once(client, reads=False):
                answer = client.torrents_add(
                    **content,
                    save_path=save_path,
                    category=category,
                    tags=list(tags) or None,
                    is_stopped=stopped,
                    use_auto_torrent_management=automatic,
                )
        except Exception as error:
            why, raised = _add_error(error), type(error).__name__
            outcomes.append(AddOutcome(source.position, "failed", why, raised))
            continue
        outcomes.append(_add_outcome(source, answer))
    return tuple(outcomes)
