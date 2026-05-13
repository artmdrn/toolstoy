"""
Toolstoy AI — Claude vision для распознавания инструментов.

Экономия токенов:
- Сжимаем до 768px перед отправкой → ~780 image tokens вместо ~5000
- Системный промпт: 35 токенов
- JSON-ответ: ~50 токенов
- Итого: ~865 токенов ≈ $0.002 за распознавание
"""

import anthropic
import base64
import os
import json
from dotenv import load_dotenv
from io import BytesIO
from PIL import Image

load_dotenv()
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
if not ANTHROPIC_API_KEY:
    raise RuntimeError("ANTHROPIC_API_KEY is not set. Put it into .env or export it in the environment.")
client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

MAX_PX = int(os.getenv("IMAGE_MAX_PX", "768"))  # lower = cheaper, e.g. 512 for MVP
JPEG_QUALITY = int(os.getenv("IMAGE_JPEG_QUALITY", "82"))

SYSTEM_PROMPT = (
    "Respond ONLY with valid JSON, no markdown, no explanation. "
    "Schema: {\"name_ru\": string, \"name_en\": string, \"category\": string, "
    "\"confidence\": \"high\"|\"medium\"|\"low\", "
    "\"synonyms_ru\": [string], \"synonyms_en\": [string]}. "
    "synonyms_ru: colloquial, brand, and alternative Russian names (e.g. болгарка→['УШМ','угловая шлифмашина']). "
    "synonyms_en: same in English. Max 5 synonyms each. "
    "Categories: drill, saw, sander, grinder, level, hammer, wrench, "
    "ladder, pressure_washer, compressor, welder, other. "
    "If not a tool, set confidence to low and name_ru to 'не инструмент'."
)

USER_PROMPT = "What tool is shown in the image?"


def compress_image(image_bytes: bytes, max_px: int = MAX_PX) -> bytes:
    """Resize to max_px on longest side, convert to JPEG."""
    img = Image.open(BytesIO(image_bytes))
    img = img.convert("RGB")
    ratio = min(max_px / img.width, max_px / img.height, 1.0)
    if ratio < 1.0:
        new_size = (int(img.width * ratio), int(img.height * ratio))
        img = img.resize(new_size, Image.LANCZOS)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return buf.getvalue()


def _extract_json(raw: str) -> dict:
    """Extract JSON even if the model accidentally adds text or fences."""
    raw = raw.strip().replace("```json", "").replace("```", "").strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise json.JSONDecodeError("No JSON object found", raw, 0)
    return json.loads(raw[start:end + 1])


def recognize_tool(image_bytes: bytes) -> dict:
    """
    Returns:
        {
            "name_ru": "Перфоратор",
            "name_en": "Rotary hammer",
            "category": "drill",
            "confidence": "high"
        }
    """
    compressed = compress_image(image_bytes)
    b64 = base64.standard_b64encode(compressed).decode("utf-8")

    response = client.messages.create(
        model=os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-20250514"),
        max_tokens=300,
        system=SYSTEM_PROMPT,
        messages=[{
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}
                },
                {"type": "text", "text": USER_PROMPT}
            ]
        }]
    )

    raw = response.content[0].text.strip()

    try:
        result = _extract_json(raw)
    except json.JSONDecodeError:
        print(f"[AI] failed to parse response: {raw!r}")
        result = {
            "name_ru": "Неизвестный инструмент",
            "name_en": "Unknown tool",
            "category": "other",
            "confidence": "low",
            "synonyms_ru": [],
            "synonyms_en": [],
        }

    # Normalize missing keys so bot.py can rely on them.
    result.setdefault("name_ru", "Неизвестный инструмент")
    result.setdefault("name_en", "Unknown tool")
    result.setdefault("category", "other")
    result.setdefault("confidence", "low")
    result.setdefault("synonyms_ru", [])
    result.setdefault("synonyms_en", [])

    # Log token usage for cost monitoring
    usage = response.usage
    print(f"[AI] tokens: input={usage.input_tokens} output={usage.output_tokens} "
          f"| original_size={len(image_bytes)//1024}KB compressed_size={len(compressed)//1024}KB max_px={MAX_PX}")

    return result
