"""Contract of the guided-setup domain shared by `init` and the TUI.

Deliberately exercises the real write/read round trip through
`qbit_ops.config.load_qbit_config` rather than asserting on the file's
text: what matters is that a value written comes back unchanged, not
how it was quoted.
"""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

import pytest

from qbit_core.config import CONNECTION_VARIABLES, QbitConfig
from qbit_core.errors import (
    InvalidInputError,
    QbitAuthenticationError,
    QbitConnectionError,
)
from qbit_core.features.connection_setup import (
    ENV_DIRECTORY_MODE,
    ENV_FILE_MODE,
    EnvFileExistsError,
    MaskingKind,
    build_connection_config,
    detect_masking_sources,
    render_env_file,
    try_connection,
    write_connection_env_file,
)
from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    PROJECT_ENV_FILE,
    collect_masking_sources,
    get_user_env_file,
    load_qbit_config,
)
from tests.support import use_windows_os

EXPLICIT_ENV_FILE = "/somewhere/else/.env"


def _config(**overrides: str) -> QbitConfig:
    values = {
        "host": "http://localhost:8080",
        "username": "admin",
        "password": "secret",
    }
    values.update(overrides)
    return QbitConfig(**values)  # type: ignore[arg-type]


def _file_mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# --- input validation ----------------------------------------------------


def test_build_connection_config_strips_every_value() -> None:
    config = build_connection_config(
        host="  http://h:1  ", username=" admin ", password=" pw "
    )

    assert config == QbitConfig(
        host="http://h:1", username="admin", password="pw"
    )


@pytest.mark.parametrize("field", ["host", "username", "password"])
def test_build_connection_config_rejects_a_blank_value(field: str) -> None:
    values = {"host": "http://h:1", "username": "admin", "password": "pw"}
    values[field] = "   "

    with pytest.raises(InvalidInputError):
        build_connection_config(**values)  # type: ignore[arg-type]


_KEY = "qbt_" + "setup" + "-test-" + "marker"


def test_build_connection_config_takes_a_key_without_user_and_password() -> (
    None
):
    config = build_connection_config(
        host="http://h:1", api_key=f" {_KEY} ", username="x", password="y"
    )

    assert config == QbitConfig(host="http://h:1", api_key=_KEY)


@pytest.mark.parametrize("key", ["qbt_a\nb", "qbt_a\rb", "qbt_\u4e2d"])
def test_build_connection_config_rejects_a_key_that_cannot_be_a_header(
    key: str,
) -> None:
    with pytest.raises(InvalidInputError) as refusal:
        build_connection_config(host="http://h:1", api_key=key)

    assert key not in str(refusal.value)


def _write_a_key_file_over_a_password_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv(APP_ENV_FILE_VARIABLE, raising=False)
    for variable in CONNECTION_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.chdir(tmp_path)
    target = get_user_env_file()
    write_connection_env_file(target, _config())

    write_connection_env_file(
        target,
        build_connection_config(host="http://h:1", api_key=_KEY),
        force=True,
    )
    return target


def test_the_written_key_file_has_only_the_key_and_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _write_a_key_file_over_a_password_one(tmp_path, monkeypatch)

    assigned = [
        line.split("=", 1)[0] for line in target.read_text().splitlines()
    ]
    assert assigned == ["QBIT_HOST", "QBIT_API_KEY"]
    assert load_qbit_config().api_key == _KEY


def test_the_written_key_file_is_limited_to_its_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POSIX only: Windows has no file mode."""
    target = _write_a_key_file_over_a_password_one(tmp_path, monkeypatch)

    assert _file_mode(target) == ENV_FILE_MODE


def test_switching_back_to_a_password_drops_the_old_key(
    tmp_path: Path,
) -> None:
    target = tmp_path / ".env"
    write_connection_env_file(
        target, build_connection_config(host="http://h:1", api_key=_KEY)
    )

    write_connection_env_file(target, _config(), force=True)

    assert "QBIT_API_KEY" not in target.read_text()
    assert _KEY not in target.read_text()


@pytest.mark.parametrize("field", ["host", "username", "password"])
@pytest.mark.parametrize("value", ["a\nb", "a\rb", "a\0b"])
def test_build_connection_config_rejects_an_unrepresentable_value(
    field: str, value: str
) -> None:
    """A value the env-file loader would not read back unchanged."""
    typed = {"host": "http://h:1", "username": "admin", "password": "secret"}
    with pytest.raises(InvalidInputError):
        build_connection_config(**{**typed, field: value})


# --- rendering and the write/read round trip -----------------------------


def test_render_env_file_writes_exactly_the_three_variables() -> None:
    body = render_env_file(_config())

    assigned = [line.split("=", 1)[0] for line in body.splitlines()]
    assert assigned == list(CONNECTION_VARIABLES[:3])


@pytest.mark.parametrize(
    "password",
    [
        "simple",
        "with space",
        "hash#comment",
        "trailing #comment",
        'quote"inside',
        "back\\slash",
        "trailing\\",
        "dollar$sign",
        "=equals=",
        "'single'",
        "a${HOME}b",
    ],
)
def test_a_written_value_is_read_back_unchanged(
    password: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv(APP_ENV_FILE_VARIABLE, raising=False)
    for variable in CONNECTION_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    working_directory = tmp_path / "cwd"
    working_directory.mkdir()
    monkeypatch.chdir(working_directory)

    config = build_connection_config(
        host="http://localhost:8080", username="ad min", password=password
    )
    write_connection_env_file(get_user_env_file(), config)

    assert load_qbit_config() == config


# --- file permissions ----------------------------------------------------


def test_the_written_file_is_created_with_owner_only_permissions(
    tmp_path: Path,
) -> None:
    target = tmp_path / "nested" / ".env"

    written = write_connection_env_file(target, _config())

    assert _file_mode(written) == ENV_FILE_MODE


def test_the_parent_directory_is_created_owner_only(tmp_path: Path) -> None:
    target = tmp_path / "nested" / ".env"

    write_connection_env_file(target, _config())

    assert _file_mode(target.parent) == ENV_DIRECTORY_MODE


def test_overwriting_a_world_readable_file_restores_owner_only_permissions(
    tmp_path: Path,
) -> None:
    """`O_CREAT`'s mode only applies to a file being created: an
    overwrite would otherwise leave the old permissions in place."""
    target = tmp_path / ".env"
    target.write_text("QBIT_HOST=old\n", encoding="utf-8")
    os.chmod(target, 0o644)

    write_connection_env_file(target, _config(), force=True)

    assert _file_mode(target) == ENV_FILE_MODE


def test_the_key_never_lands_in_a_file_others_can_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new text is written to a `0600` temporary file; the old
    world-readable file holds the old content until it is replaced."""
    target = tmp_path / ".env"
    target.write_text("QBIT_HOST=old\n", encoding="utf-8")
    os.chmod(target, 0o644)
    during: list[tuple[int, str, str]] = []
    real_replace = os.replace

    def spy(source: Path, destination: Path) -> None:
        during.append(
            (
                _file_mode(Path(source)),
                Path(source).read_text(encoding="utf-8"),
                target.read_text(encoding="utf-8"),
            )
        )
        real_replace(source, destination)

    monkeypatch.setattr("qbit_core.shared.private_file.os.replace", spy)

    write_connection_env_file(
        target,
        build_connection_config(host="http://h:1", api_key=_KEY),
        force=True,
    )

    assert during == [
        (
            ENV_FILE_MODE,
            f'QBIT_HOST="http://h:1"\nQBIT_API_KEY="{_KEY}"\n',
            "QBIT_HOST=old\n",
        )
    ]
    assert _file_mode(target) == ENV_FILE_MODE


def test_a_failed_write_keeps_the_old_file_and_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / ".env"
    target.write_text("QBIT_HOST=old\n", encoding="utf-8")

    def fail(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("qbit_core.shared.private_file.os.replace", fail)

    with pytest.raises(OSError, match="disk full"):
        write_connection_env_file(target, _config(), force=True)

    assert target.read_text(encoding="utf-8") == "QBIT_HOST=old\n"
    assert [path.name for path in tmp_path.iterdir()] == [".env"]


def test_the_file_is_written_where_fchmod_does_not_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_windows_os(monkeypatch)
    target = tmp_path / "qbit-ops" / ".env"

    write_connection_env_file(target, _config())

    assert target.read_text(encoding="utf-8") == render_env_file(_config())
    assert list(target.parent.iterdir()) == [target]


def test_a_failing_fchmod_still_fails_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object) -> None:
        raise PermissionError("fchmod refused")

    monkeypatch.setattr("qbit_core.shared.private_file.os.fchmod", refuse)

    with pytest.raises(PermissionError, match="fchmod refused"):
        write_connection_env_file(tmp_path / ".env", _config())

    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a user that file modes restrict",
)
@pytest.mark.parametrize("missing", ["", "sub"], ids=["beside", "parent"])
def test_a_folder_that_cannot_be_written_to_is_named(
    tmp_path: Path, missing: str
) -> None:
    folder = tmp_path / "locked"
    folder.mkdir()
    target = folder / missing / ".env"
    folder.chmod(0o500)

    try:
        with pytest.raises(PermissionError) as raised:
            write_connection_env_file(target, _config(), force=True)
    finally:
        folder.chmod(0o700)

    said = str(raised.value)
    assert f"{folder} " in said and "QBIT_HOST" in said
    assert ".qbit-ops-env-" not in said and "secret" not in said


@pytest.mark.parametrize("code", [errno.EBUSY, errno.EXDEV])
def test_a_file_that_cannot_be_replaced_is_said_with_its_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    """What `rename` answers for a file mounted on its own."""
    target = tmp_path / ".env"
    target.write_text("QBIT_HOST=old\n", encoding="utf-8")

    def refuse(source: str, destination: str) -> None:
        raise OSError(code, os.strerror(code), source, None, destination)

    monkeypatch.setattr("qbit_core.shared.private_file.os.replace", refuse)

    with pytest.raises(OSError) as raised:
        write_connection_env_file(target, _config(), force=True)

    said = str(raised.value)
    assert f"{tmp_path} " in said and "QBIT_HOST" in said
    assert ".qbit-ops-env-" not in said
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_text(encoding="utf-8") == "QBIT_HOST=old\n"


def test_a_symlinked_env_file_stays_a_symlink_and_its_target_is_written(
    tmp_path: Path,
) -> None:
    real = tmp_path / "dotfiles" / "qbit.env"
    real.parent.mkdir()
    real.write_text("QBIT_HOST=old\n", encoding="utf-8")
    os.chmod(real, 0o644)
    link = tmp_path / ".env"
    link.symlink_to(real)

    write_connection_env_file(link, _config(host="http://new:1"), force=True)

    assert link.is_symlink()
    assert link.resolve() == real.resolve()
    assert "http://new:1" in real.read_text(encoding="utf-8")
    assert _file_mode(real) == ENV_FILE_MODE


@pytest.mark.parametrize("shape", ["itself", "pair"])
def test_a_symlink_that_loops_is_an_os_error_not_a_crash(
    tmp_path: Path, shape: str
) -> None:
    """Both front ends catch `OSError` to report a write that failed. The
    refusal is the same on every Python version, and the link is left as is."""
    loop = tmp_path / ".env"
    if shape == "itself":
        loop.symlink_to(loop)
    else:
        other = tmp_path / "other.env"
        loop.symlink_to(other)
        other.symlink_to(loop)

    with pytest.raises(OSError, match="loop of symbolic links") as raised:
        write_connection_env_file(loop, _config(), force=True)

    # `init` puts the path before it: said once there.
    assert str(loop) not in str(raised.value)
    assert loop.is_symlink()
    assert not loop.is_file()


def test_a_symlink_to_a_file_that_does_not_exist_yet_is_written(
    tmp_path: Path,
) -> None:
    real = tmp_path / "dotfiles" / "qbit.env"
    real.parent.mkdir()
    link = tmp_path / ".env"
    link.symlink_to(real)

    write_connection_env_file(link, _config(host="http://new:1"), force=True)

    assert link.is_symlink()
    assert "http://new:1" in real.read_text(encoding="utf-8")


# --- overwrite protection ------------------------------------------------


def test_writing_over_an_existing_file_is_refused(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    target.write_text("QBIT_HOST=old\n", encoding="utf-8")

    with pytest.raises(EnvFileExistsError) as raised:
        write_connection_env_file(target, _config())

    assert raised.value.path == target
    assert target.read_text(encoding="utf-8") == "QBIT_HOST=old\n"


def test_force_overwrites_an_existing_file(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    target.write_text("QBIT_HOST=old\n", encoding="utf-8")

    write_connection_env_file(target, _config(host="http://new:1"), force=True)

    assert "http://new:1" in target.read_text(encoding="utf-8")
    assert "old" not in target.read_text(encoding="utf-8")


# --- connection test -----------------------------------------------------


def test_a_successful_login_reports_a_successful_attempt() -> None:
    attempt = try_connection(_config(), client_factory=lambda config: object())

    assert attempt.ok is True
    assert attempt.detail is None


@pytest.mark.parametrize(
    "error",
    [
        QbitConnectionError("Unable to connect."),
        QbitAuthenticationError("Authentication failed."),
        OSError("Network is unreachable."),
    ],
)
def test_a_recognized_failure_reports_a_failed_attempt(
    error: Exception,
) -> None:
    def _raise(config: QbitConfig) -> object:
        raise error

    attempt = try_connection(_config(), client_factory=_raise)

    assert attempt.ok is False
    assert attempt.detail == str(error)


def test_an_unexpected_failure_is_never_reported_as_a_connection_problem() -> (
    None
):
    def _raise(config: QbitConfig) -> object:
        raise ValueError("programming defect")

    with pytest.raises(ValueError):
        try_connection(_config(), client_factory=_raise)


# --- masking classification ----------------------------------------------


def test_no_masking_source_is_reported_when_nothing_outranks_the_file() -> None:
    sources = detect_masking_sources(
        Path("/home/x/.config/qbit-ops/.env"),
        environment={},
        explicit_env_file_variable=APP_ENV_FILE_VARIABLE,
    )

    assert sources == ()


@pytest.mark.parametrize("variable", CONNECTION_VARIABLES)
def test_an_exported_variable_is_reported_and_named(variable: str) -> None:
    target = Path("/home/x/.config/qbit-ops/.env")

    sources = detect_masking_sources(
        target,
        environment={variable: "value"},
        explicit_env_file_variable=APP_ENV_FILE_VARIABLE,
    )

    assert [source.kind for source in sources] == [MaskingKind.ENVIRONMENT]
    assert sources[0].variable == variable
    assert variable in sources[0].message


def test_a_blank_exported_variable_is_reported_too() -> None:
    """A file never overrides an exported variable, blank or not: the
    blank one is what `load_qbit_config` sees, and reports as missing."""
    sources = detect_masking_sources(
        Path("/home/x/.config/qbit-ops/.env"),
        environment={"QBIT_HOST": "   "},
        explicit_env_file_variable=APP_ENV_FILE_VARIABLE,
    )

    assert [source.variable for source in sources] == ["QBIT_HOST"]


def test_a_project_env_file_is_reported_and_named() -> None:
    project = Path("/work/.env")

    sources = detect_masking_sources(
        Path("/home/x/.config/qbit-ops/.env"),
        environment={},
        explicit_env_file_variable=APP_ENV_FILE_VARIABLE,
        project_env_file=project,
        project_env_variables=("QBIT_HOST",),
    )

    assert [source.kind for source in sources] == [MaskingKind.PROJECT_ENV_FILE]
    assert str(project) in sources[0].message
    assert "QBIT_HOST" in sources[0].message


def test_an_env_file_override_pointing_elsewhere_is_reported() -> None:
    sources = detect_masking_sources(
        Path("/home/x/.config/qbit-ops/.env"),
        environment={APP_ENV_FILE_VARIABLE: EXPLICIT_ENV_FILE},
        explicit_env_file_variable=APP_ENV_FILE_VARIABLE,
    )

    assert [source.kind for source in sources] == [
        MaskingKind.EXPLICIT_ENV_FILE
    ]
    assert EXPLICIT_ENV_FILE in sources[0].message
    assert APP_ENV_FILE_VARIABLE in sources[0].message


def test_an_env_file_override_pointing_at_the_target_is_not_reported() -> None:
    target = Path("/home/x/.config/qbit-ops/.env")

    sources = detect_masking_sources(
        target,
        environment={APP_ENV_FILE_VARIABLE: str(target)},
        explicit_env_file_variable=APP_ENV_FILE_VARIABLE,
    )

    assert sources == ()


def test_an_exported_variable_is_reported_even_under_an_env_file_override() -> (
    None
):
    """An exported variable beats every file, override included."""
    sources = detect_masking_sources(
        Path("/home/x/.config/qbit-ops/.env"),
        environment={
            APP_ENV_FILE_VARIABLE: EXPLICIT_ENV_FILE,
            "QBIT_HOST": "http://elsewhere:1",
        },
        explicit_env_file_variable=APP_ENV_FILE_VARIABLE,
    )

    assert [source.kind for source in sources] == [
        MaskingKind.EXPLICIT_ENV_FILE,
        MaskingKind.ENVIRONMENT,
    ]


# --- masking observation -------------------------------------------------


def _isolate_configuration_sources(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv(APP_ENV_FILE_VARIABLE, raising=False)
    for variable in CONNECTION_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    working_directory = tmp_path / "cwd"
    working_directory.mkdir()
    monkeypatch.chdir(working_directory)
    return working_directory


def test_collect_reports_nothing_when_the_written_file_is_the_only_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_configuration_sources(monkeypatch, tmp_path)

    assert collect_masking_sources(get_user_env_file()) == ()


def test_collect_reports_a_project_env_file_in_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    working_directory = _isolate_configuration_sources(monkeypatch, tmp_path)
    (working_directory / PROJECT_ENV_FILE).write_text(
        "QBIT_HOST=http://elsewhere:1\n", encoding="utf-8"
    )

    sources = collect_masking_sources(get_user_env_file())

    assert [source.kind for source in sources] == [MaskingKind.PROJECT_ENV_FILE]
    assert str(working_directory / PROJECT_ENV_FILE) in sources[0].message


def test_collect_survives_a_project_env_file_that_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report comes after a save that worked: a working-directory
    `.env` that is not text must not turn it into an error."""
    working_directory = _isolate_configuration_sources(monkeypatch, tmp_path)
    (working_directory / PROJECT_ENV_FILE).write_bytes(b"QBIT_HOST=\xff\xfe\n")
    monkeypatch.setenv("QBIT_PASSWORD", "exported")

    sources = collect_masking_sources(get_user_env_file())

    assert [source.kind for source in sources] == [MaskingKind.ENVIRONMENT]


def test_collect_reports_a_key_in_the_project_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    working_directory = _isolate_configuration_sources(monkeypatch, tmp_path)
    (working_directory / PROJECT_ENV_FILE).write_text(
        f"QBIT_API_KEY={_KEY}\n", encoding="utf-8"
    )

    sources = collect_masking_sources(get_user_env_file())

    assert [(s.kind, s.variable) for s in sources] == [
        (MaskingKind.PROJECT_ENV_FILE, "QBIT_API_KEY")
    ]
    assert _KEY not in sources[0].message


def test_collect_reports_an_exported_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_configuration_sources(monkeypatch, tmp_path)
    monkeypatch.setenv("QBIT_PASSWORD", "exported")

    sources = collect_masking_sources(get_user_env_file())

    assert [source.kind for source in sources] == [MaskingKind.ENVIRONMENT]
    assert sources[0].variable == "QBIT_PASSWORD"


def test_collect_ignores_a_project_env_file_under_an_env_file_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The override short-circuits file resolution entirely, so the
    working directory's `.env` never gets read."""
    working_directory = _isolate_configuration_sources(monkeypatch, tmp_path)
    (working_directory / PROJECT_ENV_FILE).write_text(
        "QBIT_HOST=http://elsewhere:1\n", encoding="utf-8"
    )
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, EXPLICIT_ENV_FILE)

    sources = collect_masking_sources(get_user_env_file())

    assert [source.kind for source in sources] == [
        MaskingKind.EXPLICIT_ENV_FILE
    ]
