"""Run the canvas in the terminal of this process, on the made-up library."""

from __future__ import annotations

import sys

from qbit_ops.tui.canvas.app import CanvasApp
from tests.canvas_library import HOST, library_client


def main() -> None:
    client = library_client()
    app = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.2
    )
    app.run()
    app.close_history()
    sys.exit(app.return_code)


if __name__ == "__main__":
    main()
