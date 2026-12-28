"""Split a configured host into what may be shown and what may not.

Free of `qbittorrentapi`, so a display path can import it cheaply.
"""

from __future__ import annotations

import re
import unicodedata

__all__ = ["AT_SIGN", "split_host"]

# The schemes the library reads at the head of an address. It reads no
# other: in "x://y" the host it would reach is "x".
_SCHEME = re.compile(r"\Ahttps?://", re.IGNORECASE)
# The same words without "//": what follows cannot be read as an address.
_MISWRITTEN_SCHEME = re.compile(r"\Ahttps?:", re.IGNORECASE)
# An "@" as written or percent-encoded, however many times over.
AT_SIGN = re.compile(r"@|%(?:25)*40")
# A host name or a bracketed IPv6 address, and a port: nowhere for a
# credential, a path or a query to hide.
_ADDRESS = re.compile(
    r"(?:\[[0-9A-Fa-f:.]+(?:%[\w.-]+)?\]|[\w.-]+)(?::\d{1,5})?"
)


def split_host(host: str) -> tuple[str, str, str] | None:
    """`(scheme, host[:port], rest)` of `host`, without its userinfo.

    `scheme` keeps its "://" and is empty when `host` names none. `None`
    when no part of `host` is safe to show: the address does not read as
    one, or a later "@", encoded or not, may mean the split fell inside a
    password.
    """
    rest = _SCHEME.sub("", host)
    # Behind a real scheme, "http:" starts a user or a host of that name.
    if rest == host and _MISWRITTEN_SCHEME.match(rest):
        return None
    authority = re.split(r"[/?#\\]", rest, maxsplit=1)[0]
    address = authority.rpartition("@")[2]
    tail = rest[len(authority) :]
    # NFKC: a fullwidth "@" reads as one.
    if AT_SIGN.search(unicodedata.normalize("NFKC", tail)):
        return None
    if AT_SIGN.search(address) or not _ADDRESS.fullmatch(address):
        return None
    return host[: len(host) - len(rest)], address, tail
