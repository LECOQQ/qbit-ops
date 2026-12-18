from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

from qbit_core.config import QbitConfig
from qbit_core.errors import InvalidInputError
from qbit_core.instances import (
    QbitInstance,
    instances_from_environment,
    validate_instance_name,
)
from qbit_ops.config import load_qbit_config

_SECRET = "s3cret-value-never-in-messages"
_FIELD = {"HOST": "host", "USER": "username", "PASSWORD": "password"}


def _env(**extra: str) -> dict[str, str]:
    return dict(extra)


def test_without_declaration_one_default_instance() -> None:
    env = _env(QBIT_HOST="http://h:8080", QBIT_USER="u", QBIT_PASSWORD="p")

    assert instances_from_environment(env) == (
        QbitInstance("default", QbitConfig("http://h:8080", "u", "p")),
    )


def test_blank_declaration_is_treated_as_absent() -> None:
    env = _env(
        QBIT_INSTANCES="  ", QBIT_HOST="h", QBIT_USER="u", QBIT_PASSWORD="p"
    )

    assert [i.name for i in instances_from_environment(env)] == ["default"]


def test_named_instances_keep_declaration_order() -> None:
    env = _env(
        QBIT_INSTANCES="main, share-wood",
        QBIT_MAIN_HOST="http://a",
        QBIT_MAIN_USER="ua",
        QBIT_MAIN_PASSWORD="pa",
        QBIT_SHARE_WOOD_HOST="http://b",
        QBIT_SHARE_WOOD_USER="ub",
        QBIT_SHARE_WOOD_PASSWORD="pb",
        QBIT_HOST="ignored",
    )

    assert instances_from_environment(env) == (
        QbitInstance("main", QbitConfig("http://a", "ua", "pa")),
        QbitInstance("share-wood", QbitConfig("http://b", "ub", "pb")),
    )


def test_missing_variables_are_all_named_without_values() -> None:
    env = _env(
        QBIT_INSTANCES="main", QBIT_MAIN_HOST="http://a", QBIT_MAIN_USER=" "
    )

    with pytest.raises(InvalidInputError) as caught:
        instances_from_environment(env)

    message = str(caught.value)
    assert "QBIT_MAIN_USER" in message
    assert "QBIT_MAIN_PASSWORD" in message
    assert "QBIT_MAIN_HOST" not in message


def test_an_instance_can_use_a_key_instead_of_the_user_and_password() -> None:
    key = "qbt_" + "instance" + "-test-" + "marker"
    env = _env(
        QBIT_INSTANCES="main,other",
        QBIT_MAIN_HOST="http://a",
        QBIT_MAIN_API_KEY=key,
        QBIT_MAIN_USER="ignored",
        QBIT_OTHER_HOST="http://b",
        QBIT_OTHER_USER="u",
        QBIT_OTHER_PASSWORD="p",
    )

    main, other = instances_from_environment(env)

    assert main.config == QbitConfig("http://a", api_key=key)
    assert other.config == QbitConfig("http://b", "u", "p")
    assert key not in repr(main)


def test_a_missing_credential_names_the_key_as_the_other_way() -> None:
    env = _env(QBIT_INSTANCES="main", QBIT_MAIN_HOST="http://a")

    with pytest.raises(InvalidInputError, match="QBIT_MAIN_API_KEY"):
        instances_from_environment(env)


def test_a_missing_host_with_a_key_does_not_advise_the_key() -> None:
    key = "qbt_" + "instance" + "-test-" + "marker"
    env = _env(QBIT_INSTANCES="main", QBIT_MAIN_API_KEY=key)

    with pytest.raises(InvalidInputError) as caught:
        instances_from_environment(env)

    message = str(caught.value)
    assert "QBIT_MAIN_HOST" in message
    assert "QBIT_MAIN_API_KEY" not in message
    assert key not in message


def test_password_value_never_leaks_into_errors() -> None:
    env = _env(
        QBIT_INSTANCES="main,main",
        QBIT_MAIN_HOST="h",
        QBIT_MAIN_USER="u",
        QBIT_MAIN_PASSWORD=_SECRET,
    )

    with pytest.raises(InvalidInputError) as caught:
        instances_from_environment(env)

    assert _SECRET not in str(caught.value)


def test_missing_default_variables_are_named() -> None:
    with pytest.raises(InvalidInputError, match="QBIT_HOST"):
        instances_from_environment({})


@pytest.mark.parametrize("variable", ["HOST", "USER", "PASSWORD"])
def test_both_readers_take_a_value_the_same_way(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, variable: str
) -> None:
    for name, value in (("HOST", "h"), ("USER", "u"), ("PASSWORD", "p")):
        monkeypatch.setenv(f"QBIT_{name}", value)
    monkeypatch.setenv(f"QBIT_{variable}", f"\t edge {variable} \n")
    monkeypatch.chdir(tmp_path)

    [instance] = instances_from_environment(os.environ)

    assert instance.config == load_qbit_config()
    assert instance.config == replace(
        QbitConfig("h", "u", "p"), **{_FIELD[variable]: f"edge {variable}"}
    )


@pytest.mark.parametrize("declared", ["main,main", "a-b,a_b"])
def test_duplicate_names_are_rejected(declared: str) -> None:
    with pytest.raises(InvalidInputError, match="unique"):
        instances_from_environment(_env(QBIT_INSTANCES=declared))


@pytest.mark.parametrize("declared", ["main,", ",main", "Main", "a b"])
def test_bad_declared_names_are_rejected(declared: str) -> None:
    with pytest.raises(InvalidInputError, match="Invalid instance name"):
        instances_from_environment(_env(QBIT_INSTANCES=declared))


@pytest.mark.parametrize("name", ["a", "main", "a-b_c9", "x" * 32])
def test_valid_names_pass_through(name: str) -> None:
    assert validate_instance_name(name) == name


@pytest.mark.parametrize("name", ["", "Main", "a b", "a.b", "x" * 33, "é"])
def test_invalid_names_raise(name: str) -> None:
    with pytest.raises(InvalidInputError):
        validate_instance_name(name)
