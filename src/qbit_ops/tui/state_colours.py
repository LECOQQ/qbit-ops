"""Health and state colours, by meaning.

ANSI names, not hex: a `Text` style and a markup tag render them through
the terminal's own palette. The stale state is not here: it is
`$warning`, in the stylesheet and in markup. Apart from `theme.py`, which
re-exports them, so that `tui.state` can use them without `textual`.
"""

from typing import Final

HEALTHY: Final = "green"
CAUTION: Final = "yellow"
FAILURE: Final = "red"
ACTIVE: Final = "cyan"
UNCLASSIFIED: Final = "magenta"
