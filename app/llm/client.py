"""Gemini client: JSON output, retries on rate limits, and an on-disk cache so the
same prompt is never paid for twice (this also makes evaluation runs repeatable)."""
import hashlib
import json
import time
from pathlib import Path
from typing import Callable, Protocol

import httpx


class LLMError(Exception):
    pass


class LLM(Protocol):
    def complete_json(self, system: str, user: str) -> str: ...


class GeminiClient:
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, api_key: str, model: str, *, cache_dir: str | Path = ".llm_cache",
                 http: httpx.Client | None = None, max_retries: int = 3,
                 sleep: Callable[[float], None] = time.sleep,
                 fallback_models: list[str] | None = None):
        if not api_key:
            raise LLMError("GEMINI_API_KEY is empty")
        if not model:
            raise LLMError("GEMINI_MODEL is empty; run: python -m scripts.list_models")
        self.api_key = api_key
        self.model = model.removeprefix("models/")
        self.fallback_models = [m.strip().removeprefix("models/") for m in (fallback_models or []) if m.strip()]
        self.model_used = self.model
        self.cache_dir = Path(cache_dir)
        self.http = http or httpx.Client(timeout=90)
        self.max_retries = max_retries
        self.sleep = sleep
        self.calls = 0        # real requests sent
        self.cache_hits = 0

    def _cache_path(self, system: str, user: str) -> Path:
        digest = hashlib.sha256(json.dumps([self.model, system, user]).encode()).hexdigest()
        return self.cache_dir / f"{digest}.json"

    def complete_json(self, system: str, user: str) -> str:
        path = self._cache_path(system, user)
        if path.exists():
            self.cache_hits += 1
            return json.loads(path.read_text())["text"]

        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
        }
        problems = []
        for model in [self.model, *self.fallback_models]:
            text, problem = self._try_model(model, body)
            if text is not None:
                self.model_used = model
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"text": text}))
                return text
            problems.append(f"{model}: {problem}")
        raise LLMError("every model failed after retries: " + " | ".join(problems))

    def _try_model(self, model: str, body: dict) -> tuple[str | None, str]:
        """Returns (text, '') on success or (None, reason) when this model stays unavailable."""
        reason = "no attempt made"
        for attempt in range(self.max_retries + 1):
            self.calls += 1
            try:
                r = self.http.post(self.URL.format(model=model), json=body, headers={"x-goog-api-key": self.api_key})
            except httpx.TransportError as exc:  # timeout, dropped connection, DNS problem
                reason = f"no answer ({type(exc).__name__})"
                if attempt < self.max_retries:
                    self.sleep(min(5 * 2 ** attempt, 30))
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                reason = f"{r.status_code} {self._message(r)}"
                try:
                    wait = float(r.headers.get("retry-after", ""))
                except ValueError:
                    wait = min(5 * 2 ** attempt, 60)
                if attempt < self.max_retries:
                    self.sleep(wait)
                continue
            if r.status_code == 404:  # model retired or unknown: skip to the next one
                return None, f"404 {self._message(r)}"
            if r.status_code >= 400:
                raise LLMError(f"Gemini returned {r.status_code} for {model}: {r.text[:300]}")
            return self._extract_text(r.json()), ""
        return None, reason

    @staticmethod
    def _message(r: httpx.Response) -> str:
        try:
            return str(r.json()["error"]["message"])[:160]
        except Exception:
            return r.text[:160]

    @staticmethod
    def _extract_text(data: dict) -> str:
        candidates = data.get("candidates") or []
        if not candidates:
            raise LLMError(f"Gemini returned no answer: {json.dumps(data)[:300]}")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        if not text.strip():
            raise LLMError(f"Gemini answer was empty (finish reason: {candidates[0].get('finishReason')})")
        return text
