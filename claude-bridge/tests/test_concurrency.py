"""Tests del limite de concurrencia de llamadas a runner.run."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import httpx

from tests.conftest import FakeRunner


def _body(i: int) -> dict[str, Any]:
    return {
        "model": "sonnet",
        "messages": [{"role": "user", "content": f"peticion {i}"}],
    }


async def test_nunca_mas_de_max_concurrency_llamadas_simultaneas(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    fake_runner.delay = 0.05
    app = build_app({"BRIDGE_MAX_CONCURRENCY": "2"})

    async with client_factory(app) as client:
        responses = await asyncio.gather(
            *(client.post("/v1/chat/completions", json=_body(i)) for i in range(6))
        )

    assert all(r.status_code == 200 for r in responses)
    assert len(fake_runner.calls) == 6
    assert fake_runner.max_in_flight == 2
