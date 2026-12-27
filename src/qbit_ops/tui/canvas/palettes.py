"""The seven themes: in each, one hue sends and another receives."""

from __future__ import annotations

from dataclasses import dataclass

from qbit_ops.tui.canvas.colours import Colour, Ramp, mix


@dataclass(frozen=True)
class Palette:
    """`text`, `soft` and `faint` make the hierarchy; colour only tells
    sending, receiving, and what needs someone."""

    name: str
    background: Colour
    panel: Colour
    hover: Colour
    cursor: Colour
    line: Colour
    text: Colour
    soft: Colour
    faint: Colour
    night: Colour
    land: Colour
    peer: Colour
    sea: Colour
    rim: Colour
    upload: Ramp
    download: Ramp
    warning: Colour
    error: Colour
    ok: Colour

    @property
    def brand(self) -> tuple[Colour, Colour, Colour, Colour]:
        """The colours of the name, from its first letter to its last."""
        return (
            self.upload[1],
            self.upload[2],
            self.download[2],
            self.download[1],
        )

    @property
    def rule(self) -> Colour:
        """The lines above and below a page."""
        return mix(self.background, self.line, 0.75)

    @property
    def border(self) -> Colour:
        return mix(self.line, self.faint, 0.55)

    @property
    def is_light(self) -> bool:
        return sum(self.background) > 380


_PALETTES = (
    Palette(
        name="Midnight",
        background=(14, 19, 27),
        panel=(23, 28, 38),
        hover=(56, 64, 78),
        cursor=(35, 41, 52),
        line=(46, 51, 60),
        text=(240, 236, 228),
        soft=(173, 180, 193),
        faint=(142, 149, 161),
        night=(24, 29, 38),
        land=(81, 88, 101),
        peer=(183, 190, 202),
        sea=(45, 50, 59),
        rim=(126, 135, 150),
        upload=((100, 61, 23), (238, 185, 123), (249, 230, 191)),
        download=((10, 77, 112), (131, 196, 234), (213, 240, 254)),
        warning=(224, 207, 124),
        error=(243, 140, 141),
        ok=(145, 206, 166),
    ),
    Palette(
        name="Dusk",
        background=(24, 17, 25),
        panel=(35, 26, 36),
        hover=(73, 60, 75),
        cursor=(48, 38, 49),
        line=(57, 49, 58),
        text=(243, 235, 229),
        soft=(188, 177, 190),
        faint=(157, 146, 158),
        night=(35, 27, 36),
        land=(95, 83, 97),
        peer=(196, 186, 198),
        sea=(56, 48, 57),
        rim=(142, 129, 144),
        upload=((112, 51, 37), (252, 160, 124), (255, 225, 206)),
        download=((76, 62, 110), (187, 178, 234), (233, 233, 254)),
        warning=(224, 207, 124),
        error=(243, 140, 141),
        ok=(145, 206, 166),
    ),
    Palette(
        name="Aurora",
        background=(9, 20, 19),
        panel=(16, 30, 29),
        hover=(48, 67, 65),
        cursor=(29, 43, 42),
        line=(40, 52, 51),
        text=(231, 239, 233),
        soft=(166, 182, 181),
        faint=(136, 151, 150),
        night=(19, 30, 29),
        land=(75, 92, 91),
        peer=(179, 193, 192),
        sea=(39, 51, 50),
        rim=(119, 139, 137),
        upload=((30, 84, 46), (137, 229, 177), (190, 246, 227)),
        download=((82, 57, 114), (190, 170, 237), (235, 232, 253)),
        warning=(224, 207, 124),
        error=(243, 140, 141),
        ok=(145, 206, 166),
    ),
    Palette(
        name="Catppuccin",
        background=(30, 30, 46),
        panel=(38, 38, 55),
        hover=(88, 91, 112),
        cursor=(58, 59, 80),
        line=(69, 71, 90),
        text=(205, 214, 244),
        soft=(200, 201, 225),
        faint=(166, 167, 190),
        night=(41, 41, 57),
        land=(85, 85, 109),
        peer=(187, 188, 209),
        sea=(62, 63, 80),
        rim=(131, 131, 159),
        upload=((108, 65, 40), (250, 179, 135), (245, 224, 220)),
        download=((54, 75, 126), (137, 180, 250), (180, 190, 254)),
        warning=(249, 226, 175),
        error=(243, 139, 168),
        ok=(166, 227, 161),
    ),
    Palette(
        name="Ember",
        background=(20, 16, 12),
        panel=(30, 25, 20),
        hover=(67, 60, 53),
        cursor=(43, 37, 32),
        line=(52, 47, 43),
        text=(243, 235, 229),
        soft=(181, 175, 169),
        faint=(151, 145, 139),
        night=(30, 26, 22),
        land=(93, 87, 81),
        peer=(194, 189, 183),
        sea=(51, 46, 42),
        rim=(140, 133, 125),
        upload=((106, 57, 17), (242, 173, 108), (254, 228, 188)),
        download=((35, 75, 107), (146, 193, 227), (216, 239, 253)),
        warning=(224, 207, 124),
        error=(243, 140, 141),
        ok=(145, 206, 166),
    ),
    Palette(
        name="Graphite",
        background=(16, 15, 14),
        panel=(26, 25, 23),
        hover=(61, 60, 57),
        cursor=(38, 37, 35),
        line=(48, 47, 45),
        text=(241, 236, 228),
        soft=(176, 175, 173),
        faint=(145, 144, 142),
        night=(26, 25, 24),
        land=(89, 88, 86),
        peer=(191, 189, 187),
        sea=(47, 46, 44),
        rim=(135, 134, 131),
        upload=((89, 67, 39), (227, 198, 151), (240, 232, 204)),
        download=((52, 74, 95), (160, 187, 211), (222, 238, 249)),
        warning=(224, 207, 124),
        error=(243, 140, 141),
        ok=(145, 206, 166),
    ),
    Palette(
        name="Paper",
        background=(249, 245, 238),
        panel=(242, 236, 227),
        hover=(224, 216, 204),
        cursor=(229, 221, 209),
        line=(209, 201, 191),
        text=(39, 34, 29),
        soft=(89, 81, 72),
        faint=(112, 106, 97),
        night=(227, 221, 213),
        land=(154, 145, 133),
        peer=(92, 84, 73),
        sea=(214, 208, 201),
        rim=(135, 127, 115),
        upload=((230, 195, 162), (160, 79, 24), (125, 52, 20)),
        download=((175, 208, 228), (47, 104, 150), (28, 68, 110)),
        warning=(120, 97, 7),
        error=(179, 45, 55),
        ok=(47, 115, 70),
    ),
)

PALETTES: dict[str, Palette] = {palette.name: palette for palette in _PALETTES}

DEFAULT_PALETTE = "Midnight"
