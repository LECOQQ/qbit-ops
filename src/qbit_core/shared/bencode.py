"""Minimal bencode decoder (BEP 0003), scoped to `.torrent` validation.

Only decodes -- no encoder needed here. `decode_torrent` additionally
returns the raw byte span of the top-level `info` value so its SHA-1
infohash can be computed from the original bytes rather than a
re-encoding, avoiding any risk of a round-trip mismatch.
"""

import hashlib
import re
from dataclasses import dataclass
from typing import Any

# BEP 3: an optional minus, then digits with no leading zero; `-0` is invalid.
_INTEGER_LITERAL = re.compile(rb"0|-?[1-9][0-9]*")

# A hostile buffer can nest lists/dicts deep enough to exhaust the
# interpreter stack with `RecursionError`, which callers scoped to
# `BencodeError` cannot catch. No legitimate `.torrent` nests anywhere
# close to this; it exists purely to keep decoding inside recursion
# limits regardless of caller stack depth.
MAX_NESTING_DEPTH = 100


class BencodeError(ValueError):
    """Report malformed or unsupported bencode input."""


def decode(data: bytes) -> Any:
    """Decode a complete bencode buffer, rejecting trailing bytes."""
    value, offset = _decode(data, 0, 0)
    if offset != len(data):
        raise BencodeError("trailing data after top-level value")
    return value


def _decode(data: bytes, offset: int, depth: int) -> tuple[Any, int]:
    if offset >= len(data):
        raise BencodeError("unexpected end of data")
    if depth > MAX_NESTING_DEPTH:
        raise BencodeError(
            f"nesting depth exceeds the maximum of {MAX_NESTING_DEPTH}"
        )

    marker = data[offset]
    if marker == ord("i"):
        return _decode_int(data, offset)
    if marker == ord("l"):
        return _decode_list(data, offset, depth)
    if marker == ord("d"):
        return _decode_dict(data, offset, depth)
    if ord("0") <= marker <= ord("9"):
        return _decode_bytes(data, offset)
    raise BencodeError(f"invalid marker at offset {offset}")


def _decode_int(data: bytes, offset: int) -> tuple[int, int]:
    end = data.find(b"e", offset)
    if end == -1:
        raise BencodeError("unterminated integer")
    malformed = f"malformed integer literal at offset {offset}"
    raw = data[offset + 1 : end]
    if _INTEGER_LITERAL.fullmatch(raw) is None:
        raise BencodeError(malformed)
    try:
        return int(raw), end + 1
    except ValueError as error:  # more digits than the interpreter converts
        raise BencodeError(malformed) from error


def _decode_bytes(data: bytes, offset: int) -> tuple[bytes, int]:
    colon = data.find(b":", offset)
    if colon == -1:
        raise BencodeError("unterminated byte-string length")
    # No byte read is quoted: a file may carry a credential anywhere.
    malformed = f"malformed byte-string length at offset {offset}"
    length_raw = data[offset:colon]
    if not length_raw.isdigit():
        raise BencodeError(malformed)
    try:
        length = int(length_raw)
    except ValueError as error:  # more digits than the interpreter converts
        raise BencodeError(malformed) from error
    start = colon + 1
    end = start + length
    if end > len(data):
        raise BencodeError("byte-string length exceeds buffer")
    return data[start:end], end


def _decode_list(data: bytes, offset: int, depth: int) -> tuple[list[Any], int]:
    offset += 1
    items: list[Any] = []
    while True:
        if offset >= len(data):
            raise BencodeError("unterminated list")
        if data[offset] == ord("e"):
            return items, offset + 1
        value, offset = _decode(data, offset, depth + 1)
        items.append(value)


def _decode_dict(
    data: bytes, offset: int, depth: int
) -> tuple[dict[bytes, Any], int]:
    offset += 1
    result: dict[bytes, Any] = {}
    while True:
        if offset >= len(data):
            raise BencodeError("unterminated dict")
        if data[offset] == ord("e"):
            return result, offset + 1
        key, offset = _decode_bytes(data, offset)
        value, offset = _decode(data, offset, depth + 1)
        _set_once(result, key, value)


def _set_once(result: dict[bytes, Any], key: bytes, value: Any) -> None:
    # Two values under one key: another reader could keep the other one.
    if key in result:
        raise BencodeError("repeated dictionary key")
    result[key] = value


@dataclass(frozen=True)
class DecodedTorrent:
    """A parsed `.torrent` file: its root dict and computed infohash."""

    root: dict[bytes, Any]
    info_hash: str
    info_hash_v2: str | None = None


def decode_torrent(data: bytes) -> DecodedTorrent:
    """Parse `.torrent` bytes, validating shape and computing the infohash.

    Requires a top-level dict with an `info` dict value. The infohash is
    the SHA-1 of `info`'s original byte span, not a re-encoding of the
    decoded value.
    """
    if not data.startswith(b"d"):
        raise BencodeError("torrent file is not a bencoded dict")

    offset = 1
    result: dict[bytes, Any] = {}
    info_span: tuple[int, int] | None = None
    while True:
        if offset >= len(data):
            raise BencodeError("unterminated dict")
        if data[offset] == ord("e"):
            offset += 1
            break
        key, offset = _decode_bytes(data, offset)
        value_start = offset
        value, offset = _decode(data, offset, 1)
        _set_once(result, key, value)
        if key == b"info":
            info_span = (value_start, offset)

    if offset != len(data):
        raise BencodeError("trailing data after top-level value")

    info = result.get(b"info")
    if not isinstance(info, dict) or info_span is None:
        raise BencodeError("torrent file has no 'info' dict")

    # The BitTorrent v1 info-hash is SHA-1 by protocol, not a security choice.
    # nosemgrep: insecure-hash-algorithm-sha1
    info_hash = hashlib.sha1(data[info_span[0] : info_span[1]]).hexdigest()
    # BEP 52: a v2 or hybrid torrent is also known by the SHA-256.
    info_hash_v2 = None
    if info.get(b"meta version") == 2:
        info_hash_v2 = hashlib.sha256(
            data[info_span[0] : info_span[1]]
        ).hexdigest()
    return DecodedTorrent(
        root=result, info_hash=info_hash, info_hash_v2=info_hash_v2
    )
