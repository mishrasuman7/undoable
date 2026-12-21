"""Lists the Gemini models your key can use. Put one name in .env as GEMINI_MODEL=
Run from the project root:  python -m scripts.list_models
"""
import sys

import httpx

from app.config import settings


def main() -> int:
    if not settings.gemini_api_key:
        print("GEMINI_API_KEY is empty in .env")
        return 1
    r = httpx.get("https://generativelanguage.googleapis.com/v1beta/models",
                  headers={"x-goog-api-key": settings.gemini_api_key}, params={"pageSize": 200}, timeout=20)
    if r.status_code != 200:
        print(f"Gemini returned {r.status_code}: {r.text[:200]}")
        return 1
    for m in r.json().get("models", []):
        if "generateContent" in m.get("supportedGenerationMethods", []):
            print(m["name"].removeprefix("models/"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
