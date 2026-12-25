"""Tests de la API HTTP compatible con OpenAI (app/main.py)."""

from __future__ import annotations

import base64
import json
import logging
import secrets
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.runner import RunnerError, RunnerTimeout
from tests.conftest import FakeRunner

CHAT = "/v1/chat/completions"
JPEG_B64 = base64.b64encode(b"\xff\xd8\xff fake-jpeg-bytes").decode()


def _chat_body(content: Any = "hola", model: str = "sonnet", **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
    }
    body.update(extra)
    return body


def _assert_openai_error(response: httpx.Response, status: int) -> None:
    assert response.status_code == status
    payload = response.json()
    assert set(payload) == {"error"}
    error = payload["error"]
    assert isinstance(error["message"], str) and error["message"]
    assert isinstance(error["type"], str) and error["type"]
    assert "code" in error


async def test_health_responde_ok_sin_auth_y_sin_llamar_al_runner(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    app = build_app({"BRIDGE_API_KEY": secrets.token_urlsafe(16)})

    async with client_factory(app) as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert fake_runner.calls == []


async def test_models_sin_api_key_configurada_lista_los_alias(
    build_app: Callable[..., Any],
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    async with client_factory(build_app()) as client:
        response = await client.get("/v1/models")

    assert response.status_code == 200
    assert response.json() == {
        "object": "list",
        "data": [
            {"id": "sonnet", "object": "model", "owned_by": "anthropic"},
            {"id": "haiku", "object": "model", "owned_by": "anthropic"},
            {"id": "opus", "object": "model", "owned_by": "anthropic"},
        ],
    }


@pytest.mark.parametrize(
    "headers_factory",
    [
        lambda key: {},
        lambda key: {"Authorization": f"Bearer {secrets.token_urlsafe(16)}"},
        lambda key: {"Authorization": f"Basic {key}"},
        lambda key: {"Authorization": key},
    ],
    ids=["sin_cabecera", "clave_incorrecta", "esquema_basic", "sin_esquema_bearer"],
)
async def test_models_con_auth_invalida_devuelve_401(
    headers_factory: Callable[[str], dict[str, str]],
    build_app: Callable[..., Any],
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    key = secrets.token_urlsafe(16)
    app = build_app({"BRIDGE_API_KEY": key})

    async with client_factory(app) as client:
        response = await client.get("/v1/models", headers=headers_factory(key))

    assert response.status_code == 401


async def test_models_con_api_key_correcta_devuelve_200(
    build_app: Callable[..., Any],
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    key = secrets.token_urlsafe(16)
    app = build_app({"BRIDGE_API_KEY": key})

    async with client_factory(app) as client:
        response = await client.get("/v1/models", headers={"Authorization": f"Bearer {key}"})

    assert response.status_code == 200
    assert [m["id"] for m in response.json()["data"]] == ["sonnet", "haiku", "opus"]


async def test_chat_sin_auth_devuelve_401_y_no_llama_al_runner(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    app = build_app({"BRIDGE_API_KEY": secrets.token_urlsafe(16)})

    async with client_factory(app) as client:
        response = await client.post(CHAT, json=_chat_body())

    assert response.status_code == 401
    assert fake_runner.calls == []


async def test_chat_texto_devuelve_forma_exacta_de_openai(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    app = build_app({"BRIDGE_TIMEOUT_SECONDS": "42"})

    async with client_factory(app) as client:
        response = await client.post(CHAT, json=_chat_body("hola"))

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"].startswith("chatcmpl-")
    assert payload["object"] == "chat.completion"
    assert isinstance(payload["created"], int)
    assert payload["model"] == "sonnet"
    assert payload["choices"] == [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "respuesta de prueba"},
            "finish_reason": "stop",
        }
    ]
    assert payload["usage"] == {
        "prompt_tokens": 11,
        "completion_tokens": 7,
        "total_tokens": 18,
    }

    assert len(fake_runner.calls) == 1
    call = fake_runner.calls[0]
    assert call["model"] == "sonnet"
    assert call["system"] is None
    assert call["timeout"] == 42
    assert json.loads(call["stdin_line"]) == {
        "type": "user",
        "message": {"role": "user", "content": [{"type": "text", "text": "hola"}]},
    }


async def test_chat_con_imagen_envia_bloque_image_al_runner(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    content = [
        {"type": "text", "text": "que prenda es"},
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{JPEG_B64}"},
        },
    ]

    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json=_chat_body(content))

    assert response.status_code == 200
    line = json.loads(fake_runner.calls[0]["stdin_line"])
    assert line["message"]["content"][1] == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/jpeg", "data": JPEG_B64},
    }


async def test_system_se_pasa_como_system_prompt(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    body = {
        "model": "sonnet",
        "messages": [
            {"role": "system", "content": "Eres un estilista."},
            {"role": "user", "content": "hola"},
        ],
    }

    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json=body)

    assert response.status_code == 200
    assert fake_runner.calls[0]["system"] == "Eres un estilista."


async def test_alias_opus_se_respeta(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json=_chat_body(model="opus"))

    assert response.status_code == 200
    assert fake_runner.calls[0]["model"] == "opus"
    assert response.json()["model"] == "opus"


async def test_modelo_no_claude_usa_el_modelo_por_defecto(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    app = build_app({"BRIDGE_DEFAULT_MODEL": "haiku"})

    async with client_factory(app) as client:
        response = await client.post(CHAT, json=_chat_body(model="gpt-4o"))

    assert response.status_code == 200
    assert fake_runner.calls[0]["model"] == "haiku"
    assert response.json()["model"] == "haiku"


async def test_campos_desconocidos_se_ignoran(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    body = _chat_body(
        logprobs=True,
        reasoning_effort="high",
        temperature=0.2,
        max_tokens=256,
        campo_inventado={"a": 1},
    )

    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json=body)

    assert response.status_code == 200
    assert len(fake_runner.calls) == 1


async def test_stream_true_devuelve_400_con_error_openai(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json=_chat_body(stream=True))

    _assert_openai_error(response, 400)
    assert fake_runner.calls == []


async def test_sin_mensaje_user_devuelve_400(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    body = {
        "model": "sonnet",
        "messages": [{"role": "system", "content": "solo sistema"}],
    }

    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json=body)

    _assert_openai_error(response, 400)
    assert fake_runner.calls == []


async def test_lista_de_mensajes_vacia_devuelve_400(
    build_app: Callable[..., Any],
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json={"model": "sonnet", "messages": []})

    _assert_openai_error(response, 400)


async def test_campo_messages_ausente_es_error_de_entrada(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    # Pendiente de confirmar: el encargo no fija si el fallo de validacion
    # de Pydantic debe salir como 400 OpenAI o como el 422 por defecto de FastAPI.
    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json={"model": "sonnet"})

    assert response.status_code in (400, 422)
    assert fake_runner.calls == []


@pytest.mark.parametrize(
    "url",
    ["http://example.com/prenda.jpg", "https://example.com/prenda.jpg"],
)
async def test_url_remota_de_imagen_devuelve_400(
    url: str,
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    content = [{"type": "image_url", "image_url": {"url": url}}]

    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json=_chat_body(content))

    _assert_openai_error(response, 400)
    assert fake_runner.calls == []


async def test_media_type_invalido_devuelve_400(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    content = [
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/svg+xml;base64,{JPEG_B64}"},
        }
    ]

    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json=_chat_body(content))

    _assert_openai_error(response, 400)
    assert fake_runner.calls == []


async def test_base64_invalido_devuelve_400(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    content = [
        {
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64,@@@no-base64@@@"},
        }
    ]

    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json=_chat_body(content))

    _assert_openai_error(response, 400)
    assert fake_runner.calls == []


async def test_cuerpo_mayor_que_limite_devuelve_413(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    app = build_app({"BRIDGE_MAX_REQUEST_BYTES": "200"})

    async with client_factory(app) as client:
        response = await client.post(CHAT, json=_chat_body("x" * 1000))

    _assert_openai_error(response, 413)
    assert fake_runner.calls == []


async def test_timeout_del_runner_devuelve_504(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    fake_runner.exc = RunnerTimeout()

    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json=_chat_body())

    _assert_openai_error(response, 504)


async def test_error_del_runner_devuelve_502_con_mensaje_generico(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
) -> None:
    detalle_interno = f"detalle-interno-{secrets.token_urlsafe(12)}"
    fake_runner.exc = RunnerError(detalle_interno)

    async with client_factory(build_app()) as client:
        response = await client.post(CHAT, json=_chat_body())

    _assert_openai_error(response, 502)
    assert detalle_interno not in response.text


async def test_contenido_de_mensajes_nunca_aparece_en_logs(
    build_app: Callable[..., Any],
    fake_runner: FakeRunner,
    client_factory: Callable[[Any], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    secreto_texto = f"texto-privado-{secrets.token_urlsafe(12)}"
    secreto_imagen = f"{JPEG_B64}{secrets.token_urlsafe(8)}"
    content = [
        {"type": "text", "text": secreto_texto},
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{secreto_imagen}"},
        },
    ]
    caplog.set_level(logging.DEBUG)
    app = build_app()

    async with client_factory(app) as client:
        ok = await client.post(CHAT, json=_chat_body(content))
        fake_runner.exc = RunnerError("fallo")
        ko = await client.post(CHAT, json=_chat_body(content))

    assert ok.status_code == 200
    assert ko.status_code == 502
    assert secreto_texto not in caplog.text
    assert secreto_imagen not in caplog.text
    for record in caplog.records:
        assert secreto_texto not in record.getMessage()
        assert secreto_imagen not in record.getMessage()
