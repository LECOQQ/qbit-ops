"""Export and restore qBittorrent instance state."""

import json
import os
import stat
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, Literal, Protocol

from qbit_core.config import QbitConfig
from qbit_core.errors import QbitAuthenticationError, QbitConnectionError
from qbit_core.features.torrents import list_torrents_with_trackers
from qbit_core.features.trackers import (
    TrackerMatchMode,
    _read_tracker_url,
    describe_tracker_url,
    is_pseudo_tracker_marker,
    normalize_tracker_url,
    redact_tracker_identity,
    sanitize_tracker_text,
)
from qbit_core.qbit.client import (
    failed_change_text,
    failure_text,
    is_qbit_error,
    went_unanswered,
)
from qbit_core.qbit.fields import (
    get_field_as_string,
    get_field_as_tag_list,
    is_disabled_tracker,
)
from qbit_core.qbit.protocols import QbitRssRuleMutator, QbitRssRuleReader
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.inspection import read_item_trackers
from qbit_core.shared.private_file import write_private_text

__all__ = [
    "BackupExportError",
    "BackupRestorePlan",
    "BackupRestoreResult",
    "apply_backup_restore",
    "count_rss_rules",
    "diff_backup_exports",
    "export_destination_problem",
    "export_instance_state",
    "has_backup_diff",
    "load_export_file",
    "plan_backup_restore",
    "redact_backup_diff",
    "write_export_file",
]


class BackupExportError(ValueError):
    """Report an export file that cannot be written, read or used."""


_FAILED_READS = (QbitAuthenticationError, QbitConnectionError, OSError)
_NOT_RULES = "the answer is not a list of rules"


def export_instance_state(
    client: Any,
    config: QbitConfig,
    qbit_ops_version: str,
    qbittorrent_version: str,
    web_api_version: str,
    match_mode: TrackerMatchMode = "exact",
    on_rules_unread: Callable[[str], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Export torrents, trackers, RSS rules and metadata.

    qbit-ops's one deliberately sensitive export: unlike `trackers
    list`/`inspect`/`status`/`export`, this legitimately needs raw
    tracker announce URLs (including any passkey) to restore trackers
    later, and the RSS feed addresses a rule names, which often carry a
    key too. Treat the resulting file as a credential: never echo it to
    a terminal summary, and store it with restrictive permissions.
    `metadata.qbit_host` is reduced to scheme + host[:port] since
    `QBIT_HOST` can itself embed the qBittorrent password as userinfo.

    `rss_rules` and `summary.rss_rules` are `None` when the rules could
    not be read, which is not the same as no rule: `on_rules_unread` is
    then told why, in words safe to show.
    """
    torrents = _add_normalized_trackers(
        list_torrents_with_trackers(client, on_progress),
        match_mode,
    )
    # Counted from the torrents just read: a second library read could
    # describe another moment than the entries beside it.
    usage = Counter(
        tracker
        for torrent in torrents
        for tracker in torrent["normalized_trackers"]
    )
    tracker_usage = dict(sorted(usage.items()))
    # The rest of the backup stands without the rules; the file says so.
    try:
        rss_rules = _as_rules(client.rss_rules())
        unread = _NOT_RULES
    except Exception as error:
        # A failed read only: a defect of ours is raised.
        if not (isinstance(error, _FAILED_READS) or is_qbit_error(error)):
            raise
        rss_rules, unread = None, sanitize_tracker_text(failure_text(error))
    if rss_rules is None and on_rules_unread is not None:
        on_rules_unread(unread)

    return {
        "metadata": {
            "exported_at": datetime.now(UTC).isoformat(),
            "qbit_ops_version": qbit_ops_version,
            "qbit_host": redact_tracker_identity(config.host),
            "qbit_user": config.username or None,
            "qbittorrent_version": qbittorrent_version,
            "web_api_version": web_api_version,
            "tracker_match": match_mode,
        },
        "summary": {
            "torrents": len(torrents),
            "unique_trackers": len(tracker_usage),
            "tracker_match": match_mode,
            "rss_rules": None if rss_rules is None else len(rss_rules),
        },
        "torrents": torrents,
        "tracker_usage": tracker_usage,
        "rss_rules": rss_rules,
    }


# Matching history: qBittorrent rewrites it whenever a rule matches.
_RULE_HISTORY_FIELDS = frozenset({"lastMatch", "previouslyMatchedEpisodes"})


def _as_rules(value: Any) -> dict[str, dict[str, Any]] | None:
    """Return RSS rules by name, or `None` if `value` is not that."""
    if not isinstance(value, Mapping) or not all(
        isinstance(name, str) and isinstance(rule, Mapping)
        for name, rule in value.items()
    ):
        return None

    return {name: dict(rule) for name, rule in value.items()}


def count_rss_rules(client: Any) -> int | None:
    """How many RSS rules an export would hold, `None` if the instance does
    not answer with rules."""
    rules = _as_rules(client.rss_rules())
    return None if rules is None else len(rules)


def export_destination_problem(path: Path) -> str | None:
    """Why an export cannot be written to `path`, `None` when it can.
    Creates nothing."""
    try:
        # `lstat`, not `is_dir`: a symlink there is replaced, and from
        # Python 3.14 `is_dir` answers False instead of raising.
        if stat.S_ISDIR(path.lstat().st_mode):
            return "it is a folder"
    except (FileNotFoundError, NotADirectoryError):
        pass
    except (OSError, ValueError):
        return "the path cannot be accessed"
    if not path.parent.is_dir():
        return "its folder does not exist"
    if not os.access(path.parent, os.W_OK | os.X_OK):
        return "its folder is not writable"
    return None


def _differing_rule_fields(
    rule: Mapping[str, Any], other: Mapping[str, Any]
) -> list[str]:
    """Name the settings both rules record with another value.

    A setting only one of them has is not compared: rules gain fields
    from one qBittorrent version to the next.
    """
    return sorted(
        key
        for key in (rule.keys() & other.keys()) - _RULE_HISTORY_FIELDS
        if rule[key] != other[key]
    )


def write_export_file(
    path: Path, state: dict[str, Any], *, compact: bool = False
) -> None:
    """Write an export to `path`, readable by `load_export_file`.

    The export holds raw tracker announce URLs, so it is written by
    `write_private_text`: `0600` before the first byte, replaced
    atomically, no leftover, and a temporary name already taken is an
    ordinary error that removes nothing.
    """
    indent = None if compact else 2
    try:
        # Not held in a variable: a traceback may print the locals.
        write_private_text(
            path,
            json.dumps(state, sort_keys=True, indent=indent) + "\n",
            temp_prefix=".backup-export-",
        )
    except OSError as error:
        raise BackupExportError(
            f"Unable to write export file {path}: {error.strerror or error}"
        ) from error


def load_export_file(path: Path) -> dict[str, Any]:
    """Load a backup or tracker export JSON file."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise BackupExportError(
            f"Unable to read export file {path}: {error}"
        ) from error
    except UnicodeDecodeError:
        # `from None`: the decoding error holds the whole file.
        raise BackupExportError(
            f"Export file {path} is not UTF-8 text."
        ) from None
    except json.JSONDecodeError as error:
        reason = (
            "it starts with a byte order mark (BOM); "
            "save it as UTF-8 without one"
            if error.doc.startswith("\ufeff")
            else error.msg
        )
        raise BackupExportError(
            f"Invalid JSON in export file {path}: {reason}"
        ) from error
    except ValueError:
        raise BackupExportError(
            f"Invalid JSON in export file {path}: a number has too many digits"
        ) from None
    except RecursionError:
        raise BackupExportError(
            f"Invalid JSON in export file {path}: nested too deeply"
        ) from None

    if not isinstance(payload, dict):
        raise BackupExportError(
            f"Export file {path} must contain a JSON object at the root."
        )

    torrents = payload.get("torrents")
    if not isinstance(torrents, list):
        raise BackupExportError(
            f"Export file {path} is missing a 'torrents' list."
        )

    for index, entry in enumerate(torrents):
        tags = entry.get("tags") if isinstance(entry, dict) else None
        if tags is not None and not (
            isinstance(tags, list) and all(isinstance(tag, str) for tag in tags)
        ):
            raise BackupExportError(
                f"Export file {path} has an invalid 'tags' value for "
                f"torrent #{index + 1} (hash {entry.get('hash')!r}): "
                "expected a list of strings."
            )
        category = entry.get("category") if isinstance(entry, dict) else None
        if category is not None and not isinstance(category, str):
            raise BackupExportError(
                f"Export file {path} has an invalid 'category' value for "
                f"torrent #{index + 1} (hash {entry.get('hash')!r}): "
                "expected a string."
            )

    tracker_usage = payload.get("tracker_usage", {})
    if not isinstance(tracker_usage, dict):
        raise BackupExportError(
            f"Export file {path} has an invalid 'tracker_usage' object."
        )

    # `null` says the export could not read them.
    rss_rules = payload.get("rss_rules")
    if rss_rules is not None and _as_rules(rss_rules) is None:
        raise BackupExportError(
            f"Export file {path} has an invalid 'rss_rules' object: "
            "expected an object of rules by name."
        )

    return payload


def diff_backup_exports(
    baseline: dict[str, Any],
    target: dict[str, Any],
    *,
    baseline_source: str = "baseline",
    target_source: str = "target",
) -> dict[str, Any]:
    """Compare trackers, category, tags and RSS rules of two payloads.

    A category or tags that either side does not record are counted as
    unknown for that torrent, never compared. `summary.identical` is
    `None` when no difference was found but something was unknown.

    Rules are compared by name, and only the names of differing settings
    are reported, never a value: a feed address may hold a key.
    `rss_rules` is `None`, with `None` counts, when they were not
    compared: neither side records any, or one side's are unknown.
    """
    baseline_torrents = _index_torrents_by_hash(baseline["torrents"])
    target_torrents = _index_torrents_by_hash(target["torrents"])
    baseline_usage = _normalize_tracker_usage(baseline.get("tracker_usage", {}))
    target_usage = _normalize_tracker_usage(target.get("tracker_usage", {}))

    added_torrents = _list_torrent_refs_from_index(
        (
            hash_value
            for hash_value in target_torrents
            if hash_value not in baseline_torrents
        ),
        target_torrents,
    )
    removed_torrents = _list_torrent_refs_from_index(
        (
            hash_value
            for hash_value in baseline_torrents
            if hash_value not in target_torrents
        ),
        baseline_torrents,
    )

    changed_torrents: list[dict[str, Any]] = []
    category_changes: list[dict[str, Any]] = []
    tag_changes: list[dict[str, Any]] = []
    category_unknown = 0
    tags_unknown = 0
    for hash_value, baseline_torrent in baseline_torrents.items():
        target_torrent = target_torrents.get(hash_value)
        if target_torrent is None:
            continue

        torrent_ref = {
            "hash": baseline_torrent["hash"],
            "name": baseline_torrent["name"],
        }
        old_category = baseline_torrent["category"]
        new_category = target_torrent["category"]
        if old_category is None or new_category is None:
            category_unknown += 1
        elif old_category != new_category:
            category_changes.append(
                {
                    **torrent_ref,
                    "baseline": old_category,
                    "target": new_category,
                }
            )
        old_tags = baseline_torrent["tags"]
        new_tags = target_torrent["tags"]
        if old_tags is None or new_tags is None:
            tags_unknown += 1
        else:
            changes = _diff_sorted_values(old_tags, new_tags)
            if changes["added"] or changes["removed"]:
                tag_changes.append({**torrent_ref, **changes})

        tracker_changes = _diff_sorted_values(
            baseline_torrent.get("normalized_trackers", []),
            target_torrent.get("normalized_trackers", []),
        )
        if not tracker_changes["added"] and not tracker_changes["removed"]:
            continue

        changed_torrents.append(
            {**torrent_ref, "normalized_trackers": tracker_changes}
        )

    tracker_usage_diff = _diff_tracker_usage(baseline_usage, target_usage)
    baseline_rules = _as_rules(baseline.get("rss_rules"))
    target_rules = _as_rules(target.get("rss_rules"))
    rules_diff = None
    if baseline_rules is not None and target_rules is not None:
        rules_diff = _diff_rules(baseline_rules, target_rules)
    # Two exports made before rules were kept have none to compare.
    rules_unknown = rules_diff is None and (
        "rss_rules" in baseline or "rss_rules" in target
    )
    differs = bool(
        added_torrents
        or removed_torrents
        or changed_torrents
        or category_changes
        or tag_changes
        or tracker_usage_diff["added"]
        or tracker_usage_diff["removed"]
        or tracker_usage_diff["changed"]
        or (rules_diff is not None and any(rules_diff.values()))
    )
    identical: bool | None = not differs
    if not differs and (category_unknown or tags_unknown or rules_unknown):
        identical = None

    return {
        "summary": {
            "identical": identical,
            "baseline": {
                "source": baseline_source,
                "torrents": len(baseline_torrents),
                "unique_trackers": len(baseline_usage),
            },
            "target": {
                "source": target_source,
                "torrents": len(target_torrents),
                "unique_trackers": len(target_usage),
            },
            "added_torrents": len(added_torrents),
            "removed_torrents": len(removed_torrents),
            "changed_torrents": len(changed_torrents),
            "tracker_usage_added": len(tracker_usage_diff["added"]),
            "tracker_usage_removed": len(tracker_usage_diff["removed"]),
            "tracker_usage_changed": len(tracker_usage_diff["changed"]),
            "category_changes": len(category_changes),
            "category_unknown": category_unknown,
            "tag_changes": len(tag_changes),
            "tags_unknown": tags_unknown,
            **{
                f"rss_rules_{kind}": (
                    None if rules_diff is None else len(rules_diff[kind])
                )
                for kind in ("added", "removed", "changed")
            },
            "rss_rules_unknown": rules_unknown,
        },
        "added_torrents": added_torrents,
        "removed_torrents": removed_torrents,
        "changed_torrents": changed_torrents,
        "category_changes": category_changes,
        "tag_changes": tag_changes,
        "tracker_usage": tracker_usage_diff,
        "rss_rules": rules_diff,
    }


def _diff_rules(
    baseline: dict[str, dict[str, Any]], target: dict[str, dict[str, Any]]
) -> dict[str, list[Any]]:
    changed = [
        {"name": name, "fields": fields}
        for name in sorted(baseline.keys() & target.keys())
        if (fields := _differing_rule_fields(baseline[name], target[name]))
    ]

    return {
        "added": sorted(target.keys() - baseline.keys()),
        "removed": sorted(baseline.keys() - target.keys()),
        "changed": changed,
    }


def has_backup_diff(report: dict[str, Any]) -> bool:
    """Return whether a backup diff report contains any difference."""
    # `identical` is None when something is unknown but nothing differs.
    return report["summary"]["identical"] is False


def redact_backup_diff(report: dict[str, Any]) -> dict[str, Any]:
    """Reduce a diff report's tracker fields to safe `host[:port]` identities.

    Addresses inside torrent, category, tag and rule names are removed too.

    `backup diff`'s default rendering: `report` (from
    `diff_backup_exports`) compares the tracker URLs as exported (raw in
    the default `exact` match mode, so a passkey rotation is then a real
    difference), and its tracker fields reach output only through here --
    `--reveal-sensitive` bypasses this and renders `report` directly.
    Never mutates `report`; fields with no raw tracker data are passed
    through unchanged.
    """
    redacted_changed_torrents = [
        {
            "hash": torrent["hash"],
            "name": _redact_name(torrent["name"]),
            "normalized_trackers": {
                "added": _redact_identity_list(
                    torrent["normalized_trackers"]["added"]
                ),
                "removed": _redact_identity_list(
                    torrent["normalized_trackers"]["removed"]
                ),
            },
        }
        for torrent in report["changed_torrents"]
    ]
    # Category and tag names are free text: one may hold an announce URL.
    redacted_category_changes = [
        {
            **change,
            "name": _redact_name(change["name"]),
            "baseline": sanitize_tracker_text(change["baseline"]),
            "target": sanitize_tracker_text(change["target"]),
        }
        for change in report["category_changes"]
    ]
    redacted_tag_changes = [
        {
            **change,
            "name": _redact_name(change["name"]),
            "added": [sanitize_tracker_text(tag) for tag in change["added"]],
            "removed": [
                sanitize_tracker_text(tag) for tag in change["removed"]
            ],
        }
        for change in report["tag_changes"]
    ]

    tracker_usage = report["tracker_usage"]
    redacted_usage = {
        "added": _redact_usage_counts(tracker_usage["added"]),
        "removed": _redact_usage_counts(tracker_usage["removed"]),
        "changed": _redact_usage_changed(tracker_usage["changed"]),
    }

    return {
        "summary": report["summary"],
        "added_torrents": [
            {**ref, "name": _redact_name(ref["name"])}
            for ref in report["added_torrents"]
        ],
        "removed_torrents": [
            {**ref, "name": _redact_name(ref["name"])}
            for ref in report["removed_torrents"]
        ],
        "changed_torrents": redacted_changed_torrents,
        "category_changes": redacted_category_changes,
        "tag_changes": redacted_tag_changes,
        "tracker_usage": redacted_usage,
        "rss_rules": _redact_rules_diff(report["rss_rules"]),
    }


def _redact_rules_diff(rules_diff: dict[str, Any] | None) -> Any:
    if rules_diff is None:
        return None

    return {
        "added": [sanitize_tracker_text(n) for n in rules_diff["added"]],
        "removed": [sanitize_tracker_text(n) for n in rules_diff["removed"]],
        # A setting's name is free text too in a hand-written export.
        "changed": [
            {
                "name": sanitize_tracker_text(change["name"]),
                "fields": [
                    sanitize_tracker_text(str(f)) for f in change["fields"]
                ],
            }
            for change in rules_diff["changed"]
        ],
    }


def _redact_name(name: Any) -> Any:
    # A hand-written export may hold something else than a string here.
    return sanitize_tracker_text(name) if isinstance(name, str) else name


def _redact_identity_list(urls: list[str]) -> list[str]:
    """Reduce a list of raw tracker URLs to one sorted identity per tracker.

    Two trackers can both read `unknown`: they are told apart on the address
    as read, which is not returned.
    """
    shown = {
        _read_tracker_url(url).identity: describe_tracker_url(url).identity
        for url in urls
    }
    return sorted(shown.values())


def _redact_usage_counts(usage: dict[str, int]) -> dict[str, int]:
    """Re-key a raw-URL-keyed usage dict by identity, summing collisions."""
    redacted: dict[str, int] = {}
    for tracker_url, count in usage.items():
        identity = describe_tracker_url(tracker_url).identity
        redacted[identity] = redacted.get(identity, 0) + count

    return dict(sorted(redacted.items()))


def _redact_usage_changed(
    changed: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Re-key raw-URL `tracker_usage.changed` entries by tracker, each named
    by its identity.
    """
    merged: dict[str, dict[str, Any]] = {}
    for entry in changed:
        url = entry["tracker"]
        bucket = merged.setdefault(
            _read_tracker_url(url).identity,
            {
                "tracker": describe_tracker_url(url).identity,
                "baseline": 0,
                "target": 0,
            },
        )
        bucket["baseline"] += entry["baseline"]
        bucket["target"] += entry["target"]

    return sorted(merged.values(), key=lambda bucket: bucket["tracker"])


def _index_torrents_by_hash(
    torrents: list[Any],
) -> dict[str, dict[str, Any]]:
    """Index export torrents by lowercase hash."""
    indexed_torrents: dict[str, dict[str, Any]] = {}

    for torrent in torrents:
        if not isinstance(torrent, dict):
            raise BackupExportError(
                "Export torrent entries must be JSON objects."
            )

        hash_value = str(torrent.get("hash", "")).strip()
        if hash_value == "":
            raise BackupExportError(
                "Export torrent entries must include a hash."
            )

        category = torrent.get("category")
        tags = torrent.get("tags")
        indexed_torrents[hash_value.lower()] = {
            "hash": hash_value,
            "name": str(torrent.get("name", hash_value)),
            "normalized_trackers": _as_string_list(
                torrent.get("normalized_trackers", [])
            ),
            # None: not recorded, which is not the same as none set.
            "category": category if isinstance(category, str) else None,
            "tags": _as_string_list(tags) if isinstance(tags, list) else None,
        }

    return indexed_torrents


def _normalize_tracker_usage(tracker_usage: Any) -> dict[str, int]:
    """Normalize tracker usage counts from an export payload."""
    if not isinstance(tracker_usage, dict):
        return {}

    normalized_usage: dict[str, int] = {}
    for tracker_url, torrent_count in tracker_usage.items():
        try:
            normalized_usage[str(tracker_url)] = int(torrent_count)
        except (TypeError, ValueError, OverflowError):
            continue

    return normalized_usage


def _list_torrent_refs_from_index(
    hash_values: Any,
    torrents_by_hash: dict[str, dict[str, Any]],
) -> list[dict[str, str]]:
    """Build sorted torrent references using indexed torrent metadata."""
    torrent_refs: list[dict[str, str]] = []

    for hash_value in hash_values:
        torrent = torrents_by_hash[hash_value]
        torrent_refs.append(
            {
                "hash": torrent["hash"],
                "name": torrent["name"],
            }
        )

    return sorted(torrent_refs, key=lambda item: item["hash"])


def _diff_sorted_values(
    baseline_values: list[str],
    target_values: list[str],
) -> dict[str, list[str]]:
    """Return added and removed values between two sorted lists."""
    baseline_set = set(baseline_values)
    target_set = set(target_values)

    return {
        "added": sorted(target_set - baseline_set),
        "removed": sorted(baseline_set - target_set),
    }


def _diff_tracker_usage(
    baseline_usage: dict[str, int],
    target_usage: dict[str, int],
) -> dict[str, Any]:
    """Compare tracker usage maps between two exports."""
    added = {
        tracker_url: target_usage[tracker_url]
        for tracker_url in sorted(target_usage)
        if tracker_url not in baseline_usage
    }
    removed = {
        tracker_url: baseline_usage[tracker_url]
        for tracker_url in sorted(baseline_usage)
        if tracker_url not in target_usage
    }
    changed = [
        {
            "tracker": tracker_url,
            "baseline": baseline_usage[tracker_url],
            "target": target_usage[tracker_url],
        }
        for tracker_url in sorted(baseline_usage)
        if tracker_url in target_usage
        and baseline_usage[tracker_url] != target_usage[tracker_url]
    ]

    return {
        "added": added,
        "removed": removed,
        "changed": changed,
    }


def _as_string_list(values: Any) -> list[str]:
    """Convert export list values to strings."""
    if not isinstance(values, list):
        return []

    return [str(value) for value in values]


def _add_normalized_trackers(
    torrents: list[dict[str, Any]],
    match_mode: TrackerMatchMode,
) -> list[dict[str, Any]]:
    """Attach normalized active tracker identities to exported torrents."""
    enriched_torrents: list[dict[str, Any]] = []

    for torrent in torrents:
        normalized_trackers = sorted(
            {
                normalized_tracker
                for tracker in torrent["trackers"]
                if not tracker["disabled"]
                and (
                    normalized_tracker := normalize_tracker_url(
                        tracker["url"],
                        match_mode,
                    )
                )
                != ""
            }
        )
        enriched_torrent = dict(torrent)
        enriched_torrent["normalized_trackers"] = normalized_trackers
        enriched_torrents.append(enriched_torrent)

    return enriched_torrents


# --- Restore: additive-only replay of an export onto the live instance ----
#
# Never touches a torrent absent from the live instance (no torrent is
# ever created here -- that is `torrents import`'s job). Every mutation
# is additive: an existing category is never overwritten, an existing
# tag or tracker is never removed. A field missing from an older export
# (e.g. no "tags" key) naturally yields zero
# changes for that field -- "not captured" is indistinguishable from
# "nothing to add", which is exactly the safe behavior wanted.


@dataclass(frozen=True)
class BackupRestoreRuleChange:
    """An RSS rule to add. `definition` holds it as recorded, feed
    addresses and their keys included: never render it."""

    name: str
    definition: Mapping[str, Any] = field(repr=False)

    @property
    def enabled(self) -> bool:
        # qBittorrent reads a rule without the setting as enabled.
        return self.definition.get("enabled") is not False


@dataclass(frozen=True)
class BackupRestoreCategoryChange:
    hash: str
    name: str
    category: str


@dataclass(frozen=True)
class BackupRestoreTagChange:
    hash: str
    name: str
    added_tags: tuple[str, ...]


@dataclass(frozen=True)
class BackupRestoreTrackerChange:
    """`added_trackers` holds raw announce URLs (may carry a passkey) --
    needed by `apply_backup_restore`, but never meant to be rendered, so
    it is left out of `repr`. Callers must only ever display their
    number and what `describe_tracker_url` keeps of them."""

    hash: str
    name: str
    added_trackers: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True)
class BackupRestorePlan:
    operation: ClassVar = MutationOperation.BACKUP_RESTORE

    matched: int
    unmatched_hashes: tuple[str, ...]
    categories_to_create: tuple[str, ...]
    category_changes: tuple[BackupRestoreCategoryChange, ...]
    tag_changes: tuple[BackupRestoreTagChange, ...]
    tracker_changes: tuple[BackupRestoreTrackerChange, ...]
    # "absent": the export predates rules; "unknown": it could not read
    # them; "compared": the three tuples below cover all of its rules.
    rules_status: Literal["absent", "unknown", "compared"] = "absent"
    rule_changes: tuple[BackupRestoreRuleChange, ...] = ()
    identical_rules: tuple[str, ...] = ()
    differing_rules: tuple[str, ...] = ()
    # Torrents whose category is not the one recorded, and stays.
    kept_categories: tuple[str, ...] = ()

    @property
    def rules_matched(self) -> int:
        return (
            len(self.rule_changes)
            + len(self.identical_rules)
            + len(self.differing_rules)
        )

    @property
    def has_changes(self) -> bool:
        return bool(
            self.category_changes
            or self.tag_changes
            or self.tracker_changes
            or self.rule_changes
        )


@dataclass(frozen=True)
class BackupRestoreFailure:
    hash: str
    name: str
    action: str
    message: str
    # The call may still be carried out.
    unanswered: bool = False


@dataclass(frozen=True)
class BackupRestoreResult:
    categories_created: tuple[str, ...]
    categories_restored: int
    tags_restored: int
    trackers_restored: int
    failures: tuple[BackupRestoreFailure, ...]
    rules_restored: int = 0
    # Added by someone else since the preview, as recorded.
    rules_unchanged: tuple[str, ...] = ()
    # Torrents at least one change was written to.
    torrents_restored: int = 0
    # The caller no longer wanted the restore: the rest was not sent.
    stopped: bool = False


def _read_live_rules(client: Any) -> dict[str, dict[str, Any]]:
    rules = _as_rules(client.rss_rules())
    if rules is None:
        # Read as "no rule", it would let the restore overwrite them.
        raise BackupExportError(
            f"Unable to read the RSS rules of this instance: {_NOT_RULES}. "
            "Nothing was changed."
        )

    return rules


def _read_live_categories(client: Any) -> set[str]:
    categories = client.torrents_categories()
    if not isinstance(categories, Mapping):
        raise BackupExportError(
            "Unable to read the categories of this instance: the answer is "
            "not a list of categories. Nothing was changed."
        )

    return set(categories)


def _real_tracker_urls_from_export(trackers: Any) -> set[str]:
    """Extract real (non-disabled, non-pseudo) announce URLs from an
    export torrent's raw `trackers` list."""
    if not isinstance(trackers, list):
        return set()

    urls: set[str] = set()
    for tracker in trackers:
        if not isinstance(tracker, dict):
            continue
        if tracker.get("disabled"):
            continue
        url = str(tracker.get("url", "")).strip()
        if url == "" or is_pseudo_tracker_marker(url):
            continue
        urls.add(url)

    return urls


def _real_tracker_urls_live(trackers: Any) -> set[str]:
    """Extract real (non-disabled, non-pseudo) announce URLs from a live
    `client.torrents_trackers()` response."""
    urls: set[str] = set()
    for tracker in trackers:
        if is_disabled_tracker(tracker):
            continue
        url = get_field_as_string(tracker, "url")
        if url == "" or is_pseudo_tracker_marker(url):
            continue
        urls.add(url)

    return urls


def _sort_rules(
    recorded: Mapping[str, Mapping[str, Any]],
    live: Mapping[str, Mapping[str, Any]],
) -> tuple[list[BackupRestoreRuleChange], list[str], list[str]]:
    """Return the rules to add, then the names already there and the names
    taken by another rule."""
    changes: list[BackupRestoreRuleChange] = []
    identical: list[str] = []
    differing: list[str] = []
    # qBittorrent may drop the spaces around a name as it writes it: a name
    # that differs only by them is taken.
    taken = {name.strip() for name in live}
    for name, definition in sorted(recorded.items()):
        if name in live:
            differs = _differing_rule_fields(definition, live[name])
            (differing if differs else identical).append(name)
        elif name.strip() in taken:
            differing.append(name)
        else:
            taken.add(name.strip())
            changes.append(BackupRestoreRuleChange(name, definition))
    return changes, identical, differing


def plan_backup_restore(
    client: Any,
    export: dict[str, Any],
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> BackupRestorePlan:
    """Plan an additive restore from `export`.

    Category, tags and trackers only affect torrents already present
    locally (matched by hash); never adds a torrent absent locally,
    never overwrites an existing category, and never removes a tag or
    tracker. An RSS rule is planned only under a name the instance does
    not have, spaces around it aside. The feeds, categories and folders
    a rule cites are not checked.

    Raises `BackupExportError` when the export records rules and the
    instance's own cannot be read.
    """
    recorded_rules = _as_rules(export.get("rss_rules"))
    live_rules = _read_live_rules(client) if recorded_rules else {}
    rules_status: Literal["absent", "unknown", "compared"] = "absent"
    if recorded_rules is not None:
        rules_status = "compared"
    elif "rss_rules" in export:
        rules_status = "unknown"
    rule_changes, identical_rules, differing_rules = _sort_rules(
        recorded_rules or {}, live_rules
    )

    wants_trackers = any(
        _real_tracker_urls_from_export(entry.get("trackers"))
        for entry in export.get("torrents", [])
        if isinstance(entry, dict)
    )
    live_items = (
        client.torrents_info(include_trackers=True)
        if wants_trackers
        else client.torrents_info()
    )
    live_torrents = {
        get_field_as_string(torrent, "hash").lower(): torrent
        for torrent in live_items
    }
    existing_categories = _read_live_categories(client)

    matched = 0
    unmatched: list[str] = []
    categories_needed: set[str] = set()
    category_changes: list[BackupRestoreCategoryChange] = []
    tag_changes: list[BackupRestoreTagChange] = []
    tracker_changes: list[BackupRestoreTrackerChange] = []
    kept_categories: list[str] = []
    entries = export.get("torrents", [])

    for index, entry in enumerate(entries):
        if on_progress is not None:
            on_progress(index, len(entries))
        if not isinstance(entry, dict):
            continue
        export_hash = str(entry.get("hash", "")).strip()
        if export_hash == "":
            continue

        live_torrent = live_torrents.get(export_hash.lower())
        if live_torrent is None:
            unmatched.append(export_hash)
            continue
        matched += 1

        torrent_hash = get_field_as_string(live_torrent, "hash")
        name = get_field_as_string(live_torrent, "name")

        desired_category = str(entry.get("category") or "").strip()
        current_category = get_field_as_string(live_torrent, "category").strip()
        if desired_category != "" and current_category == "":
            category_changes.append(
                BackupRestoreCategoryChange(
                    hash=torrent_hash, name=name, category=desired_category
                )
            )
            if desired_category not in existing_categories:
                categories_needed.add(desired_category)
        elif desired_category not in ("", current_category):
            kept_categories.append(torrent_hash)

        desired_tags = {str(tag) for tag in entry.get("tags", []) or []}
        current_tags = set(get_field_as_tag_list(live_torrent))
        missing_tags = sorted(desired_tags - current_tags)
        if missing_tags:
            tag_changes.append(
                BackupRestoreTagChange(
                    hash=torrent_hash,
                    name=name,
                    added_tags=tuple(missing_tags),
                )
            )

        desired_trackers = _real_tracker_urls_from_export(entry.get("trackers"))
        if not desired_trackers:
            continue
        current_trackers = _real_tracker_urls_live(
            read_item_trackers(client, live_torrent)
        )
        missing_trackers = sorted(desired_trackers - current_trackers)
        if missing_trackers:
            tracker_changes.append(
                BackupRestoreTrackerChange(
                    hash=torrent_hash,
                    name=name,
                    added_trackers=tuple(missing_trackers),
                )
            )

    return BackupRestorePlan(
        matched=matched,
        unmatched_hashes=tuple(sorted(unmatched)),
        categories_to_create=tuple(sorted(categories_needed)),
        category_changes=tuple(category_changes),
        tag_changes=tuple(tag_changes),
        tracker_changes=tuple(tracker_changes),
        rules_status=rules_status,
        rule_changes=tuple(rule_changes),
        identical_rules=tuple(identical_rules),
        differing_rules=tuple(differing_rules),
        kept_categories=tuple(kept_categories),
    )


class QbitRestoreClient(QbitRssRuleReader, QbitRssRuleMutator, Protocol):
    """Everything a restore may call: it removes nothing."""

    def torrents_create_category(self, name: str) -> None: ...

    def torrents_set_category(
        self, torrent_hashes: str | list[str], category: str
    ) -> None: ...

    def torrents_add_tags(
        self, torrent_hashes: str | list[str], tags: str | list[str]
    ) -> None: ...

    def torrents_add_trackers(
        self, torrent_hash: str, urls: str | list[str]
    ) -> None: ...


def apply_backup_restore(
    client: QbitRestoreClient,
    plan: BackupRestorePlan,
    *,
    still_wanted: Callable[[], bool] = lambda: True,
) -> BackupRestoreResult:
    """Apply `plan`. Every action's outcome is recorded independently --
    one failure (e.g. a category that can't be created) never hides or
    blocks the others. `still_wanted` is asked before each write: on no,
    nothing more is sent."""
    categories_created: list[str] = []
    failures: list[BackupRestoreFailure] = []
    written: set[str] = set()
    stopped = False

    def go_on() -> bool:
        nonlocal stopped
        stopped = stopped or not still_wanted()
        return not stopped

    for category in plan.categories_to_create:
        if not go_on():
            break
        try:
            client.torrents_create_category(name=category)
            categories_created.append(category)
        except Exception as error:
            failures.append(
                BackupRestoreFailure(
                    hash="",
                    name=category,
                    action="create_category",
                    message=failed_change_text(error),
                    unanswered=went_unanswered(error),
                )
            )

    categories_restored = 0
    for change in plan.category_changes:
        if not go_on():
            break
        try:
            client.torrents_set_category(
                torrent_hashes=change.hash, category=change.category
            )
            categories_restored += 1
            written.add(change.hash)
        except Exception as error:
            failures.append(
                BackupRestoreFailure(
                    hash=change.hash,
                    name=change.name,
                    action="set_category",
                    message=failed_change_text(error),
                    unanswered=went_unanswered(error),
                )
            )

    tags_restored = 0
    for change in plan.tag_changes:
        if not go_on():
            break
        try:
            client.torrents_add_tags(
                torrent_hashes=change.hash, tags=list(change.added_tags)
            )
            tags_restored += 1
            written.add(change.hash)
        except Exception as error:
            failures.append(
                BackupRestoreFailure(
                    hash=change.hash,
                    name=change.name,
                    action="add_tags",
                    message=failed_change_text(error),
                    unanswered=went_unanswered(error),
                )
            )

    trackers_restored = 0
    for change in plan.tracker_changes:
        if not go_on():
            break
        try:
            client.torrents_add_trackers(
                torrent_hash=change.hash, urls=list(change.added_trackers)
            )
            trackers_restored += 1
            written.add(change.hash)
        except Exception as error:
            failures.append(
                BackupRestoreFailure(
                    hash=change.hash,
                    name=change.name,
                    action="add_trackers",
                    message=sanitize_tracker_text(failed_change_text(error)),
                    unanswered=went_unanswered(error),
                )
            )

    # Last: an enabled rule may start downloading into the categories.
    rules_restored, rules_unchanged = _add_rules(
        client, plan.rule_changes, failures, go_on
    )

    return BackupRestoreResult(
        categories_created=tuple(categories_created),
        categories_restored=categories_restored,
        tags_restored=tags_restored,
        trackers_restored=trackers_restored,
        failures=tuple(failures),
        rules_restored=rules_restored,
        rules_unchanged=rules_unchanged,
        torrents_restored=len(written),
        stopped=stopped,
    )


def _add_rules(
    client: QbitRestoreClient,
    changes: tuple[BackupRestoreRuleChange, ...],
    failures: list[BackupRestoreFailure],
    go_on: Callable[[], bool],
) -> tuple[int, tuple[str, ...]]:
    """Add each rule whose name is still free. Return how many were, and
    the names found there as recorded."""
    if not changes or not go_on():
        return 0, ()

    def _failed(
        change: BackupRestoreRuleChange,
        message: str,
        *,
        unanswered: bool = False,
    ) -> None:
        failures.append(
            BackupRestoreFailure(
                hash="",
                name=sanitize_tracker_text(change.name),
                action="set_rss_rule",
                # The request holds the feed addresses.
                message=sanitize_tracker_text(message),
                unanswered=unanswered,
            )
        )

    # Read again: `rss/setRule` replaces a rule of the same name, and one
    # may have been added since the preview.
    try:
        live_rules = _as_rules(client.rss_rules())
        unread = _NOT_RULES
    except Exception as error:
        live_rules, unread = None, failure_text(error)
    if live_rules is None:
        for change in changes:
            _failed(change, f"Not written: {unread}")
        return 0, ()

    taken = {name.strip() for name in live_rules}
    restored = 0
    unchanged: list[str] = []
    for change in changes:
        live_rule = live_rules.get(change.name)
        if live_rule is not None:
            if _differing_rule_fields(change.definition, live_rule):
                _failed(
                    change, "Added since the preview: it was not overwritten."
                )
            else:
                unchanged.append(change.name)
        elif change.name.strip() in taken:
            _failed(
                change,
                "Not written: a name that differs only by spaces was added "
                "since the preview.",
            )
        else:
            if not go_on():
                break
            try:
                client.rss_set_rule(
                    rule_name=change.name, rule_def=dict(change.definition)
                )
                restored += 1
            except Exception as error:
                _failed(
                    change,
                    failed_change_text(error),
                    unanswered=went_unanswered(error),
                )

    return restored, tuple(unchanged)
