"""What was typed or pasted, as the screen may show it."""

from __future__ import annotations

import re

from qbit_core.features.torrent_import import (
    TorrentImportError,
    is_absolute_path,
    parse_add_source,
)
from qbit_core.features.trackers import sanitize_tracker_text
from qbit_ops.tui.formatting import visible

_LINK = re.compile(r"magnet:|://|%(25)*3a|%(25)*2f|[?&][\w.]+=", re.IGNORECASE)
_MAGNET = re.compile(r"magnet:\?xt=urn:bt[im]h:\w{0,8}", re.IGNORECASE)


def typed(text: str) -> str:
    """A link, whole or not, stops before what may be a passkey."""
    found = _LINK.search(text)
    if found is None:
        return visible(text) if is_absolute_path(text) else _plain(text)
    start = found.start()
    found = _MAGNET.match(text, start) or found
    kept = _plain(text[:start]) + found.group()
    if text.lower().startswith(("http://", "https://")):
        kept += _host(text)
    return kept if kept.lower() == text.lower() else f"{kept}…"


def _plain(text: str) -> str:
    hidden = sanitize_tracker_text(text) != text.strip()
    return "…" if hidden else visible(text)


def _host(url: str) -> str:
    try:
        host = parse_add_source(url).host or ""
    except TorrentImportError:
        return ""
    return f"{host}/" if url.count("/") > 2 else host
