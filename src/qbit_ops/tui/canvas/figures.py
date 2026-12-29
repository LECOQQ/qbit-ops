"""Numbers as the canvas writes them: short, and at a constant width."""

from __future__ import annotations

from qbit_core.shared.parsers import format_byte_rate

_KIB = 1024
_MIB = 1024 * 1024

#: Between thousands: it never breaks a number over two lines.
_NO_BREAK_SPACE = "\u00a0"


def counted(number: int) -> str:
    return f"{number:,}".replace(",", _NO_BREAK_SPACE)


def ratio(value: float | None) -> str:
    return "unknown" if value is None else f"{value:.2f}"


def short_rate(rate: float) -> str:
    """A rate in at most four characters, the second being implied:
    `38K`, `940K`, `5.1M`, `120M`. Empty when nothing moves."""
    if rate < 1:
        return ""
    if rate < 999.5 * _KIB:
        return f"{max(1, round(rate / _KIB))}K"
    if rate < 9.95 * _MIB:
        return f"{rate / _MIB:.1f}M"
    return f"{rate / _MIB:.0f}M"


def rounded(text: str) -> str:
    """The same measure, without decimals from a hundred up: `864 KiB`."""
    number, space, unit = text.partition(" ")
    if number.replace(".", "", 1).isdecimal() and float(number) >= 99.95:
        number = f"{float(number):.0f}"
    return f"{number}{space}{unit}"


def whole_rate(rate: int) -> str:
    """A rate limit, a round one written whole: `1 MiB/s`."""
    return format_byte_rate(rate).replace(".0 ", " ")


def time_left(seconds: float) -> str:
    if seconds < 59.5:
        return f"{seconds:.0f} s"
    if seconds < 99.5 * 60:
        return f"{seconds / 60:.0f} min"
    if seconds < 48 * 3600:
        return f"{seconds / 3600:.0f} h"
    return days(seconds)


def short_time_left(seconds: float) -> str:
    """The same in at most six cells, for a column."""
    if seconds < 48 * 3600:
        return time_left(seconds)
    number = round(seconds / 86400)
    if number < 1000:
        return f"{number} d"
    years = number // 365
    return f"{years} y" if years < 100 else "> 99 y"


def days(seconds: float) -> str:
    number = round(seconds / 86400)
    return f"{number} day" if number == 1 else f"{counted(number)} days"


def plural(number: int, singular: str, several: str | None = None) -> str:
    """`3 torrents`, `1 torrent`."""
    word = singular if number == 1 else several or f"{singular}s"
    return f"{counted(number)} {word}"
