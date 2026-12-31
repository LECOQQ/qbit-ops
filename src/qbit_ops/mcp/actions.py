"""Bulk actions an agent prepares and the user approves, and the plans kept."""

from __future__ import annotations

import re
import secrets
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

from qbit_core.errors import QbitAuthenticationError
from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    apply_bulk_torrent_action,
    list_torrent_snapshots,
    plan_bulk_torrent_action,
)
from qbit_core.features.trackers import (
    is_link_or_credential,
    normalize_tracker_host,
    sanitize_tracker_text,
)
from qbit_core.qbit.client import went_unanswered
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.parsers import format_byte_rate, parse_rate
from qbit_core.shared.selection import TorrentFilter, normalize_tags
from qbit_ops.changes_store import record_and_apply
from qbit_ops.command_lines import instance_words
from qbit_ops.config import named_instance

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
_OPERATIONS = {
    "pause": MutationOperation.TORRENTS_PAUSE,
    "start": MutationOperation.TORRENTS_START,
    "reannounce": MutationOperation.TORRENTS_REANNOUNCE,
    "tag_add": MutationOperation.TORRENTS_TAG_ADD,
    "tag_remove": MutationOperation.TORRENTS_TAG_REMOVE,
    "throttle": MutationOperation.TORRENTS_THROTTLE,
}
_COMMANDS = {
    "pause": "pause",
    "start": "start",
    "reannounce": "reannounce",
    "tag_add": "tag add",
    "tag_remove": "tag remove",
    "throttle": "throttle",
}
# What PowerShell, cmd or fish do not read as a POSIX shell does, quoted or
# not; and a dash after a space, which cmd reads as an option of its own.
_SHELL_DIVERGENT = re.compile(r"""[&|;<>$%^\\"'`,@\u2018-\u201f]|\s-""")
# Still read inside double quotes by bash, fish, PowerShell or cmd; PowerShell
# takes a curly double quote for a plain one.
_READ_IN_QUOTES = re.compile(r'["$`\\%!\u201c-\u201e]')
_BARE_WORD = re.compile(r"[A-Za-z0-9_./:+-]+")
# Characters that show nothing, though Python calls them printable.
_BLANK = re.compile(
    r"[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164"
    r"\ufe00-\ufe0f\uffa0\U0001d159\U000e0100-\U000e01ef]"
)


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
    # Where it was planned: never answered nor logged, a host can be private.
    instance: str = field(repr=False)
    selected_by: str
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

    def keep(
        self,
        plan: BulkTorrentActionPlan,
        command: str | None,
        instance: str,
        selected_by: str,
    ) -> str:
        with self._lock:
            self._forget_expired()
            while len(self._plans) >= MAX_PLANS:
                del self._plans[next(iter(self._plans))]
            plan_id = secrets.token_urlsafe(16)
            self._plans[plan_id] = KeptPlan(
                plan_id,
                plan,
                command,
                instance,
                selected_by,
                self._clock() + PLAN_SECONDS,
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
        names = normalize_tags(tags or ())
        # qBittorrent reads an empty list of tags to remove as all of them.
        if not names:
            raise ValueError(f"{action} takes at least one tag name.")
        if len(names) > MAX_TAGS:
            raise ValueError(f"Give at most {MAX_TAGS} tags.")
        # A new tag is written as given, so the question shows it as given.
        # One to remove may be a mistake: what must not show is hidden.
        if action == "tag_add" and any(
            len(name) > MAX_TAG_LENGTH
            or shown(name, MAX_TAG_LENGTH) != name
            or is_link_or_credential(name)
            for name in names
        ):
            raise ValueError(
                f"Give tags of at most {MAX_TAG_LENGTH} characters, that the "
                "confirmation can show as written: no hidden character, "
                "address or key."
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


def instance_of(client: Any) -> str:
    """Which qBittorrent `client` talks to, to compare and never to show."""
    return str(getattr(client, "host", ""))


def plan(client: Any, request: Request) -> tuple[str, BulkTorrentActionPlan]:
    """Select and judge the torrents, and say where. Changes nothing."""
    rates = {name: parse_rate(value) for name, value in request.rates}
    return instance_of(client), plan_bulk_torrent_action(
        client,
        request.action,
        filters=request.selector,
        tags=request.tags,
        download_limit=rates.get("download_limit"),
        upload_limit=rates.get("upload_limit"),
    )


def preview(
    store: PlanStore,
    request: Request,
    instance: str,
    planned: BulkTorrentActionPlan,
) -> dict[str, Any]:
    """The bounded view of a plan, kept when it would change something."""
    command = cli_command(request)
    selected_by = _selected_by(request.filters)
    answer: dict[str, Any] = {
        "action": request.action,
        "summary": _headline(planned),
        "selected_by": selected_by,
        "will_change": len(planned.changes),
        "unchanged": dict(Counter(skip.reason for skip in planned.skipped)),
        "names": [shown(c.name) for c in planned.changes[:SHOWN_NAMES]],
    }
    if request.tags:
        answer["tags"] = [shown(tag, MAX_TAG_LENGTH) for tag in request.tags]
    answer.update(request.rates)
    if planned.changes:
        answer["plan_id"] = store.keep(planned, command, instance, selected_by)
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


def _criteria(
    filters: Mapping[str, Any],
) -> Iterator[tuple[str, str | None]]:
    """The filters that restrict, with `None` for one that takes no value.

    A tracker address is its host.
    """
    for name, value in filters.items():
        if value is None or value is False:
            continue
        if value is True:
            yield name, None
        elif name == "tracker":
            yield name, normalize_tracker_host(str(value))
        else:
            yield name, str(value)


def _selected_by(filters: Mapping[str, Any]) -> str:
    return ", ".join(
        name if text is None else f"{name} {_quoted(text)}"
        for name, text in _criteria(filters)
    )


def command_line(words: Sequence[str]) -> str | None:
    """`words` as bash, fish, PowerShell and cmd all read them, or `None`.

    Double quotes only: cmd keeps single quotes as part of the value.
    """
    if any(
        not word.isprintable() or _READ_IN_QUOTES.search(word) for word in words
    ):
        return None
    return " ".join(
        word if _BARE_WORD.fullmatch(word) else f'"{word}"' for word in words
    )


def cli_command(request: Request) -> str | None:
    """The `qbit-ops` preview of the same request, or `None`.

    `None` when a value holds something a command must not carry: a
    character that does not print, one another shell reads differently, or
    an address with its key.
    """
    words = ["qbit-ops", "torrents", *_COMMANDS[request.action].split()]
    words += instance_words(named_instance())
    values: list[str] = []
    for name, text in _criteria(request.filters):
        flag = "state" if name == "state_group" else name.replace("_", "-")
        words.append(f"--{flag}")
        if text is not None:
            words.append(text)
            values.append(text)
    for name, value in request.rates:
        flag = "--down" if name == "download_limit" else "--up"
        words += [flag, value]
        values.append(value)
    if request.tags:
        # After `--`, a tag that starts with a dash stays a tag.
        words += ["--", *request.tags]
        values += request.tags
    if any(
        _SHELL_DIVERGENT.search(value)
        or sanitize_tracker_text(value) != value.strip()
        for value in values
    ):
        return None
    return command_line(words)


def shown(text: str, length: int = SHOWN_NAME_LENGTH) -> str:
    """One third-party text on one line, bounded, with nothing hidden."""
    cleaned = "".join(map(_visible, sanitize_tracker_text(text)))
    return cleaned if len(cleaned) <= length else f"{cleaned[: length - 3]}..."


def _visible(character: str) -> str:
    category = unicodedata.category(character)
    if category == "Zs":
        return " "
    # Controls, direction marks, invisible and line separators.
    if category[0] in "CZ" or _BLANK.match(character):
        return f"\\u{ord(character):04x}"
    return character


def _headline(planned: BulkTorrentActionPlan) -> str:
    """The action and how much of the library it touches."""
    noun = "torrent" if planned.scanned == 1 else "torrents"
    return (
        f"{_VERBS[planned.action]} {len(planned.changes)} of "
        f"{planned.scanned} {noun}"
    )


def confirmation(kept: KeptPlan) -> str:
    """The question put to the user, written from the plan alone.

    The same plan gives the same text: the SDK accepts an answer only for
    the text it recorded, and the plan's reference ties it to this plan.
    """
    planned = kept.plan
    count = len(planned.changes)
    lines = [
        f"qbit-ops: {_headline(planned)}?",
        f"Selected by: {kept.selected_by}",
    ]
    if planned.tags:
        tags = (_quoted(tag, MAX_TAG_LENGTH) for tag in planned.tags)
        lines.append(f"Tags: {', '.join(tags)}")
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


def _quoted(text: str, length: int = SHOWN_NAME_LENGTH) -> str:
    escaped = shown(text, length).replace('"', '\\"')
    return f'"{escaped}"'


def count_listed(client: Any, planned: BulkTorrentActionPlan) -> int:
    """How many of the frozen torrents qBittorrent still lists."""
    hashes = [change.hash for change in planned.changes]
    return len(list_torrent_snapshots(client, hashes=hashes))


def apply(
    client: Any,
    planned: BulkTorrentActionPlan,
    on_refused_login: Callable[[QbitAuthenticationError], None],
) -> dict[str, Any]:
    """Send the frozen plan once, record it for `qbit-ops undo`, and say
    only what is known."""
    answer: dict[str, Any] = {
        "action": planned.action,
        "torrents": len(planned.changes),
    }
    warnings: list[str] = []

    try:
        record_and_apply(
            client,
            _OPERATIONS[planned.action],
            planned,
            lambda: apply_bulk_torrent_action(client, planned),
            warn=warnings.append,
        )
    except Exception as error:
        # The core wraps what a call raised: a login refused while sending
        # is one the caller must not send again.
        if isinstance(error.__cause__, QbitAuthenticationError):
            on_refused_login(error.__cause__)
        if warnings:
            answer["warnings"] = warnings
        # Two limits are two requests: the first may have been taken.
        two_requests = None not in (
            planned.download_limit,
            planned.upload_limit,
        )
        if not (two_requests or went_unanswered(error)):
            return answer | {
                "status": "not_applied",
                "reason": (
                    "qBittorrent refused the request, or never got it: "
                    "nothing changed. It is not sent again."
                ),
            }
        return answer | {
            "status": "unknown",
            "note": (
                "The request failed after it may have been sent: all, part "
                "or none of the change applied. It is not sent again. Look "
                "with find_torrents before preparing it again."
            ),
        }
    if warnings:
        answer["warnings"] = warnings
    return answer | {
        "status": "sent",
        "note": (
            "qBittorrent took the request, which does not confirm the "
            "change. Look with find_torrents."
        ),
    }
