"""The TUI drawn cell by cell, behind `qbit-ops tui --canvas`.

Only `app.py` and `screen.py` import Textual: pages and windows draw into
a `Frame` and take keys as plain names, so they are tested without a
terminal.
"""
