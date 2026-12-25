"""A question folds between words at the width of the terminal."""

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


def _asked(
    monkeypatch: pytest.MonkeyPatch,
    ask: str,
    question: str,
    *,
    width: int,
    terminal: bool = True,
) -> str:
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
