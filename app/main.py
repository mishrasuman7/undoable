import psycopg
from fastapi import FastAPI, HTTPException

from app.config import settings

app = FastAPI(title="Undoable")


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/health/db")
def health_db() -> dict:
    try:
        with psycopg.connect(settings.database_url, connect_timeout=3) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"database unreachable: {type(exc).__name__}")
    return {"status": "ok"}
