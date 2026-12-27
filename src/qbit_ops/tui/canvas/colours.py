"""Mix colours, and pace what fades in."""

from __future__ import annotations

type Colour = tuple[int, int, int]
#: A colour at three strengths: at rest, normal, bright.
type Ramp = tuple[Colour, Colour, Colour]


def mix(start: Colour, end: Colour, part: float) -> Colour:
    return (
        round(start[0] + (end[0] - start[0]) * part),
        round(start[1] + (end[1] - start[1]) * part),
        round(start[2] + (end[2] - start[2]) * part),
    )


def along(ramp: Ramp, part: float) -> Colour:
    """The colour at `part` of the way from rest (0) to bright (1)."""
    if part < 0.625:
        return mix(ramp[0], ramp[1], max(0.0, part) * 1.6)
    return mix(ramp[1], ramp[2], min(1.0, (part - 0.625) / 0.375))


def across(
    colours: tuple[Colour, Colour, Colour, Colour], part: float
) -> Colour:
    """The two halves of the name side by side: sending, then receiving."""
    if part < 0.5:
        return mix(colours[0], colours[1], 2 * part)
    return mix(colours[2], colours[3], 2 * part - 1)


def eased(part: float) -> float:
    """`part` of a movement that starts and ends gently, within 0 to 1."""
    part = min(1.0, max(0.0, part))
    return part * part * (3 - 2 * part)


def stepped(part: float, steps: int = 8) -> float:
    """`eased`, in few enough steps that most images change nothing."""
    return round(steps * eased(part)) / steps


def contrast(ink: Colour, paper: Colour) -> float:
    """The WCAG contrast ratio of two colours."""
    dark, light = sorted((_luminance(ink), _luminance(paper)))
    return (light + 0.05) / (dark + 0.05)


def _luminance(colour: Colour) -> float:
    total = 0.0
    for weight, value in zip((0.2126, 0.7152, 0.0722), colour, strict=True):
        part = value / 255
        total += weight * (
            part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4
        )
    return total
