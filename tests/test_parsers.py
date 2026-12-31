"""Test the human-typed quantity parsers (`qbit_core.shared.parsers`).

These values reach destructive commands, so the tests focus on the
forms a shell user actually types and on every way a wrong reading
would be silent: unit families that differ by 4.8%, abbreviations that
belong to neither, calendar units with no fixed length, and the bare
number that could be read as both a fraction and a percentage.
"""

import re
from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from qbit_core.errors import InvalidInputError
from qbit_core.shared.parsers import (
    format_exact_duration,
    format_percentage,
    parse_duration,
    parse_duration_window,
    parse_percentage,
    parse_rate,
    parse_ratio,
    parse_size,
)

_NOW = datetime(2026, 1, 1, tzinfo=UTC)

# --- sizes ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0", 0),
        ("1024", 1024),
        ("512B", 512),
        ("1KiB", 1024),
        ("512KiB", 524_288),
        ("10GiB", 10_737_418_240),
        ("1.5TiB", 1_649_267_441_664),
        ("1PiB", 1024**5),
        ("1KB", 1000),
        ("500MB", 500_000_000),
        ("2GB", 2_000_000_000),
        ("1TB", 1_000_000_000_000),
        ("1PB", 1000**5),
    ],
)
def test_parse_size_accepts_both_unit_families(value: str, expected: int):
    assert parse_size(value) == expected


def test_binary_and_decimal_units_are_never_conflated() -> None:
    """The 4.8% gap between 500MB and 500MiB is invisible when read back
    from a summary, and destructive on a delete -- the suffix alone
    decides, never a default."""
    assert parse_size("500MB") == 500_000_000
    assert parse_size("500MiB") == 524_288_000
    assert parse_size("500MB") != parse_size("500MiB")


@pytest.mark.parametrize("value", ["500mib", "500MIB", "500MiB", "500mIb"])
def test_parse_size_suffix_is_case_insensitive(value: str) -> None:
    assert parse_size(value) == 524_288_000


def test_case_never_decides_the_unit_family() -> None:
    """Only the `i` separates binary from decimal; lowering the case of
    a decimal suffix must not turn it into a binary one."""
    assert parse_size("500mb") == parse_size("500MB")
    assert parse_size("500mib") == parse_size("500MiB")


@pytest.mark.parametrize("value", ["500M", "10G", "1T", "5K", "2P"])
def test_parse_size_rejects_ambiguous_abbreviations(value: str) -> None:
    with pytest.raises(InvalidInputError, match="Ambiguous size unit"):
        parse_size(value)


def test_ambiguous_abbreviation_error_names_both_alternatives() -> None:
    with pytest.raises(InvalidInputError) as error:
        parse_size("500M")

    message = str(error.value)
    assert "500MiB" in message
    assert "500MB" in message


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "MB",
        "500 MB",
        "1 024",
        "-5",
        "-1GiB",
        "abc",
        "5Gib?",
        "1,5GiB",
    ],
)
def test_parse_size_rejects_malformed_values(value: str) -> None:
    with pytest.raises(InvalidInputError):
        parse_size(value)


def test_parse_size_rejects_an_unknown_unit() -> None:
    with pytest.raises(InvalidInputError, match="Unknown size unit"):
        parse_size("10ZiB")


# --- durations --------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0s", 0),
        ("30s", 30),
        ("30m", 1_800),
        ("12h", 43_200),
        ("7d", 604_800),
        ("90d", 7_776_000),
        ("2w", 1_209_600),
        ("1.5h", 5_400),
        ("365d", 31_536_000),
    ],
)
def test_parse_duration_accepts_one_unit(value: str, expected: int) -> None:
    assert parse_duration(value) == expected


def test_parse_duration_suffix_is_case_insensitive() -> None:
    assert parse_duration("90D") == parse_duration("90d")


@pytest.mark.parametrize("value", ["1y", "2y", "1mo", "6months", "3mon"])
def test_parse_duration_rejects_calendar_units(value: str) -> None:
    """A month has no fixed length and a year has two plausible ones;
    `1y` would look precise while being an approximation."""
    with pytest.raises(InvalidInputError, match="Calendar unit"):
        parse_duration(value)


def test_calendar_unit_error_points_at_the_explicit_form() -> None:
    with pytest.raises(InvalidInputError) as error:
        parse_duration("1y")

    assert "365d" in str(error.value)


@pytest.mark.parametrize("value", ["1d12h", "1h30m", "90"])
def test_parse_duration_rejects_compound_and_unitless_values(
    value: str,
) -> None:
    with pytest.raises(InvalidInputError):
        parse_duration(value)


@pytest.mark.parametrize("value", ["", "  ", "-7d", "d", "7 d", "7x"])
def test_parse_duration_rejects_malformed_values(value: str) -> None:
    with pytest.raises(InvalidInputError):
        parse_duration(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("47d 7h", 4_086_000),
        ("47D 7H", 4_086_000),
        ("  1m 30s ", 90),
        ("1d 1s", 86_401),
        ("2d 23h 59m 59s", 259_199),
    ],
)
def test_parse_duration_accepts_the_several_unit_form(
    value: str, expected: int
) -> None:
    assert parse_duration(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "7h 47d",  # order
        "1d 1d",  # duplicate
        "1d 0h",  # zero component
        "0d 5h",
        "01d 5h",  # leading zero
        "-1d 5h",
        "1d -5h",
        "25h 1m",  # carry left over
        "1h 60m",
        "1m 90s",
        "1d  5h",  # two spaces
        "1d\t5h",
        "1d\n 5h",
        "1d, 5h",
        "1d 5 h",
        "1w 2d",  # weeks are never written
        "1.5d 1h",
        "1d 5x",
        "1y 2d",
        "1d 5",  # no unit
        "\u0661d 5h",  # non-ASCII digit
    ],
)
def test_parse_duration_accepts_nothing_wider_than_it_writes(
    value: str,
) -> None:
    with pytest.raises(InvalidInputError):
        parse_duration(value)


@pytest.mark.parametrize(
    "value",
    [
        "25h 1m",
        "7h 47d",
        "1w 2d",
        "1d 0h",
        "1d  5h",
        "1h 90m",
        "47 d 7 h",
        "1 000",
    ],
)
def test_a_refused_spaced_duration_names_a_form_that_works(
    value: str,
) -> None:
    """Removing the spaces would be refused too, so the error must not
    advise it."""
    with pytest.raises(InvalidInputError) as error:
        parse_duration(value)

    message = str(error.value)
    assert "remove the spaces" not in message
    assert "'47d 7h'" in message


def test_one_spaced_unit_is_still_told_to_drop_the_space() -> None:
    with pytest.raises(InvalidInputError, match="remove the spaces"):
        parse_duration("7 d")

    assert parse_duration("7d") == 604_800


def test_a_single_unit_integer_count_is_read_exactly() -> None:
    """A float would read this one second short."""
    assert parse_duration(f"{2**53 + 1}s") == 2**53 + 1


@pytest.mark.parametrize(
    "value",
    [
        "1" * 5000 + "s",
        "1d " + "1" * 5000 + "s",
        "1" * 4001 + "s",
        "9" * 4000 + "w",
    ],
    ids=["one_unit", "several_units", "just_over", "too_large_in_seconds"],
)
def test_parse_duration_refuses_an_oversized_number_as_input(
    value: str,
) -> None:
    with pytest.raises(InvalidInputError):
        parse_duration(value)


def test_leading_zeros_do_not_count_as_an_oversized_number() -> None:
    assert parse_duration("0" * 5000 + "7s") == 7


def test_the_longest_accepted_number_can_still_be_written_back() -> None:
    seconds = parse_duration("9" * 4000 + "s")

    assert parse_duration(format_exact_duration(seconds)) == seconds


@pytest.mark.parametrize(
    ("seconds", "written"),
    [
        (0, "0s"),
        (90, "1m 30s"),
        (129_600, "1d 12h"),
        (3_888_000, "45d"),
        (4_086_000, "47d 7h"),
        (90_061, "1d 1h 1m 1s"),
    ],
)
def test_format_exact_duration_keeps_every_component(
    seconds: int, written: str
) -> None:
    assert format_exact_duration(seconds) == written


@pytest.mark.parametrize(
    "seconds",
    [
        *range(0, 200),
        *range(0, 200_000, 997),
        86_400 * 3_000,
        86_400 * 47 + 1,
        2**53 + 1,
    ],
)
def test_what_is_written_reads_back_to_the_same_value(seconds: int) -> None:
    assert parse_duration(format_exact_duration(seconds)) == seconds


def test_format_exact_duration_refuses_a_negative_value() -> None:
    with pytest.raises(InvalidInputError):
        format_exact_duration(-1)


# --- percentages ------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0", 0.0),
        ("1", 1.0),
        ("0.95", 0.95),
        ("0%", 0.0),
        ("95%", 0.95),
        ("99.5%", 0.995),
        ("100%", 1.0),
    ],
)
def test_parse_percentage_accepts_both_forms(
    value: str, expected: float
) -> None:
    assert parse_percentage(value) == pytest.approx(expected)


def test_bare_one_is_full_progress_not_one_percent() -> None:
    """A bare number is already a fraction, so `1` is 100%."""
    assert parse_percentage("1") == 1.0
    assert parse_percentage("1%") == pytest.approx(0.01)


@pytest.mark.parametrize("value", ["95", "1.5", "-0.5", "2"])
def test_parse_percentage_rejects_ambiguous_bare_numbers(value: str) -> None:
    """`95` could be read as 95% or as 9500%; refusing it is what makes
    the two accepted forms unambiguous."""
    with pytest.raises(InvalidInputError, match="fraction range"):
        parse_percentage(value)


def test_out_of_range_bare_number_suggests_the_percent_form() -> None:
    with pytest.raises(InvalidInputError) as error:
        parse_percentage("95")

    assert "95%" in str(error.value)


@pytest.mark.parametrize("value", ["101%", "-1%", "-5%"])
def test_parse_percentage_rejects_out_of_range_percentages(
    value: str,
) -> None:
    with pytest.raises(InvalidInputError, match="out of range"):
        parse_percentage(value)


@pytest.mark.parametrize("value", ["", " ", "%", "abc%", "nan", "inf"])
def test_parse_percentage_rejects_malformed_values(value: str) -> None:
    with pytest.raises(InvalidInputError):
        parse_percentage(value)


# --- ratios -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0", 0.0), ("1", 1.0), ("2.5", 2.5), ("500", 500.0)],
)
def test_parse_ratio_accepts_any_finite_non_negative_value(
    value: str, expected: float
) -> None:
    assert parse_ratio(value) == pytest.approx(expected)


def test_parse_ratio_has_no_upper_bound() -> None:
    """A long-lived seed legitimately reaches a ratio in the hundreds."""
    assert parse_ratio("9999.5") == pytest.approx(9999.5)


@pytest.mark.parametrize("value", ["-1", "-0.5"])
def test_parse_ratio_rejects_negative_values(value: str) -> None:
    with pytest.raises(InvalidInputError, match="must not be negative"):
        parse_ratio(value)


@pytest.mark.parametrize("value", ["nan", "NaN", "inf", "-inf", "Infinity"])
def test_parse_ratio_rejects_non_finite_values(value: str) -> None:
    """`float()` accepts all of these, and every one would silently
    break a bounds comparison."""
    with pytest.raises(InvalidInputError, match="finite"):
        parse_ratio(value)


@pytest.mark.parametrize("value", ["", "   ", "abc", "1 5"])
def test_parse_ratio_rejects_malformed_values(value: str) -> None:
    with pytest.raises(InvalidInputError):
        parse_ratio(value)


# --- shared guarantees ------------------------------------------------------


@pytest.mark.parametrize(
    "parse",
    [
        lambda huge: parse_duration(f"{huge}.5d"),
        lambda huge: parse_duration(f"{huge * 20}d"),
        lambda huge: parse_size(f"{huge}TiB"),
        lambda huge: parse_rate(f"{huge}TiB"),
        lambda huge: parse_duration_window(f"{huge}d", None, now=_NOW),
        lambda huge: parse_duration_window(None, "800000d", now=_NOW),
    ],
    ids=["decimal", "integer", "size", "rate", "older", "within"],
)
def test_a_value_out_of_range_is_refused_as_input(
    parse: Callable[[str], object],
) -> None:
    """Both types: a surface that refuses bad input handles it, and one
    that tells the two apart can."""
    with pytest.raises(InvalidInputError) as error:
        parse("9" * 400)

    assert isinstance(error.value, OverflowError)


@pytest.mark.parametrize(
    "value", ["abc", "5x", "1y", "25h 1m", f"{'9' * 400}.5d"]
)
def test_a_refused_duration_shows_an_example_first(value: str) -> None:
    """A narrow surface cuts the message after one line."""
    with pytest.raises(InvalidInputError) as error:
        parse_duration(value)

    assert re.search(r"'\d+d'", str(error.value)[:45])


@pytest.mark.parametrize("decimals", [0, 1])
@pytest.mark.parametrize("missing", [10.0**-power for power in range(1, 17)])
def test_what_is_not_whole_never_reads_100(
    missing: float, decimals: int
) -> None:
    assert 1 - missing < 1
    assert not format_percentage(1 - missing, decimals).startswith("100")
    assert float(format_percentage(1, decimals).rstrip("%")) == 100


@pytest.mark.parametrize("hundredths", range(101))
def test_a_whole_percentage_is_written_as_it_is(hundredths: int) -> None:
    assert format_percentage(hundredths / 100) == f"{hundredths}%"
    assert format_percentage(hundredths / 100, 1) == f"{hundredths}.0%"


def test_every_parser_raises_the_same_local_input_error() -> None:
    """One exception type across the family, so a CLI boundary catches
    `InvalidInputError` once instead of per parser."""
    for parser in (parse_size, parse_duration, parse_percentage, parse_ratio):
        with pytest.raises(InvalidInputError):
            parser("definitely not a value")
