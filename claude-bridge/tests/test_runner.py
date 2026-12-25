"""Tests de app/runner.py: SubprocessRunner con proceso falso.

Se parchea `app.runner.asyncio.create_subprocess_exec`; no se ejecuta
ningun binario `claude` real ni hay red.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from typing import Any

import pytest

from app.runner import RunnerError, RunnerTimeout, RunResult, SubprocessRunner

PATCH_TARGET = "app.runner.asyncio.create_subprocess_exec"
ASSISTANT_MODEL = "claude-sonnet-4-5-20250929"


class FakeStdin:
    def __init__(self) -> None:
        self.buffer = b""
        self.closed = False

    def write(self, data: bytes | str) -> None:
        self.buffer += data if isinstance(data, bytes) else data.encode("utf-8")

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


class FakeProcess:
    """Proceso falso. Si `hang` es True, nunca termina hasta que se mata."""

    def __init__(self, stdout: bytes, returncode: int = 0, hang: bool = False) -> None:
        self.stdin = FakeStdin()
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self._exit_code = returncode
        self._exited = asyncio.Event()
        self.returncode: int | None = None
        self.killed = False
        self.terminated = False
        if not hang:
            self.stdout.feed_data(stdout)
            self.stdout.feed_eof()
            self.stderr.feed_eof()
            self.returncode = returncode
            self._exited.set()

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        if input is not None:
            self.stdin.write(input)
        self.stdin.close()
        out = await self.stdout.read()
        err = await self.stderr.read()
        await self.wait()
        return out, err

    async def wait(self) -> int:
        await self._exited.wait()
        assert self.returncode is not None
        return self.returncode

    def _finish(self, code: int) -> None:
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        if self.returncode is None:
            self.returncode = code
        self._exited.set()

    def kill(self) -> None:
        self.killed = True
        self._finish(-9)

    def terminate(self) -> None:
        self.terminated = True
        self._finish(-15)


def _ndjson(*objs: dict[str, Any]) -> bytes:
    return "".join(json.dumps(o) + "\n" for o in objs).encode("utf-8")


def _assistant(model: str = ASSISTANT_MODEL) -> dict[str, Any]:
    return {
        "type": "assistant",
        "message": {
            "model": model,
            "role": "assistant",
            "content": [{"type": "text", "text": "hola"}],
        },
    }


def _result(
    text: str = "hola", is_error: bool = False, inp: int = 12, out: int = 3
) -> dict[str, Any]:
    return {
        "type": "result",
        "subtype": "error_during_execution" if is_error else "success",
        "is_error": is_error,
        "result": text,
        "usage": {"input_tokens": inp, "output_tokens": out},
    }


def _user_line(content: list[dict[str, Any]]) -> str:
    return json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"


@pytest.fixture
def fake_exec(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Instala un create_subprocess_exec falso que devuelve el proceso dado."""

    def _install(proc: FakeProcess) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []

        async def _fake_exec(*argv: str, **kwargs: Any) -> FakeProcess:
            calls.append({"argv": list(argv), **kwargs})
            return proc

        monkeypatch.setattr(PATCH_TARGET, _fake_exec)
        return calls

    return _install


def _value_after(argv: list[str], flag: str) -> str:
    index = argv.index(flag)
    return argv[index + 1]


async def test_argv_incluye_flags_obligatorios_y_modelo(fake_exec: Any) -> None:
    proc = FakeProcess(_ndjson(_assistant(), _result()))
    calls = fake_exec(proc)

    await SubprocessRunner("claude").run(
        model="opus",
        system="Eres un estilista.",
        stdin_line=_user_line([{"type": "text", "text": "hola"}]),
        timeout=5,
    )

    argv = calls[0]["argv"]
    assert argv[0] == "claude"
    assert "-p" in argv
    assert _value_after(argv, "--input-format") == "stream-json"
    assert _value_after(argv, "--output-format") == "stream-json"
    assert "--verbose" in argv
    assert _value_after(argv, "--tools") == ""
    assert _value_after(argv, "--setting-sources") == ""
    assert "--strict-mcp-config" in argv
    assert "--no-session-persistence" in argv
    assert _value_after(argv, "--model") == "opus"
    assert _value_after(argv, "--system-prompt") == "Eres un estilista."


async def test_sin_system_usa_system_prompt_por_defecto(fake_exec: Any) -> None:
    proc = FakeProcess(_ndjson(_assistant(), _result()))
    calls = fake_exec(proc)

    await SubprocessRunner("claude").run(
        model="sonnet",
        system=None,
        stdin_line=_user_line([{"type": "text", "text": "hola"}]),
        timeout=5,
    )

    argv = calls[0]["argv"]
    assert _value_after(argv, "--system-prompt") == "You are a helpful assistant."
    assert _value_after(argv, "--model") == "sonnet"


async def test_argv_nunca_incluye_flags_prohibidos(fake_exec: Any) -> None:
    proc = FakeProcess(_ndjson(_assistant(), _result()))
    calls = fake_exec(proc)

    await SubprocessRunner("claude").run(
        model="sonnet",
        system="sistema",
        stdin_line=_user_line([{"type": "text", "text": "hola"}]),
        timeout=5,
    )

    argv = calls[0]["argv"]
    assert "--allowedTools" not in argv
    assert "--dangerously-skip-permissions" not in argv
    assert "--permission-mode" not in argv
    assert not any("allowedTools" in arg for arg in argv)
    assert not any("dangerously-skip-permissions" in arg for arg in argv)


async def test_stdin_recibe_exactamente_la_linea_pasada(fake_exec: Any) -> None:
    proc = FakeProcess(_ndjson(_assistant(), _result()))
    fake_exec(proc)
    line = _user_line([{"type": "text", "text": "linea\nnueva"}])

    await SubprocessRunner("claude").run(model="sonnet", system=None, stdin_line=line, timeout=5)

    assert proc.stdin.buffer.decode("utf-8") == line


async def test_parsea_texto_usage_y_modelo_de_la_salida(fake_exec: Any) -> None:
    proc = FakeProcess(
        _ndjson(
            {"type": "system", "subtype": "init"},
            _assistant(),
            _result(text="hola", inp=12, out=3),
        )
    )
    fake_exec(proc)

    result = await SubprocessRunner("claude").run(
        model="sonnet",
        system=None,
        stdin_line=_user_line([{"type": "text", "text": "hola"}]),
        timeout=5,
    )

    assert isinstance(result, RunResult)
    assert result.text == "hola"
    assert result.model == ASSISTANT_MODEL
    assert result.input_tokens == 12
    assert result.output_tokens == 3


async def test_is_error_lanza_runner_error_sin_filtrar_contenido(
    fake_exec: Any,
) -> None:
    secreto_salida = f"salida-{secrets.token_urlsafe(12)}"
    secreto_imagen = f"imagen-{secrets.token_urlsafe(12)}"
    proc = FakeProcess(_ndjson(_result(text=secreto_salida, is_error=True)))
    fake_exec(proc)
    line = _user_line([{"type": "image", "source": {"type": "base64", "data": secreto_imagen}}])

    with pytest.raises(RunnerError) as exc_info:
        await SubprocessRunner("claude").run(
            model="sonnet", system=None, stdin_line=line, timeout=5
        )

    assert secreto_salida not in str(exc_info.value)
    assert secreto_imagen not in str(exc_info.value)


async def test_exit_distinto_de_cero_lanza_runner_error(fake_exec: Any) -> None:
    proc = FakeProcess(_ndjson(_assistant(), _result()), returncode=1)
    fake_exec(proc)

    with pytest.raises(RunnerError):
        await SubprocessRunner("claude").run(
            model="sonnet",
            system=None,
            stdin_line=_user_line([{"type": "text", "text": "hola"}]),
            timeout=5,
        )


async def test_sin_linea_result_lanza_runner_error(fake_exec: Any) -> None:
    proc = FakeProcess(_ndjson(_assistant()), returncode=0)
    fake_exec(proc)

    with pytest.raises(RunnerError):
        await SubprocessRunner("claude").run(
            model="sonnet",
            system=None,
            stdin_line=_user_line([{"type": "text", "text": "hola"}]),
            timeout=5,
        )


async def test_timeout_lanza_runner_timeout_y_mata_el_proceso(fake_exec: Any) -> None:
    proc = FakeProcess(b"", hang=True)
    fake_exec(proc)

    with pytest.raises(RunnerTimeout):
        await SubprocessRunner("claude").run(
            model="sonnet",
            system=None,
            stdin_line=_user_line([{"type": "text", "text": "hola"}]),
            timeout=0.05,
        )

    assert proc.killed or proc.terminated


async def test_entorno_del_hijo_solo_incluye_variables_permitidas(
    fake_exec: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = f"oauth-{secrets.token_urlsafe(16)}"
    api_key = f"bridge-{secrets.token_urlsafe(16)}"
    otro = f"otro-{secrets.token_urlsafe(8)}"
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", token)
    monkeypatch.setenv("BRIDGE_API_KEY", api_key)
    monkeypatch.setenv("LANG", "es_ES.UTF-8")
    monkeypatch.setenv("LC_ALL", "es_ES.UTF-8")
    monkeypatch.setenv("CLAUDE_BRIDGE_OTRO_SECRETO", otro)

    proc = FakeProcess(_ndjson(_assistant(), _result()))
    calls = fake_exec(proc)

    await SubprocessRunner("claude").run(
        model="sonnet",
        system=None,
        stdin_line=_user_line([{"type": "text", "text": "hola"}]),
        timeout=5,
    )

    env = calls[0]["env"]
    assert env is not None
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == token
    assert "PATH" in env
    assert env["LANG"] == "es_ES.UTF-8"
    assert env["LC_ALL"] == "es_ES.UTF-8"
    assert "BRIDGE_API_KEY" not in env
    assert "CLAUDE_BRIDGE_OTRO_SECRETO" not in env
    assert api_key not in env.values()
    assert otro not in env.values()
