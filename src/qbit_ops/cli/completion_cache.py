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
raising. A shell-completion callback that raises breaks the user's
shell, not just the command -- see the module docstring of
`completion_live.py`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from qbit_core.features.status import shown_host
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
]

CACHE_DIRECTORY = "qbit-ops"
CACHE_FILENAME = "completion.json"
SCHEMA_VERSION = 1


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
    data = _read_cache_document()
    entry = data.get("instances", {}).get(key)
    if not isinstance(entry, dict):
        return InstanceVocabulary()

    return InstanceVocabulary(
        categories=_string_tuple(entry.get("categories")),
        tags=_string_tuple(entry.get("tags")),
        tracker_hosts=_string_tuple(entry.get("tracker_hosts")),
        cold_start_probe_failed=bool(
            entry.get("cold_start_probe_failed", False)
        ),
        cold_start_probe_succeeded=(
            entry.get("cold_start_probe_succeeded") is True
        ),
    )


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
    data = _read_cache_document()
    instances = data.get("instances")
    if not isinstance(instances, dict):
        instances = {}
    # A key that is not its own shown form may hold what is never shown.
    instances = {
        name: value
        for name, value in instances.items()
        if cache_key(name) == name
    }
    existing = instances.get(key)
    entry: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}

    if categories is not None:
        entry["categories"] = _merged(entry.get("categories"), categories)
    if tags is not None:
        entry["tags"] = _merged(entry.get("tags"), tags)
    if tracker_hosts is not None:
        entry["tracker_hosts"] = _merged(
            entry.get("tracker_hosts"), tracker_hosts
        )
    if cold_start_probe_failed is not None:
        entry["cold_start_probe_failed"] = cold_start_probe_failed
    if cold_start_probe_succeeded is not None:
        entry["cold_start_probe_succeeded"] = cold_start_probe_succeeded

    instances[key] = entry
    _write_cache_document(
        {"schema_version": SCHEMA_VERSION, "instances": instances}
    )


def _merged(existing: Any, new_values: Iterable[str]) -> list[str]:
    return sorted(
        set(_string_tuple(existing)) | {value for value in new_values}
    )


def _string_tuple(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def _read_cache_document() -> dict[str, Any]:
    try:
        raw = cache_file_path().read_text(encoding="utf-8")
        document = json.loads(raw)
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return document if isinstance(document, dict) else {}


def _write_cache_document(document: dict[str, Any]) -> None:
    """Write `document` to the cache file, tolerating a write failure.

    The file is written by `write_private_text` (`0600`, atomic); the
    directory is created `0700` when it is missing.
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
            pass
        else:
            path.parent.chmod(0o700)
        write_private_text(
            path,
            json.dumps(document, indent=2, sort_keys=True) + "\n",
            temp_prefix=".completion-",
        )
    except OSError:
        return
