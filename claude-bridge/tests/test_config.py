"""Tests de app/config.py: lectura de variables de entorno del puente."""

from __future__ import annotations

import secrets

import pytest

from app.config import Settings


def test_valores_por_defecto_sin_variables() -> None:
    settings = Settings.from_env({})

    assert not settings.api_key
    assert settings.max_concurrency == 2
    assert settings.timeout_seconds == 120
    assert settings.default_model == "sonnet"
    assert settings.claude_bin == "claude"
    assert settings.max_request_bytes == 20_000_000


def test_lee_todas_las_variables_del_mapping() -> None:
    api_key = secrets.token_urlsafe(16)
    env = {
        "BRIDGE_API_KEY": api_key,
        "BRIDGE_MAX_CONCURRENCY": "4",
        "BRIDGE_TIMEOUT_SECONDS": "45.5",
        "BRIDGE_DEFAULT_MODEL": "haiku",
        "BRIDGE_CLAUDE_BIN": "/opt/claude/bin/claude",
        "BRIDGE_MAX_REQUEST_BYTES": "1024",
    }

    settings = Settings.from_env(env)

    assert settings.api_key == api_key
    assert settings.max_concurrency == 4
    assert settings.timeout_seconds == 45.5
    assert settings.default_model == "haiku"
    assert settings.claude_bin == "/opt/claude/bin/claude"
    assert settings.max_request_bytes == 1024


def test_api_key_vacia_equivale_a_sin_autenticacion() -> None:
    settings = Settings.from_env({"BRIDGE_API_KEY": ""})

    assert not settings.api_key


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BRIDGE_MAX_CONCURRENCY", "0"),
        ("BRIDGE_MAX_CONCURRENCY", "-1"),
        ("BRIDGE_MAX_CONCURRENCY", "dos"),
        ("BRIDGE_TIMEOUT_SECONDS", "rapido"),
        ("BRIDGE_MAX_REQUEST_BYTES", "mucho"),
    ],
)
def test_valores_invalidos_lanzan_value_error(name: str, value: str) -> None:
    with pytest.raises(ValueError):
        Settings.from_env({name: value})
