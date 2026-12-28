"""The peers of one country, by the client software they run."""

from __future__ import annotations

from collections.abc import Sequence

from qbit_core.features.peers import PeerGroup
from qbit_core.shared.parsers import format_byte_rate
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import Frame, clipped
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.window import Window
from qbit_ops.tui.formatting import visible

#: The lines of the screen the list does not take.
_AROUND = 14


class PeersWindow(Window):
    """Follows the traffic as it is read, for as long as it stays open."""

    width = 70

    def __init__(self, stage: Stage, code: str, name: str) -> None:
        super().__init__(stage)
        self._code = code
        self._name = name
        self._first = 0
        self._more = False

    def _clients(self) -> tuple[PeerGroup, ...]:
        traffic = self.stage.state.peer_traffic
        for country in traffic.countries if traffic else ():
            if country.code == self._code:
                return country.clients
        return ()

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        self.title(frame, x, y, width, f"Peers in {self._name}")
        clients = self._clients()
        self._more = False
        if clients:
            end = self._draw_clients(frame, x + 2, y + 2, width - 4, clients)
        else:
            said = "No peer connected"
            if self.stage.state.peers_unread:
                said = "Peers could not be read"
            frame.write_centred(x, y + 2, width, said, frame.palette.faint)
            end = y + 4
        return self.buttons(
            frame, x + 2, end, width - 4, ("Done", self.stage.close)
        )

    def _draw_clients(
        self,
        frame: Frame,
        x: int,
        y: int,
        width: int,
        clients: Sequence[PeerGroup],
    ) -> int:
        palette, end = frame.palette, x + width
        peers = sum(group.peers for group in clients)
        frame.write_centred(
            x, y, width, f"{counted(peers)} connected", palette.faint
        )
        columns = (end - 40, end - 29, end - 15, end)
        frame.write(x, y + 2, "Client", palette.faint)
        for column, title in zip(
            columns, ("Peers", "Torrents", "Up", "Down"), strict=True
        ):
            frame.write_right(column, y + 2, title, palette.faint)
        shown = max(1, frame.height - _AROUND)
        self._more = len(clients) > shown
        self._first = max(0, min(self._first, len(clients) - shown))
        line = y + 3
        for group in clients[self._first : self._first + shown]:
            moving = group.upload_rate or group.download_rate
            ink = palette.text if moving else palette.soft
            name = visible(group.name) or "Unknown"
            frame.write(x, line, clipped(name, width - 47), ink)
            frame.write_right(columns[0], line, counted(group.peers), ink)
            frame.write_right(columns[1], line, counted(group.torrents), ink)
            for column, rate, ramp in (
                (columns[2], group.upload_rate, palette.upload),
                (columns[3], group.download_rate, palette.download),
            ):
                colour: Colour = ramp[1] if rate else palette.faint
                frame.write_right(column, line, format_byte_rate(rate), colour)
            line += 1
        if self._more:
            last = line - y - 3 + self._first
            said = f"{self._first + 1} to {last} of {len(clients)}"
            frame.write(x, line, said, palette.faint)
            line += 1
        return line + 1

    def hints(self) -> Sequence[Hint | None]:
        scroll = [Hint("↑↓", "Scroll")] if self._more else []
        return (*scroll, Hint("enter", "Done"))

    def press_key(self, key: str) -> bool:
        if key in ("up", "down"):
            self._first += 1 if key == "down" else -1
            return True
        return super().press_key(key)
