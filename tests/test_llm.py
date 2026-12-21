import json

import httpx
import pytest

from app.llm.client import GeminiClient, LLMError


def make_client(handler, tmp_path, **kw):
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return GeminiClient("secret-key", "models/test-model", cache_dir=tmp_path, http=http,
                        sleep=lambda s: None, **kw)


def answer(text, thought=None):
    parts = ([{"text": thought, "thought": True}] if thought else []) + [{"text": text}]
    return httpx.Response(200, json={"candidates": [{"content": {"parts": parts}}]})


def test_returns_text_and_skips_thought_parts(tmp_path):
    seen = {}

    def handler(request):
        seen["key"] = request.headers["x-goog-api-key"]
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return answer('{"ok": true}', thought="thinking...")

    client = make_client(handler, tmp_path)
    assert client.complete_json("sys", "user") == '{"ok": true}'
    assert seen["key"] == "secret-key"
    assert "models/test-model:generateContent" in seen["url"]
    assert seen["body"]["generationConfig"]["responseMimeType"] == "application/json"


def test_identical_prompt_is_cached(tmp_path):
    calls = []

    def handler(request):
        calls.append(1)
        return answer("{}")

    client = make_client(handler, tmp_path)
    client.complete_json("s", "u")
    client.complete_json("s", "u")
    assert len(calls) == 1 and client.cache_hits == 1
    client.complete_json("s", "different")
    assert len(calls) == 2


def test_retries_after_rate_limit(tmp_path):
    responses = [httpx.Response(429, headers={"retry-after": "1"}), httpx.Response(503), answer("{}")]
    client = make_client(lambda request: responses.pop(0), tmp_path)
    assert client.complete_json("s", "u") == "{}"
    assert client.calls == 3


def test_gives_up_after_too_many_failures_and_says_why(tmp_path):
    busy = httpx.Response(503, json={"error": {"message": "high demand right now"}})
    client = make_client(lambda request: busy, tmp_path, max_retries=2)
    with pytest.raises(LLMError) as exc:
        client.complete_json("s", "u")
    assert "503" in str(exc.value) and "high demand" in str(exc.value) and "secret-key" not in str(exc.value)


def test_falls_back_to_the_next_model_when_the_first_is_busy(tmp_path):
    def handler(request):
        if "test-model" in str(request.url):
            return httpx.Response(503, json={"error": {"message": "busy"}})
        return answer('{"from": "backup"}')

    client = make_client(handler, tmp_path, max_retries=1, fallback_models=["models/backup-model"])
    assert client.complete_json("s", "u") == '{"from": "backup"}'
    assert client.model_used == "backup-model"


def test_client_error_is_reported_without_the_key(tmp_path):
    client = make_client(lambda request: httpx.Response(400, text="bad model"), tmp_path)
    with pytest.raises(LLMError) as exc:
        client.complete_json("s", "u")
    assert "secret-key" not in str(exc.value)


def test_empty_answer_is_an_error(tmp_path):
    client = make_client(lambda request: httpx.Response(200, json={"candidates": []}), tmp_path)
    with pytest.raises(LLMError):
        client.complete_json("s", "u")


def test_missing_key_or_model_is_reported():
    with pytest.raises(LLMError):
        GeminiClient("", "m")
    with pytest.raises(LLMError):
        GeminiClient("k", "")


def test_a_timeout_is_retried_and_then_falls_back(tmp_path):
    def handler(request):
        if "test-model" in str(request.url):
            raise httpx.ReadTimeout("no answer", request=request)
        return answer('{"from": "backup"}')

    client = make_client(handler, tmp_path, max_retries=1, fallback_models=["backup-model"])
    assert client.complete_json("s", "u") == '{"from": "backup"}'
    assert client.calls == 3  # two tries on the first model, one on the backup


def test_a_timeout_on_every_model_is_reported_not_raised_raw(tmp_path):
    def handler(request):
        raise httpx.ConnectTimeout("down", request=request)

    client = make_client(handler, tmp_path, max_retries=1)
    with pytest.raises(LLMError) as exc:
        client.complete_json("s", "u")
    assert "ConnectTimeout" in str(exc.value)


def test_a_retired_model_is_skipped_not_fatal(tmp_path):
    def handler(request):
        if "old-model" in str(request.url):
            return httpx.Response(404, json={"error": {"message": "no longer available"}})
        return answer('{"ok": 1}')

    client = make_client(handler, tmp_path, fallback_models=["new-model"])
    client.model = "old-model"
    assert client.complete_json("s", "u") == '{"ok": 1}'
    assert client.model_used == "new-model"


def test_every_model_missing_is_reported(tmp_path):
    client = make_client(lambda request: httpx.Response(404, json={"error": {"message": "gone"}}), tmp_path)
    with pytest.raises(LLMError) as exc:
        client.complete_json("s", "u")
    assert "404" in str(exc.value) and "gone" in str(exc.value)
