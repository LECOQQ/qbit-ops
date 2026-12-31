"""A made-up library for the tests of the canvas."""

from __future__ import annotations

import re
from typing import Any

from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.state import TuiController
from tests.support import FakeQbitClient, make_torrent

HOST = "https://seedbox.example"

#: Bytes per second sent and received, by country.
TRAFFIC = {
    "us": (900_000, 0),
    "fr": (600_000, 0),
    "nl": (100_000, 2_000_000),
    "jp": (50_000, 0),
}


def torrent(number: int, **fields: Any) -> dict[str, Any]:
    return make_torrent(
        hash=f"{number:040x}", name=f"example-{number}.iso", **fields
    )


def library_client(**fields: Any) -> FakeQbitClient:
    """Two downloads on their way, one stalled, and some seeds."""
    settings = {
        "download_speed": 2_000_000,
        "upload_speed": 1_650_000,
        "all_time_downloaded": 10**12,
        "all_time_uploaded": 3 * 10**12,
        "global_ratio": "3.00",
        "free_space": 10**12,
        "torrents": [
            torrent(1, state="downloading", progress=0.9, dlspeed=1_000_000),
            torrent(2, state="downloading", progress=0.5, dlspeed=1_000_000),
            torrent(3, state="stalledDL", progress=0.2),
            torrent(4, state="uploading", upspeed=1_650_000, num_leechs=9),
            torrent(5, state="stalledUP"),
        ],
    }
    client = FakeQbitClient(**{**settings, **fields})
    client.peers_by_hash[f"{4:040x}"] = [
        {"country_code": code, "up_speed": up, "dl_speed": down}
        for code, (up, down) in TRAFFIC.items()
    ]
    return client


def shell_on(client: Any, *, read: bool = True, **fields: Any) -> Shell:
    """A shell, one refresh done, its first seconds gone by."""
    controller = TuiController(client_factory=lambda: client, host=HOST)
    shell = Shell(controller, **fields)
    if read:
        read_again(shell)
    wait(shell, 6)
    return shell


def read_again(shell: Shell) -> None:
    controller = shell.stage.controller
    controller.refresh()
    controller.apply_peer_traffic(controller.collect_peer_traffic())


def wait(shell: Shell, seconds: float) -> None:
    for _ in range(round(seconds / 0.05)):
        shell.advance(shell.stage.now + 0.05)


def screen(shell: Shell, width: int = 120, height: int = 36) -> str:
    return shell.draw(width, height).text()


def moved(shown: str, name: str) -> list[str]:
    """The figures of a line of the traffic of Statistics, without its
    balance."""
    line = next(line for line in shown.split("\n") if f"│  {name} " in line)
    said = line.split(name)[1].split("│")[0].replace("━", " ")
    return re.split(r" {2,}", said.strip())


def figures(shown: str) -> dict[str, str]:
    """The figures of the library in Statistics, each by the name under it."""
    lines = shown.split("\n")
    names = next(n for n, line in enumerate(lines) if "Median Seeding" in line)
    middle = lines[names].index("Median Seeding")
    left = lines[names].rindex("│", 0, middle) + 1
    right = lines[names].index("│", middle)
    above, under = (
        [
            (found.start() + found.end(), found.group())
            for found in re.finditer(r"[^ ]+(?: [^ ]+)*", row[left:right])
        ]
        for row in lines[names - 1 : names + 1]
    )
    return {
        name: min(above, key=lambda one: abs(one[0] - middle))[1]
        for middle, name in under
    }
