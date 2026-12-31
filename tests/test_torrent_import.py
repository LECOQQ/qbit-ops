"""Test `.torrent` import: bencode decoding, discovery, planning, apply."""

import hashlib
import os
import threading
import tracemalloc
import zipfile
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi

from qbit_core.features.torrent_import import (
    IMPORT_BATCH_SIZE,
    MAX_SERVER_TEXT_LENGTH,
    MAX_ZIP_ENTRIES,
    MAX_ZIP_PATH_DEPTH,
    NOT_SENT_MESSAGE,
    TorrentImportError,
    apply_torrent_import,
    classify_torrent_import,
    parse_add_sources,
    plan_torrent_import,
    read_torrent_import,
)
from qbit_core.shared.bencode import BencodeError, decode, decode_torrent
from tests.integration._bencode import bencode


def _build_torrent(name: str, *, announce: str | None = None) -> bytes:
    payload = (f"synthetic payload for {name}".encode() * 64)[:16384]
    info = {
        "name": name,
        "piece length": 16384,
        "pieces": hashlib.sha1(payload, usedforsecurity=False).digest(),
        "length": len(payload),
    }
    torrent: dict[str, Any] = {"info": info, "creation date": 0}
    if announce is not None:
        torrent["announce"] = announce
    return bencode(torrent)


def _info_hash(torrent_bytes: bytes) -> str:
    return decode_torrent(torrent_bytes).info_hash


class _FakeImportClient:
    """Minimal client fake for `qbit_core`-level import tests.

    `add_error_for` maps an infohash to an exception raised only when a
    batch containing that hash is added, letting tests build mixed
    success/failure batches deterministically.
    """

    def __init__(
        self,
        *,
        existing_hashes: list[str] | None = None,
        add_error_for: dict[str, Exception] | None = None,
        answers: list[Any] | None = None,
    ) -> None:
        self._existing = [{"hash": h} for h in (existing_hashes or [])]
        self._add_error_for = add_error_for or {}
        self._answers = list(answers or [])
        self.add_calls: list[dict[str, Any]] = []

    def torrents_info(self) -> list[dict[str, Any]]:
        return self._existing

    def torrents_add(self, **kwargs: Any) -> Any:
        self.add_calls.append(kwargs)
        batch_files: list[bytes] = kwargs["torrent_files"]
        for data in batch_files:
            info_hash = _info_hash(data)
            if info_hash in self._add_error_for:
                raise self._add_error_for[info_hash]
        answer = self._answers.pop(0) if self._answers else "Ok."
        if isinstance(answer, Exception):
            raise answer
        return answer


# --- bencode decoding ----------------------------------------------------


def test_decode_round_trips_encoder_output() -> None:
    value = {"a": 1, "b": [1, 2, b"raw"], "c": {"d": "e"}}
    assert decode(bencode(value)) == {
        b"a": 1,
        b"b": [1, 2, b"raw"],
        b"c": {b"d": b"e"},
    }


def test_decode_rejects_trailing_data() -> None:
    with pytest.raises(BencodeError):
        decode(bencode(1) + b"garbage")


@pytest.mark.parametrize(
    "data",
    [b"", b"x", b"i1", b"3:ab", b"d3:abe", b"l3:abc"],
)
def test_decode_rejects_malformed_input(data: bytes) -> None:
    with pytest.raises(BencodeError):
        decode(data)


@pytest.mark.parametrize(
    "data",
    [
        b"i1_0e",
        b"i 1e",
        b"i1 e",
        b"i-0e",
        b"i-03e",
        b"i03e",
        b"i+5e",
        b"i--5e",
        b"i1.5e",
        b"i0x10e",
        b"i\xd9\xa1e",
        b"i-e",
        b"ie",
    ],
)
def test_decode_rejects_malformed_integer(data: bytes) -> None:
    with pytest.raises(BencodeError, match="malformed integer"):
        decode(data)


@pytest.mark.parametrize(
    ("data", "offset"),
    [
        (b"iUNMISTAKABLE-BYTESe", 0),
        (b"li" + b"1" * 5000 + b"ee", 1),
        (b"l9UNMISTAKABLE-BYTES:xe", 1),
        (b"d9UNMISTAKABLE-BYTES:xe", 1),
        (b"l" + b"1" * 5000 + b":xe", 1),
        (b"d" + b"1" * 5000 + b":xe", 1),
    ],
    ids=[
        "integer",
        "integer too long",
        "length",
        "key length",
        "length too long",
        "key length too long",
    ],
)
def test_a_decode_error_gives_the_position_and_no_byte_read(
    data: bytes, offset: int
) -> None:
    for read in (decode, decode_torrent):
        if read is decode_torrent and not data.startswith(b"d"):
            continue
        with pytest.raises(BencodeError) as caught:
            read(data)

        message = str(caught.value)
        assert f"at offset {offset}" in message
        assert "UNMISTAKABLE" not in message
        assert "11111" not in message


def test_plan_import_quotes_no_byte_of_a_mislabelled_file(
    tmp_path: Path,
) -> None:
    url = b"http://t.example/0123UNMISTAKABLE-KEY/announce"
    path = tmp_path / "short.torrent"
    # The declared length stops early, so the rest reads as the next key.
    path.write_bytes(b"d8:announce17:" + url + b"4:infodee")

    plan = plan_torrent_import(_FakeImportClient(), path)

    [issue] = plan.invalid_entries
    assert "UNMISTAKABLE" not in issue.message
    assert "at offset" in issue.message


@pytest.mark.parametrize(
    ("data", "expected"),
    [(b"i0e", 0), (b"i7e", 7), (b"i-5e", -5), (b"i1200e", 1200)],
)
def test_decode_accepts_spec_integers(data: bytes, expected: int) -> None:
    assert decode(data) == expected


@pytest.mark.parametrize(
    "data",
    [b"d1:ai1e1:ai2ee", b"ld1:ai1e1:ai2eee", b"d1:ad1:bi1e1:bi2eee"],
    ids=["top level", "inside a list", "inside a dict"],
)
def test_decode_rejects_a_repeated_key(data: bytes) -> None:
    with pytest.raises(BencodeError):
        decode(data)


@pytest.mark.parametrize(
    "data",
    [
        b"d4:infod1:ai1ee4:infod1:ai2eee",
        b"d4:infod6:lengthi1e6:lengthi2eee",
    ],
    ids=["two info dicts", "key repeated in info"],
)
def test_decode_torrent_rejects_a_repeated_key(data: bytes) -> None:
    with pytest.raises(BencodeError):
        decode_torrent(data)


def test_plan_import_refuses_a_torrent_with_a_repeated_key(
    tmp_path: Path,
) -> None:
    path = tmp_path / "twice.torrent"
    path.write_bytes(b"d4:infod4:name1:a4:name1:bee")

    plan = plan_torrent_import(_FakeImportClient(), path)

    assert not plan.ready
    assert [issue.source_name for issue in plan.invalid_entries] == [
        "twice.torrent"
    ]


def test_decode_torrent_computes_infohash_from_raw_info_span() -> None:
    torrent_bytes = _build_torrent("sample")
    decoded = decode_torrent(torrent_bytes)
    info = decode(torrent_bytes)[b"info"]
    assert decoded.info_hash == hashlib.sha1(bencode(info)).hexdigest()


def test_decode_torrent_rejects_missing_info_dict() -> None:
    with pytest.raises(BencodeError):
        decode_torrent(bencode({"announce": "http://example/announce"}))


def test_decode_torrent_rejects_non_dict_root() -> None:
    with pytest.raises(BencodeError):
        decode_torrent(bencode([1, 2, 3]))


def test_decode_torrent_rejects_deeply_nested_input_as_bencode_error() -> None:
    hostile = b"d4:infod1:x" + b"l" * 2000 + b"e" * 2000 + b"ee"
    with pytest.raises(BencodeError):
        decode_torrent(hostile)


# --- single file source ---------------------------------------------------


def test_plan_import_valid_file(tmp_path: Path) -> None:
    torrent_bytes = _build_torrent("t1")
    path = tmp_path / "t1.torrent"
    path.write_bytes(torrent_bytes)

    plan = plan_torrent_import(_FakeImportClient(), path)

    assert plan.discovered == 1
    assert len(plan.ready) == 1
    assert plan.ready[0].info_hash == _info_hash(torrent_bytes)
    assert not plan.invalid_entries


def test_plan_import_invalid_file(tmp_path: Path) -> None:
    path = tmp_path / "broken.torrent"
    path.write_bytes(b"not bencode")

    plan = plan_torrent_import(_FakeImportClient(), path)

    assert plan.discovered == 1
    assert not plan.ready
    assert len(plan.invalid_entries) == 1


def test_plan_import_rejects_non_torrent_file(tmp_path: Path) -> None:
    path = tmp_path / "readme.txt"
    path.write_text("hello")

    with pytest.raises(TorrentImportError):
        plan_torrent_import(_FakeImportClient(), path)


def test_plan_import_rejects_missing_source(tmp_path: Path) -> None:
    with pytest.raises(TorrentImportError):
        plan_torrent_import(_FakeImportClient(), tmp_path / "missing.torrent")


# --- directory source -------------------------------------------------


def test_plan_import_directory_with_multiple_torrents(tmp_path: Path) -> None:
    for name in ("b", "a", "c"):
        (tmp_path / f"{name}.torrent").write_bytes(_build_torrent(name))

    plan = plan_torrent_import(_FakeImportClient(), tmp_path)

    assert plan.discovered == 3
    assert len(plan.ready) == 3


def test_plan_import_directory_with_one_hostile_torrent_does_not_abort(
    tmp_path: Path,
) -> None:
    (tmp_path / "good.torrent").write_bytes(_build_torrent("good"))
    hostile = b"d4:infod1:x" + b"l" * 2000 + b"e" * 2000 + b"ee"
    (tmp_path / "hostile.torrent").write_bytes(hostile)

    plan = plan_torrent_import(_FakeImportClient(), tmp_path)

    assert plan.discovered == 2
    assert len(plan.ready) == 1
    assert len(plan.invalid_entries) == 1
    assert plan.invalid_entries[0].source_name == "hostile.torrent"


def test_plan_import_directory_ignores_non_torrent_files(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.torrent").write_bytes(_build_torrent("a"))
    (tmp_path / "notes.txt").write_text("not a torrent")

    plan = plan_torrent_import(_FakeImportClient(), tmp_path)

    assert plan.discovered == 1


def test_plan_import_directory_recursive_disabled_ignores_subdirs(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.torrent").write_bytes(_build_torrent("a"))
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "b.torrent").write_bytes(_build_torrent("b"))

    plan = plan_torrent_import(_FakeImportClient(), tmp_path, recursive=False)

    assert plan.discovered == 1


def test_plan_import_directory_recursive_enabled_descends(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.torrent").write_bytes(_build_torrent("a"))
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "b.torrent").write_bytes(_build_torrent("b"))

    plan = plan_torrent_import(_FakeImportClient(), tmp_path, recursive=True)

    assert plan.discovered == 2


def test_plan_import_directory_order_is_deterministic(tmp_path: Path) -> None:
    for name in ("z", "y", "x"):
        (tmp_path / f"{name}.torrent").write_bytes(_build_torrent(name))

    first = plan_torrent_import(_FakeImportClient(), tmp_path)
    second = plan_torrent_import(_FakeImportClient(), tmp_path)

    names = [c.source_name for c in first.candidates]
    assert names == sorted(names)
    assert [c.source_name for c in second.candidates] == names


# --- zip source ---------------------------------------------------------


def _write_zip(
    path: Path, members: dict[str, bytes], **zip_kwargs: Any
) -> None:
    with zipfile.ZipFile(path, "w", **zip_kwargs) as archive:
        for name, data in members.items():
            archive.writestr(name, data)


def test_plan_import_valid_zip(tmp_path: Path) -> None:
    zip_path = tmp_path / "archive.zip"
    _write_zip(
        zip_path,
        {"a.torrent": _build_torrent("a"), "b.torrent": _build_torrent("b")},
    )

    plan = plan_torrent_import(_FakeImportClient(), zip_path)

    assert plan.discovered == 2
    assert len(plan.ready) == 2


def test_plan_import_zip_with_subdirectories(tmp_path: Path) -> None:
    zip_path = tmp_path / "archive.zip"
    _write_zip(
        zip_path,
        {
            "dir/a.torrent": _build_torrent("a"),
            "dir/sub/b.torrent": _build_torrent("b"),
        },
    )

    plan = plan_torrent_import(_FakeImportClient(), zip_path)

    assert plan.discovered == 2
    assert [c.source_name for c in plan.candidates] == [
        "dir/a.torrent",
        "dir/sub/b.torrent",
    ]


def test_plan_import_empty_zip(tmp_path: Path) -> None:
    zip_path = tmp_path / "empty.zip"
    _write_zip(zip_path, {})

    plan = plan_torrent_import(_FakeImportClient(), zip_path)

    assert plan.discovered == 0
    assert not plan.ready


def test_plan_import_zip_with_invalid_entries(tmp_path: Path) -> None:
    zip_path = tmp_path / "archive.zip"
    _write_zip(
        zip_path,
        {"good.torrent": _build_torrent("good"), "bad.torrent": b"garbage"},
    )

    plan = plan_torrent_import(_FakeImportClient(), zip_path)

    assert plan.discovered == 2
    assert len(plan.ready) == 1
    assert len(plan.invalid_entries) == 1


def test_plan_import_zip_rejects_path_traversal(tmp_path: Path) -> None:
    zip_path = tmp_path / "evil.zip"
    _write_zip(zip_path, {"../escape.torrent": _build_torrent("escape")})

    with pytest.raises(TorrentImportError):
        plan_torrent_import(_FakeImportClient(), zip_path)


def _set_zip_encryption_bit(zip_path: Path) -> None:
    """Flip the general-purpose encryption bit on a single-entry zip.

    `zipfile` always overwrites `ZipInfo.flag_bits` on write, so the
    only way to produce an "encrypted" archive without a real
    encryption backend is to patch both header copies after the fact.
    """
    data = bytearray(zip_path.read_bytes())
    local_offset = data.find(b"PK\x03\x04") + 6
    central_offset = data.find(b"PK\x01\x02") + 8
    data[local_offset] |= 0x1
    data[central_offset] |= 0x1
    zip_path.write_bytes(bytes(data))


def test_plan_import_zip_rejects_encrypted_archive(tmp_path: Path) -> None:
    zip_path = tmp_path / "encrypted.zip"
    _write_zip(zip_path, {"a.torrent": _build_torrent("a")})
    _set_zip_encryption_bit(zip_path)

    with pytest.raises(TorrentImportError):
        plan_torrent_import(_FakeImportClient(), zip_path)


def test_plan_import_zip_rejects_symlink_member(tmp_path: Path) -> None:
    zip_path = tmp_path / "link.zip"
    link = zipfile.ZipInfo("link.torrent")
    link.create_system = 3  # unix: the mode bits below are meaningful
    link.external_attr = 0o120777 << 16  # S_IFLNK
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr(link, "/etc/passwd")

    with pytest.raises(TorrentImportError, match="symlink"):
        plan_torrent_import(_FakeImportClient(), zip_path)


def test_plan_import_zip_rejects_path_deeper_than_the_limit(
    tmp_path: Path,
) -> None:
    zip_path = tmp_path / "deep.zip"
    name = "/".join(["d"] * (MAX_ZIP_PATH_DEPTH + 1)) + "/a.torrent"
    _write_zip(zip_path, {name: _build_torrent("a")})

    with pytest.raises(TorrentImportError, match="deeper"):
        plan_torrent_import(_FakeImportClient(), zip_path)


def test_plan_import_zip_rejects_archive_exceeding_entry_limit(
    tmp_path: Path,
) -> None:
    zip_path = tmp_path / "huge.zip"
    members = {f"{i}.torrent": b"x" for i in range(MAX_ZIP_ENTRIES + 1)}
    _write_zip(zip_path, members)

    with pytest.raises(TorrentImportError):
        plan_torrent_import(_FakeImportClient(), zip_path)


# --- duplicate / existing classification --------------------------------


def test_plan_import_detects_exact_duplicate_in_source(tmp_path: Path) -> None:
    data = _build_torrent("dup")
    (tmp_path / "first.torrent").write_bytes(data)
    (tmp_path / "second.torrent").write_bytes(data)

    plan = plan_torrent_import(_FakeImportClient(), tmp_path)

    assert len(plan.ready) == 1
    assert len(plan.duplicate_hashes) == 1


def test_plan_import_detects_existing_torrent(tmp_path: Path) -> None:
    data = _build_torrent("already-present")
    path = tmp_path / "t.torrent"
    path.write_bytes(data)
    info_hash = _info_hash(data)

    plan = plan_torrent_import(
        _FakeImportClient(existing_hashes=[info_hash.upper()]), path
    )

    assert not plan.ready
    assert plan.existing_hashes == (info_hash,)


# --- reading alone, and giving up ------------------------------------------


class _Stop(Exception):
    pass


def test_a_folder_listing_stops_before_the_folder_is_read_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.torrent").write_bytes(_build_torrent("a"))
    (tmp_path / "notes.txt").write_text("not a torrent")
    looked: list[str] = []
    real = Path.is_file

    def is_file(path: Path) -> bool:
        looked.append(path.name)
        return real(path)

    monkeypatch.setattr(Path, "is_file", is_file)

    def stop() -> None:
        raise _Stop

    with pytest.raises(_Stop):
        read_torrent_import(tmp_path, between_files=stop)
    assert looked == []

    read_torrent_import(tmp_path)
    assert looked == ["a.torrent"]


# A folder is asked at its three names first, then at each file.
@pytest.mark.parametrize(("packed", "stop_at"), [("folder", 5), ("zip", 2)])
def test_a_reading_stops_at_the_file_it_is_told_to(
    tmp_path: Path,
    packed: str,
    stop_at: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = ["a.torrent", "b.torrent", "c.torrent"]
    source = tmp_path
    if packed == "zip":
        source = tmp_path / "batch.zip"
        with zipfile.ZipFile(source, "w") as archive:
            for name in names:
                archive.writestr(name, _build_torrent(name))
    else:
        for name in names:
            (tmp_path / name).write_bytes(_build_torrent(name))
    asked: list[None] = []
    decoded: list[bytes] = []
    monkeypatch.setattr(
        "qbit_core.features.torrent_import.decode_torrent", decoded.append
    )

    def stop_at_the_second_file() -> None:
        asked.append(None)
        if len(asked) == stop_at:
            raise _Stop

    with pytest.raises(_Stop):
        read_torrent_import(source, between_files=stop_at_the_second_file)

    assert (len(asked), decoded) == (stop_at, [])


def test_what_was_read_is_compared_with_the_client_later(
    tmp_path: Path,
) -> None:
    data = _build_torrent("later")
    path = tmp_path / "t.torrent"
    path.write_bytes(data)
    read = read_torrent_import(path)
    path.unlink()

    plan = classify_torrent_import(
        _FakeImportClient(existing_hashes=[_info_hash(data)]), read
    )

    assert plan.existing_hashes == (_info_hash(data),)
    assert (plan.discovered, plan.ready) == (1, ())


def test_an_archive_of_an_unknown_version_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "batch.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("a.torrent", _build_torrent("a"))
    data = bytearray(source.read_bytes())
    # The version needed to read the member, in the central directory.
    data[data.index(b"PK\x01\x02") + 6] = 0xFF
    source.write_bytes(data)

    with pytest.raises(TorrentImportError):
        read_torrent_import(source)


@pytest.mark.parametrize("given", ["folder", "file"])
def test_an_oversized_file_is_not_read_whole(
    tmp_path: Path, given: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "qbit_core.features.torrent_import.MAX_TORRENT_FILE_SIZE", 1024
    )
    path = tmp_path / "big.torrent"
    with path.open("wb") as handle:
        handle.truncate(8 * 1024 * 1024)

    tracemalloc.start()
    try:
        read = read_torrent_import(tmp_path if given == "folder" else path)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert [e.source_name for e in read.invalid_entries] == ["big.torrent"]
    assert peak < 1024 * 1024


@pytest.mark.parametrize(
    ("compression", "at"),
    [(zipfile.ZIP_DEFLATED, 0), (zipfile.ZIP_LZMA, 4)],
    ids=["deflate", "lzma"],
)
def test_a_damaged_member_is_named_and_the_others_are_read(
    tmp_path: Path, compression: int, at: int
) -> None:
    source = tmp_path / "batch.zip"
    names = ["a.torrent", "b.torrent", "c.torrent"]
    with zipfile.ZipFile(source, "w", compression=compression) as archive:
        for name in names:
            archive.writestr(name, _build_torrent(name))
        header = archive.getinfo("b.torrent").header_offset
    data = bytearray(source.read_bytes())
    # A byte neither compression can start from.
    data[header + 30 + len("b.torrent") + at] = 0xFF
    source.write_bytes(data)

    read = read_torrent_import(source)

    assert [c.source_name for c in read.candidates] == [names[0], names[2]]
    assert [e.source_name for e in read.invalid_entries] == [names[1]]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes")
@pytest.mark.parametrize(
    ("name", "kind"),
    [("pipe.zip", "pipe"), ("pipe.torrent", "pipe"), ("device.zip", "device")],
)
def test_a_pipe_or_a_device_is_refused_before_it_is_opened(
    tmp_path: Path, name: str, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / name
    if kind == "pipe":
        os.mkfifo(source)
    else:
        # Nothing comes out of this one, should it be read all the same.
        source.symlink_to("/dev/null")
    opened: list[object] = []
    real = zipfile.ZipFile

    def open_archive(file: Path) -> zipfile.ZipFile:
        opened.append(file)
        return real(file)

    monkeypatch.setattr(zipfile, "ZipFile", open_archive)
    raised: list[Exception] = []

    def read() -> None:
        try:
            read_torrent_import(source)
        except Exception as error:
            raised.append(error)

    reading = threading.Thread(target=read, daemon=True)
    reading.start()
    reading.join(2)
    blocked = reading.is_alive()
    if blocked:
        # A writer that comes and goes lets the reader out.
        os.close(os.open(source, os.O_WRONLY | os.O_NONBLOCK))
        reading.join(2)

    assert (blocked, opened) == (False, [])
    assert [type(error) for error in raised] == [TorrentImportError]


def test_no_batch_starts_once_the_add_is_no_longer_wanted(
    tmp_path: Path,
) -> None:
    for number in range(IMPORT_BATCH_SIZE * 2 + 1):
        (tmp_path / f"{number:02}.torrent").write_bytes(
            _build_torrent(str(number))
        )
    client = _FakeImportClient()
    plan = plan_torrent_import(client, tmp_path)

    result = apply_torrent_import(
        client, plan, still_wanted=lambda: not client.add_calls
    )

    assert len(client.add_calls) == 1
    assert len(result.imported_hashes) == IMPORT_BATCH_SIZE
    assert [failure.message for failure in result.failed] == [
        NOT_SENT_MESSAGE
    ] * (IMPORT_BATCH_SIZE + 1)


# --- apply ----------------------------------------------------------------


def test_apply_import_sends_ready_candidates_paused_by_default(
    tmp_path: Path,
) -> None:
    path = tmp_path / "t.torrent"
    path.write_bytes(_build_torrent("t"))
    client = _FakeImportClient()
    plan = plan_torrent_import(client, path)

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == tuple(c.info_hash for c in plan.ready)
    assert not result.failed
    assert client.add_calls[0]["is_stopped"] is True


def test_apply_import_start_flag_adds_unpaused(tmp_path: Path) -> None:
    path = tmp_path / "t.torrent"
    path.write_bytes(_build_torrent("t"))
    client = _FakeImportClient()
    plan = plan_torrent_import(client, path)

    apply_torrent_import(client, plan, paused=False)

    assert client.add_calls[0]["is_stopped"] is False


def test_apply_import_forwards_save_path_category_and_tags(
    tmp_path: Path,
) -> None:
    path = tmp_path / "t.torrent"
    path.write_bytes(_build_torrent("t"))
    client = _FakeImportClient()
    plan = plan_torrent_import(client, path)

    apply_torrent_import(
        client,
        plan,
        save_path="/downloads",
        category="movies",
        tags=["imported"],
    )

    call = client.add_calls[0]
    assert call["save_path"] == "/downloads"
    assert call["category"] == "movies"
    assert call["tags"] == ["imported"]


def test_apply_import_records_api_failure_without_raising(
    tmp_path: Path,
) -> None:
    data = _build_torrent("t")
    path = tmp_path / "t.torrent"
    path.write_bytes(data)
    info_hash = _info_hash(data)
    client = _FakeImportClient(add_error_for={info_hash: RuntimeError("boom")})
    plan = plan_torrent_import(client, path)

    result = apply_torrent_import(client, plan)

    assert not result.imported_hashes
    assert len(result.failed) == 1
    assert result.failed[0].info_hash == info_hash


def test_apply_import_one_bad_batch_does_not_hide_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "qbit_core.features.torrent_import.IMPORT_BATCH_SIZE", 1
    )
    good = _build_torrent("good")
    bad = _build_torrent("bad")
    (tmp_path / "good.torrent").write_bytes(good)
    (tmp_path / "bad.torrent").write_bytes(bad)
    bad_hash = _info_hash(bad)
    client = _FakeImportClient(add_error_for={bad_hash: RuntimeError("boom")})
    plan = plan_torrent_import(client, tmp_path)

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == (_info_hash(good),)
    assert [f.info_hash for f in result.failed] == [bad_hash]


class _Conflict(Exception):
    """A 409 as the client library raises it, with no text."""

    http_status_code = 409


def _plan_of(tmp_path: Path, count: int) -> tuple[Any, Any, list[str]]:
    for index in range(count):
        (tmp_path / f"t{index:02d}.torrent").write_bytes(
            _build_torrent(f"t{index:02d}")
        )
    client = _FakeImportClient()
    plan = plan_torrent_import(client, tmp_path)
    return client, plan, [c.info_hash for c in plan.ready]


def _answer(
    success: Any, failure: int, pending: int, ids: Any
) -> dict[str, Any]:
    return {
        "success_count": success,
        "failure_count": failure,
        "pending_count": pending,
        "added_torrent_ids": ids,
    }


def test_apply_import_reads_a_fails_answer_as_a_refused_batch(
    tmp_path: Path,
) -> None:
    client, plan, hashes = _plan_of(tmp_path, 2)
    client._answers = ["Fails."]

    result = apply_torrent_import(client, plan)

    assert not result.imported_hashes
    assert [f.info_hash for f in result.failed] == hashes
    assert all(f.message for f in result.failed)


def test_apply_import_reads_an_ok_answer_as_imported(tmp_path: Path) -> None:
    client, plan, hashes = _plan_of(tmp_path, 2)

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == tuple(hashes)
    assert not result.failed


@pytest.mark.parametrize(
    "error", [_Conflict(), RuntimeError(""), RuntimeError("   ")]
)
def test_apply_import_gives_a_refused_batch_a_message_even_without_text(
    tmp_path: Path, error: Exception
) -> None:
    data = _build_torrent("t")
    (tmp_path / "t.torrent").write_bytes(data)
    client = _FakeImportClient(add_error_for={_info_hash(data): error})
    plan = plan_torrent_import(client, tmp_path)

    result = apply_torrent_import(client, plan)

    assert not result.imported_hashes
    assert result.failed[0].message.strip()


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "Something else.",
        None,
        42,
        ["success_count"],
        {},
        {"success_count": 1},
        _answer(True, 0, 0, []),
        _answer(-1, 0, 0, []),
        _answer(1, 0, 0, "abc"),
        _answer(1, 0, 0, [7]),
    ],
)
def test_apply_import_never_counts_an_unknown_answer_as_imported(
    tmp_path: Path, answer: Any
) -> None:
    client, plan, hashes = _plan_of(tmp_path, 1)
    client._answers = [answer]

    result = apply_torrent_import(client, plan)

    assert not result.imported_hashes
    assert [f.info_hash for f in result.failed] == hashes


def test_apply_import_reads_a_complete_json_answer_as_imported(
    tmp_path: Path,
) -> None:
    client, plan, hashes = _plan_of(tmp_path, 3)
    client._answers = [_answer(3, 0, 0, hashes)]

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == tuple(hashes)
    assert not result.failed and not result.pending_hashes


def test_apply_import_splits_a_partly_refused_json_answer_by_identifier(
    tmp_path: Path,
) -> None:
    client, plan, hashes = _plan_of(tmp_path, 3)
    client._answers = [_answer(2, 1, 0, [hashes[0].upper(), hashes[2]])]

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == (hashes[0], hashes[2])
    assert [f.info_hash for f in result.failed] == [hashes[1]]


def test_apply_import_knows_a_v2_torrent_by_its_identifier(
    tmp_path: Path,
) -> None:
    for name in ("a", "b"):
        info = {"name": name, "meta version": 2, "file tree": {}}
        path = tmp_path / f"{name}.torrent"
        path.write_bytes(bencode({"info": info}))
    client = _FakeImportClient()
    plan = plan_torrent_import(client, tmp_path)
    first, second = (candidate.info_hash for candidate in plan.ready)
    client._answers = [_answer(1, 1, 0, [first[:40]])]

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == (first,)
    assert [f.info_hash for f in result.failed] == [second]


def test_apply_import_does_not_guess_when_identifiers_do_not_match(
    tmp_path: Path,
) -> None:
    client, plan, hashes = _plan_of(tmp_path, 3)
    truncated_sha256 = "f" * 40
    client._answers = [_answer(2, 1, 0, [hashes[0], truncated_sha256])]

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == (hashes[0],)
    assert [f.info_hash for f in result.failed] == [hashes[1], hashes[2]]
    assert all("cannot say which" in f.message for f in result.failed)


def test_apply_import_trusts_the_counts_when_every_torrent_was_added(
    tmp_path: Path,
) -> None:
    client, plan, hashes = _plan_of(tmp_path, 2)
    client._answers = [_answer(2, 0, 0, ["a" * 40, "b" * 40])]

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == tuple(hashes)


def test_apply_import_reports_pending_torrents_as_neither_imported_nor_failed(
    tmp_path: Path,
) -> None:
    client, plan, hashes = _plan_of(tmp_path, 3)
    client._answers = [_answer(2, 0, 1, hashes[:2])]

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == tuple(hashes[:2])
    assert result.pending_hashes == (hashes[2],)
    assert not result.failed


def test_apply_import_does_not_guess_between_refused_and_pending(
    tmp_path: Path,
) -> None:
    client, plan, hashes = _plan_of(tmp_path, 3)
    client._answers = [_answer(1, 1, 1, [hashes[0]])]

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == (hashes[0],)
    assert not result.pending_hashes
    assert [f.info_hash for f in result.failed] == hashes[1:]


def test_apply_import_reads_the_answer_of_every_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "qbit_core.features.torrent_import.IMPORT_BATCH_SIZE", 2
    )
    client, plan, hashes = _plan_of(tmp_path, 4)
    client._answers = ["Fails.", "Ok."]

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == tuple(hashes[2:])
    assert [f.info_hash for f in result.failed] == hashes[:2]
    assert len(client.add_calls) == 2


def test_apply_import_reads_an_ok_answer_with_surrounding_whitespace(
    tmp_path: Path,
) -> None:
    client, plan, hashes = _plan_of(tmp_path, 1)
    client._answers = [" Ok.\n"]

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == tuple(hashes)


@pytest.mark.parametrize(
    ("success", "failure", "pending"),
    [(1, 1, 0), (1, 0, 1), (1, 1, 1)],
)
def test_apply_import_does_not_trust_the_batch_size_when_others_are_counted(
    tmp_path: Path, success: int, failure: int, pending: int
) -> None:
    client, plan, hashes = _plan_of(tmp_path, 1)
    client._answers = [_answer(success, failure, pending, [])]

    result = apply_torrent_import(client, plan)

    assert not result.imported_hashes
    assert [f.info_hash for f in result.failed] == hashes


def test_apply_import_refuses_a_negative_count_even_when_ids_match(
    tmp_path: Path,
) -> None:
    client, plan, hashes = _plan_of(tmp_path, 1)
    client._answers = [_answer(1, -1, 0, hashes)]

    result = apply_torrent_import(client, plan)

    assert not result.imported_hashes
    assert [f.info_hash for f in result.failed] == hashes


def test_apply_import_says_it_cannot_tell_when_an_extra_id_comes_back(
    tmp_path: Path,
) -> None:
    client, plan, hashes = _plan_of(tmp_path, 2)
    client._answers = [_answer(1, 1, 0, [hashes[0], "f" * 40])]

    result = apply_torrent_import(client, plan)

    assert result.imported_hashes == (hashes[0],)
    assert [f.info_hash for f in result.failed] == [hashes[1]]
    assert "cannot say which" in result.failed[0].message


def test_apply_import_names_a_409_and_tells_it_from_another_status(
    tmp_path: Path,
) -> None:
    class _Other(Exception):
        http_status_code = 500

    data = _build_torrent("t")
    (tmp_path / "t.torrent").write_bytes(data)
    key = _info_hash(data)
    plan = plan_torrent_import(_FakeImportClient(), tmp_path)

    conflict = apply_torrent_import(
        _FakeImportClient(add_error_for={key: _Conflict()}), plan
    )
    other = apply_torrent_import(
        _FakeImportClient(add_error_for={key: _Other()}), plan
    )

    assert "none of the torrents" in conflict.failed[0].message
    assert "409" in conflict.failed[0].message
    assert "none of the torrents" not in other.failed[0].message


def test_apply_import_warns_that_earlier_torrents_of_a_batch_may_be_added(
    tmp_path: Path,
) -> None:
    client, plan, _ = _plan_of(tmp_path, 2)
    client._answers = [RuntimeError("unreadable file")]
    many = apply_torrent_import(client, plan)
    single_dir = tmp_path / "single"
    single_dir.mkdir()
    client, plan, _ = _plan_of(single_dir, 1)
    client._answers = [RuntimeError("unreadable file")]
    single = apply_torrent_import(client, plan)

    assert "may have been added" in many.failed[0].message
    assert "may have been added" not in single.failed[0].message


def _hostile_text() -> str:
    # Built here, never a real value: a key in an announce address, an
    # address with credentials, an escape sequence and a line break.
    secret = "k" + "e" * 3 + "y9"
    return (
        f"bad http://tracker.example/announce?passkey={secret} and "
        f"http://user:{secret}@host.example/x \x1b[31mred\nforged"
    )


def _assert_safe(message: str) -> None:
    assert "tracker.example" not in message
    assert "keeey9" not in message
    assert "host.example" not in message
    assert "\x1b" not in message
    assert "\n" not in message
    assert "forged" in message


def test_apply_import_makes_an_exception_text_safe(tmp_path: Path) -> None:
    client, plan, _ = _plan_of(tmp_path, 1)
    client._answers = [RuntimeError(_hostile_text())]

    result = apply_torrent_import(client, plan)

    _assert_safe(result.failed[0].message)


def test_apply_import_makes_an_unexpected_answer_safe(tmp_path: Path) -> None:
    client, plan, _ = _plan_of(tmp_path, 1)
    client._answers = [_hostile_text()]

    result = apply_torrent_import(client, plan)

    _assert_safe(result.failed[0].message)


@pytest.mark.parametrize(
    "ends_at", [MAX_SERVER_TEXT_LENGTH - 3, MAX_SERVER_TEXT_LENGTH]
)
def test_apply_import_cuts_server_text_after_making_it_safe(
    tmp_path: Path, ends_at: int
) -> None:
    client, plan, _ = _plan_of(tmp_path, 1)
    # The credentials end exactly where the text could be cut (at the limit,
    # or at the limit minus the three dots), the "@" lies after it: cut
    # first and what is left no longer looks like credentials.
    credentials = " user:keeey9"
    padding = "x" * (ends_at - len(credentials))
    client._answers = [RuntimeError(f"{padding}{credentials}@host.example/x")]

    result = apply_torrent_import(client, plan)

    message = result.failed[0].message
    assert len(message) <= MAX_SERVER_TEXT_LENGTH
    assert "keeey9" not in message
    assert "host.example" not in message


def test_apply_import_does_not_print_the_host_of_a_cut_connection(
    tmp_path: Path,
) -> None:
    client, plan, _ = _plan_of(tmp_path, 1)
    client._answers = [
        ConnectionError("HTTPConnectionPool(host='nas.example', port=8080)")
    ]

    result = apply_torrent_import(client, plan)

    assert "nas.example" not in result.failed[0].message
    assert result.failed[0].message.strip()


@pytest.mark.parametrize(
    ("body", "from_the_body"),
    [("Torrent file is not valid", "valid"), (_hostile_text(), "forged")],
    ids=["plain", "hostile"],
)
def test_apply_import_names_an_http_error_by_its_status(
    tmp_path: Path, body: str, from_the_body: str
) -> None:
    client, plan, _ = _plan_of(tmp_path, 1)
    # What the client library raises: the body of the answer is its text.
    client._answers = [qbittorrentapi.UnsupportedMediaType415Error(body)]

    result = apply_torrent_import(client, plan)

    message = result.failed[0].message
    assert "415" in message
    assert from_the_body not in message
    assert "could not be reached" not in message


def test_apply_import_reports_a_timeout_by_its_type_only(
    tmp_path: Path,
) -> None:
    client, plan, _ = _plan_of(tmp_path, 1)
    client._answers = [TimeoutError("Read timed out on nas.example:8080")]

    result = apply_torrent_import(client, plan)

    assert "TimeoutError" in result.failed[0].message
    assert "nas.example" not in result.failed[0].message


def test_import_batch_size_is_a_module_constant() -> None:
    assert IMPORT_BATCH_SIZE > 0


# --- sources of `torrents add` -------------------------------------------


def test_every_bad_source_is_named_by_its_position() -> None:
    with pytest.raises(TorrentImportError) as caught:
        parse_add_sources(["magnet:?dn=x", "ftp://h.example/a", "/nowhere"])

    said = str(caught.value)
    assert all(f"argument {position}" in said for position in (1, 2, 3))


@pytest.mark.parametrize(
    ("info", "size"),
    [
        ({"length": 7}, 7),
        (
            {
                "files": [
                    {"length": 3},
                    {"length": 4},
                    {"length": 9, "attr": "p"},
                ]
            },
            7,
        ),
        ({"file tree": {"d": {"a": {"": {"length": 3}}}, "b": {"": {}}}}, None),
        (
            {
                "file tree": {
                    "d": {"a": {"": {"length": 3}}},
                    "b": {"": {"length": 4}},
                }
            },
            7,
        ),
        ({"files": "none"}, None),
        ({"length": -1}, None),
        ({"length": 2**63 - 1}, 2**63 - 1),
        ({"files": [{"length": 2**62}, {"length": 2**62}]}, None),
    ],
    ids=[
        "single",
        "padding",
        "length missing",
        "v2 tree",
        "no files",
        "bad",
        "largest",
        "too large",
    ],
)
def test_the_size_of_a_file_source_is_read_or_left_unknown(
    tmp_path: Path, info: dict[str, Any], size: int | None
) -> None:
    path = tmp_path / "a.torrent"
    path.write_bytes(bencode({"info": {"name": "a", **info}}))

    (source,) = parse_add_sources([str(path)])

    assert source.size == size


@pytest.mark.parametrize(
    "name",
    [
        "announce?UNMISTAKABLE",
        "user:UNMISTAKABLE@tracker.example",
        "passkey:" + "0" * 12,
        "authkey:" + "0" * 12,
    ],
    ids=["query", "credentials", "labelled passkey", "labelled authkey"],
)
def test_a_name_that_could_carry_a_link_is_not_shown(
    tmp_path: Path, name: str
) -> None:
    path = tmp_path / "a?b.torrent"
    path.write_bytes(bencode({"info": {"name": name, "length": 1}}))

    magnet, file = parse_add_sources(
        [f"magnet:?xt=urn:btih:{'aa' * 20}&dn={name}", str(path)]
    )

    assert magnet.name is None
    assert file.name is None


def test_a_source_does_not_print_its_link_or_its_content(
    tmp_path: Path,
) -> None:
    secret = "UNMISTAKABLE-PASSKEY-0123456789"
    path = tmp_path / "a.torrent"
    path.write_bytes(
        _build_torrent("a", announce=f"https://t.example/{secret}")
    )

    sources = parse_add_sources(
        [
            f"magnet:?xt=urn:btih:{'aa' * 20}&tr={secret}",
            f"https://dl.example/{secret}",
            str(path),
        ]
    )

    assert "UNMISTAKABLE" not in repr(sources)
