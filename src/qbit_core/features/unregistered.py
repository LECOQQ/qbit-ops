"""Recognize the tracker answers that mean "this torrent is not registered".

A closed list of failure reasons, each as public tracker software writes
it. A message is compared whole, or up to the detail its software appends,
so a neighbouring answer (a refused passkey, a torrent awaiting approval,
a tracker that is down) never matches, and an unknown wording stays an
ordinary failure.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from qbit_core.features.trackers import TrackerHealth

__all__ = [
    "KNOWN_UNREGISTERED_MESSAGES",
    "UnregisteredMessage",
    "are_unregistered",
    "is_unregistered_message",
]


@dataclass(frozen=True)
class UnregisteredMessage:
    """One failure reason, and the public source that writes it."""

    text: str
    source: str
    #: When the software appends a detail, what introduces it.
    detail_after: str | None = None


_UNIT3D = (
    "https://github.com/HDInnovations/UNIT3D-Community-Edition/blob/master/"
    "app/Exceptions/TrackerException.php"
)
_UNIT3D_ANNOUNCE = (
    "https://github.com/Roardom/UNIT3D-Announce/blob/main/src/error.rs"
)
_NEXUSPHP = (
    "https://github.com/xiaomlove/nexusphp/blob/php8/public/announce.php"
)
_OCELOT = "https://github.com/Mosasauroidea/Ocelot/blob/main/worker.cpp"
_TORRENTPIER = (
    "https://github.com/torrentpier/torrentpier/blob/master/"
    "app/Http/Controllers/Tracker/AnnounceController.php"
)

KNOWN_UNREGISTERED_MESSAGES: tuple[UnregisteredMessage, ...] = (
    # Also XBT Tracker's wording, in `misc/bt_strings.h`.
    UnregisteredMessage("Unregistered torrent", _OCELOT, detail_after=":"),
    UnregisteredMessage("Torrent not registered with this tracker", _UNIT3D),
    UnregisteredMessage("Torrent not exists", _NEXUSPHP),
    UnregisteredMessage("InfoHash not found", _UNIT3D_ANNOUNCE),
    UnregisteredMessage("Torrent not found", _UNIT3D_ANNOUNCE),
    UnregisteredMessage("Torrent has been deleted", _UNIT3D_ANNOUNCE),
    UnregisteredMessage(
        "Torrent not registered", _TORRENTPIER, detail_after=", info_hash ="
    ),
)


def _normalized(text: str) -> str:
    """Fold case and blanks, and drop one closing period."""
    return " ".join(text.split()).casefold().removesuffix(".")


_WHOLE = frozenset(
    _normalized(known.text) for known in KNOWN_UNREGISTERED_MESSAGES
)
_OPENINGS = tuple(
    _normalized(known.text + known.detail_after)
    for known in KNOWN_UNREGISTERED_MESSAGES
    if known.detail_after is not None
)


def is_unregistered_message(message: str | None) -> bool:
    """Whether a tracker's answer is one of the known wordings."""
    if not message:
        return False
    text = _normalized(message)
    return text in _WHOLE or text.startswith(_OPENINGS)


def are_unregistered(endpoints: Iterable[Mapping[str, Any]]) -> bool:
    """Whether these trackers of one torrent no longer register it.

    `endpoints` is the view `get_safe_tracker_details` returns, limited to
    the trackers being judged. Every enabled one must be failing with a
    known wording: a tracker that works, has not been contacted yet,
    answers anything else or cannot be classified leaves the doubt, and
    with a doubt the torrent is not unregistered. A disabled tracker
    proves nothing either way.
    """
    enabled = [
        endpoint
        for endpoint in endpoints
        if endpoint["health"] != TrackerHealth.DISABLED.value
    ]
    return bool(enabled) and all(
        endpoint["health"] == TrackerHealth.CRITICAL.value
        and is_unregistered_message(endpoint["message"])
        for endpoint in enabled
    )
