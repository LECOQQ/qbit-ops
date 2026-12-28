"""The `qbit-ops` command line that carries out a suggested next step.

Outside `cli/` because the TUI shows it too, where it has no gesture.
"""

import re
import shlex

from qbit_core.features.explain import NextAction, NextStep
from qbit_ops.config import selected_instance

__all__ = ["cli_command", "instance_words", "on_selected_instance"]

# A tracker host comes from a third party: a host name or an IPv6 address,
# with its port, is all a command ever carries.
_HOST = re.compile(
    r"(?:\w[\w.-]*|[0-9a-f]*:[0-9a-f]*:[0-9a-f:.]*)(?::\d{1,5})?",
    re.IGNORECASE,
)
_ON_A_HOST = frozenset(
    {
        NextAction.TRACKER_STATUS,
        NextAction.INSPECT_TRACKER,
        NextAction.LIST_UNREGISTERED,
    }
)

_COMMANDS: dict[NextAction, str] = {
    NextAction.INSPECT_TORRENT: "qbit-ops torrents inspect --hash {target}",
    NextAction.REANNOUNCE_TORRENT: (
        "qbit-ops torrents reannounce --hash {target} --dry-run"
    ),
    NextAction.TRACKER_STATUS: "qbit-ops trackers status --tracker {target}",
    NextAction.INSPECT_TRACKER: "qbit-ops trackers inspect --tracker {target}",
    NextAction.DIAGNOSE: "qbit-ops doctor",
    NextAction.START_TORRENT: (
        "qbit-ops torrents start --hash {target} --dry-run"
    ),
    NextAction.LIST_ACTIVE: "qbit-ops torrents list --active",
    NextAction.PREVIEW_REMOVAL: (
        "qbit-ops torrents delete --hash {target} --dry-run"
    ),
    NextAction.LIST_UNREGISTERED: (
        "qbit-ops torrents list --tracker {target} --unregistered"
    ),
}


def instance_words(name: str | None) -> list[str]:
    """The words that make a command read the instance `name`."""
    return [] if name is None else ["--instance", name]


def on_selected_instance(command: str) -> str:
    """`command`, reading the instance this one was asked to read."""
    words = instance_words(selected_instance())
    return " ".join([command, *map(shlex.quote, words)])


def cli_command(step: NextStep) -> str | None:
    """Return the command line that carries out `step`.

    The target is quoted for the shell. `None` when the step is about a
    tracker whose target does not look like a host, or is the `unknown`
    label, which names none.
    """
    target = step.target or ""
    if step.action in _ON_A_HOST and (
        target == "unknown" or not _HOST.fullmatch(target)
    ):
        return None
    return _COMMANDS[step.action].format(target=shlex.quote(target))
