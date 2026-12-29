"""The peers of one country, a line each, the fastest first."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from math import floor

from qbit_core.features.peers import ConnectedPeer, PeerTraffic
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.chrome import LOST, Hint
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import Frame, clipped
from qbit_ops.tui.canvas.pages.overview_data import FOUND_BY, rate_words
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.strokes import figure
from qbit_ops.tui.canvas.window import Window
from qbit_ops.tui.formatting import visible

#: Lines of peers on a screen 36 lines high; two more lines show one more.
_ROWS = 14
_PAGE = 10
_STEPS = {"up": -1, "down": 1, "pageup": -_PAGE, "pagedown": _PAGE}


class PeersWindow(Window):
    """Follows the traffic as it is read, for as long as it stays open."""

    width = 100

    def __init__(
        self,
        stage: Stage,
        code: str,
        name: str,
        traffic: Callable[[], PeerTraffic | None],
    ) -> None:
        super().__init__(stage)
        self._code = code
        self._name = name
        #: The peers last read, those of every instance on screen.
        self._traffic = traffic
        self._top = 0
        #: The last line the list can start on, as drawn: 0 when all fit.
        self._last = 0

    def _peers(self) -> tuple[ConnectedPeer, ...]:
        traffic = self._traffic()
        for country in traffic.countries if traffic else ():
            if country.code == self._code:
                return country.connected
        return ()

    def _lacking(self) -> bool:
        """Whether the peers of one of the instances on screen are missing
        from the list."""
        return together.shown(self.stage) and any(
            member.state.peer_traffic is None or member.state.connection in LOST
            for member in together.members(self.stage)
        )

    def _unread(self) -> bool:
        return self._traffic() is None and any(
            member.state.peers_unread for member in together.members(self.stage)
        )

    def _torrent_names(self, wanted: set[str]) -> dict[str, str]:
        """The names of the torrents `wanted`, each named by
        `together.key`, read on the instance which has it."""
        by_instance: dict[str, set[str]] = {}
        for name in wanted:
            instance, torrent_hash = together.split(name)
            by_instance.setdefault(instance, set()).add(torrent_hash)
        return {
            together.key(member.name, torrent.hash): torrent.name
            for member in together.members(self.stage)
            if (hashes := by_instance.get(member.name))
            for torrent in member.controller.library
            if torrent.hash in hashes
        }

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        self.title(frame, x, y, width, f"Peers in {self._name}")
        peers = self._peers()
        self._last = 0
        if peers:
            end = self._draw_peers(frame, x, y, width, peers)
        else:
            said = "No peer connected"
            if self._unread():
                said = "Peers could not be read"
            elif self._lacking():
                said = "Not all instances were read"
            frame.write_centred(x, y + 2, width, said, frame.palette.faint)
            end = y + 4
        return self.buttons(
            frame, x + 2, end, width - 4, ("Done", self.stage.close)
        )

    def _draw_peers(
        self,
        frame: Frame,
        x: int,
        y: int,
        width: int,
        peers: Sequence[ConnectedPeer],
    ) -> int:
        palette = frame.palette
        left, right = x + 4, x + width - 4
        has_end = left + 53
        said = f"{counted(len(peers))} connected"
        if self._lacking():
            said += ", not all instances read"
        frame.write_centred(x, y + 1, width, said, palette.faint)
        for column, title in (
            (left, "Client"),
            (left + 15, "Torrent"),
            (has_end - 3, "Has"),
            (left + 58, "Found By"),
            (right - 5, "Speed"),
        ):
            frame.write(column, y + 3, title, palette.faint)

        rows = min(len(peers), _ROWS + max(0, frame.height - 36) // 2)
        self._last = len(peers) - rows
        # The line asked for is kept while the list is shorter than it.
        first = min(self._top, self._last)
        shown = peers[first : first + rows]
        names = self._torrent_names({peer.torrent_hash for peer in shown})
        for line, peer in enumerate(shown, start=y + 4):
            rate = max(peer.upload_rate, peer.download_rate)
            ink = palette.text if rate else palette.soft
            faded = palette.soft if rate else palette.faint
            client = visible(peer.client) or "Unknown"
            frame.write(left, line, clipped(client, 14), ink)
            name = visible(names.get(peer.torrent_hash, "unknown"))
            frame.write(left + 15, line, clipped(name, 33), faded)
            has = "?"
            if peer.progress is not None:
                has = f"{floor(peer.progress * 100)}%"
            frame.write_right(has_end, line, has, faded)
            frame.write(left + 58, line, FOUND_BY[peer.source], faded)
            if rate:
                down = peer.download_rate > peer.upload_rate
                ramp = palette.download if down else palette.upload
                frame.write(right - 9, line, "↓" if down else "↑", ramp[1])
                figure(frame, right, line, rate_words(rate), ramp[1])

        end = y + 4 + rows
        if self._last:
            said = (
                f"{counted(first + 1)} to "
                f"{counted(first + rows)} of {counted(len(peers))}"
            )
            frame.write(left, end + 1, said, palette.faint)
        return end

    def hints(self) -> Sequence[Hint | None]:
        scroll = [Hint("↑↓", "Scroll")] if self._last else []
        return (*scroll, Hint("enter", "Done"))

    def press_key(self, key: str) -> bool:
        if key in _STEPS:
            # Several keys may be read between two images: each one counts.
            if self._last:
                first = min(self._top, self._last) + _STEPS[key]
                self._top = max(0, min(first, self._last))
            return True
        return super().press_key(key)
