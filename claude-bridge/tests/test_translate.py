"""Tests de app/translate.py: traduccion de mensajes OpenAI a bloques Claude."""

from __future__ import annotations

import base64
import json

import pytest

from app.translate import BadRequest, build_input, pick_model, stream_json_line

JPEG_B64 = base64.b64encode(b"\xff\xd8\xff fake-jpeg-bytes").decode()
PNG_B64 = base64.b64encode(b"\x89PNG fake-png-bytes").decode()


def test_texto_simple_se_convierte_en_bloque_text() -> None:
    system, blocks = build_input([{"role": "user", "content": "hola"}])

    assert system is None
    assert blocks == [{"type": "text", "text": "hola"}]


def test_lista_de_partes_texto_se_mantiene_en_orden() -> None:
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "uno"},
                {"type": "text", "text": "dos"},
            ],
        }
    ]

    _, blocks = build_input(messages)

    assert blocks == [
        {"type": "text", "text": "uno"},
        {"type": "text", "text": "dos"},
    ]


def test_imagen_data_url_se_convierte_en_bloque_image() -> None:
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "mira"},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{JPEG_B64}"},
                },
            ],
        }
    ]

    _, blocks = build_input(messages)

    assert blocks == [
        {"type": "text", "text": "mira"},
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/jpeg",
                "data": JPEG_B64,
            },
        },
    ]


@pytest.mark.parametrize("media_type", ["image/jpeg", "image/png", "image/webp", "image/gif"])
def test_media_types_permitidos_se_aceptan(media_type: str) -> None:
    messages = [
        {
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{media_type};base64,{PNG_B64}"},
                }
            ],
        }
    ]

    _, blocks = build_input(messages)

    assert blocks[0]["source"]["media_type"] == media_type


def test_mensajes_system_se_unen_con_doble_salto_y_no_son_bloques() -> None:
    messages = [
        {"role": "system", "content": "Regla A"},
        {"role": "system", "content": [{"type": "text", "text": "Regla B"}]},
        {"role": "user", "content": "hola"},
    ]

    system, blocks = build_input(messages)

    assert system == "Regla A\n\nRegla B"
    assert blocks == [{"type": "text", "text": "hola"}]


def test_texto_assistant_se_antepone_con_prefijo_y_conserva_orden() -> None:
    messages = [
        {"role": "user", "content": "hola"},
        {"role": "assistant", "content": "respuesta previa"},
        {"role": "user", "content": "siguiente"},
    ]

    _, blocks = build_input(messages)

    assert blocks == [
        {"type": "text", "text": "hola"},
        {"type": "text", "text": "[assistant] respuesta previa"},
        {"type": "text", "text": "siguiente"},
    ]


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/prenda.jpg",
        "https://example.com/prenda.jpg",
        "file:///etc/passwd",
    ],
)
def test_url_no_data_se_rechaza(url: str) -> None:
    messages = [
        {
            "role": "user",
            "content": [{"type": "image_url", "image_url": {"url": url}}],
        }
    ]

    with pytest.raises(BadRequest):
        build_input(messages)


@pytest.mark.parametrize(
    "media_type",
    ["image/svg+xml", "image/bmp", "application/pdf"],
)
def test_media_type_no_permitido_se_rechaza(media_type: str) -> None:
    messages = [
        {
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{media_type};base64,{PNG_B64}"},
                }
            ],
        }
    ]

    with pytest.raises(BadRequest):
        build_input(messages)


def test_base64_invalido_se_rechaza() -> None:
    messages = [
        {
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/jpeg;base64,@@no-es-base64@@"},
                }
            ],
        }
    ]

    with pytest.raises(BadRequest):
        build_input(messages)


def test_sin_mensaje_user_se_rechaza() -> None:
    with pytest.raises(BadRequest):
        build_input([{"role": "system", "content": "solo sistema"}])


def test_lista_de_mensajes_vacia_se_rechaza() -> None:
    with pytest.raises(BadRequest):
        build_input([])


def test_bad_request_es_value_error() -> None:
    assert issubclass(BadRequest, ValueError)


@pytest.mark.parametrize(
    ("requested", "has_images"),
    [
        ("sonnet", False),
        ("haiku", False),
        ("opus", True),
        ("claude-sonnet-4-5", False),
        ("claude-opus-4-1", True),
    ],
)
def test_pick_model_respeta_alias_o_id_claude(requested: str, has_images: bool) -> None:
    assert pick_model(requested, has_images, "haiku") == requested


@pytest.mark.parametrize("requested", ["gpt-4o", None, ""])
def test_pick_model_usa_default_si_no_es_modelo_claude(requested: str | None) -> None:
    assert pick_model(requested, False, "haiku") == "haiku"


def test_stream_json_line_produce_una_sola_linea_json_terminada_en_salto() -> None:
    content = [
        {"type": "text", "text": "linea\nnueva"},
        {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": PNG_B64},
        },
    ]

    line = stream_json_line(content)

    assert line.endswith("\n")
    assert line.count("\n") == 1
    assert json.loads(line) == {
        "type": "user",
        "message": {"role": "user", "content": content},
    }
