"""The alternative limits of one instance, turned on or off."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from qbit_ops.tui.canvas.chrome import LOST, Hint
from qbit_ops.tui.canvas.stage import Stage, reason
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import ConnectionState, TuiController

LIMITS_HINT = Hint("space", "Alternative Limits")


def switch_limits(
    stage: Stage,
    controller: TuiController,
    name: str | None,
    *,
    wanted: Callable[[], bool],
    say: Callable[[str, bool], None],
) -> None:
    """Ask for the opposite of what the screen shows, and say what the
    instance answers: `say(text, good)`."""
    of_it = "" if name is None else f" for {visible(name)}"
    who = "The instance" if name is None else visible(name)
    state = controller.state
    stats = state.instance_stats
    if state.connection is not ConnectionState.CONNECTED or stats is None:
        refused = state.connection in LOST and (
            state.connection is not ConnectionState.RECONNECTING
        )
        why = (
            f": {LOST[state.connection].lower()}"
            if refused
            else " is not answering"
        )
        say(f"{who}{why}. Nothing was changed.", False)
        return
    enabled = not stats.alternative_limits_enabled

    def done(read: bool | None, error: Exception | None) -> None:
        if error is not None:
            said = f"Alternative limits{of_it} not confirmed: {reason(error)}"
            say(said, False)
        elif read is not None:
            on = "on" if read else "off"
            say(f"Alternative limits are {on}{of_it}", True)
        stage.refresh()

    stage.run(
        partial(controller.switch_alternative_limits, enabled, wanted), done
    )
