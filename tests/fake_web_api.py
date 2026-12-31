"""A WebUI on 127.0.0.1 that answers a page where it is told to."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from tests.support import make_torrent

BODY_MARKER = "UNMISTAKABLE-BODY-OF-A-PROXY-PAGE"


class FakeWebApi:
    """A path in `broken`, or every path once `down`, answers 200 with a page,
    as a proxy or a captive portal does.

    `failing` gives what the next requests to a path get, one after the
    other: an HTTP status, or 0 for a connection closed with no answer. A
    307 sets the same cookie each time, and sends to the path `leads` gives,
    or back to the same one."""

    # A function is given the parameters of the request, whichever way sent.
    ANSWERS: dict[str, object] = {
        "auth/login": "Ok.",
        "app/version": "v5.0.0",
        "app/webapiVersion": "2.11.0",
        "transfer/info": {"dl_info_speed": 0, "up_info_speed": 0},
        "sync/maindata": {
            "rid": 1,
            "full_update": True,
            "torrents": {make_torrent()["hash"]: make_torrent()},
        },
        "torrents/info": [make_torrent()],
        "torrents/trackers": [],
        "torrents/categories": {},
        "torrents/tags": [],
    }

    def __init__(self) -> None:
        self.answers = dict(self.ANSWERS)
        self.broken: set[str] = set()
        self.failing: dict[str, list[int]] = {}
        self.leads: dict[str, str] = {}
        self.down = False
        self.asked: list[str] = []
        web = self

        class _Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                form = self.rfile.read(size).decode(errors="replace")
                url = urlsplit(self.path)
                path = url.path.removeprefix("/api/v2/")
                body = web.answers.get(path, "")
                if callable(body):
                    body = body(dict(parse_qsl(form or url.query)))
                text = body if isinstance(body, str) else json.dumps(body)
                if web.down or path in web.broken:
                    text = f"<html>{BODY_MARKER}</html>"
                web.asked.append(path)
                status = (
                    web.failing[path].pop(0) if web.failing.get(path) else 200
                )
                if not status:
                    self.close_connection = True
                    return
                data = text.encode() if status == 200 else b""
                self.send_response(status)
                if status == 307:
                    to = web.leads.get(path, path)
                    self.send_header("Location", f"/api/v2/{to}")
                    self.send_header("Set-Cookie", "front=1; Path=/")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

            do_GET = do_POST = do_HEAD = _answer

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.host = f"http://127.0.0.1:{self.server.server_port}"


@contextmanager
def fake_web_api() -> Iterator[FakeWebApi]:
    web = FakeWebApi()
    threading.Thread(target=web.server.serve_forever, daemon=True).start()
    try:
        yield web
    finally:
        web.server.shutdown()
        web.server.server_close()
