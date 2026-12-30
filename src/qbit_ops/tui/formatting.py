"""Text from the server, made safe to paint."""

from __future__ import annotations

from qbit_core.features.trackers import make_control_characters_visible


def visible(value: object, *, keep_layout: bool = False) -> str:
    """Text from the server, with its control characters spelled out so
    none reaches the terminal. Nothing else changes: this is the form for
    a `Text` object or a table cell, which no markup parser reads.
    `keep_layout` leaves the line breaks of a message qbit-ops composed."""
    return make_control_characters_visible(str(value), keep_layout=keep_layout)
