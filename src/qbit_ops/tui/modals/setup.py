"""`SetupScreen` -- the connection form: first run, refused login, `ctrl+o`.

Collects and renders only. Validating, testing and writing all happen
through `qbit_core.features.connection_setup`, the same path
`qbit-ops init` uses, so the two façades cannot diverge on the file mode
or on the precedence warning.

See `qbit_ops.tui.modals`'s module docstring for the `self.app` typing
note.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, cast

from textual.app import ComposeResult
from textual.widgets import Button, Input, Static

from qbit_core.features.connection_setup import DEFAULT_HOST, DEFAULT_USERNAME
from qbit_ops.tui.formatting import shown
from qbit_ops.tui.modals.base import KeyHint, QbitModal

if TYPE_CHECKING:
    from qbit_ops.tui.app import QbitOpsTuiApp

_SAVE_LABEL = "Test and save"
_CONFIRM_LABEL = "Save anyway"


class SetupScreen(QbitModal):
    """Ask for the host, then a user and password or an API key.

    Deliberately has no escape binding of its own: on first run the
    dashboard behind it has nothing to show, so leaving is an explicit
    Quit rather than a dismissal that lands nowhere.
    """

    MODAL_TITLE = "Connection setup"
    MODAL_WIDTH = "medium"
    MODAL_KEYS = (
        KeyHint(("tab",), "Move"),
        KeyHint(("enter",), "Save"),
    )
    DIALOG_ID = "setup-dialog"

    def modal_keys(self) -> tuple[KeyHint, ...]:
        """`esc` only where it does something.

        On first run the form is the whole application: dismissing it
        would leave a TUI with no instance to talk to, so
        `action_dismiss_overlay` refuses, and announcing the key would
        name a no-op. Reopened from a running TUI, there is a dashboard
        behind it and cancelling is the expected way out.
        """
        app = cast("QbitOpsTuiApp", self.app)
        if app.needs_setup:
            return self.MODAL_KEYS
        return (*self.MODAL_KEYS, KeyHint(("escape",), "Cancel"))

    def __init__(
        self,
        *,
        host: str | None = None,
        username: str | None = None,
        note: str = "",
    ) -> None:
        """`host` and `username`, when given, are the active
        configuration: the cursor then starts on the password (on the API
        key when the configuration has no user), neither ever prefilled.
        `note` is a line of ours shown under the fields until the first
        message replaces it."""
        super().__init__()
        self._confirming = False
        self._prefilled = host is not None
        self._host = DEFAULT_HOST if host is None else host
        self._username = DEFAULT_USERNAME if username is None else username
        self._note = note

    def compose_dialog(self) -> ComposeResult:
        yield Static(
            "qbit-ops needs a qBittorrent instance to talk to.",
            classes="setup-label",
        )
        yield Static("Host", classes="setup-label")
        yield Input(value=self._host, id="setup-host")
        yield Static("User", classes="setup-label")
        yield Input(value=self._username, id="setup-user")
        yield Static("Password", classes="setup-label")
        yield Input(password=True, id="setup-password")
        yield Static(
            "API key (qBittorrent 5.2+, instead of user and password)",
            classes="setup-label",
        )
        yield Input(password=True, id="setup-api-key")
        yield Static(self._note, id="setup-status")
        yield Button(_SAVE_LABEL, id="setup-save")
        yield Button("Quit", id="setup-quit")

    def on_mount(self) -> None:
        if not self._prefilled or not self._host:
            field = "#setup-host"
        elif self._username:
            field = "#setup-password"
        else:
            field = "#setup-api-key"
        self.query_one(field, Input).focus()

    @property
    def confirming(self) -> bool:
        """Whether the next press means "save despite what I was told"."""
        return self._confirming

    def show_message(self, message: str) -> None:
        """Report a local validation failure; the form stays as it is."""
        self._confirming = False
        self.query_one("#setup-status", Static).update(shown(message))
        self.query_one("#setup-save", Button).label = _SAVE_LABEL

    def request_confirmation(self, reasons: Sequence[str]) -> None:
        """Report what stands in the way and offer to write regardless."""
        self._confirming = True
        self.query_one("#setup-status", Static).update(
            "\n".join(shown(reason) for reason in reasons)
        )
        save = self.query_one("#setup-save", Button)
        save.label = _CONFIRM_LABEL
        save.focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "setup-quit":
            self.app.exit()
            return
        if event.button.id == "setup-save":
            self.submit(force=self._confirming)

    def submit(self, *, force: bool = False) -> None:
        """Test the fields, then save. Only the button offered after a
        failed test passes `force`; `enter` in a field always tests."""
        app = cast("QbitOpsTuiApp", self.app)
        app.submit_setup(
            host=self.query_one("#setup-host", Input).value,
            username=self.query_one("#setup-user", Input).value,
            password=self.query_one("#setup-password", Input).value,
            api_key=self.query_one("#setup-api-key", Input).value,
            force=force,
        )
