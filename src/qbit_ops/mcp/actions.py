"""Bulk actions an agent prepares and the user approves, and the plans kept."""

from __future__ import annotations

import secrets
import shlex
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, get_args

from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    apply_bulk_torrent_action,
    list_torrent_snapshots,
    plan_bulk_torrent_action,
)
from qbit_core.features.trackers import (
    normalize_tracker_host,
    sanitize_tracker_text,
)
from qbit_core.qbit.client import send_once
from qbit_core.shared.parsers import format_byte_rate, parse_rate
from qbit_core.shared.selection import TorrentFilter, normalize_tokens

# The whole of what `--allow-changes` lets an agent prepare: a subset of
# the core's actions, never derived from it.
ActionName = Literal[
    "pause", "start", "reannounce", "tag_add", "tag_remove", "throttle"
]
ACTIONS: tuple[str, ...] = get_args(ActionName)
_TAG_ACTIONS = ("tag_add", "tag_remove")

PLAN_SECONDS = 600
MAX_PLANS = 8
MAX_TAGS = 10
MAX_TAG_LENGTH = 64
SHOWN_NAMES = 5
SHOWN_NAME_LENGTH = 60

_VERBS = {
    "pause": "pause",
    "start": "start",
    "reannounce": "reannounce",
    "tag_add": "add tags to",
    "tag_remove": "remove tags from",
    "throttle": "set rate limits on",
}
_COMMANDS = {
    "pause": "pause",
    "start": "start",
    "reannounce": "reannounce",
    "tag_add": "tag add",
    "tag_remove": "tag remove",
    "throttle": "throttle",
}


@dataclass(frozen=True)
class Request:
    """A checked request: what to plan, and the values as they were given."""

    action: ActionName
    selector: TorrentFilter
    filters: Mapping[str, Any]
    tags: tuple[str, ...] = ()
    rates: tuple[tuple[str, str], ...] = ()


@dataclass
class KeptPlan:
    plan_id: str
    plan: BulkTorrentActionPlan
    command: str | None
    expires_at: float
    asked: bool = False


class PlanStore:
    """The plans waiting for an answer, in this process only.

    A plan leaves at its first use, whatever the answer, so that the user
    is asked about it once and it applies once.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._plans: dict[str, KeptPlan] = {}

    def keep(self, plan: BulkTorrentActionPlan, command: str | None) -> str:
        with self._lock:
            self._forget_expired()
            while len(self._plans) >= MAX_PLANS:
                del self._plans[next(iter(self._plans))]
            plan_id = secrets.token_urlsafe(16)
            self._plans[plan_id] = KeptPlan(
                plan_id, plan, command, self._clock() + PLAN_SECONDS
            )
            return plan_id

    def question(self, plan_id: str, *, resumed: bool) -> KeptPlan | None:
        """The plan to put to the user, or `None`.

        `resumed` says the call carries the SDK's sealed state of a
        question already put; without it a plan is asked about only once.
        """
        with self._lock:
            self._forget_expired()
            kept = self._plans.get(plan_id)
            if kept is None or (kept.asked and not resumed):
                return None
            kept.asked = True
            return kept

    def take(self, plan_id: str) -> KeptPlan | None:
        with self._lock:
            self._forget_expired()
            return self._plans.pop(plan_id, None)

    def waiting(self, plan_id: str) -> bool:
        with self._lock:
            self._forget_expired()
            return plan_id in self._plans

    def _forget_expired(self) -> None:
        now = self._clock()
        for plan_id, kept in list(self._plans.items()):
            if now >= kept.expires_at:
                del self._plans[plan_id]


def check_request(
    action: str,
    selector: TorrentFilter,
    filters: Mapping[str, Any],
    tags: Sequence[str] | None,
    download_limit: str | None,
    upload_limit: str | None,
) -> Request:
    """Refuse, before any call, a request that names no bounded change."""
    if action not in ACTIONS:
        raise ValueError(f"action is one of {', '.join(ACTIONS)}.")
    if selector.is_empty:
        raise ValueError(
            "Give at least one filter: no action applies to every torrent."
        )

    names: tuple[str, ...] = ()
    if action in _TAG_ACTIONS:
        names = normalize_tokens(tags or ())
        # qBittorrent reads an empty list of tags to remove as all of them.
        if not names:
            raise ValueError(f"{action} takes at least one tag name.")
        if len(names) > MAX_TAGS or any(
            len(name) > MAX_TAG_LENGTH or "," in name or not name.isprintable()
            for name in names
        ):
            raise ValueError(
                f"Give at most {MAX_TAGS} tags of {MAX_TAG_LENGTH} printable "
                "characters each, without commas."
            )
    elif tags is not None:
        raise ValueError(f"{action} takes no tags.")

    given = (
        ("download_limit", download_limit),
        ("upload_limit", upload_limit),
    )
    rates = tuple((name, value) for name, value in given if value is not None)
    if action != "throttle" and rates:
        raise ValueError(f"{action} takes no rate limit.")
    if action == "throttle" and not rates:
        raise ValueError("throttle takes download_limit, upload_limit or both.")
    for name, value in rates:
        try:
            parse_rate(value)
        except (ValueError, OverflowError):
            raise ValueError(
                f"Invalid {name}: give a rate like '500KB' or 'unlimited'."
            ) from None

    return Request(action, selector, dict(filters), names, rates)  # type: ignore[arg-type]


def plan(client: Any, request: Request) -> BulkTorrentActionPlan:
    """Select and judge the torrents. Changes nothing."""
    rates = {name: parse_rate(value) for name, value in request.rates}
    return plan_bulk_torrent_action(
        client,
        request.action,
        filters=request.selector,
        tags=request.tags,
        download_limit=rates.get("download_limit"),
        upload_limit=rates.get("upload_limit"),
    )


def preview(
    store: PlanStore, request: Request, planned: BulkTorrentActionPlan
) -> dict[str, Any]:
    """The bounded view of a plan, kept when it would change something."""
    command = cli_command(request)
    answer: dict[str, Any] = {
        "action": request.action,
        "will_change": len(planned.changes),
        "unchanged": dict(Counter(skip.reason for skip in planned.skipped)),
        "names": [shown(c.name) for c in planned.changes[:SHOWN_NAMES]],
    }
    if request.tags:
        answer["tags"] = [shown(name) for name in request.tags]
    answer.update(request.rates)
    if planned.changes:
        answer["plan_id"] = store.keep(planned, command)
        answer["expires_in_seconds"] = PLAN_SECONDS
    else:
        answer["note"] = "Nothing would change: there is no plan to apply."
    answer.update(terminal_way(command))
    return answer


def terminal_way(command: str | None) -> dict[str, str | None]:
    """How the user does the same from a terminal."""
    if command is None:
        return {
            "command": None,
            "how_to_apply": (
                "A value cannot be written safely in a command: the user "
                "types it in a terminal."
            ),
        }
    return {
        "command": command,
        "how_to_apply": (
            "In a terminal this command only previews; adding --no-dry-run "
            "applies it. It selects the torrents again."
        ),
    }


def cli_command(request: Request) -> str | None:
    """The `qbit-ops` preview of the same request, or `None`.

    `None` when a value holds something a command must not carry: a
    character that does not print, or an address with its key.
    """
    words = ["qbit-ops", "torrents", *_COMMANDS[request.action].split()]
    values: list[str] = []
    for name, value in request.filters.items():
        if value is None or value is False:
            continue
        flag = "state" if name == "state_group" else name.replace("_", "-")
        words.append(f"--{flag}")
        if value is not True:
            text = str(value)
            if name == "tracker":
                text = normalize_tracker_host(text)
            words.append(shlex.quote(text))
            values.append(text)
    for name, value in request.rates:
        flag = "--down" if name == "download_limit" else "--up"
        words += [flag, shlex.quote(value)]
        values.append(value)
    if request.tags:
        # After `--`, a tag that starts with a dash stays a tag.
        words += ["--", *map(shlex.quote, request.tags)]
        values += request.tags
    if any(
        not value.isprintable() or sanitize_tracker_text(value) != value.strip()
        for value in values
    ):
        return None
    return " ".join(words)


def shown(text: str, length: int = SHOWN_NAME_LENGTH) -> str:
    """One third-party text on one line, bounded, with nothing hidden."""
    cleaned = "".join(map(_visible, sanitize_tracker_text(text)))
    return cleaned if len(cleaned) <= length else f"{cleaned[: length - 3]}..."


def _visible(character: str) -> str:
    category = unicodedata.category(character)
    if category == "Zs":
        return " "
    # Controls, direction marks, invisible and line separators.
    if category[0] in "CZ":
        return f"\\u{ord(character):04x}"
    return character


def confirmation(kept: KeptPlan) -> str:
    """The question put to the user, written from the plan alone.

    The same plan gives the same text: the SDK accepts an answer only for
    the text it recorded, and the plan's reference ties it to this plan.
    """
    planned = kept.plan
    count = len(planned.changes)
    noun = "torrent" if count == 1 else "torrents"
    lines = [f"qbit-ops: {_VERBS[planned.action]} {count} {noun}?"]
    if planned.tags:
        lines.append(f"Tags: {', '.join(map(_quoted, planned.tags))}")
    for label, limit in (
        ("Download", planned.download_limit),
        ("Upload", planned.upload_limit),
    ):
        if limit is not None:
            rate = (
                "unlimited"
                if limit == 0
                else f"{format_byte_rate(limit)} ({limit} B/s)"
            )
            lines.append(f"{label} limit: {rate}")
    lines += [f"- {_quoted(c.name)}" for c in planned.changes[:SHOWN_NAMES]]
    if count > SHOWN_NAMES:
        lines.append(f"and {count - SHOWN_NAMES} more")
    lines.append(f"Plan {kept.plan_id[:8]}")
    return "\n".join(lines)


def _quoted(text: str) -> str:
    escaped = shown(text).replace('"', '\\"')
    return f'"{escaped}"'


def count_listed(client: Any, planned: BulkTorrentActionPlan) -> int:
    """How many of the frozen torrents qBittorrent still lists."""
    hashes = [change.hash for change in planned.changes]
    return len(list_torrent_snapshots(client, hashes=hashes))


def apply(client: Any, planned: BulkTorrentActionPlan) -> dict[str, Any]:
    """Send the frozen plan once, and say only what is known."""
    answer: dict[str, Any] = {
        "action": planned.action,
        "torrents": len(planned.changes),
    }
    try:
        with send_once(client):
            apply_bulk_torrent_action(client, planned)
    except Exception:
        return answer | {
            "status": "unknown",
            "note": (
                "The request failed after it may have been sent: all, part "
                "or none of the change applied. It is not sent again. Look "
                "with find_torrents before preparing it again."
            ),
        }
    return answer | {
        "status": "sent",
        "note": (
            "qBittorrent took the request, which does not confirm the "
            "change. Look with find_torrents."
        ),
    }
