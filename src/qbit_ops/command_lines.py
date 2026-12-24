"""The `qbit-ops` command line that carries out a suggested next step.

Outside `cli/` because the TUI shows it too, where it has no gesture.
"""

from qbit_core.features.explain import NextAction, NextStep

__all__ = ["cli_command"]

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
}


def cli_command(step: NextStep) -> str:
    """Return the command line that carries out `step`."""
    return _COMMANDS[step.action].format(target=step.target)
