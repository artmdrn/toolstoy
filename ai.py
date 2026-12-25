"""
Toolstoy AI — Claude vision для распознавания инструментов.

- Фото сжимается до 768px перед отправкой, чтобы не платить за лишние токены.
- Ответ приходит сразу по схеме (structured outputs), разбирать текст не нужно.
- Клиент создаётся при первом фото: без ключа бот работает, просто название
  инструмента вводится вручную.
"""

import base64
import logging
import os
from functools import lru_cache
from io import BytesIO
from typing import Literal

import anthropic
from PIL import Image, ImageOps
from pydantic import BaseModel

log = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-sonnet-5-6"
MAX_TOKENS = 16000  # потолок вместе с размышлениями модели; оплачивается только использованное

SYSTEM_PROMPT = (
    "You identify tools in photos for a Russian-speaking neighbourhood tool-sharing service. "
    "name_ru is the common Russian name, name_en the English one. "
    "synonyms_ru: colloquial, brand, and alternative Russian names "
    "(e.g. болгарка → УШМ, угловая шлифмашина). synonyms_en: the same in English. "
    "At most 5 synonyms in each list. "
    "If the photo does not show a tool, set confidence to low and name_ru to 'не инструмент'."
)

USER_PROMPT = "What tool is shown in the image?"


class RecognitionError(Exception):
    """Claude did not return a usable answer for this photo."""


class Tool(BaseModel):
    name_ru: str
    name_en: str
    category: Literal[
        "drill", "saw", "sander", "grinder", "level", "hammer", "wrench",
        "ladder", "pressure_washer", "compressor", "welder", "other",
    ]
    confidence: Literal["high", "medium", "low"]
    synonyms_ru: list[str]
    synonyms_en: list[str]


@lru_cache(maxsize=1)
def get_client() -> anthropic.Anthropic:
    return anthropic.Anthropic(timeout=60.0, max_retries=2)


def compress_image(image_bytes: bytes, max_px: int | None = None) -> bytes:
    """Rotate as the camera intended, shrink to max_px on the longest side, convert to JPEG."""
    max_px = max_px or int(os.getenv("IMAGE_MAX_PX") or 768)
    quality = int(os.getenv("IMAGE_JPEG_QUALITY") or 82)
    img = ImageOps.exif_transpose(Image.open(BytesIO(image_bytes))).convert("RGB")
    img.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def recognize_tool(image_bytes: bytes) -> dict:
    """Blocking call: run it in a thread. Raises if there is no usable answer."""
    compressed = compress_image(image_bytes)

    response = get_client().messages.parse(
        model=os.getenv("ANTHROPIC_MODEL") or DEFAULT_MODEL,
        max_tokens=MAX_TOKENS,
        output_config={"effort": "low"},
        output_format=Tool,
        system=SYSTEM_PROMPT,
        messages=[{
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/jpeg",
                        "data": base64.standard_b64encode(compressed).decode("ascii"),
                    },
                },
                {"type": "text", "text": USER_PROMPT},
            ],
        }],
    )

    log.info(
        "Claude tokens: input=%s output=%s | photo %sKB -> %sKB",
        response.usage.input_tokens, response.usage.output_tokens,
        len(image_bytes) // 1024, len(compressed) // 1024,
    )
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise RecognitionError(f"stop_reason={response.stop_reason}")
    return response.parsed_output.model_dump()
