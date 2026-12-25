"""Fixtures compartidas de claude-bridge.

Los imports de `app.*` se hacen dentro de las funciones para que cada
fichero de test falle por su propio modulo inexistente y no por un
error global de conftest.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any

import httpx
import pytest


class FakeRunner:
    """Doble de ClaudeRunner: registra llamadas y permite fijar resultado,
    espera o excepcion. Mide la concurrencia maxima observada."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.text = "respuesta de prueba"
        self.input_tokens = 11
        self.output_tokens = 7
        self.model_override: str | None = None
        self.delay = 0.0
        self.exc: BaseException | None = None
        self.in_flight = 0
        self.max_in_flight = 0

    async def run(
        self,
        *,
        model: str,
        system: str | None,
        stdin_line: str,
        timeout: float,
    ) -> Any:
        from app.runner import RunResult

        self.calls.append(
            {
                "model": model,
                "system": system,
                "stdin_line": stdin_line,
                "timeout": timeout,
            }
        )
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.exc is not None:
                raise self.exc
            return RunResult(
                text=self.text,
                model=self.model_override or model,
                input_tokens=self.input_tokens,
                output_tokens=self.output_tokens,
            )
        finally:
            self.in_flight -= 1


@pytest.fixture
def fake_runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def make_settings() -> Callable[[Mapping[str, str] | None], Any]:
    """Construye Settings solo desde el mapping pasado (nunca desde os.environ)."""

    def _make(env: Mapping[str, str] | None = None) -> Any:
        from app.config import Settings

        return Settings.from_env(dict(env or {}))

    return _make


@pytest.fixture
def build_app(
    fake_runner: FakeRunner,
    make_settings: Callable[[Mapping[str, str] | None], Any],
) -> Callable[..., Any]:
    def _build(
        env: Mapping[str, str] | None = None,
        runner: Any = None,
    ) -> Any:
        from app.main import create_app

        return create_app(make_settings(env), runner if runner is not None else fake_runner)

    return _build


@pytest.fixture
def client_factory() -> Callable[[Any], httpx.AsyncClient]:
    def _client(app: Any) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=app)
        return httpx.AsyncClient(transport=transport, base_url="http://testserver")

    return _client
