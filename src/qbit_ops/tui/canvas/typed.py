"""What was typed or pasted, as the screen may show it."""

from __future__ import annotations

import re

from qbit_core.features.torrent_import import (
    TorrentImportError,
    is_absolute_path,
    parse_add_source,
)
from qbit_core.features.trackers import sanitize_tracker_text
from qbit_ops.tui.canvas.frame import spelled

_LINK = re.compile(r"magnet:|://|%(25)*3a|%(25)*2f|[?&][\w.]+=", re.IGNORECASE)
_MAGNET = re.compile(r"magnet:\?xt=urn:bt[im]h:\w{0,8}", re.IGNORECASE)

#: A tracker address made of a host, a port and path pieces that hold no
#: secret. A list of what is admitted: anything else stays hidden.
_KNOWN_ADDRESS = re.compile(
    r"(?i:https?://(?:[a-z0-9.-]+|\[[0-9a-f:.]+\]))(?::[0-9]{1,5})?"
    r"(?:/(?:announce(?:\.php)?|\{passkey\}))+/?"
)


#: What shows of a value with no scheme, up to its first slash: a host and
#: a port, or a scheme being typed.
_BARE_HOST = re.compile(
    r"(?:[a-z0-9.-]*|\[[0-9a-f:.]*\]?)(?::[0-9]{0,5})?", re.IGNORECASE
)


def typed_address(text: str) -> str:
    """A tracker address being typed: its path shows only when every piece
    of it is a known one."""
    if "://" not in text:
        head, _, rest = text.partition("/")
        if not _BARE_HOST.fullmatch(head.strip()):
            return "…"
        return f"{typed(head)}/…" if rest.strip("/") else typed(text)
    shown = typed(text)
    # Only where `typed` read a host and cut a path off.
    if shown.endswith("/…") and _KNOWN_ADDRESS.fullmatch(text):
        return text
    return shown


def typed(text: str) -> str:
    """A link, whole or not, stops before what may be a passkey."""
    found = _LINK.search(text)
    if found is None:
        return _path(text) if is_absolute_path(text) else _plain(text)
    start = found.start()
    found = _MAGNET.match(text, start) or found
    kept = _plain(text[:start]) + found.group()
    if text.lower().startswith(("http://", "https://")):
        kept += _host(text)
    return kept if kept.lower() == text.lower() else f"{kept}…"


def _plain(text: str) -> str:
    hidden = sanitize_tracker_text(text) != text.strip()
    return "…" if hidden else spelled(text)


def _path(path: str) -> str:
    """A name that carries a key is hidden. A piece at a time: a whole path
    would read as the address of a tracker."""
    pieces = re.split(r"([/\\])", path)
    return spelled(
        "".join(
            "…" if sanitize_tracker_text(piece) != piece.strip() else piece
            for piece in pieces
        )
    )


def _host(url: str) -> str:
    try:
        host = parse_add_source(url).host or ""
    except TorrentImportError:
        return ""
    return f"{host}/" if url.count("/") > 2 else host
