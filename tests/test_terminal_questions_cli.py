"""A question and a message fold between words on a terminal."""

import io
import re

import pytest
from rich.cells import cell_len

from qbit_ops.cli import rendering

_SGR = re.compile(r"\x1b\[[0-9;]*m")
_QUESTION = (
    "Replace the passkey of 12 torrent(s) on tracker.example? An incorrect "
    "passkey takes over [the announce] URL. This cannot be undone."
)
_LONG_WORD = "https://tracker.example/" + "segment-" * 15 + "announce?"


def _screen(
    monkeypatch: pytest.MonkeyPatch, *, width: int, terminal: bool
) -> io.StringIO:
    """Put stderr on a screen of this width, and give what it receives."""
    buffer = io.StringIO()
    monkeypatch.setattr(
        rendering,
        "err_console",
        rendering._SafeConsole(
            file=buffer,
            stderr=True,
            soft_wrap=True,
            force_terminal=terminal,
            color_system="standard",
            no_color=False,
            width=width,
        ),
    )
    return buffer


def _asked(
    monkeypatch: pytest.MonkeyPatch,
    ask: str,
    question: str,
    *,
    width: int,
    terminal: bool = True,
) -> str:
    buffer = _screen(monkeypatch, width=width, terminal=terminal)
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    monkeypatch.setattr("getpass.getpass", lambda *_, **__: "n")
    if ask == "confirm":
        assert rendering.confirm(question) is False
    elif ask == "line":
        rendering.prompt_line(question, default="http://localhost:8080")
    else:
        rendering.prompt_secret(question)
    return _SGR.sub("", buffer.getvalue())


_SUFFIXES = {
    "confirm": " [y/n] (n): ",
    "line": " (http://localhost:8080): ",
    "secret": ": ",
}


@pytest.mark.parametrize("ask", sorted(_SUFFIXES))
@pytest.mark.parametrize("width", [40, 72, 100])
@pytest.mark.parametrize(
    "question", [_QUESTION, f"Remove {_LONG_WORD} now"], ids=["words", "url"]
)
def test_a_question_folds_between_words(
    monkeypatch: pytest.MonkeyPatch, ask: str, width: int, question: str
) -> None:
    shown = _asked(monkeypatch, ask, question, width=width)

    whole = question + _SUFFIXES[ask]
    lines = shown.split("\n")
    assert max(cell_len(line.rstrip()) for line in lines) <= width
    assert not any(line.startswith(" ") for line in lines)
    # Nothing is lost, and the input follows the last line.
    assert "".join(shown.split()) == "".join(whole.split())
    assert shown.endswith((":", ": "))
    for word in whole.split():
        if cell_len(word) <= width:
            assert any(word in line.split() for line in lines), word


# Around 40 columns, "(n):" is the first thing that no longer fits.
@pytest.mark.parametrize("width", range(36, 46))
def test_the_choices_of_a_question_stay_together(
    monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    shown = _asked(monkeypatch, "confirm", "a" * 29 + "?", width=width)

    assert "[y/n] (n):" in shown.split("\n")[-1]


def test_a_question_into_a_pipe_stays_on_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shown = _asked(monkeypatch, "confirm", _QUESTION, width=40, terminal=False)

    assert shown == f"{_QUESTION} [y/n] (n): "


_MESSAGE = (
    "No file of the chosen torrents was found here: set the path map to the "
    "folder this machine reads them in, then run the command again."
)
_SAY = {
    "error": (rendering.print_error, "✗ ERROR"),
    "warning": (rendering.print_warning, "⚠"),
}


def _said(
    monkeypatch: pytest.MonkeyPatch,
    say: str,
    message: str,
    *,
    width: int,
    terminal: bool = True,
) -> str:
    buffer = _screen(monkeypatch, width=width, terminal=terminal)
    _SAY[say][0](message)
    return _SGR.sub("", buffer.getvalue())


# A path: an error message masks the path of a tracker address.
_LONG_PATH = "/data/torrents/" + "segment-" * 15 + "end"


@pytest.mark.parametrize("say", sorted(_SAY))
@pytest.mark.parametrize("width", [40, 72, 100])
@pytest.mark.parametrize(
    "message",
    [_MESSAGE, f"Not read: {_LONG_PATH} today"],
    ids=["words", "path"],
)
def test_a_message_breaks_between_words(
    monkeypatch: pytest.MonkeyPatch, say: str, width: int, message: str
) -> None:
    shown = _said(monkeypatch, say, message, width=width)

    lines = shown.splitlines()
    assert len(lines) > 1
    # Nothing is lost and no word is cut in two.
    assert " ".join(shown.split()) == f"{_SAY[say][1]} {message}"
    # Only a word wider than the screen goes past it, alone on its line.
    for line in lines:
        assert cell_len(line.rstrip()) <= width or len(line.split()) == 1


@pytest.mark.parametrize("say", sorted(_SAY))
@pytest.mark.parametrize("width", [20, 40, 60])
@pytest.mark.parametrize(
    "command",
    [
        "`qbit-ops --instance box undo --list`",
        "'qbit-ops torrents list --all'",
    ],
    ids=["backticks", "apostrophes"],
)
def test_a_quoted_command_is_never_broken(
    monkeypatch: pytest.MonkeyPatch, say: str, width: int, command: str
) -> None:
    message = f"Part of the change was applied. Run {command}, then try again."

    shown = _said(monkeypatch, say, message, width=width)

    # On one line, so that it can be copied as it is.
    assert command in shown
    assert " ".join(shown.split()) == f"{_SAY[say][1]} {message}"
    for line in shown.splitlines():
        alone = line.strip().rstrip(",") == command
        assert cell_len(line.rstrip()) <= width or alone


def test_an_apostrophe_inside_a_word_opens_no_quote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    message = "You don't need it if the library's own copies aren't linked."

    shown = _said(monkeypatch, "warning", message, width=20)

    assert all(cell_len(line.rstrip()) <= 20 for line in shown.splitlines())


@pytest.mark.parametrize("say", sorted(_SAY))
def test_a_message_into_a_pipe_stays_on_one_line(
    monkeypatch: pytest.MonkeyPatch, say: str
) -> None:
    shown = _said(monkeypatch, say, _MESSAGE, width=40, terminal=False)

    assert shown == f"{_SAY[say][1]} {_MESSAGE}\n"
