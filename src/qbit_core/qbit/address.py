"""Split a configured host into what may be shown and what may not.

Free of `qbittorrentapi`, so a display path can import it cheaply.
"""

from __future__ import annotations

import re

# The schemes the library reads at the head of an address. It reads no
# other: in "x://y" the host it would reach is "x".
_SCHEME = re.compile(r"\Ahttps?://", re.IGNORECASE)
# A host name or a bracketed IPv6 address, and a port: nowhere for a
# credential, a path or a query to hide.
_ADDRESS = re.compile(
    r"(?:\[[0-9A-Fa-f:.]+(?:%25[\w.-]+)?\]|[\w.-]+)(?::\d{1,5})?"
)


def split_host(host: str) -> tuple[str, str, str] | None:
    """`(scheme, host[:port], rest)` of `host`, without its userinfo.

    `scheme` keeps its "://" and is empty when `host` names none. `None`
    when no part of `host` is safe to show: the address does not read as
    one, or a later "@" may mean the split fell inside a password.
    """
    rest = _SCHEME.sub("", host)
    authority = re.split(r"[/?#\\]", rest, maxsplit=1)[0]
    address = authority.rpartition("@")[2]
    tail = rest[len(authority) :]
    if "@" in tail or not _ADDRESS.fullmatch(address):
        return None
    return host[: len(host) - len(rest)], address, tail
