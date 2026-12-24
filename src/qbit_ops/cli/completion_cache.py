"""Disk-backed cache of live vocabularies for shell completion.

This module owns *storage* only: where the cache file lives, how it is
read and merge-written, and the cold-start probe outcome. Building the
Typer `autocompletion` callback that decides *when* to read, probe or
skip is `qbit_ops.cli.completion_live`.

The cache is one file in `$XDG_CACHE_HOME/qbit-ops/` (`~/.cache/qbit-ops/`
when that variable is empty or not an absolute path), written for its
owner only. Entries are indexed by the instance address as
`qbit_core.features.status.shown_host` shows it, taken from the resolved
configuration: two instances never share an entry, and no credential
reaches the file. An address that cannot be shown, or that holds a query
or a fragment (`cache_key`), has no entry: nothing is read or written for
it. Nothing is written next to a `.env`.

Every read is exception-safe by construction: a missing, truncated or
otherwise unreadable file reads back exactly like an empty cache, never
raising, and so does any part of it that is not of the shape written
here. A write starts from what reads back. A shell-completion callback
that raises breaks the user's shell, not just the command -- see the
module docstring of `completion_live.py`.
"""

from __future__ import annotations

import json
import stat
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from qbit_core.features.status import shown_host
from qbit_core.features.trackers import make_control_characters_visible
from qbit_core.shared.private_file import write_private_text
from qbit_ops.config import xdg_base_directory

__all__ = [
    "InstanceVocabulary",
    "cache_file_path",
    "cache_key",
    "read_instance_vocabulary",
    "merge_instance_vocabulary",
    "mark_cold_start_probe_failed",
    "record_cold_start_probe",
    "printable_strings",
]

CACHE_DIRECTORY = "qbit-ops"
CACHE_FILENAME = "completion.json"
SCHEMA_VERSION = 1
_LIST_FIELDS = ("categories", "tags", "tracker_hosts")
_FLAG_FIELDS = ("cold_start_probe_failed", "cold_start_probe_succeeded")


@dataclass(frozen=True)
class InstanceVocabulary:
    """One instance's cached completion values, plus its probe witness."""

    categories: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    tracker_hosts: tuple[str, ...] = ()
    cold_start_probe_failed: bool = False
    cold_start_probe_succeeded: bool = False


def cache_file_path() -> Path:
    """Return the completion cache file, in the user's cache directory."""
    root = xdg_base_directory("XDG_CACHE_HOME", ".cache")
    return root / CACHE_DIRECTORY / CACHE_FILENAME


def cache_key(host: str) -> str | None:
    """The key of `host`'s entry, or `None` when it has none.

    A query or a fragment is left out of the shown address, while the
    library may then reach another path: such an address shares no entry.
    """
    if "?" in host or "#" in host:
        return None
    return shown_host(host)


def read_instance_vocabulary(host: str) -> InstanceVocabulary:
    """Read one instance's cached vocabulary, indexed by `cache_key`.

    Never raises: a missing file, an unreadable file, invalid JSON, or a
    payload shaped unexpectedly all read back as an empty, non-failed
    entry -- the same thing a cache that was never written would report.
    """
    key = cache_key(host)
    if key is None:
        return InstanceVocabulary()
    return InstanceVocabulary(**_read_instances().get(key, {}))


def merge_instance_vocabulary(
    host: str,
    *,
    categories: Iterable[str] | None = None,
    tags: Iterable[str] | None = None,
    tracker_hosts: Iterable[str] | None = None,
) -> None:
    """Union newly observed values into `host`'s cached entry, atomically.

    A merge, not a replace: a command that only saw a filtered subset of
    the library must never erase names a broader run already learned.
    Also clears the cold-start probe witness for `host` -- writing fresh
    data *is* "a command that reached the instance", the signal the
    witness exists to react to.
    """
    _update_entry(
        host,
        categories=categories,
        tags=tags,
        tracker_hosts=tracker_hosts,
        cold_start_probe_failed=False,
    )


def record_cold_start_probe(
    host: str, *, categories: Iterable[str], tags: Iterable[str]
) -> None:
    """Store a complete probe, even if one or both vocabularies are empty."""
    _update_entry(
        host,
        categories=categories,
        tags=tags,
        cold_start_probe_failed=False,
        cold_start_probe_succeeded=True,
    )


def mark_cold_start_probe_failed(host: str) -> None:
    """Record that the one-shot cold-start probe for `host` failed.

    Leaves any existing cached lists untouched -- only the witness
    changes -- so a probe failure can never regress data a prior
    successful command already wrote.
    """
    _update_entry(host, cold_start_probe_failed=True)


def _update_entry(
    host: str,
    *,
    categories: Iterable[str] | None = None,
    tags: Iterable[str] | None = None,
    tracker_hosts: Iterable[str] | None = None,
    cold_start_probe_failed: bool | None = None,
    cold_start_probe_succeeded: bool | None = None,
) -> None:
    key = cache_key(host)
    if key is None:
        return
    # A key that is not its own shown form may hold what is never shown.
    instances = {
        name: value
        for name, value in _read_instances().items()
        if cache_key(name) == name
    }
    entry = instances.setdefault(key, {})

    if categories is not None:
        entry["categories"] = _merged(entry.get("categories", ()), categories)
    if tags is not None:
        entry["tags"] = _merged(entry.get("tags", ()), tags)
    if tracker_hosts is not None:
        entry["tracker_hosts"] = _merged(
            entry.get("tracker_hosts", ()), tracker_hosts
        )
    if cold_start_probe_failed is not None:
        entry["cold_start_probe_failed"] = cold_start_probe_failed
    if cold_start_probe_succeeded is not None:
        entry["cold_start_probe_succeeded"] = cold_start_probe_succeeded

    _write_cache_document(
        {"schema_version": SCHEMA_VERSION, "instances": instances}
    )


def _merged(
    existing: Iterable[str], new_values: Iterable[str]
) -> tuple[str, ...]:
    return tuple(sorted(set(existing) | set(printable_strings(new_values))))


def _sound_entry(value: dict[str, Any]) -> dict[str, Any]:
    """The fields of `InstanceVocabulary` that `value` holds well typed."""
    return {
        name: _string_tuple(value[name])
        for name in _LIST_FIELDS
        if name in value
    } | {
        name: value[name]
        for name in _FLAG_FIELDS
        if isinstance(value.get(name), bool)
    }


def printable_strings(values: Iterable[Any]) -> tuple[str, ...]:
    """The strings of `values` a terminal shows as written, in their order."""
    # A line break would make two proposals of one name, and a lone
    # surrogate raises once it is printed.
    return tuple(
        item
        for item in values
        if isinstance(item, str)
        and make_control_characters_visible(item) == item
    )


def _string_tuple(value: Any) -> tuple[str, ...]:
    return printable_strings(value) if isinstance(value, list) else ()


def _read_instances() -> dict[str, dict[str, Any]]:
    """Every cached entry, holding only what `_sound_entry` keeps.

    Never raises: anything else reads as absent.
    """
    try:
        path = cache_file_path()
        # Reading a named pipe would block.
        if not path.is_file():
            return {}
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(document, dict):
        return {}
    instances = document.get("instances")
    if not isinstance(instances, dict):
        return {}
    return {
        name: _sound_entry(value)
        for name, value in instances.items()
        if isinstance(value, dict)
    }


def _write_cache_document(document: dict[str, Any]) -> None:
    """Write `document` to the cache file, tolerating a write failure.

    The file is written by `write_private_text` (`0600`, atomic); the
    directory is created `0700` when it is missing, and an existing one
    loses its group and other permissions.
    Writing the cache is a side effect of a command that already
    succeeded at its real purpose, so any I/O failure here (a full
    disk, a read-only directory, a file where the directory should be)
    is swallowed rather than surfaced as a command failure.
    """
    path = cache_file_path()
    try:
        try:
            path.parent.mkdir(parents=True, mode=0o700)
        except FileExistsError:
            _close_to_others(path.parent)
        else:
            path.parent.chmod(0o700)
        write_private_text(
            path,
            json.dumps(document, indent=2, sort_keys=True) + "\n",
            temp_prefix=".completion-",
        )
    except OSError:
        return


def _close_to_others(directory: Path) -> None:
    """Take group and other permissions off `directory`, if it is one.

    Owner permissions are never added: a read-only directory stays so.
    """
    with suppress(OSError):
        mode = directory.stat().st_mode
        if stat.S_ISDIR(mode) and mode & 0o077:
            directory.chmod(stat.S_IMODE(mode) & ~0o077)
