"""Step 0 check: confirms the database and each external service can be reached.

Run from the project root:  python -m scripts.check_connections
Only harmless read calls are made.
"""
import sys

import httpx
import psycopg

from app.config import settings


def check_db() -> str:
    with psycopg.connect(settings.database_url, connect_timeout=3) as conn:
        row = conn.execute("SELECT version()").fetchone()
    return str(row[0]).split(",")[0]


def check_stripe() -> str:
    key = settings.stripe_secret_key
    if not key:
        raise RuntimeError("STRIPE_SECRET_KEY is empty")
    if not key.startswith(("sk_test_", "rk_test_")):
        raise RuntimeError("key is not a TEST mode key; refusing to use it")
    r = httpx.get("https://api.stripe.com/v1/balance", auth=(key, ""), timeout=10)
    r.raise_for_status()
    return f"test mode, livemode={r.json().get('livemode')}"


def check_github() -> str:
    if not settings.github_token or not settings.github_repo:
        raise RuntimeError("GITHUB_TOKEN or GITHUB_REPO is empty")
    r = httpx.get(
        f"https://api.github.com/repos/{settings.github_repo}",
        headers={
            "Authorization": f"Bearer {settings.github_token}",
            "Accept": "application/vnd.github+json",
        },
        timeout=10,
    )
    r.raise_for_status()
    data = r.json()
    return f"{data['full_name']} (private={data['private']})"


def check_gemini() -> str:
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is empty")
    r = httpx.get(
        "https://generativelanguage.googleapis.com/v1beta/models",
        headers={"x-goog-api-key": settings.gemini_api_key},
        timeout=10,
    )
    r.raise_for_status()
    return f"{len(r.json().get('models', []))} models visible"


CHECKS = [
    ("PostgreSQL", check_db, True),
    ("Stripe (test mode)", check_stripe, True),
    ("GitHub test repo", check_github, True),
    ("Gemini API", check_gemini, False),  # optional until Step 3
]


def main() -> int:
    failed = False
    for name, fn, required in CHECKS:
        try:
            detail = fn()
            print(f"PASS  {name}: {detail}")
        except Exception as exc:
            label = "FAIL" if required else "WARN"
            print(f"{label}  {name}: {type(exc).__name__}: {exc}")
            failed = failed or required
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
