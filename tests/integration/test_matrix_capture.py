"""Capture authentic `captured-container` payload fixtures for one matrix entry.

Run via `make capture-qbit-fixtures QBIT_MATRIX_ID=<id>`; asserts the
capture is non-empty and security-clean so a bad capture fails loudly.
"""

from __future__ import annotations

from tests.compatibility._security_scan import scan_text
from tests.integration._capture import (
    capture_matrix_fixtures,
    capture_peer_list,
)
from tests.integration._harness import (
    start_peer_container,
    teardown_matrix_container,
)


def test_capture_matrix_fixtures_for_this_entry(qbit_container, seeded_corpus):
    result = capture_matrix_fixtures(qbit_container, seeded_corpus)

    assert result.written_files, "capture produced no fixture files"
    for path in result.written_files:
        text = path.read_text(encoding="utf-8")
        assert not scan_text(
            text
        ), f"{path} failed the post-write security re-scan"


def test_capture_the_peer_list_of_this_entry(qbit_container):
    peer, address = start_peer_container(qbit_container)
    try:
        path = capture_peer_list(qbit_container, peer, target_address=address)
    finally:
        teardown_matrix_container(peer)

    assert not scan_text(
        path.read_text(encoding="utf-8")
    ), f"{path} failed the post-write security re-scan"
