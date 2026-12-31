"""Manage qBittorrent trackers.

Every tracker-facing surface must route through the sanitization
primitives defined here (`redact_tracker_identity`,
`normalize_tracker_host`, `describe_tracker_url`,
`sanitize_tracker_text`) before rendering anything derived from a
tracker announce URL or tracker-provided message. Sanitization is
structural (strip anything shaped like a credential-bearing URL) and
never relies on a configured password or passkey. A tracker-provided
message goes through `tracker_message_sanitizer`, which also masks the
values its torrent's own tracker URLs carry.
"""

import ipaddress
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import cache
from typing import Any, Literal
from urllib.parse import (
    parse_qsl,
    quote_plus,
    unquote,
    unquote_plus,
    urlsplit,
    urlunsplit,
)

from qbit_core.errors import InvalidInputError, RefusalCode
from qbit_core.qbit.client import (
    failed_change,
    failed_change_text,
    went_unanswered,
)
from qbit_core.qbit.fields import (
    get_field_as_string,
    get_raw_tracker_status,
    is_pseudo_tracker_marker,
    pseudo_tracker_label,
)
from qbit_core.qbit.protocols import QbitTrackerMutator
from qbit_core.shared.inspection import (
    InspectedTorrent,
    Inspection,
    select_and_inspect,
)
from qbit_core.shared.selection import SelectionRequest

__all__ = [
    "PASSKEY_MIN_LENGTH",
    "PASSKEY_PLACEHOLDER",
    "AmbiguousSourceError",
    "PasskeyReplacementChange",
    "PasskeyReplacementPlan",
    "PasskeyUrlForm",
    "SafeTrackerIdentity",
    "TrackerAdditionChange",
    "TrackerAdditionPlan",
    "TrackerHealth",
    "TrackerMatchMode",
    "TrackerRemovalChange",
    "TrackerRemovalPlan",
    "TrackerReplacementChange",
    "TrackerReplacementPlan",
    "apply_tracker_addition",
    "apply_tracker_passkey_replacement",
    "apply_tracker_removal",
    "apply_tracker_replacement",
    "check_passkey_pair",
    "check_passkey_template",
    "compared_and_shown_host",
    "compute_tracker_aggregate_health",
    "describe_tracker_url",
    "export_tracker_state",
    "fill_passkey_template",
    "has_tracker_host",
    "inspect_tracker",
    "make_control_characters_visible",
    "normalize_tracker_host",
    "plan_passkey_rotation",
    "plan_tracker_addition",
    "plan_tracker_passkey_replacement",
    "plan_tracker_removal",
    "plan_tracker_replacement",
    "redact_tracker_identity",
    "sanitize_tracker_text",
    "shown_name",
    "tracker_host_or_none",
    "tracker_message_sanitizer",
    "without_keys",
]

TrackerMatchMode = Literal["exact", "without-query"]

# Matches a scheme-prefixed URL (`https://...`, `udp://...`), the primary
# shape a raw announce URL takes inside an otherwise-safe message. The
# scheme is bounded: an open-ended one restarts from every letter of a long
# run of letters, which takes quadratic time. A scheme longer than the bound
# leaves its first letters, never anything after the `://`.
_URL_PATTERN = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]{0,30}://\S+")

# Matches the same shape percent-encoded, as an HTTP client's exception
# text can echo a request URL that itself embeds a tracker announce URL
# (bounded for the same reason).
_PERCENT_ENCODED_URL_PATTERN = re.compile(
    r"[a-zA-Z0-9]{0,30}%3[Aa]%2[Ff]%2[Ff]\S+"
)

# Matches a bare `userinfo@host[:port]` fragment with no scheme prefix,
# narrower than a generic `\S+:\S+@\S+` so it doesn't fire on ordinary
# prose containing a colon and an "@", nor on a ratio (`24:96@web`).
_BARE_USERINFO_PATTERN = re.compile(
    r"(?<![\w.%+-])(?!\d{1,3}:\d{1,3}@)"
    r"[\w.%+-]+:[\w.%+-]+@[\w.-]+(?::\d+)?\S*"
)

# A tracker address written without a scheme: a dotted host, a port or a
# bracketed IPv6 address, then a path. It is masked only if it carries a key.
# The lookbehind starts a match only at the head of a word, and the word is
# read once after it, which keeps both linear. The labels are kept once read
# (`++`): nothing that may follow them could take one back.
_SCHEMELESS_HOST_PATTERN = re.compile(
    r"(?<![\w.-])(?:\[[0-9A-Fa-f:.]{2,45}\](?::\d{1,5})?"
    r"|[\w-]{1,63}(?:\.[\w-]{1,63})++\.?(?::\d{1,5})?"
    r"|[\w-]{1,63}:\d{1,5})/"
)
# A host with neither dot nor port reads like a folder: it is taken for a
# host before an `announce` or `scrape` path only.
_BARE_HOST_PATTERN = re.compile(r"(?<![\w.-])[\w-]{1,63}\.?/")
_ANNOUNCE_SEGMENT_PATTERN = re.compile(
    r"/(?:announce|scrape)(?:\.php)?(?![\w-])", re.IGNORECASE
)
_KEY_PARAMETER_PATTERN = re.compile(
    r"[?&][\w-]{0,32}?(?:pass|key|token|auth|secret|sig)=[^&]",
    re.IGNORECASE,
)
_WORD_PATTERN = re.compile(r"\S+")

# A tracker key after its own name (`passkey:KEY`, `passkey is KEY`). Without
# the name, a bare key cannot be told from an info hash or an ordinary word.
_LABELLED_KEY_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])"
    r"((?:passkey|pass_key|rss[_-]?key|authkey|torrent_pass|api[_-]?key)"
    r"[\"']?(?:[ \t]{0,2}(?:[:=]|%3D)[ \t]{0,2}"
    r"|[ \t]{1,2}(?:is(?::[ \t]{0,2}|[ \t]{1,2}))?)[\"']?)"
    r"(?=[\w~-]{0,64}\d)[\w~-]{8,}",
    re.IGNORECASE,
)


# C0 (including ESC), DEL and C1 (U+0080 to U+009F): what a terminal reads as
# a command (cursor moves, screen clears, OSC clipboard writes). The
# bidirectional controls (U+061C, U+200E, U+200F, U+202A to U+202E and U+2066
# to U+2069) reorder what is shown around them. U+200D is not one of them: it
# composes emoji. A lone surrogate (U+D800 to U+DFFF) is what a JSON escape can
# hold and no output can encode.
_CONTROL_CHARACTER_PATTERN = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069"
    r"\ud800-\udfff]"
)


def make_control_characters_visible(
    text: str, *, keep_layout: bool = False
) -> str:
    """Replace control characters with a visible `\\xNN` or `\\uNNNN` form.

    C0, DEL, C1, the bidirectional controls and lone surrogates. The one
    neutralization applied to third-party text (a torrent name, a tracker
    message, a server error) before it can reach a terminal. `keep_layout`
    leaves line breaks and tabs alone, for a message that qbit-ops wrote
    itself and that may span several lines.
    """

    def replace(match: re.Match[str]) -> str:
        character = match.group()
        if keep_layout and character in "\n\t":
            return character
        code = ord(character)
        return f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}"

    return _CONTROL_CHARACTER_PATTERN.sub(replace, text)


def safe_server_text(text: str) -> str:
    """Return text a server wrote with its URLs and control characters gone."""
    return make_control_characters_visible(sanitize_tracker_text(text))


def _failure_text(error: Exception) -> str:
    """Return why a change failed as one safe line."""
    return safe_server_text(failed_change_text(error))


def _carries_a_key(address: str) -> bool:
    """Say whether a host and what follows it hold a key.

    A long word mixing letters and digits, a parameter named after a key, or
    before `announce` a path segment long enough to be one.
    """
    if _key_words(address) or _KEY_PARAMETER_PATTERN.search(address):
        return True
    if not _ANNOUNCE_SEGMENT_PATTERN.search(address):
        return False
    segments = address.partition("?")[0].split("/")[1:]
    return any(
        len(segment) >= _MASKED_MIN_LENGTH and any(map(str.isdigit, segment))
        for segment in segments
    )


def _without_schemeless_address(word: re.Match[str]) -> str:
    text = word.group()
    host = _SCHEMELESS_HOST_PATTERN.search(text)
    if host is None and _ANNOUNCE_SEGMENT_PATTERN.search(text):
        host = _BARE_HOST_PATTERN.search(text)
    if host is None or not _carries_a_key(text[host.start() :]):
        return text
    return f"{text[: host.start()]}<redacted-url>"


def sanitize_tracker_text(text: str) -> str:
    """Strip tracker addresses, bare userinfo and named keys from free text.

    URLs, percent-encoded ones included, and addresses written without a
    scheme that carry a key. Purely structural -- recognizes a shape,
    never a specific password or passkey value.
    """
    sanitized = _URL_PATTERN.sub("<redacted-url>", text)
    sanitized = _PERCENT_ENCODED_URL_PATTERN.sub("<redacted-url>", sanitized)
    sanitized = _BARE_USERINFO_PATTERN.sub("<redacted-userinfo>", sanitized)
    sanitized = _WORD_PATTERN.sub(_without_schemeless_address, sanitized)
    sanitized = _LABELLED_KEY_PATTERN.sub(r"\1<secret>", sanitized)
    return sanitized.strip()


# A shorter value is a word or a flag more often than a credential, and
# masking it would garble the message.
_MASKED_MIN_LENGTH = 8
_ANNOUNCE_PATHS = frozenset({"announce", "announce.php", "scrape.php"})
# From how many characters a word can be a key. A shorter one is common in
# free text, and rare in the name of a host.
TEXT_KEY_LENGTH = 16
HOST_KEY_LENGTH = 12


def is_key_shaped(word: str, length: int) -> bool:
    """Say whether a word can be a key: `length` characters that mix letters
    and digits, or twice as many of one kind, `-` and `_` left out.

    Words and short numbers that those join (`torrent-archive-2024`) are read
    one by one.
    """
    parts = re.split(r"[-_]", word)
    if not all(
        part.isalpha() or (part.isdigit() and len(part) <= 4) for part in parts
    ):
        parts = ["".join(parts)]
    return any(
        len(part) >= (length if _mixes_digits(part) else 2 * length)
        for part in parts
    )


def _mixes_digits(word: str) -> bool:
    return any(map(str.isdigit, word)) and any(map(str.isalpha, word))


def _joined(word: str) -> str:
    """A word that sits where only a key would, so that no `-` or `_` makes
    several words of it."""
    return word.replace("-", "").replace("_", "")


_KEY_WORD_PATTERN = re.compile(rf"[A-Za-z0-9]{{{TEXT_KEY_LENGTH},}}")


def _key_words(part: str) -> list[str]:
    return [
        word
        for word in _KEY_WORD_PATTERN.findall(part)
        if is_key_shaped(word, TEXT_KEY_LENGTH)
    ]


_UUID_PATTERN = re.compile(
    r"(?<![0-9a-z])[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![0-9a-z])",
    re.IGNORECASE,
)


# A UUID or a long word: what a key looks like, in a host name included. The
# long word of an I2P or an onion address is the host itself.
_KEY_SHAPE_PATTERN = re.compile(
    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}[a-z0-9]*"
    rf"|(?<![a-z0-9])[a-z0-9]{{{TEXT_KEY_LENGTH},}}+"
    r"(?!\.(?:b32\.i2p|onion)(?![\w.-]))",
    re.IGNORECASE,
)


def without_keys(text: str) -> str:
    """A tracker host, or words a tracker wrote, with every word that looks
    like a key written `<key>`."""

    def shown(found: re.Match[str]) -> str:
        word = found.group()
        return "<key>" if is_key_shaped(word, TEXT_KEY_LENGTH) else word

    return _KEY_SHAPE_PATTERN.sub(shown, text)


# What an address in a name ends at: a title goes on after a bracket.
_NAME_PIECE_PATTERN = re.compile(r"[^\s\])}>|】》」』）]+")
# The address of a site, which an ordinary name may quote: a host, then short
# words without a digit, none of them the path of an announce.
_SITE_PATTERN = re.compile(
    r"[^:]+://([\w.-]+(?::\d{1,5})?)"
    r"(?:/(?!announce|scrape)[a-z_.-]{1,23})*/?[^\w/?#@%&=]*",
    re.IGNORECASE,
)
# What an address without a scheme has to hold to be one of a tracker. A title
# may join a dotted word and a long one by a slash.
_TRACKER_ADDRESS_PATTERN = re.compile(
    rf"{_ANNOUNCE_SEGMENT_PATTERN.pattern}|[0-9a-f]{{32}}", re.IGNORECASE
)


def shown_name(name: str) -> str:
    """A torrent name as every page and the journal show it: `<redacted>`
    when it holds an announce address, or a key after its own name.

    Narrower than `sanitize_tracker_text`, which would also take ordinary
    titles for one: `Title:Part@Group`, `Some.Title/Extras2160pRemux`.
    """
    if any(map(_is_a_named_key, _LABELLED_KEY_PATTERN.finditer(name))) or any(
        map(_is_an_announce_address, _NAME_PIECE_PATTERN.findall(name))
    ):
        return "<redacted>"
    return name


def _is_a_named_key(found: re.Match[str]) -> bool:
    """`passkey=KEY` names a key whatever its length. `Passkey: Title2` does
    not: past a space, the word has to look like one."""
    label = found.group(1)
    value = found.group()[len(label) :]
    return (
        not re.search(r"[ \t]", label)
        or without_keys(value) != value
        or (
            bool(re.search(r"[:=]", label))
            and is_key_shaped(_joined(value), HOST_KEY_LENGTH)
        )
    )


def _is_an_announce_address(piece: str) -> bool:
    if _PERCENT_ENCODED_URL_PATTERN.search(piece):
        return True
    url = _URL_PATTERN.search(piece)
    if url is None:
        return bool(
            _TRACKER_ADDRESS_PATTERN.search(piece)
            and sanitize_tracker_text(piece) != piece
        )
    site = _SITE_PATTERN.fullmatch(url.group())
    return site is None or without_keys(site[1]) != site[1]


def _url_holds_a_key(url: str) -> bool:
    """Say whether a tracker URL holds a key in its path or its query.

    A parameter named after a key, a UUID, or a long word mixing letters and
    digits; the last one also takes a long fixed word of that kind for a key.
    Missed: any other unnamed key that is shorter than 16, cut by `-` or `_`,
    or all letters or digits, and a key in the host name or the userinfo.
    """
    address = url.strip().partition("#")[0]
    address = address.partition("://")[2] or address
    after_host = address[len(re.split(r"[/?]", address, maxsplit=1)[0]) :]
    return bool(
        _KEY_PARAMETER_PATTERN.search(after_host)
        or _UUID_PATTERN.search(after_host)
        or _key_words(after_host)
    )


def _url_values(url: str) -> list[str]:
    """The parts of a tracker URL that may hold a credential.

    Split by hand: a URL that `urlsplit` refuses still has its parts masked.
    """
    _, separator, rest = url.strip().partition("://")
    rest = rest if separator else url.strip()
    netloc = re.split(r"[/?#]", rest, maxsplit=1)[0]
    before_fragment, _, fragment = rest[len(netloc) :].partition("#")
    path, _, query = before_fragment.partition("?")
    userinfo = netloc.rpartition("@")[0]
    values = [userinfo, *userinfo.split(":"), fragment]
    for part in (*path.split("/"), *query.split("&")):
        _, _, value = part.partition("=")
        # A trailing `=` is padding, not the name of a parameter.
        values.append(value if value.strip("=") else part)
    host = netloc.rpartition("@")[2]
    # A key can be a label of the host, or one word of `dl-KEY`.
    values.extend([w for part in (host, *values) for w in _key_words(part)])
    return values


def tracker_message_sanitizer(
    trackers: Iterable[Any],
) -> Callable[[str], str]:
    """`sanitize_tracker_text` for the messages of one torrent's trackers.

    A tracker may echo a passkey back outside any URL, so the values found
    in the torrent's own tracker URLs are masked too. Nothing is parsed
    until a message needs it.
    """
    urls = [get_field_as_string(tracker, "url") for tracker in trackers]

    @cache
    def url_values() -> re.Pattern[str] | None:
        values = {
            form
            for url in urls
            for value in _url_values(url)
            for form in (value, unquote(value))
            if len(form) >= _MASKED_MIN_LENGTH
            and form.lower() not in _ANNOUNCE_PATHS
        }
        if not values:
            return None
        # Longest first, so that no value leaves the tail of another.
        longest_first = sorted(values, key=len, reverse=True)
        return re.compile(
            "|".join(map(re.escape, longest_first)), re.IGNORECASE
        )

    def sanitize(message: str) -> str:
        text = sanitize_tracker_text(message)
        pattern = url_values()
        return pattern.sub("<secret>", text) if pattern else text

    return sanitize


_KNOWN_PARAMETERS = frozenset(
    "auth authkey compact hash info_hash passkey peer_id port secret token "
    "torrent_pass user".split()
)


@dataclass(frozen=True)
class SafeTrackerIdentity:
    """A tracker announce URL reduced to structural fields.

    `path_shape` never reveals path content: every non-empty segment
    becomes a uniform `<secret>` placeholder, since qbit-ops cannot
    reliably distinguish a fixed path element from a secret one.
    `query_keys` carries the parameter names it knows and those of three
    characters or fewer, never a value; any other name reads `<secret>`.
    A host or a scheme that could be a key is left out.
    """

    identity: str
    scheme: str | None
    host: str | None
    port: int | None
    path_shape: str | None
    query_keys: tuple[str, ...]


def describe_tracker_url(url: str) -> SafeTrackerIdentity:
    """Reduce a tracker announce URL to a `SafeTrackerIdentity`.

    Handles qBittorrent's DHT/PeX/LSD pseudo-tracker markers (e.g.
    `"** [DHT] **"`) specially. A malformed or unparsable value degrades
    to `identity="unknown"` with every other field `None`/empty, rather
    than raising. So does the identity of an address whose host could be a
    key, which keeps the shape of its path and query. A scheme that could
    be one is left out.
    """
    read = _read_tracker_url(url)
    if read.scheme and is_key_shaped(_joined(read.scheme), HOST_KEY_LENGTH):
        read = replace(read, scheme=None)
    if _reads_as_a_host(url, read.identity):
        return read
    return replace(read, identity="unknown", host=None, port=None)


def _read_tracker_url(url: str) -> SafeTrackerIdentity:
    """The structural fields of an announce URL, before anything that could
    be a key is left out. Never shown as it is.
    """
    stripped = url.strip()

    pseudo_label = pseudo_tracker_label(stripped)
    if pseudo_label is not None:
        return SafeTrackerIdentity(
            identity=pseudo_label,
            scheme=None,
            host=None,
            port=None,
            path_shape=None,
            query_keys=(),
        )

    parseable = stripped if "://" in stripped else f"//{stripped}"
    bare_ipv6 = _is_unbracketed_ipv6(stripped.split("/", 1)[0].lower())
    try:
        identity = _announced_tracker_host(stripped)
        parsed = urlsplit(parseable)
        # The parser would read the first group of an unbracketed IPv6
        # address as its host, and fail on the rest as a port.
        hostname = None if bare_ipv6 else parsed.hostname
        port = parsed.port if hostname else None
    except ValueError:
        return SafeTrackerIdentity(
            identity="unknown",
            scheme=None,
            host=None,
            port=None,
            path_shape=None,
            query_keys=(),
        )

    segments = [segment for segment in parsed.path.split("/") if segment]
    path_shape = (
        "/" + "/".join("<secret>" for _ in segments) if segments else None
    )
    # A bare token (`?SECRET`, no `=`) has no name; parse_qsl would
    # otherwise treat the whole token as the key, leaking a passkey
    # value into "parameter names only, never values". Keep only
    # segments that are genuine `name=value` pairs before parsing.
    named_query_segments = "&".join(
        segment for segment in parsed.query.split("&") if "=" in segment
    )
    # A key can sit where a name goes (`?KEY=1`): only a known word is shown,
    # or three characters at most, which cannot be a key.
    query_keys = tuple(
        sorted(
            {
                (
                    key
                    if len(key) <= 3 or key.lower() in _KNOWN_PARAMETERS
                    else "<secret>"
                )
                for key, _value in parse_qsl(
                    named_query_segments, keep_blank_values=True
                )
            }
        )
    )

    return SafeTrackerIdentity(
        identity=identity,
        scheme=parsed.scheme or None,
        host=(hostname or "").lower() or None,
        port=port,
        path_shape=path_shape,
        query_keys=query_keys,
    )


class TrackerHealth(StrEnum):
    """Classify the health of one tracker endpoint or aggregate."""

    HEALTHY = "healthy"
    WARNING = "warning"
    CRITICAL = "critical"
    DISABLED = "disabled"
    UNKNOWN = "unknown"
    UNAVAILABLE = "unavailable"


# Maps qBittorrent's `TrackerStatus` int codes to a `TrackerHealth`.
# UPDATING -> HEALTHY (not WARNING): an announce in flight is transient
# and a healthy instance can be caught mid-announce at any moment.
# NOT_CONTACTED -> WARNING (not UNKNOWN): a recognized, expected state.
_RAW_STATUS_HEALTH: dict[int, TrackerHealth] = {
    0: TrackerHealth.DISABLED,  # DISABLED
    1: TrackerHealth.WARNING,  # NOT_CONTACTED
    2: TrackerHealth.HEALTHY,  # WORKING
    3: TrackerHealth.HEALTHY,  # UPDATING
    4: TrackerHealth.CRITICAL,  # NOT_WORKING
    5: TrackerHealth.CRITICAL,  # TRACKER_ERROR
    6: TrackerHealth.CRITICAL,  # UNREACHABLE
}


def classify_raw_tracker_status(
    raw_status: int | str | None,
) -> tuple[TrackerHealth, bool | None]:
    """Map one raw qBittorrent tracker status to `(health, enabled)`.

    `enabled` is `None` when the raw value could not be classified at
    all -- never guessed. Unrecognized values map to
    `TrackerHealth.UNKNOWN` rather than inventing a severity.
    """
    if isinstance(raw_status, str) and raw_status.strip().lower() == "disabled":
        return TrackerHealth.DISABLED, False

    try:
        code = int(raw_status)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return TrackerHealth.UNKNOWN, None

    health = _RAW_STATUS_HEALTH.get(code, TrackerHealth.UNKNOWN)
    if health is TrackerHealth.UNKNOWN:
        return health, None

    return health, health is not TrackerHealth.DISABLED


def compute_tracker_aggregate_health(
    *,
    healthy: int,
    warning: int,
    critical: int,
    disabled: int,
    unknown: int,
) -> TrackerHealth:
    """Compute one tracker identity's aggregate health from endpoint counts.

    Disabled endpoints are excluded from every comparison, so an
    intentionally-disabled tracker never pushes a working tracker's
    health toward WARNING/CRITICAL. All-CRITICAL -> CRITICAL; a mixed
    critical/healthy set is WARNING, not CRITICAL, so one failing
    endpoint never drowns out others that are working.
    """
    enabled_total = healthy + warning + critical + unknown
    if enabled_total == 0:
        return TrackerHealth.DISABLED
    if critical == enabled_total:
        return TrackerHealth.CRITICAL
    if healthy == enabled_total:
        return TrackerHealth.HEALTHY
    if unknown == enabled_total:
        return TrackerHealth.UNKNOWN
    return TrackerHealth.WARNING


@dataclass(frozen=True)
class TrackerAdditionChange:
    """One torrent that will gain the target tracker."""

    hash: str
    name: str


@dataclass(frozen=True)
class TrackerAdditionPlan:
    """Plan for `plan_tracker_addition`.

    `scanned` counts every torrent in the instance, `matched` those the
    torrent filters kept, and `matched_source` those among them actually
    using the source tracker. Without a filter, `matched == scanned`.
    `match` governs only whether `target_tracker` is already present
    (`already_had_target`) -- `source_tracker` is always matched by host
    or by '{passkey}' shape (see `_resolve_source_matcher`), never by
    `match`.

    The tracker URLs may carry a passkey, so they are left out of `repr`,
    here as on every other tracker plan and change.
    """

    source_tracker: str = field(repr=False)
    target_tracker: str = field(repr=False)
    match: TrackerMatchMode
    scanned: int
    matched: int
    matched_source: int
    already_had_target: tuple[TrackerAdditionChange, ...]
    changes: tuple[TrackerAdditionChange, ...]


@dataclass(frozen=True)
class TrackerRemovalChange:
    """One torrent that will have matching tracker URLs removed."""

    hash: str
    name: str
    urls: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True)
class TrackerRemovalPlan:
    """Plan for `plan_tracker_removal`.

    No `match` field: `tracker` is always matched by host or by
    '{passkey}' shape (see `_resolve_source_matcher`), never by a
    literal-URL comparison mode.
    """

    tracker: str = field(repr=False)
    scanned: int
    matched: int
    matched_tracker: int
    changes: tuple[TrackerRemovalChange, ...]

    @property
    def removed_url_count(self) -> int:
        """Total tracker URLs that would be/were removed across all torrents."""
        return sum(len(change.urls) for change in self.changes)


@dataclass(frozen=True)
class TrackerReplacementChange:
    """One torrent's replace/remove operation for a tracker replacement."""

    hash: str
    name: str
    replace_url: str | None = field(repr=False)
    remove_urls: tuple[str, ...] = field(repr=False)
    already_had_target: bool
    # A source URL holds a key and no address left in place holds one.
    loses_key: bool = False


@dataclass(frozen=True)
class TrackerReplacementPlan:
    """Plan for `plan_tracker_replacement`.

    `match` governs only whether `target_tracker` is already among the
    trackers a torrent keeps
    (`TrackerReplacementChange.already_had_target`) -- `source_tracker`
    is always matched by host or by '{passkey}' shape (see
    `_resolve_source_matcher`), never by `match`.
    """

    source_tracker: str = field(repr=False)
    target_tracker: str = field(repr=False)
    match: TrackerMatchMode
    scanned: int
    matched: int
    matched_source: int
    changes: tuple[TrackerReplacementChange, ...]

    @property
    def replaced_url_count(self) -> int:
        """Torrents that get an edited (not just removed) tracker URL."""
        return sum(
            1 for change in self.changes if change.replace_url is not None
        )

    @property
    def removed_url_count(self) -> int:
        """Total duplicate/source tracker URLs removed across all torrents."""
        return sum(len(change.remove_urls) for change in self.changes)

    @property
    def key_lost_count(self) -> int:
        """Torrents left without the tracker key they had."""
        return sum(1 for change in self.changes if change.loses_key)


@dataclass(frozen=True)
class PasskeyReplacementChange:
    """One torrent's passkey update.

    `stale_urls` holds the URLs to edit, `remove_urls` the old URLs to
    remove because the torrent cannot hold their new URL twice;
    `stale_url_count` counts both. Both embed a passkey and must never be
    rendered: `repr=False` keeps them out of default dataclass
    repr/logging. Callers must use `stale_url_count` for any user-facing
    preview.
    """

    hash: str
    name: str
    stale_url_count: int
    stale_urls: tuple[tuple[str, str], ...] = field(repr=False)
    remove_urls: tuple[str, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class PasskeyUrlForm:
    """One shape of URL holding the old passkey, every secret masked."""

    form: str
    torrent_count: int


@dataclass(frozen=True)
class PasskeyReplacementPlan:
    """Plan for `plan_tracker_passkey_replacement` or `plan_passkey_rotation`.

    Never carries a raw passkey or new URL outside of `passkeys` and each
    change's URLs, all kept out of `repr`. A template plan has no `forms`;
    a rotation has no `tracker_template`, and its `not_covered` is `None`.
    """

    tracker_template: str = field(repr=False)
    scanned: int
    matched: int
    matched_source: int
    already_up_to_date: int
    changes: tuple[PasskeyReplacementChange, ...]
    forms: tuple[PasskeyUrlForm, ...] = ()
    # Torrents with a URL on the template's host that the template misses.
    not_covered: int | None = None
    passkeys: tuple[str, ...] = field(default=(), repr=False)
    # Torrents where a rotation leaves the old key in another case, glued
    # to other text or percent-encoded.
    written_otherwise: int = 0

    @property
    def replaced_url_count(self) -> int:
        """Total tracker URLs whose passkey would be/was updated."""
        return sum(len(change.stale_urls) for change in self.changes)

    @property
    def removed_url_count(self) -> int:
        """Total old URLs removed because their new URL is already there."""
        return sum(len(change.remove_urls) for change in self.changes)


def redact_tracker_identity(url: str) -> str:
    """Return a tracker URL reduced to scheme and host[:port] for safe display.

    Private trackers commonly embed a passkey in the path or query
    string, and guessing which segment is secret is unreliable, so any
    identity shown in a prompt or preview is reduced to scheme +
    host[:port]. Rebuilds from `.hostname`/`.port` rather than
    `.netloc`, which would include userinfo (`user:pass@host`). Accepts
    a bare host too (`--source`/`--tracker` take one, see
    `_resolve_source_matcher`): `urlsplit` would misparse a bare
    `host:port` as scheme-colon-path instead of netloc, so a schemeless
    value is parsed the same `//`-prefixed way `normalize_tracker_host`
    does.
    """
    stripped = url.strip()
    written = stripped.split("/", 1)[0].lower()
    if _is_unbracketed_ipv6(written):
        return written
    parseable = stripped if "://" in stripped else f"//{stripped}"
    parsed = urlsplit(parseable)
    host = (parsed.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port is not None else host
    if parsed.scheme:
        return f"{parsed.scheme}://{netloc}"
    return netloc


def normalize_tracker_host(value: str) -> str:
    """Normalize a tracker filter value to a bare `host` or `host:port`.

    Accepts either a bare host or a full announce URL and extracts only
    the host and port; scheme, path, and query string (where a passkey
    usually sits) are always discarded. Does not collapse a scheme's
    default port (`https://host:443` stays `host:443`, distinct from
    `host`). Does not accept qBittorrent's DHT/PeX/LSD pseudo-tracker
    markers (e.g. `"** [DHT] **"`) -- callers must filter those out first.

    This reads what an operator typed, more strictly than an announced
    address (`_announced_tracker_host`). An IPv6 address may be written
    without brackets, as identities are displayed.

    Returns `""` for a blank value. Any other value that names no host, or
    whose host or port cannot be read, `host:` included, raises
    `InvalidInputError`, which never quotes it: a passkey may sit anywhere
    in it.
    """
    stripped = value.strip()
    if stripped == "":
        return ""
    written = stripped.split("/", 1)[0].lower()
    if _is_unbracketed_ipv6(written):
        return written
    try:
        parsed = urlsplit(stripped if "://" in stripped else f"//{stripped}")
    except ValueError:
        # `from None`: the parser's own message quotes the value.
        raise InvalidInputError(_UNREADABLE_TRACKER_MESSAGE) from None
    if not parsed.hostname or parsed.netloc.endswith(":"):
        raise InvalidInputError(_UNREADABLE_TRACKER_MESSAGE)
    return _announced_tracker_host(stripped)


def _announced_tracker_host(url: str) -> str:
    """Reduce an address a server announced to `host[:port]`.

    Deliberately lenient: a selection that writes or deletes compares these
    identities, so an address that names a host keeps one, `host:`
    included. Returns `""` for a blank address and raises
    `InvalidInputError` for one with no readable host or port.
    """
    stripped = url.strip()
    if stripped == "":
        return ""
    written = stripped.split("/", 1)[0].lower()
    if _is_unbracketed_ipv6(written):
        return written
    try:
        parsed = urlsplit(stripped if "://" in stripped else f"//{stripped}")
        host = (parsed.hostname or "").lower()
        if host:
            port = parsed.port
            return host if port is None else f"{host}:{port}"
    except ValueError:
        raise InvalidInputError(_UNREADABLE_TRACKER_MESSAGE) from None
    # The parser found no host: a `://` further on in the address still
    # leaves one up front.
    if not _names_a_host(written, stripped):
        raise InvalidInputError(_UNREADABLE_TRACKER_MESSAGE)
    return written


def _names_a_host(written: str, stripped: str) -> bool:
    """Tell whether the start of an address the parser missed is a host."""
    # A scheme is written `name:`, and an IPv6 address may end in `::`;
    # after anything else, `//` is only a path.
    if (
        written.endswith(":")
        and not _is_ipv6(written)
        and stripped.lower().startswith(f"{written}//")
    ):
        # A scheme, with nothing readable after it.
        return False
    if _is_unbracketed_ipv6(written) or _is_unbracketed_ipv6(
        written.removesuffix(":")
    ):
        return True
    try:
        parsed = urlsplit(f"//{written}")
        _ = parsed.port  # raises on an unreadable port
    except ValueError:
        return False
    return (
        bool(parsed.hostname)
        and parsed.netloc == written
        and "@" not in written
    )


def _is_unbracketed_ipv6(written: str) -> bool:
    """Tell whether a lowercase value is an IPv6 address without brackets,
    with or without a trailing `:port`. It is compared as written.
    """
    if _is_ipv6(written):
        return True
    address, _, port = written.rpartition(":")
    return (
        _is_ipv6(address)
        # The length first: `int` refuses a very long run of digits.
        and len(port) <= 5
        and port.isascii()
        and port.isdigit()
        and str(int(port)) == port
        and int(port) <= 65535
    )


def _is_ipv6(written: str) -> bool:
    # The zone is restricted too: `ipaddress` takes any text after `%`.
    if _IPV6_CHARACTERS.fullmatch(written) is None:
        return False
    try:
        ipaddress.IPv6Address(written)
    except ValueError:
        return False
    return True


def normalize_tracker_url(
    url: str,
    match_mode: TrackerMatchMode = "exact",
) -> str:
    """Normalize a tracker URL before comparisons.

    An address that cannot be read is compared as written; without its
    query and fragment in `without-query` mode.
    """
    stripped_url = url.strip()

    if match_mode == "exact":
        return stripped_url.rstrip("/")

    if match_mode == "without-query":
        try:
            parsed_url = urlsplit(stripped_url)
        except ValueError:
            written = stripped_url.partition("#")[0].partition("?")[0]
            return written.rstrip("/")
        normalized_path = parsed_url.path.rstrip("/")
        return urlunsplit(
            (
                parsed_url.scheme,
                parsed_url.netloc,
                normalized_path,
                "",
                "",
            )
        )

    raise ValueError(f"Unsupported tracker match mode: {match_mode}")


def has_tracker(
    trackers: list[str],
    tracker: str,
    match_mode: TrackerMatchMode = "exact",
) -> bool:
    """Return whether a tracker list contains the requested tracker."""
    normalized_tracker = normalize_tracker_url(tracker, match_mode)
    normalized_trackers = {
        normalize_tracker_url(existing_tracker, match_mode)
        for existing_tracker in trackers
    }

    return normalized_tracker in normalized_trackers


def has_tracker_host(tracker_urls: list[str], normalized_host: str) -> bool:
    """Return whether any tracker URL's host[:port] matches a normalized host.

    `normalized_host` must already be `normalize_tracker_host`'s output.
    It compares `_compared_tracker_host`, which matches more addresses than
    `tracker_host_or_none` shows.

    Entries that cannot name a host -- qBittorrent's DHT/PeX/LSD markers,
    or anything unparsable -- simply do not match. They are skipped
    rather than raising: an instance reporting an *active* `** [PeX] **`
    endpoint must never turn a filter into an internal error, and
    "not this host" is the conservative reading for the inclusion
    direction.
    """
    return any(
        _compared_tracker_host(url) == normalized_host for url in tracker_urls
    )


def tracker_host_or_none(url: str) -> str | None:
    """The `host[:port]` to show for a tracker URL, or `None`.

    `None` covers a DHT/PeX/LSD pseudo-tracker marker, an unparsable
    value, an empty result and a host that could be a key. To compare
    with a selection, use `has_tracker_host`.
    """
    host = _compared_tracker_host(url)
    return host if host and _reads_as_a_host(url, host) else None


def compared_and_shown_host(url: str) -> tuple[str, str] | None:
    """What tells the tracker of an address from the others, and what to show
    for it, or `None` for an address that names no tracker.

    The first is what a selection compares: never to be shown, it may hold a
    key. The second reads `unknown` for a host that could be one.
    """
    compared = _compared_tracker_host(url)
    if compared is None:
        return None
    return compared, tracker_host_or_none(url) or "unknown"


def _reads_as_a_host(url: str, host: str) -> bool:
    """Say whether a reduced address can be shown.

    An ordinary one always can: an IPv6 address, or a name of host name
    characters that has a scheme, a dot or a port. Any other one can unless
    a word of what was written for the host is shaped like a key.
    """
    if _is_unbracketed_ipv6(host):
        return True
    address = url.strip()
    # The parser drops tabs and line breaks: they are read as written here.
    if _SCHEME_PATTERN.match(_PARSER_DROPPED.sub("", address)):
        schemed, address = True, address.partition(":")[2].lstrip("/\t\r\n")
    else:
        schemed = False
    written = re.split(r"[/?#]", address, maxsplit=1)[0].rpartition("@")[2]
    name, separator, port = host.rpartition(":")
    if not separator:
        name = host
    if (
        (schemed or port and separator or "." in name.strip("."))
        and all(map(_is_host_character, name))
        and not _PARSER_DROPPED.search(written)
    ):
        return True
    words = "".join(
        character if _is_host_character(character) else "."
        for character in unquote(written)
    ).split(".")
    return not any(
        is_key_shaped(_joined(word), HOST_KEY_LENGTH) for word in words
    )


def _is_host_character(character: str) -> bool:
    # Marks too: some scripts write their vowels with them.
    return (
        character.isalnum()
        or character in "-._"
        or unicodedata.category(character).startswith("M")
    )


def _compared_tracker_host(url: str) -> str | None:
    """Reduce a tracker URL to what a selection compares, or `None`.

    Never to be shown: it may hold a key. Never raises, unlike
    `normalize_tracker_host`, which reads what an operator typed.
    """
    if is_pseudo_tracker_marker(url):
        return None
    try:
        normalized = _announced_tracker_host(url)
    except ValueError:
        return None
    return normalized or None


def list_tracker_usage(
    client: Any,
    match_mode: TrackerMatchMode = "exact",
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, int]:
    """List normalized-but-raw trackers and count torrents using each one.

    Deliberately not safe for display: with `match_mode="exact"` a
    result key can still carry a passkey. No command calls it: `backup
    export` counts its `tracker_usage` field from the torrents it lists.
    """
    inspection = select_and_inspect(
        client, SelectionRequest(), on_progress=on_progress
    )
    tracker_usage: dict[str, int] = {}

    for inspected in inspection.torrents:
        trackers = list(inspected.active_tracker_urls)
        normalized_trackers = {
            normalized_tracker
            for tracker_url in trackers
            if (
                normalized_tracker := normalize_tracker_url(
                    tracker_url,
                    match_mode,
                )
            )
            != ""
        }

        for normalized_tracker in normalized_trackers:
            tracker_usage[normalized_tracker] = (
                tracker_usage.get(normalized_tracker, 0) + 1
            )

    return dict(sorted(tracker_usage.items()))


def inspect_tracker(
    client: Any,
    tracker: str,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """List torrents using a tracker, matched by normalized host[:port].

    Every endpoint reported is reduced to structural fields
    (`SafeTrackerIdentity`, `TrackerHealth`) -- a full announce URL
    never reaches the returned data. Considers every tracker entry,
    including disabled ones.
    """
    normalized_identity = pseudo_tracker_label(
        tracker
    ) or normalize_tracker_host(tracker)
    inspection = select_and_inspect(
        client, SelectionRequest(), on_progress=on_progress
    )
    torrents: list[dict[str, Any]] = []

    for inspected in inspection.torrents:
        torrent = inspected.snapshot
        raw_trackers = list(inspected.raw_trackers)
        active_tracker_count = inspected.tracker_count

        matching_endpoints: list[dict[str, Any]] = []
        sanitize = tracker_message_sanitizer(raw_trackers)
        for raw_tracker in raw_trackers:
            url = get_field_as_string(raw_tracker, "url")
            if url == "":
                continue

            identity = (
                pseudo_tracker_label(url.strip())
                or _compared_tracker_host(url)
                or "unknown"
            )
            if identity != normalized_identity:
                continue
            safe_identity = describe_tracker_url(url)

            raw_status = get_raw_tracker_status(raw_tracker)
            health, enabled = classify_raw_tracker_status(raw_status)
            raw_message = get_field_as_string(raw_tracker, "msg")
            message = sanitize(raw_message) if raw_message else None

            matching_endpoints.append(
                {
                    "raw_status": raw_status,
                    "health": health.value,
                    "enabled": enabled,
                    "message": message,
                    "scheme": safe_identity.scheme,
                    "path_shape": safe_identity.path_shape,
                    "query_keys": list(safe_identity.query_keys),
                }
            )

        if matching_endpoints:
            torrents.append(
                {
                    "hash": torrent.hash,
                    "name": torrent.name,
                    "state": torrent.state,
                    "size": torrent.size,
                    "progress": torrent.progress,
                    "ratio": torrent.ratio,
                    "active_tracker_count": active_tracker_count,
                    "matching_endpoints": matching_endpoints,
                }
            )

    return {
        "tracker": normalized_identity,
        "scanned": inspection.selection.scanned,
        "matched_tracker": len(torrents),
        "torrents": torrents,
    }


def export_tracker_state(
    client: Any,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Export normalized tracker identities for every torrent.

    Trackers are reduced to `host[:port]` identities, never a full
    announce URL. Distinct from `backup export`, which legitimately
    carries raw announce URLs.
    """
    inspection = select_and_inspect(
        client, SelectionRequest(), on_progress=on_progress
    )
    torrents: list[dict[str, Any]] = []
    all_identities: set[str] = set()

    for inspected in inspection.torrents:
        # Told apart by what a selection compares, listed as shown.
        found = {
            read.identity: describe_tracker_url(tracker_url).identity
            for tracker_url in inspected.active_tracker_urls
            if (read := _read_tracker_url(tracker_url)).host is not None
        }
        normalized_trackers = sorted(found.values())
        all_identities.update(found)
        torrents.append(
            {
                "hash": inspected.snapshot.hash,
                "name": inspected.snapshot.name,
                "normalized_trackers": normalized_trackers,
            }
        )

    return {
        "summary": {
            "torrents": len(torrents),
            "unique_trackers": len(all_identities),
        },
        "torrents": torrents,
    }


def plan_tracker_addition(
    inspection: Inspection,
    source_tracker: str,
    target_tracker: str,
    match_mode: TrackerMatchMode = "exact",
    source_index: int | None = None,
) -> TrackerAdditionPlan:
    """Plan adding a target tracker to torrents already using the source.

    Pure: consumes an already-collected `Inspection` and makes no
    qBittorrent call, so planning is testable without a client and the
    scan it plans from can be scoped by any `SelectionRequest`.

    `source_tracker` is matched by host or by '{passkey}' shape (see
    `_resolve_source_matcher`), never by its actual passkey value. When
    that match is ambiguous across the selection, raises `RuntimeError`
    unless `source_index` picks one candidate -- see
    `_resolve_disambiguated_source_matcher`. `target_tracker` is always
    written verbatim and must already be a real, resolved URL -- a
    caller wanting a templated target resolves it with
    `fill_passkey_template` first.
    """
    matching_source_urls = _resolve_disambiguated_source_matcher(
        inspection, source_tracker, source_index
    )
    already_had_target: list[TrackerAdditionChange] = []
    changes: list[TrackerAdditionChange] = []

    for inspected in inspection.torrents:
        trackers = list(inspected.active_tracker_urls)

        if not matching_source_urls(trackers):
            continue

        change = TrackerAdditionChange(
            hash=inspected.snapshot.hash, name=inspected.snapshot.name
        )
        if has_tracker(trackers, target_tracker, match_mode):
            already_had_target.append(change)
            continue

        changes.append(change)

    return TrackerAdditionPlan(
        source_tracker=source_tracker,
        target_tracker=target_tracker,
        match=match_mode,
        scanned=inspection.selection.scanned,
        matched=len(inspection.torrents),
        matched_source=len(already_had_target) + len(changes),
        already_had_target=tuple(already_had_target),
        changes=tuple(changes),
    )


def apply_tracker_addition(
    client: QbitTrackerMutator, plan: TrackerAdditionPlan
) -> None:
    """Apply a previously built plan. Mutates exactly `plan.changes`."""
    for change in plan.changes:
        try:
            client.torrents_add_trackers(
                torrent_hash=change.hash,
                urls=plan.target_tracker,
            )
        except Exception as error:
            raise RuntimeError(
                "Failed to add tracker to torrent "
                f"'{make_control_characters_visible(change.name)}' "
                f"({change.hash}): {_failure_text(error)}"
            ) from error


def plan_tracker_removal(
    inspection: Inspection,
    tracker: str,
) -> TrackerRemovalPlan:
    """Plan removing a tracker from every torrent using it.

    Pure: consumes an already-collected `Inspection` and makes no
    qBittorrent call.

    `tracker` is matched by host or by '{passkey}' shape (see
    `_resolve_source_matcher`), never by its actual passkey value.
    Unlike `add-if-present`/`replace`, an ambiguous match (more than one
    distinct raw URL) is never refused here: removal has no "the"
    source to pick -- every matching URL is meant to go regardless.
    """
    matching_source_urls = _resolve_source_matcher(tracker)
    changes: list[TrackerRemovalChange] = []

    for inspected in inspection.torrents:
        matching_tracker_urls = matching_source_urls(
            list(inspected.active_tracker_urls)
        )

        if not matching_tracker_urls:
            continue

        changes.append(
            TrackerRemovalChange(
                hash=inspected.snapshot.hash,
                name=inspected.snapshot.name,
                urls=tuple(matching_tracker_urls),
            )
        )

    return TrackerRemovalPlan(
        tracker=tracker,
        scanned=inspection.selection.scanned,
        matched=len(inspection.torrents),
        matched_tracker=len(changes),
        changes=tuple(changes),
    )


def apply_tracker_removal(
    client: QbitTrackerMutator, plan: TrackerRemovalPlan
) -> None:
    """Apply a previously built plan. Mutates exactly `plan.changes`."""
    for change in plan.changes:
        try:
            client.torrents_remove_trackers(
                torrent_hash=change.hash,
                urls=list(change.urls),
            )
        except Exception as error:
            raise RuntimeError(
                "Failed to remove tracker from torrent "
                f"'{make_control_characters_visible(change.name)}' "
                f"({change.hash}): {_failure_text(error)}"
            ) from error


def plan_tracker_replacement(
    inspection: Inspection,
    source_tracker: str,
    target_tracker: str,
    match_mode: TrackerMatchMode = "exact",
    source_index: int | None = None,
    target_templated: bool = False,
) -> TrackerReplacementPlan:
    """Plan replacing a source tracker with a target on matching torrents.

    Pure: consumes an already-collected `Inspection` and makes no
    qBittorrent call.

    `source_tracker` is matched by host or by '{passkey}' shape (see
    `_resolve_source_matcher`), never by its actual passkey value. When
    that match is ambiguous across the selection, raises `RuntimeError`
    unless `source_index` picks one candidate -- see
    `_resolve_disambiguated_source_matcher`. `target_tracker` is always
    written verbatim and must already be a real, resolved URL -- a
    caller wanting a templated target resolves it with
    `fill_passkey_template` first, and says so with `target_templated`:
    it then holds a key, whatever its shape.
    """
    matching_source_urls_fn = _resolve_disambiguated_source_matcher(
        inspection, source_tracker, source_index
    )
    _ensure_distinct_tracker_identity(matching_source_urls_fn, target_tracker)

    written_target = normalize_tracker_url(target_tracker)
    changes: list[TrackerReplacementChange] = []

    for inspected in inspection.torrents:
        torrent_hash = inspected.snapshot.hash
        torrent_name = inspected.snapshot.name
        trackers = list(inspected.active_tracker_urls)
        matching_source_urls = matching_source_urls_fn(trackers)

        if not matching_source_urls:
            continue

        # Among what stays only: a source that reads like the target must not
        # pass for it, or it would go with nothing written in its place.
        staying = [url for url in trackers if url not in matching_source_urls]
        already_there = _get_matching_tracker_urls(
            staying, target_tracker, match_mode
        )
        # A target already there is not written again: what stays counts.
        left_in_place = already_there or [target_tracker]
        loses_key = any(map(_url_holds_a_key, matching_source_urls)) and not (
            any(
                _url_holds_a_key(url)
                or (
                    target_templated
                    and normalize_tracker_url(url) == written_target
                )
                for url in left_in_place
            )
        )

        if already_there:
            changes.append(
                TrackerReplacementChange(
                    hash=torrent_hash,
                    name=torrent_name,
                    replace_url=None,
                    remove_urls=tuple(matching_source_urls),
                    already_had_target=True,
                    loses_key=loses_key,
                )
            )
        else:
            changes.append(
                TrackerReplacementChange(
                    hash=torrent_hash,
                    name=torrent_name,
                    replace_url=matching_source_urls[0],
                    remove_urls=tuple(matching_source_urls[1:]),
                    already_had_target=False,
                    loses_key=loses_key,
                )
            )

    return TrackerReplacementPlan(
        source_tracker=source_tracker,
        target_tracker=target_tracker,
        match=match_mode,
        scanned=inspection.selection.scanned,
        matched=len(inspection.torrents),
        matched_source=len(changes),
        changes=tuple(changes),
    )


def apply_tracker_replacement(
    client: QbitTrackerMutator, plan: TrackerReplacementPlan
) -> None:
    """Apply a previously built plan. Mutates exactly `plan.changes`."""
    for change in plan.changes:
        try:
            if change.replace_url is not None:
                client.torrents_edit_tracker(
                    torrent_hash=change.hash,
                    original_url=change.replace_url,
                    new_url=plan.target_tracker,
                )

            if change.remove_urls:
                client.torrents_remove_trackers(
                    torrent_hash=change.hash,
                    urls=list(change.remove_urls),
                )
        except Exception as error:
            raise RuntimeError(
                "Failed to replace tracker on torrent "
                f"'{make_control_characters_visible(change.name)}' "
                f"({change.hash}): {_failure_text(error)}"
            ) from error


PASSKEY_PLACEHOLDER = "{passkey}"

_UNREADABLE_TRACKER_MESSAGE = (
    "A tracker must be a host, a host:port or a URL that names a host. "
    "The value is not repeated: it may hold a passkey."
)

# A scheme, at the start of an address.
_SCHEME_PATTERN = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://")
# What `urlsplit` removes from an address before reading it.
_PARSER_DROPPED = re.compile(r"[\t\r\n]")

# What a lowercase IPv6 address and its zone are written with.
_IPV6_CHARACTERS = re.compile(r"[0-9a-f:.]+(%[0-9a-z._-]+)?")


def _parse_passkey_template(
    template: str,
) -> tuple[str, str, Literal["query", "path"], str | int]:
    """Locate the passkey placeholder in a tracker URL template.

    Returns the template's scheme, netloc, placeholder mode, and
    position: a query parameter name in "query" mode, or a zero-based
    path segment index in "path" mode.
    """
    stripped_template = template.strip()
    if stripped_template.count(PASSKEY_PLACEHOLDER) != 1:
        raise RuntimeError(
            "Tracker template must contain exactly one "
            f"'{PASSKEY_PLACEHOLDER}' placeholder marking the passkey "
            "position."
        )

    parsed_template = urlsplit(stripped_template)

    if PASSKEY_PLACEHOLDER in parsed_template.query:
        query_params = parse_qsl(parsed_template.query, keep_blank_values=True)
        placeholder_keys = [
            key for key, value in query_params if value == PASSKEY_PLACEHOLDER
        ]
        if len(placeholder_keys) == 1:
            return (
                parsed_template.scheme,
                parsed_template.netloc,
                "query",
                placeholder_keys[0],
            )

    path_segments = parsed_template.path.split("/")
    placeholder_indexes = [
        index
        for index, segment in enumerate(path_segments)
        if segment == PASSKEY_PLACEHOLDER
    ]
    if len(placeholder_indexes) == 1:
        return (
            parsed_template.scheme,
            parsed_template.netloc,
            "path",
            placeholder_indexes[0],
        )

    raise RuntimeError(
        f"Tracker template must place the '{PASSKEY_PLACEHOLDER}' "
        "placeholder either as a query parameter value "
        "(e.g. '?passkey={passkey}') or as a full path segment "
        "(e.g. '/announce/{passkey}')."
    )


def _query_value_spans(url: str, parameter: str) -> list[tuple[int, int]]:
    """Locate the non-empty values a URL's query gives a parameter."""
    before_fragment = url.partition("#")[0]
    end = len(before_fragment.partition("?")[0])
    spans: list[tuple[int, int]] = []
    for pair in before_fragment[end + 1 :].split("&"):
        end += 1 + len(pair)
        name, _, value = pair.partition("=")
        if value and unquote_plus(name) == parameter:
            spans.append((end - len(value), end))
    return spans


def _match_path_passkey(
    actual_url: str,
    scheme: str,
    netloc: str,
    template_segments: list[str],
    placeholder_index: int,
) -> str | None:
    """Return the current passkey value if a URL matches the path template."""
    try:
        parsed_actual = urlsplit(actual_url)
    except ValueError:
        return None
    if parsed_actual.scheme != scheme or parsed_actual.netloc != netloc:
        return None

    actual_segments = parsed_actual.path.split("/")
    if len(actual_segments) != len(template_segments):
        return None

    for index, (actual_segment, template_segment) in enumerate(
        zip(actual_segments, template_segments, strict=True)
    ):
        if index == placeholder_index:
            if not actual_segment:
                return None
        elif actual_segment != template_segment:
            return None

    return actual_segments[placeholder_index]


def _build_path_passkey_url(
    actual_url: str,
    placeholder_index: int,
    new_passkey: str,
) -> str:
    """Return a tracker URL with its passkey path segment replaced, and
    every other character as it was."""
    address = re.split(r"[?#]", actual_url, maxsplit=1)[0]
    segments = address.split("/")
    # Counted from the end: the scheme and the host come before the path.
    path_length = len(urlsplit(actual_url).path.split("/"))
    segments[placeholder_index - path_length] = new_passkey
    return "/".join(segments) + actual_url[len(address) :]


def fill_passkey_template(template: str, passkey: str) -> str:
    """Fill a tracker URL template's single '{passkey}' placeholder.

    `template` must place the placeholder the same way `replace-passkey`
    requires (see `_parse_passkey_template`): a full query parameter
    value or a full path segment. A query-position value is
    percent-encoded and a path-position value is inserted as-is, as that
    command does; the rest of the template is left as written. Raises
    `RuntimeError` when the placeholder is missing, duplicated, or not in
    one of those two positions.
    """
    mode = _parse_passkey_template(template)[2]
    return template.strip().replace(
        PASSKEY_PLACEHOLDER, quote_plus(passkey) if mode == "query" else passkey
    )


# Longer than the words of an announce path (`announce`, `torrents`), any
# scheme and any port; private tracker keys run from 16 characters up. A
# host name can be longer: the preview shows it.
PASSKEY_MIN_LENGTH = 10

_PASSKEY_PATTERN = re.compile(r"[A-Za-z0-9_~-]+")
_PERCENT_ESCAPE = re.compile(r"%[0-9A-Fa-f]{2}")
# Path words a masked form may show: anything else can be a secret.
_SHOWN_PATH_WORDS = frozenset({"announce", "announce.php", "tracker"})
# The other parts it shows, each only when it is well formed.
_SHOWN_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*")
_SHOWN_HOST = re.compile(
    r"(?:[\w.~-]*|\[[0-9A-Fa-f:.]+(?:%25[\w.~-]+)?\])(?::\d{1,5})?"
)
_SHOWN_NAME = re.compile(r"[a-z_]{1,16}")


def check_passkey_template(template: str) -> None:
    """Refuse a template that `replace-passkey` cannot read.

    Raises `InvalidInputError`, never quoting the template: it may hold a
    key typed by mistake.
    """
    try:
        parsed = urlsplit(template.strip())
        parsed.port  # noqa: B018 - raises on an unreadable port
        _parse_passkey_template(template)
        readable = bool(parsed.scheme and parsed.hostname)
    except (RuntimeError, ValueError):
        readable = False

    if not readable:
        raise InvalidInputError(
            "The tracker template must be a tracker URL with one "
            f"'{PASSKEY_PLACEHOLDER}' placeholder, as a query parameter "
            "value or as a full path segment."
        )


def check_passkey_pair(old_passkey: str, new_passkey: str) -> None:
    """Refuse keys that `plan_passkey_rotation` cannot replace safely.

    Raises `InvalidInputError`, never quoting either key.
    """
    for label, passkey in (("old", old_passkey), ("new", new_passkey)):
        if not _PASSKEY_PATTERN.fullmatch(passkey):
            raise InvalidInputError(
                f"The {label} passkey must be one word of letters, digits, "
                "'-', '_' or '~': no blank, separator or control character."
            )
        if len(passkey) < PASSKEY_MIN_LENGTH:
            raise InvalidInputError(
                f"The {label} passkey is too short to be one: at least "
                f"{PASSKEY_MIN_LENGTH} characters."
            )

    # A second run would find the old key again, inside the new one.
    if _passkey_spans(new_passkey, old_passkey):
        raise InvalidInputError(
            "The new passkey is the old one, or holds it as a part."
        )


def _belongs_to_a_word(character: str) -> bool:
    # `_` and `~` can be part of a key; `-` separates, as in `u-<key>`.
    return character.isalnum() or character in "_~"


def _ends_a_word(url: str, index: int) -> bool:
    """Tell whether a key may start at `index`: a separator comes before."""
    if index == 0:
        return True
    escape = url[max(index - 3, 0) : index]
    if _PERCENT_ESCAPE.fullmatch(escape):
        return not _belongs_to_a_word(chr(int(escape[1:], 16)))
    return not _belongs_to_a_word(url[index - 1]) and url[index - 1] != "%"


def _starts_a_word(url: str, index: int) -> bool:
    """Tell whether a key may end at `index`: a separator comes after."""
    if index == len(url):
        return True
    escape = url[index : index + 3]
    if _PERCENT_ESCAPE.fullmatch(escape):
        return not _belongs_to_a_word(chr(int(escape[1:], 16)))
    return not _belongs_to_a_word(url[index])


def _passkey_spans(url: str, passkey: str) -> list[tuple[int, int]]:
    """Locate a key where it stands alone between separators, case exact."""
    spans: list[tuple[int, int]] = []
    start = url.find(passkey)
    while start != -1:
        end = start + len(passkey)
        if _ends_a_word(url, start) and _starts_a_word(url, end):
            spans.append((start, end))
            start = url.find(passkey, end)
        else:
            start = url.find(passkey, start + 1)
    return spans


def _replace_spans(
    text: str, spans: list[tuple[int, int]], replacement: str
) -> str:
    pieces: list[str] = []
    copied = 0
    for start, end in spans:
        pieces.extend((text[copied:start], replacement))
        # One key can sit inside another: never go back.
        copied = max(copied, end)
    pieces.append(text[copied:])
    return "".join(pieces)


def _hide_passkeys(text: str, passkeys: tuple[str, ...]) -> str:
    """Mask every occurrence of each key, whatever its case or neighbours."""
    for passkey in passkeys:
        text = re.sub(re.escape(passkey), "<secret>", text, flags=re.IGNORECASE)
    return text


def _masked_token(token: str, passkeys: tuple[str, ...]) -> str:
    """Show a key as `<key>`, a number as `<n>`, the unknown as `<secret>`."""

    def kept(piece: str) -> str:
        # Three characters cannot be a key: `u-` in `u-KEY`.
        if len(piece) <= 3 or piece.lower() in _SHOWN_PATH_WORDS:
            return piece
        return "<secret>"

    spans = sorted(
        span for passkey in passkeys for span in _passkey_spans(token, passkey)
    )
    if not spans:
        if token.lower() in _SHOWN_PATH_WORDS or not token:
            return token
        return "<n>" if token.isdigit() else "<secret>"

    shown: list[str] = []
    copied = 0
    for start, end in spans:
        shown.extend((kept(token[copied:start]), "<key>"))
        copied = max(copied, end)
    shown.append(kept(token[copied:]))
    return "".join(shown)


def _masked_netloc(netloc: str, passkeys: tuple[str, ...]) -> str:
    userinfo, at, host = netloc.rpartition("@")
    if at:
        holds_a_key = any(_passkey_spans(userinfo, key) for key in passkeys)
        userinfo = "<key>" if holds_a_key else "<secret>"
    # What is not a host and port may be a secret cut at the wrong place.
    if not _SHOWN_HOST.fullmatch(host):
        return f"{userinfo}{at}<secret>"
    spans = sorted(
        span for passkey in passkeys for span in _passkey_spans(host, passkey)
    )
    return f"{userinfo}{at}{_replace_spans(host, spans, '<key>')}"


def _masked_parameter(parameter: str, passkeys: tuple[str, ...]) -> str:
    name, _, value = parameter.partition("=")
    # With no value, or only padding, what precedes `=` is not a name.
    if not value.strip("="):
        return _masked_token(parameter, passkeys)
    holds_a_key = any(_passkey_spans(name, key) for key in passkeys)
    if holds_a_key or not _SHOWN_NAME.fullmatch(name):
        name = _masked_token(name, passkeys)
    return f"{name}={_masked_token(value, passkeys)}"


def _masked_url_form(url: str, passkeys: tuple[str, ...]) -> str:
    """Return a tracker URL's shape, fit for a preview.

    Cut by hand rather than by `urlsplit`, which refuses some addresses
    qBittorrent holds. A host is shown when well formed.
    """
    scheme, marker, rest = url.partition("://")
    if not marker or not _SHOWN_SCHEME.fullmatch(scheme):
        scheme, marker, rest = "", "", url
    netloc, slash, tail = re.split(r"([/?#]|$)", rest, maxsplit=1)
    tail, hash_sign, fragment = (slash + tail).partition("#")
    path, question, query = tail.partition("?")

    form = (
        f"{scheme}{marker}{_masked_netloc(netloc, passkeys)}"
        + "/".join(
            _masked_token(segment, passkeys) for segment in path.split("/")
        )
        + question
        + "&".join(
            _masked_parameter(parameter, passkeys)
            for parameter in query.split("&")
        )
        + hash_sign
        + _masked_token(fragment, passkeys)
    )
    # The last net: a key glued to other text, or written in another case.
    return _hide_passkeys(form, passkeys)


def _passkey_change(
    inspected: InspectedTorrent, stale_urls: dict[str, str]
) -> PasskeyReplacementChange:
    """Split a torrent's old URLs into those to edit and those to remove.

    qBittorrent refuses a URL the torrent already has: an old URL whose new
    one is there, or is written by an earlier edit, is removed instead.
    """
    present = set(inspected.active_tracker_urls) - stale_urls.keys()
    edits: list[tuple[str, str]] = []
    removals: list[str] = []
    for source, target in stale_urls.items():
        if target in present:
            removals.append(source)
        else:
            edits.append((source, target))
            present.add(target)

    return PasskeyReplacementChange(
        hash=inspected.snapshot.hash,
        name=inspected.snapshot.name,
        stale_url_count=len(stale_urls),
        stale_urls=tuple(edits),
        remove_urls=tuple(removals),
    )


def plan_passkey_rotation(
    inspection: Inspection,
    old_passkey: str,
    new_passkey: str,
) -> PasskeyReplacementPlan:
    """Plan replacing an old passkey wherever a tracker URL holds it.

    Pure, like every planner. The key is replaced only where it stands
    alone between separators of the URL, with its exact case; every other
    character of the URL is left as it is. Raises `InvalidInputError` for
    keys `check_passkey_pair` refuses.
    """
    check_passkey_pair(old_passkey, new_passkey)
    passkeys = (old_passkey, new_passkey)

    matched_source = 0
    already_up_to_date = 0
    written_otherwise = 0
    changes: list[PasskeyReplacementChange] = []
    torrents_by_form: dict[str, int] = {}

    for inspected in inspection.torrents:
        stale_urls: dict[str, str] = {}
        holds_new_passkey = False
        leaves_old_passkey = False
        for url in inspected.active_tracker_urls:
            spans = _passkey_spans(url, old_passkey)
            new_spans = _passkey_spans(url, new_passkey)
            if spans:
                stale_urls[url] = _replace_spans(url, spans, new_passkey)
            elif new_spans:
                holds_new_passkey = True
            # What neither key accounts for, read without case or escapes.
            rest = _replace_spans(url, sorted(spans + new_spans), " ")
            if old_passkey.casefold() in unquote(rest).casefold():
                leaves_old_passkey = True
        written_otherwise += leaves_old_passkey

        if not stale_urls:
            if holds_new_passkey:
                matched_source += 1
                already_up_to_date += 1
            continue

        matched_source += 1
        for form in {_masked_url_form(url, passkeys) for url in stale_urls}:
            torrents_by_form[form] = torrents_by_form.get(form, 0) + 1
        changes.append(_passkey_change(inspected, stale_urls))

    return PasskeyReplacementPlan(
        tracker_template="",
        scanned=inspection.selection.scanned,
        matched=len(inspection.torrents),
        matched_source=matched_source,
        already_up_to_date=already_up_to_date,
        changes=tuple(changes),
        forms=tuple(
            PasskeyUrlForm(form=form, torrent_count=count)
            for form, count in sorted(
                torrents_by_form.items(), key=lambda item: (-item[1], item[0])
            )
        ),
        passkeys=passkeys,
        written_otherwise=written_otherwise,
    )


def _hostname_or_none(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def plan_tracker_passkey_replacement(
    inspection: Inspection,
    tracker_template: str,
    new_passkey: str,
) -> PasskeyReplacementPlan:
    """Plan replacing a tracker's passkey on every torrent using it.

    Pure: consumes an already-collected `Inspection` and makes no
    qBittorrent call.

    The tracker template locates the passkey with a literal
    '{passkey}' placeholder, either as a query parameter value or a
    full path segment. The plan holds `new_passkey` in `passkeys` and in
    each change's `stale_urls` only, both left out of `repr`. A URL with
    no key at that position is left as it is; `not_covered` counts the
    torrents with such a URL on the template's host.
    """
    scheme, netloc, mode, position = _parse_passkey_template(tracker_template)
    template_path_segments = (
        urlsplit(tracker_template.strip()).path.split("/")
        if mode == "path"
        else []
    )
    query_base_url = (
        urlunsplit(
            (scheme, netloc, urlsplit(tracker_template.strip()).path, "", "")
        )
        if mode == "query"
        else ""
    )

    matched_source = 0
    already_up_to_date = 0
    not_covered = 0
    changes: list[PasskeyReplacementChange] = []
    template_host = _hostname_or_none(tracker_template.strip())
    old_passkeys: set[str] = set()

    for inspected in inspection.torrents:
        trackers = list(inspected.active_tracker_urls)

        if mode == "query":
            assert isinstance(position, str)
            matching_urls = []
            stale_urls = {}
            for url in _get_matching_tracker_urls(
                trackers, query_base_url, "without-query"
            ):
                spans = _query_value_spans(url, position)
                current = {unquote_plus(url[slice(*span)]) for span in spans}
                if not current:
                    continue

                matching_urls.append(url)
                old_passkeys |= current
                if current != {new_passkey}:
                    stale_urls[url] = _replace_spans(
                        url, spans, quote_plus(new_passkey)
                    )
        else:
            assert isinstance(position, int)
            matching_urls = []
            stale_urls = {}
            for tracker_entry_url in trackers:
                current_passkey = _match_path_passkey(
                    tracker_entry_url,
                    scheme,
                    netloc,
                    template_path_segments,
                    position,
                )
                if current_passkey is None:
                    continue

                matching_urls.append(tracker_entry_url)
                old_passkeys.add(current_passkey)
                if current_passkey == new_passkey:
                    continue

                stale_urls[tracker_entry_url] = _build_path_passkey_url(
                    tracker_entry_url,
                    position,
                    new_passkey,
                )

        covered = set(matching_urls)
        if any(
            url not in covered and _hostname_or_none(url) == template_host
            for url in trackers
        ):
            not_covered += 1

        if not matching_urls:
            continue

        matched_source += 1

        if not stale_urls:
            already_up_to_date += 1
            continue

        changes.append(_passkey_change(inspected, stale_urls))

    return PasskeyReplacementPlan(
        tracker_template=tracker_template,
        scanned=inspection.selection.scanned,
        matched=len(inspection.torrents),
        matched_source=matched_source,
        already_up_to_date=already_up_to_date,
        changes=tuple(changes),
        not_covered=not_covered,
        # A value of a few characters is no key, and masking it would eat
        # the words of an error message.
        passkeys=tuple(
            key for key in (*sorted(old_passkeys), new_passkey) if len(key) > 3
        ),
    )


def apply_tracker_passkey_replacement(
    client: QbitTrackerMutator,
    plan: PasskeyReplacementPlan,
) -> None:
    """Apply a previously built plan. Mutates exactly `plan.changes`.

    Stops at the first failure with a `RuntimeError` that names no key and
    says how many torrents were updated. A `KeyboardInterrupt` carries the
    same count.
    """
    failure: RuntimeError | None = None
    for updated, change in enumerate(plan.changes):
        try:
            for source_url, target_url in change.stale_urls:
                client.torrents_edit_tracker(
                    torrent_hash=change.hash,
                    original_url=source_url,
                    new_url=target_url,
                )
            if change.remove_urls:
                client.torrents_remove_trackers(
                    torrent_hash=change.hash, urls=list(change.remove_urls)
                )
        except KeyboardInterrupt:
            raise KeyboardInterrupt(
                f"Interrupted: {updated} of {len(plan.changes)} torrent(s) "
                "were updated. Run the same command again with the same keys "
                "to finish."
            ) from None
        except Exception as error:
            advice = (
                "Once the cause is fixed, run the same command again with the "
                "same keys to finish."
            )
            if getattr(error, "http_status_code", None) == 409:
                advice = (
                    "The torrent may already hold the new URL, written "
                    "another way, or its trackers changed since the preview: "
                    "check them in qBittorrent, remove the old URL if the new "
                    "one is there, then run the same command again with the "
                    "same keys."
                )
            message = (
                "Failed to update tracker passkey on torrent "
                f"'{make_control_characters_visible(change.name)}' "
                f"({change.hash}): "
                f"{_failure_text(error)} -- {updated} of {len(plan.changes)} "
                f"torrent(s) were updated before it. {advice}"
            )
            failure = failed_change(
                _hide_passkeys(message, plan.passkeys),
                unanswered=went_unanswered(error),
            )
        # Raised out of the handler: the library's own error can quote the
        # URL, keys included, and must not stay as this one's context.
        if failure is not None:
            raise failure


def _get_matching_tracker_urls(
    trackers: list[str],
    tracker: str,
    match_mode: TrackerMatchMode,
) -> list[str]:
    """Return raw tracker URLs matching a normalized tracker."""
    normalized_tracker = normalize_tracker_url(tracker, match_mode)

    return [
        tracker_url
        for tracker_url in trackers
        if normalize_tracker_url(tracker_url, match_mode) == normalized_tracker
    ]


def _resolve_source_matcher(source: str) -> Callable[[list[str]], list[str]]:
    """Build a matcher for a `--source`/`--tracker` identity, once.

    Two forms are accepted:

    - a '{passkey}' placeholder anywhere in `source`: the matcher
      recognizes a tracker URL by shape -- scheme, host and path, the
      query unread -- and never by the actual secret value there.
      Needed when one host serves more than one announce path, so a
      bare host would over-match.
    - otherwise, `source` is reduced to `host[:port]`
      (`normalize_tracker_host` -- a bare host or any full announce URL,
      only its host and port survive) and matched against every
      tracker URL sharing that host, the same vocabulary `--tracker`
      already uses on `torrents list` and the other read filters. No
      passkey is ever required or consulted, and a tracker with no
      secret in its URL at all (IP-authenticated) matches this way too.

    Neither form consults a `TrackerMatchMode`: a query-position
    placeholder already ignores the whole query, a path-position one
    never inspects the query either, and host matching ignores
    everything but host and port -- `exact`/`without-query` would be a
    redundant restatement of what each form already says. Parsing
    happens once here rather than per torrent, matching
    `plan_tracker_passkey_replacement`'s own hoist-once-then-scan shape.

    Either form can legitimately sweep more than one distinct raw
    tracker URL into a single match -- see `_distinct_source_identities`.
    """
    if PASSKEY_PLACEHOLDER not in source:
        normalized_host = normalize_tracker_host(source)
        return lambda trackers: [
            tracker_url
            for tracker_url in trackers
            if has_tracker_host([tracker_url], normalized_host)
        ]

    scheme, netloc, mode, position = _parse_passkey_template(source)
    stripped_source = source.strip()

    if mode == "query":
        assert isinstance(position, str)
        base_url = urlunsplit(
            (scheme, netloc, urlsplit(stripped_source).path, "", "")
        )
        return lambda trackers: _get_matching_tracker_urls(
            trackers, base_url, "without-query"
        )

    assert isinstance(position, int)
    template_segments = urlsplit(stripped_source).path.split("/")
    return lambda trackers: [
        tracker_url
        for tracker_url in trackers
        if _match_path_passkey(
            tracker_url, scheme, netloc, template_segments, position
        )
        is not None
    ]


def _ensure_distinct_tracker_identity(
    matching_source_urls: Callable[[list[str]], list[str]],
    target_tracker: str,
) -> None:
    """Raise `RuntimeError` when the target already identifies as the source.

    Reuses the same matcher a scan applies to real tracker lists,
    against a singleton list holding only `target_tracker` -- so a
    host or '{passkey}'-templated source rejects a target sharing that
    identity exactly as it would reject an existing tracker entry.
    """
    if matching_source_urls([target_tracker]):
        raise RuntimeError(
            "Source and target trackers resolve to the same tracker identity."
        )


class AmbiguousSourceError(RuntimeError):
    """Refuse an ambiguous source with a multi-line message qbit-ops wrote.

    `details["listing"]` is that message without its closing advice, for a
    surface that words its own.
    """

    code = RefusalCode.AMBIGUOUS_SOURCE

    def __init__(self, message: str, *, listing: str = "") -> None:
        """Keep the neutral message and the listing of the identities."""
        super().__init__(message)
        self.details: dict[str, object] = {"listing": listing}


class _SourceIndexError(RuntimeError):
    code = RefusalCode.SOURCE_INDEX_OUT_OF_RANGE

    def __init__(self, index: int, count: int) -> None:
        super().__init__(
            f"Source number {index} is out of range: {count} distinct "
            f"identities found (valid range 1-{count})."
        )
        self.details: dict[str, object] = {"index": index, "count": count}


@dataclass(frozen=True)
class _SourceIdentityCandidate:
    """One distinct raw tracker URL an ambiguous source/tracker matches."""

    url: str
    torrent_count: int


def _distinct_source_identities(
    inspection: Inspection,
    matching_source_urls: Callable[[list[str]], list[str]],
) -> tuple[_SourceIdentityCandidate, ...]:
    """Count torrents per distinct raw URL a source/tracker match hits.

    Host and '{passkey}' template matching both deliberately ignore
    part of the URL (the path/query, or just the secret) -- more than
    one distinct raw URL can legitimately satisfy the same match (a
    stale passkey left beside the current one, or a genuinely different
    announce path at the same host), and this is what lets a caller
    detect that instead of silently picking one. Sorted by torrent
    count descending, ties broken by URL, so the listing an operator
    sees is stable and leads with the most common candidate.
    """
    torrents_by_url: dict[str, int] = {}
    for inspected in inspection.torrents:
        matched = matching_source_urls(list(inspected.active_tracker_urls))
        for url in dict.fromkeys(matched):
            torrents_by_url[url] = torrents_by_url.get(url, 0) + 1

    return tuple(
        _SourceIdentityCandidate(url=url, torrent_count=count)
        for url, count in sorted(
            torrents_by_url.items(), key=lambda item: (-item[1], item[0])
        )
    )


def _redact_source_candidate(url: str) -> str:
    """Render one ambiguous candidate: scheme, host and masked path, no query.

    Reuses `describe_tracker_url`'s structural redaction rather than a
    bespoke renderer: in host mode there is no way to know which
    segment, if any, is the secret, so every non-empty path segment is
    reduced to a uniform `<secret>` placeholder, same as everywhere else
    a tracker identity reaches a prompt or preview.
    """
    identity = describe_tracker_url(url)
    scheme = f"{identity.scheme}://" if identity.scheme else ""
    return make_control_characters_visible(
        f"{scheme}{identity.identity}{identity.path_shape or ''}"
    )


def _ambiguous_source_listing(
    candidates: tuple[_SourceIdentityCandidate, ...],
) -> str:
    lines = [
        f"Refusing: {len(candidates)} distinct identities matched by this "
        "source in this selection",
        "",
    ]
    lines.extend(
        f"  [{index}]  {_redact_source_candidate(candidate.url)}   "
        f"{candidate.torrent_count} torrent(s)"
        for index, candidate in enumerate(candidates, start=1)
    )
    lines.append("")
    return "\n".join(lines) + "\n"


def _resolve_disambiguated_source_matcher(
    inspection: Inspection,
    source: str,
    source_index: int | None,
) -> Callable[[list[str]], list[str]]:
    """Resolve `source` to a matcher, refusing an ambiguous match.

    See `_resolve_source_matcher` for how `source` is matched, and
    `_distinct_source_identities` for what "ambiguous" means. Only
    `plan_tracker_addition` and `plan_tracker_replacement` call this:
    both build a preview around "the" source tracker, and `replace`
    additionally picks one raw URL to edit -- neither has a sound way to
    break a tie on its own, so this refuses rather than guessing.
    `plan_tracker_removal` has no such concept (every matching URL is
    meant to go regardless) and calls `_resolve_source_matcher` directly.
    """
    matcher = _resolve_source_matcher(source)
    candidates = _distinct_source_identities(inspection, matcher)

    if len(candidates) <= 1:
        return matcher

    if source_index is None:
        listing = _ambiguous_source_listing(candidates)
        raise AmbiguousSourceError(
            f"{listing}Choose one of these identities by its number, or "
            "narrow the selection with a filter.",
            listing=listing,
        )

    if not 1 <= source_index <= len(candidates):
        raise _SourceIndexError(source_index, len(candidates))

    chosen_url = candidates[source_index - 1].url
    return lambda trackers: [
        tracker_url for tracker_url in trackers if tracker_url == chosen_url
    ]


def _get_torrent_hash(torrent: Any) -> str:
    """Return the torrent hash, or raise `RuntimeError` when blank."""
    torrent_hash = get_field_as_string(torrent, "hash")
    if torrent_hash == "":
        raise RuntimeError("Unable to read torrent hash from qBittorrent data.")

    return torrent_hash


def _get_torrent_name(torrent: Any) -> str:
    """Return the torrent name, falling back to its hash when blank."""
    torrent_name = get_field_as_string(torrent, "name")
    if torrent_name == "":
        return _get_torrent_hash(torrent)

    return torrent_name
