"""The command for a tracker's new passkey or new host. Changes nothing."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from qbit_core.errors import InvalidInputError
from qbit_core.features.trackers import (
    PASSKEY_PLACEHOLDER,
    normalize_tracker_host,
    plan_tracker_passkey_replacement,
    tracker_host_or_none,
)
from qbit_core.shared.inspection import Inspection, select_and_inspect
from qbit_core.shared.selection import SelectionRequest, TorrentFilter
from qbit_ops.command_lines import instance_words
from qbit_ops.config import named_instance
from qbit_ops.mcp.actions import SHOWN_NAMES, command_line, shown

MAX_COMMANDS = 4

# ASCII only: a letter of another alphabet can pass for one of a known host.
_HOST = re.compile(
    r"(?:\w[\w.-]*|\[[0-9a-f:.]+\]|[0-9a-f]*:[0-9a-f]*:[0-9a-f:.]*)"
    r"(?::\d{1,5})?",
    re.IGNORECASE | re.ASCII,
)
# The `xn--` form of a name can hold long words of letters and digits.
_PUNYCODE_LABEL = re.compile(r"(?<![^.])xn--[a-z0-9-]+", re.IGNORECASE)
_LONG_WORD = re.compile(r"[A-Za-z0-9]{16,}")
_KEY_SEGMENT = re.compile(r"(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{16,}")
# A path word a command may repeat: anything else can be a secret.
_PATH_WORDS = frozenset({"", "announce", "announce.php", "tracker"})
_KEY_NAMES = frozenset({"passkey", "torrent_pass", "authkey"})
_SCHEMES = frozenset({"http", "https", "udp", "ws", "wss"})
# Stands for the new key while counting: never sent, never answered.
_NO_KEY_YET = "qbitopsCountsOnly"

_ROTATE = "qbit-ops trackers replace-passkey"
_PREVIEW_FIRST = (
    "It shows a preview and changes nothing; adding --no-dry-run applies it."
)
_HIDDEN_PROMPT = (
    "Run it in your own terminal: the passkey is typed at a hidden prompt, "
    f"never in this conversation. {_PREVIEW_FIRST}"
)
_CHECK_THE_HOST = (
    "Check that host on the tracker's own site, not in this conversation."
)
_MAY_REACH_MORE = (
    "That may be on other hosts and in more torrents than counted here: the "
    "preview shows how many."
)


def check_host(value: str, parameter: str) -> str:
    """A bare `host[:port]`, normalized, or a refusal that repeats nothing."""
    text = value.strip()
    refusal = ValueError(
        f"{parameter} takes a bare host in ASCII, such as tracker.example or "
        "tracker.example:2710; an internationalized name is written in its "
        "xn-- form. Do not paste an announce address or a passkey in this "
        "conversation: the command asks for the key at a hidden prompt."
    )
    if (
        len(text) > 253
        or not _HOST.fullmatch(text)
        or any(
            not word.isalpha() and not word.isdigit()
            for word in _LONG_WORD.findall(_PUNYCODE_LABEL.sub("", text))
        )
    ):
        raise refusal
    try:
        return normalize_tracker_host(text)
    except InvalidInputError:
        raise refusal from None


def prepare(
    client: Any, tracker: str, new_host: str | None = None
) -> dict[str, Any]:
    """Who announces to `tracker`, and the command the user runs for it.

    Both hosts are `check_host`'s output.
    """
    # The same selection as the commands: every torrent, one listing.
    inspection = select_and_inspect(
        client, SelectionRequest(filters=TorrentFilter())
    )
    # Each torrent announcing to the host, with its addresses there.
    affected = [
        (inspected.snapshot.name, there)
        for inspected in inspection.torrents
        if (
            there := [
                url
                for url in inspected.active_tracker_urls
                if tracker_host_or_none(url) == tracker
            ]
        )
    ]
    answer: dict[str, Any] = {
        "torrents": len(affected),
        "names": [shown(name) for name, _ in affected[:SHOWN_NAMES]],
    }
    if not affected:
        return answer | {
            "notes": ["No torrent announces to this host."],
            "commands": [],
        }
    urls = [url for _, there in affected for url in there]
    if new_host is None:
        commands, notes = _new_passkey(inspection, urls)
    else:
        commands, notes = _new_host(tracker, new_host, urls, len(affected))
    # The notes first: what to check is read before what to run.
    return answer | {"notes": notes, "commands": commands}


def _rotate_words() -> list[str]:
    return [*_ROTATE.split(), *instance_words(named_instance())]


def _new_passkey(
    inspection: Inspection, urls: list[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    forms = {_passkey_form(url) for url in urls}
    templates = sorted(form for form in forms if form)
    if None in forms or len(templates) > MAX_COMMANDS:
        return [{"command": command_line(_rotate_words())}], [
            _HIDDEN_PROMPT,
            "These announce addresses have no single shape to name, so it "
            "asks for the old and the new passkey and changes the old one "
            "in every tracker address that holds it.",
            _MAY_REACH_MORE,
        ]
    if not templates:
        return [], [
            "These announce addresses hold no passkey: there is none to "
            "replace."
        ]
    commands = [
        {
            "command": command_line([*_rotate_words(), "--tracker", template]),
            "torrents": plan_tracker_passkey_replacement(
                inspection, template, _NO_KEY_YET
            ).matched_source,
        }
        for template in templates
    ]
    notes = [_HIDDEN_PROMPT]
    if len(commands) > 1:
        notes.append(
            "The host is announced to in several forms: run each command."
        )
    if "" in forms:
        notes.append("Addresses with no passkey are left as they are.")
    return commands, notes


def _new_host(
    tracker: str, new_host: str, urls: list[str], torrents: int
) -> tuple[list[dict[str, Any]], list[str]]:
    keyless = all(_passkey_form(url) == "" for url in urls)
    target = f"https://{new_host}/announce"
    if not keyless:
        target = f"{target}/{PASSKEY_PLACEHOLDER}"
    command = command_line(
        ["qbit-ops", "trackers", "replace"]
        + instance_words(named_instance())
        + ["--source", tracker, "--target", target]
    )
    if keyless:
        notes = [
            f"The torrents will announce to {new_host}. {_CHECK_THE_HOST}",
            f"Run it in your own terminal. {_PREVIEW_FIRST}",
        ]
    else:
        notes = [
            f"The passkey you type will be sent to {new_host}. "
            f"{_CHECK_THE_HOST}",
            _HIDDEN_PROMPT,
        ]
    notes.append(
        "The address after --target is a guess: replace it with the one the "
        "tracker gives, keeping {passkey} where the passkey goes."
    )
    if len(set(urls)) > 1:
        notes.append(
            "The host has several announce addresses: the preview lists them "
            "and asks for one with --source-index, one per run."
        )
    return [{"command": command, "torrents": torrents}], notes


def _passkey_form(url: str) -> str | None:
    """The `--tracker` template of an announce address, rebuilt from the
    parts that hold no secret.

    `""` for an address with no key, `None` for one whose shape is not
    certain.
    """
    try:
        parsed = urlsplit(url)
        netloc = parsed.netloc
        if parsed.scheme not in _SCHEMES or "@" in netloc:
            return None
        check_host(netloc, "tracker")
    except ValueError:
        return None
    segments = parsed.path.split("/")
    keys = [
        index
        for index, segment in enumerate(segments)
        if segment not in _PATH_WORDS
    ]
    names = [name for name, _ in parse_qsl(parsed.query) if name in _KEY_NAMES]
    if not keys and not parsed.query:
        return ""
    query = ""
    in_path = [
        index for index in keys if _KEY_SEGMENT.fullmatch(segments[index])
    ]
    if not keys and len(names) == 1:
        query = f"{names[0]}={PASSKEY_PLACEHOLDER}"
    elif len(keys) == 1 and in_path and not names:
        segments[in_path[0]] = PASSKEY_PLACEHOLDER
    else:
        return None
    return urlunsplit((parsed.scheme, netloc, "/".join(segments), query, ""))
