"""Disk-backed cache of live vocabularies for shell completion.

This module owns *storage* only: where the cache file lives, how it is
read and merge-written, and the cold-start probe outcome. Building the
Typer `autocompletion` callback that decides *when* to read, probe or
skip is `qbit_ops.cli.completion_live`.

The cache is one file in `$XDG_CACHE_HOME/qbit-ops/` (`~/.cache/qbit-ops/`
when that variable is empty or not an absolute path), written for its
owner only. Entries are indexed by the address of the resolved
configuration in its one form, whatever the way it is written: two
instances never share an entry, and no credential reaches the file. An
address that cannot be shown (`status.shown_host`), or that holds a query
or a fragment (`cache_key`), has no entry: nothing is read or written for
it. Nothing is written next to a `.env`.

Every read is exception-safe by construction: a missing, truncated or
otherwise unreadable file reads back exactly like an empty cache, never
raising, and so does any part of it that is not of the shape written
here. A write starts from what reads back. A shell-completion callback
that raises breaks the user's shell, not just the command -- see the
module docstring of `completion_live.py`.

A shell may put a proposed value on the command line unquoted, so only
a plain name (`offerable_names`) or `host[:port]` (`offerable_hosts`) is
written, read or offered.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from qbit_core.features.status import shown_host
from qbit_core.features.trackers import shown_name
from qbit_core.shared.private_file import close_to_others, write_private_text
from qbit_ops.config import instance_address, xdg_base_directory

__all__ = [
    "InstanceVocabulary",
    "cache_file_path",
    "cache_key",
    "read_instance_vocabulary",
    "merge_instance_vocabulary",
    "mark_cold_start_probe_failed",
    "record_cold_start_probe",
    "offerable_names",
    "offerable_hosts",
]

CACHE_DIRECTORY = "qbit-ops"
CACHE_FILENAME = "completion.json"
SCHEMA_VERSION = 1
_FLAG_FIELDS = ("cold_start_probe_failed", "cold_start_probe_succeeded")
# Besides the letters, marks and numbers of any script.
_NAME_PUNCTUATION = frozenset("_-.+:/")
# A name or an IPv4 address, or IPv6 as tracker identities write it,
# without brackets; then an optional port.
_HOST = re.compile(r"(?!-)[\w.-]+(?::[0-9]+)?|[0-9a-f]*:[0-9a-f]*:[0-9a-f.:]*")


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
    shown = shown_host(host)
    return None if shown is None else instance_address(shown) or shown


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
    instances = _read_instances()
    entry = instances.setdefault(key, {})

    if categories is not None:
        entry["categories"] = _merged(
            entry.get("categories", ()), offerable_names(categories)
        )
    if tags is not None:
        entry["tags"] = _merged(entry.get("tags", ()), offerable_names(tags))
    if tracker_hosts is not None:
        entry["tracker_hosts"] = _merged(
            entry.get("tracker_hosts", ()), offerable_hosts(tracker_hosts)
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
    return tuple(sorted(set(existing) | set(new_values)))


def _sound_entry(value: dict[str, Any]) -> dict[str, Any]:
    """The fields of `InstanceVocabulary` that `value` holds well typed."""
    return {
        name: offer(value[name]) if isinstance(value[name], list) else ()
        for name, offer in (
            ("categories", offerable_names),
            ("tags", offerable_names),
            ("tracker_hosts", offerable_hosts),
        )
        if name in value
    } | {
        name: value[name]
        for name in _FLAG_FIELDS
        if isinstance(value.get(name), bool)
    }


def offerable_names(values: Iterable[Any]) -> tuple[str, ...]:
    """The plain names of `values` that a page shows as they are, in their
    order; none starts with `-`."""
    return tuple(
        item
        for item in values
        if isinstance(item, str)
        and item
        and not item.startswith("-")
        and all(
            character in _NAME_PUNCTUATION
            or unicodedata.category(character)[0] in "LMN"
            for character in item
        )
        and shown_name(item) == item
    )


def offerable_hosts(values: Iterable[Any]) -> tuple[str, ...]:
    """The `host[:port]` values of `values`, in their order."""
    return tuple(
        item
        for item in values
        if isinstance(item, str) and _HOST.fullmatch(item)
    )


def _read_instances() -> dict[str, dict[str, Any]]:
    """Every cached entry by `cache_key`, holding only what `_sound_entry`
    keeps: up to 0.11, each spelling of an address had its own.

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
    entries: dict[str, dict[str, Any]] = {}
    for name, value in instances.items():
        key = cache_key(name)
        # A name that is not its own shown form may hold what is never shown.
        if key is None or shown_host(name) != name:
            continue
        if not isinstance(value, dict):
            continue
        entry = entries.setdefault(key, {})
        for field, found in _sound_entry(value).items():
            known = entry.get(field)
            entry[field] = (
                known or found
                if isinstance(found, bool)
                else _merged(known or (), found)
            )
    return entries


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
            close_to_others(path.parent)
        else:
            path.parent.chmod(0o700)
        write_private_text(
            path,
            json.dumps(document, indent=2, sort_keys=True) + "\n",
            temp_prefix=".completion-",
        )
    except OSError:
        return
