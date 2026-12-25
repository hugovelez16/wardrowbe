"""API HTTP compatible con OpenAI que reenvia las peticiones al runner de Claude."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import Settings
from app.runner import ClaudeRunner, RunnerError, RunnerTimeout
from app.translate import BadRequest, build_input, pick_model, stream_json_line

logger = logging.getLogger("claude_bridge")

MODEL_IDS = ("sonnet", "haiku", "opus")


def _error(status: int, message: str, error_type: str, code: str | None = None) -> JSONResponse:
    body = {"error": {"message": message, "type": error_type, "code": code}}
    return JSONResponse(status_code=status, content=body)


def _is_authorized(request: Request, api_key: str) -> bool:
    if not api_key:
        return True
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        return False
    return hmac.compare_digest(token.encode("utf-8"), api_key.encode("utf-8"))


async def _read_limited(request: Request, limit: int) -> bytes | None:
    """Lee el cuerpo en streaming; devuelve None si supera el limite."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def create_app(settings: Settings, runner: ClaudeRunner) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    semaphore = asyncio.Semaphore(settings.max_concurrency)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/models")
    async def models(request: Request) -> JSONResponse:
        if not _is_authorized(request, settings.api_key):
            return _unauthorized()
        data = [{"id": mid, "object": "model", "owned_by": "anthropic"} for mid in MODEL_IDS]
        return JSONResponse({"object": "list", "data": data})

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request) -> JSONResponse:
        if not _is_authorized(request, settings.api_key):
            return _unauthorized()
        raw = await _read_limited(request, settings.max_request_bytes)
        if raw is None:
            return _error(413, "el cuerpo de la peticion supera el limite", "invalid_request_error")
        try:
            body = json.loads(raw)
        except ValueError:
            return _error(400, "el cuerpo no es JSON valido", "invalid_request_error")
        if not isinstance(body, dict):
            return _error(400, "el cuerpo debe ser un objeto JSON", "invalid_request_error")
        if body.get("stream"):
            return _error(400, "stream no esta soportado", "invalid_request_error", "stream")
        if "messages" not in body:
            return _error(400, "messages es obligatorio", "invalid_request_error")

        requested = body.get("model") if isinstance(body.get("model"), str) else None
        model = pick_model(requested, _has_images(body["messages"]), settings.default_model)
        try:
            system, blocks = build_input(body["messages"])
        except BadRequest as exc:
            return _error(400, str(exc), "invalid_request_error")
        stdin_line = stream_json_line(blocks)

        async with semaphore:
            try:
                result = await runner.run(
                    model=model,
                    system=system,
                    stdin_line=stdin_line,
                    timeout=settings.timeout_seconds,
                )
            except RunnerTimeout:
                logger.warning("[WARNING] tiempo agotado en el runner")
                return _error(504, "tiempo agotado al generar la respuesta", "timeout_error")
            except RunnerError as exc:
                logger.warning("[WARNING] fallo del runner: %s", type(exc).__name__)
                return _error(502, "fallo al generar la respuesta", "upstream_error")

        return JSONResponse(
            {
                "id": f"chatcmpl-{secrets.token_hex(12)}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": result.text},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": result.input_tokens,
                    "completion_tokens": result.output_tokens,
                    "total_tokens": result.input_tokens + result.output_tokens,
                },
            }
        )

    return app


def _unauthorized() -> JSONResponse:
    return _error(401, "API key invalida o ausente", "authentication_error", "invalid_api_key")


def _has_images(messages: Any) -> bool:
    if not isinstance(messages, list):
        return False
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "image_url" for part in content
        ):
            return True
    return False
