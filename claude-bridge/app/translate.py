"""Traduccion de mensajes OpenAI (chat completions) a bloques de Claude Code."""

from __future__ import annotations

import json
import re
from typing import Any

MODEL_ALIASES = frozenset({"sonnet", "haiku", "opus"})
_CLAUDE_MODEL_ID = re.compile(r"claude-[a-z0-9.-]+")
_DATA_URL = re.compile(r"data:(image/(?:jpeg|png|webp|gif));base64,([A-Za-z0-9+/_=-]+)")


class BadRequest(ValueError):
    """Entrada no valida; se devuelve como 400 al cliente."""


def build_input(messages: list[dict[str, Any]]) -> tuple[str | None, list[dict[str, Any]]]:
    """Devuelve (system, bloques de contenido) a partir de los mensajes OpenAI."""
    if not isinstance(messages, list) or not messages:
        raise BadRequest("messages debe ser una lista no vacia")

    system_parts: list[str] = []
    blocks: list[dict[str, Any]] = []
    has_user = False
    for message in messages:
        if not isinstance(message, dict):
            raise BadRequest("cada mensaje debe ser un objeto")
        role = message.get("role")
        content = message.get("content")
        if role == "system":
            system_parts.extend(_text_parts(content))
        elif role == "user":
            has_user = True
            blocks.extend(_user_blocks(content))
        elif role == "assistant":
            blocks.extend(
                {"type": "text", "text": f"[assistant] {text}"} for text in _text_parts(content)
            )
        else:
            raise BadRequest("rol de mensaje no soportado")

    if not has_user:
        raise BadRequest("se requiere al menos un mensaje de usuario")
    system = "\n\n".join(system_parts) if system_parts else None
    return system, blocks


def _text_parts(content: Any) -> list[str]:
    """Textos de un contenido solo-texto (cadena o lista de partes text)."""
    if content is None:
        return []
    if isinstance(content, str):
        return [content] if content else []
    if isinstance(content, list):
        texts: list[str] = []
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "text":
                raise BadRequest("solo se admiten partes de tipo text en este rol")
            text = part.get("text")
            if not isinstance(text, str):
                raise BadRequest("parte text sin texto valido")
            if text:
                texts.append(text)
        return texts
    raise BadRequest("content debe ser cadena o lista")


def _user_blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if not isinstance(content, list):
        raise BadRequest("content debe ser cadena o lista")
    blocks: list[dict[str, Any]] = []
    for part in content:
        if not isinstance(part, dict):
            raise BadRequest("cada parte del contenido debe ser un objeto")
        kind = part.get("type")
        if kind == "text":
            text = part.get("text")
            if not isinstance(text, str):
                raise BadRequest("parte text sin texto valido")
            if text:
                blocks.append({"type": "text", "text": text})
        elif kind == "image_url":
            blocks.append(_image_block(part.get("image_url")))
        else:
            raise BadRequest("tipo de contenido no soportado")
    return blocks


def _image_block(image_url: Any) -> dict[str, Any]:
    url = image_url.get("url") if isinstance(image_url, dict) else None
    if not isinstance(url, str):
        raise BadRequest("image_url sin url valida")
    if not url.startswith("data:"):
        raise BadRequest("solo se admiten imagenes data: en base64")
    match = _DATA_URL.fullmatch(url)
    if match is None:
        raise BadRequest("data URL no valida: tipo de imagen no permitido o base64 invalido")
    media_type, data = match.group(1), match.group(2)
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": media_type, "data": data},
    }


def pick_model(requested: str | None, has_images: bool, default: str) -> str:
    """Alias o id claude-* se respetan; cualquier otro valor usa el modelo por defecto.

    `has_images` no altera la seleccion; se conserva por compatibilidad de firma.
    """
    if requested and (requested in MODEL_ALIASES or _CLAUDE_MODEL_ID.fullmatch(requested)):
        return requested
    return default


def stream_json_line(content: list[dict[str, Any]]) -> str:
    """Una linea NDJSON con un mensaje de usuario para el modo stream-json de entrada."""
    payload = {"type": "user", "message": {"role": "user", "content": content}}
    return json.dumps(payload) + "\n"
