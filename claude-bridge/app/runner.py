"""Ejecucion de Claude Code CLI en modo no interactivo, sin herramientas."""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from typing import Any, Protocol

DEFAULT_SYSTEM_PROMPT = "You are a helpful assistant."
_ENV_EXACT = ("PATH", "HOME", "CLAUDE_CODE_OAUTH_TOKEN")
_ENV_PREFIXES = ("LANG", "LC_")


class RunnerError(Exception):
    """Fallo al ejecutar el CLI. El mensaje nunca incluye contenido de entrada o salida."""


class RunnerTimeout(Exception):
    """El CLI no termino dentro del tiempo permitido; el proceso se ha matado."""


@dataclass(frozen=True)
class RunResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int


class ClaudeRunner(Protocol):
    async def run(
        self,
        *,
        model: str,
        system: str | None,
        stdin_line: str,
        timeout: float,
    ) -> RunResult: ...


def build_argv(claude_bin: str, model: str, system: str | None) -> list[str]:
    return [
        claude_bin,
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--tools",
        "",
        "--setting-sources",
        "",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--model",
        model,
        "--system-prompt",
        system or DEFAULT_SYSTEM_PROMPT,
    ]


def child_env() -> dict[str, str]:
    """Entorno minimo del hijo: nunca se heredan secretos del puente."""
    return {
        key: value
        for key, value in os.environ.items()
        if key in _ENV_EXACT or key.startswith(_ENV_PREFIXES)
    }


class SubprocessRunner:
    def __init__(self, claude_bin: str) -> None:
        self._claude_bin = claude_bin

    async def run(
        self,
        *,
        model: str,
        system: str | None,
        stdin_line: str,
        timeout: float,
    ) -> RunResult:
        argv = build_argv(self._claude_bin, model, system)
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=child_env(),
        )
        try:
            stdout, _stderr = await asyncio.wait_for(
                proc.communicate(stdin_line.encode("utf-8")), timeout
            )
        except TimeoutError as exc:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            raise RunnerTimeout() from exc
        except asyncio.CancelledError:
            # Client went away: do not leave claude running and holding a slot.
            if proc.returncode is None:
                proc.kill()
            raise

        if proc.returncode != 0:
            raise RunnerError(f"claude termino con codigo {proc.returncode}")
        return _parse_stdout(stdout, model)


def _parse_stdout(stdout: bytes, requested_model: str) -> RunResult:
    result: dict[str, Any] | None = None
    emitted_model: str | None = None
    for raw in stdout.decode("utf-8", errors="replace").splitlines():
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "assistant":
            message = event.get("message")
            if isinstance(message, dict) and isinstance(message.get("model"), str):
                emitted_model = message["model"]
        elif event.get("type") == "result":
            result = event

    if result is None:
        raise RunnerError("claude no devolvio una linea de resultado")
    if result.get("is_error"):
        raise RunnerError("claude devolvio un error de ejecucion")

    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    text = result.get("result")
    return RunResult(
        text=text if isinstance(text, str) else "",
        model=emitted_model or requested_model,
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
    )
