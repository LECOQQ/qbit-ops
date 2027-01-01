"""The alternative limits of one instance, turned on or off."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from qbit_ops.tui.canvas.chrome import LOST, Hint
from qbit_ops.tui.canvas.frame import spelled
from qbit_ops.tui.canvas.stage import Stage, reason
from qbit_ops.tui.state import ConnectionState, TuiController, TuiState

LIMITS_HINT = Hint("space", "Alternative Limits")


def unreachable(state: TuiState, name: str | None) -> str | None:
    """Why nothing can be asked of the instance, `None` when it answers."""
    if (
        state.connection is ConnectionState.CONNECTED
        and state.instance_stats is not None
    ):
        return None
    who = "The instance" if name is None else spelled(name)
    refused = state.connection in LOST and (
        state.connection is not ConnectionState.RECONNECTING
    )
    why = (
        f": {LOST[state.connection].lower()}"
        if refused
        else " is not answering"
    )
    return f"{who}{why}. Nothing was changed."


def switch_limits(
    stage: Stage,
    controller: TuiController,
    name: str | None,
    *,
    wanted: Callable[[], bool],
    say: Callable[[str, bool | None, bool], None],
) -> None:
    """Ask for the opposite of what the screen shows, and say what the
    instance answers: `say(text, mode, unsure)`, `mode` being the one read
    back. Without it, `text` says why, and `unsure` that the change may
    have been applied."""
    of_it = "" if name is None else f" for {spelled(name)}"
    why = unreachable(controller.state, name)
    if why is not None:
        say(why, None, False)
        return
    stats = controller.state.instance_stats
    assert stats is not None
    enabled = not stats.alternative_limits_enabled

    def done(read: bool | None, error: Exception | None) -> None:
        if error is not None:
            said = f"Alternative limits{of_it} not confirmed: {reason(error)}"
            say(said, None, True)
        elif read is not None:
            on = "on" if read else "off"
            say(f"Alternative limits are {on}{of_it}", read, False)
        stage.refresh()

    stage.run(
        partial(
            controller.mutations.switch_alternative_limits, enabled, wanted
        ),
        done,
    )
