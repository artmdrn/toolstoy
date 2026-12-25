import json
from io import BytesIO

import anthropic
import httpx2
import pytest
from PIL import Image
from pydantic import ValidationError

import ai

ANSWER = {"name_ru": "Дрель", "name_en": "Drill", "category": "drill", "confidence": "high",
          "synonyms_ru": ["шуруповёрт"], "synonyms_en": []}


def photo(size=(2000, 1000)):
    buf = BytesIO()
    Image.new("RGB", size, "red").save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture
def claude(monkeypatch):
    """The real SDK with a canned HTTP response; returns the request bodies it sent."""
    sent = []
    reply = {"text": json.dumps(ANSWER), "stop_reason": "end_turn"}

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "m",
            "content": [{"type": "text", "text": reply["text"]}],
            "stop_reason": reply["stop_reason"], "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })

    client = anthropic.Anthropic(api_key="test", http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    monkeypatch.setattr(ai, "get_client", lambda: client)
    return sent, reply


def test_recognises_a_tool(claude):
    sent, _ = claude
    assert ai.recognize_tool(photo()) == ANSWER
    body, = sent
    assert body["model"] == ai.DEFAULT_MODEL
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert not {"temperature", "top_p", "tool_choice"} & body.keys()  # rejected by current models


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_unusable_answers_raise(claude, stop_reason):
    _, reply = claude
    reply.update(text="{", stop_reason=stop_reason)
    with pytest.raises((ai.RecognitionError, ValidationError)):
        ai.recognize_tool(photo())


def test_photos_are_shrunk_but_never_enlarged():
    assert Image.open(BytesIO(ai.compress_image(photo()))).size == (768, 384)
    assert Image.open(BytesIO(ai.compress_image(photo((100, 50))))).size == (100, 50)
