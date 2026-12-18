"""System-clipboard copy for the TUI, beside OSC 52.

Textual's ``App.copy_to_clipboard`` speaks OSC 52, which some
terminals silently ignore -- the app cannot tell whether anything
landed. A local system clipboard command (``pbcopy`` on macOS,
``wl-copy``/``xclip`` on Linux) reports success through its exit
code, so a zero exit is a copy the app may honestly confirm. Over
SSH there is no local clipboard to reach that way -- the command
would write to the remote host's clipboard, if it has one -- so
OSC 52 stays the only route and its result stays unconfirmed.

The choice itself is a pure function of what it decides on (the
platform, whether the session runs over SSH, which commands exist),
so tests cover every path without touching a real clipboard.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Collection, Mapping

# Every command this module may ever run, by bare name. The hash is
# fed on stdin, never as an argument, and no shell is involved.
_KNOWN_COMMANDS = ("pbcopy", "wl-copy", "xclip")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def choose_system_clipboard_commands(
    platform: str,
    *,
    over_ssh: bool,
    available_commands: Collection[str],
) -> tuple[tuple[str, ...], ...]:
    """The system clipboard commands to try, in order, for a session.

    Empty over SSH (OSC 52 is the only way back to the local
    clipboard) and on platforms with no known command. Linux tries
    Wayland's ``wl-copy`` before X11's ``xclip``; a command that
    exists but cannot reach its display server fails, and the next
    one gets its turn.
    """
    if over_ssh:
        return ()
    if platform == "darwin":
        candidates = (("pbcopy",),)
    elif platform.startswith("linux"):
        candidates = (
            ("wl-copy",),
            ("xclip", "-selection", "clipboard"),
        )
    else:
        return ()
    return tuple(
        command for command in candidates if command[0] in available_commands
    )


def copy_to_system_clipboard(
    text: str,
    *,
    platform: str = sys.platform,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    runner: Runner = subprocess.run,
) -> bool:
    """Copy ``text`` through the system clipboard; True if confirmed.

    Confirmed means a clipboard command ran and exited zero. No
    command, an SSH session, a missing display server, or a timeout
    all return False, leaving the caller to say the copy could not
    be confirmed instead of claiming success.
    """
    env = os.environ if environ is None else environ
    over_ssh = bool(env.get("SSH_CONNECTION") or env.get("SSH_TTY"))
    available = {name for name in _KNOWN_COMMANDS if which(name)}
    commands = choose_system_clipboard_commands(
        platform, over_ssh=over_ssh, available_commands=available
    )
    for command in commands:
        try:
            # DEVNULL, not capture: xclip leaves a child serving
            # the selection, and that child inherits stdout/stderr,
            # so pipes would stay open and the copy would hang
            # until the timeout instead of confirming at once.
            result = runner(
                command,
                input=text,
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return True
    return False
