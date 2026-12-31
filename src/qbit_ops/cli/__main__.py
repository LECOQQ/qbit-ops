"""The `qbit-ops` command, also `python -m qbit_ops.cli`."""

import sys


def main() -> None:
    try:
        # Imported here: loading the commands takes long enough for a Ctrl-C.
        from qbit_ops.cli.app import app

        app()
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
