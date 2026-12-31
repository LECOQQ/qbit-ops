"""The `qbit-ops` command, also `python -m qbit_ops.cli`."""

import os
import re
import sys


def _first_word() -> str:
    """The word after `qbit-ops`, empty while a Tab may still complete it."""
    if len(sys.argv) > 1:
        return sys.argv[1]
    # The line a Tab completes, as the scripts of Typer pass it.
    line = os.environ.get("_TYPER_COMPLETE_ARGS", "")
    line = line or os.environ.get("COMP_WORDS", "")
    command = re.match(r"\S+\s+(\w\S*)\s", line)
    return command[1] if command else ""


def main() -> None:
    try:
        # Imported here: loading the commands takes long enough for a Ctrl-C.
        from qbit_ops.cli.app import reduced_to

        reduced_to(_first_word())()
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
