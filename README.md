# Undoable

Recovery layer for AI agents. Step 0: project setup.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env             # Windows: copy .env.example .env
docker compose up -d
```

Fill in `.env`, then:

```bash
python -m pytest
python -m scripts.check_connections
uvicorn app.main:app --reload    # open http://127.0.0.1:8000/health and /health/db
```
