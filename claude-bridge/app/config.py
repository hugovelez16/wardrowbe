"""Configuracion del puente, leida de variables de entorno BRIDGE_*."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


def _text(env: Mapping[str, str], name: str, default: str) -> str:
    value = env.get(name, "")
    return value if value.strip() else default


def _int(env: Mapping[str, str], name: str, default: int, minimum: int) -> int:
    value = _text(env, name, str(default))
    try:
        number = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} debe ser un entero") from exc
    if number < minimum:
        raise ValueError(f"{name} debe ser >= {minimum}")
    return number


def _positive_float(env: Mapping[str, str], name: str, default: float) -> float:
    value = _text(env, name, str(default))
    try:
        number = float(value)
    except ValueError as exc:
        raise ValueError(f"{name} debe ser un numero") from exc
    if number <= 0:
        raise ValueError(f"{name} debe ser mayor que 0")
    return number


@dataclass(frozen=True)
class Settings:
    """Parametros de ejecucion. `api_key` vacia desactiva la autenticacion."""

    api_key: str = ""
    max_concurrency: int = 2
    timeout_seconds: float = 120.0
    default_model: str = "sonnet"
    claude_bin: str = "claude"
    max_request_bytes: int = 20_000_000

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        """Construye la configuracion solo desde el mapping recibido."""
        return cls(
            api_key=env.get("BRIDGE_API_KEY", ""),
            max_concurrency=_int(env, "BRIDGE_MAX_CONCURRENCY", 2, minimum=1),
            timeout_seconds=_positive_float(env, "BRIDGE_TIMEOUT_SECONDS", 120.0),
            default_model=_text(env, "BRIDGE_DEFAULT_MODEL", "sonnet"),
            claude_bin=_text(env, "BRIDGE_CLAUDE_BIN", "claude"),
            max_request_bytes=_int(env, "BRIDGE_MAX_REQUEST_BYTES", 20_000_000, minimum=1),
        )
