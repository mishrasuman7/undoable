"""The web API and the page. Everything the dashboard does goes through here."""
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Literal

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app.agent.intake import IntakeError, parse_order_text
from app.api.jobs import JobBusy, Jobs, RateLimiter
from app.api.supervisor import WorkerSupervisor
from app.api.views import contracts_view, run_detail, run_view, world_state
from app.config import settings
from app.contracts.operations import OPERATIONS
from app.engine.report import build_report
from app.engine.verify import Verifier
from app.ledger.store import LedgerError
from app.scenarios import SCENARIOS, Demo, MissingContracts, require_contracts, run_scenario
from app.world import faults
from app.world.db import connect, reset_world
from app.world.registry import run_operation

ROOT = Path(__file__).resolve().parent.parent.parent
PAGE = ROOT / "app" / "web" / "index.html"

FAULT_CHOICES = {
    "ticket_fails": [("github.create_issue", "fail_before")],
    "payment_reply_lost": [("payments.charge", "lose_response")],
    "email_fails": [("email.send", "fail_before")],
    "email_fails_and_worker_killed": [("email.send", "fail_before"), ("payments.refund", "crash_after")],
}


class OrderBody(BaseModel):
    sku: str = "WIDGET-1"
    qty: int = Field(default=2, ge=1, le=10)
    amount_cents: int = Field(default=2500, ge=1, le=1_000_000)
    customer_email: str = "ada@example.com"
    notes: str = Field(default="", max_length=200)
    create_issue: bool = True
    notify_customer: bool = True
    pre_approve_by: str | None = Field(default=None, max_length=60)
    problem: Literal[tuple(FAULT_CHOICES)] | None = None


class ByBody(BaseModel):
    by: str = Field(min_length=1, max_length=60)


class OverrideBody(ByBody):
    effect_id: int


class FaultBody(BaseModel):
    operation: str
    mode: Literal["fail_before", "lose_response", "crash_before", "crash_after"]
    times: int = Field(default=1, ge=1, le=5)


class IntakeBody(BaseModel):
    text: str = Field(min_length=3, max_length=500)


def default_llm():
    from app.llm.client import GeminiClient
    if not (settings.gemini_api_key and settings.gemini_model):
        return None
    return GeminiClient(settings.gemini_api_key, settings.gemini_model, cache_dir=ROOT / ".llm_cache",
                        fallback_models=settings.gemini_fallback_models.split(","))


def scenario_dict(result) -> dict:
    return {"name": result.name, "title": result.title, "story": result.story, "run_id": result.run_id,
            "order": result.order, "recovery": result.recovery, "checks": result.checks, "passed": result.passed}


def create_app(*, demo_factory: Callable[[], Demo] | None = None, llm_factory: Callable | None = None,
               supervise_worker: bool | None = None, rate_limit: tuple[int, float] = (60, 600)) -> FastAPI:
    if supervise_worker is None:
        supervise_worker = os.environ.get("UNDOABLE_SUPERVISE_WORKER") == "1"
    supervisor = WorkerSupervisor() if supervise_worker else None
    holder: dict = {}
    jobs, limiter = Jobs(), RateLimiter(*rate_limit)

    def demo() -> Demo:
        if "demo" not in holder:
            holder["demo"] = (demo_factory or Demo)()
        return holder["demo"]

    def llm():
        if "llm" not in holder:
            holder["llm"] = (llm_factory or default_llm)()
        return holder["llm"]

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        faults.enable_persistent("api")  # faults armed on the dashboard apply here; hard crashes only in the worker
        if supervisor:
            supervisor.start()
        try:
            yield
        finally:
            if supervisor:
                supervisor.stop()
            faults.disable_persistent()

    app = FastAPI(title="Undoable", lifespan=lifespan)

    def limited(request: Request) -> None:
        who = request.client.host if request.client else "unknown"
        if not limiter.allow(who):
            raise HTTPException(429, "Too many requests from this address. Wait a few minutes and try again.")

    # ---------- the page and health ----------
    @app.get("/", include_in_schema=False)
    def page():
        return FileResponse(PAGE, media_type="text/html")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return Response(status_code=204)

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

    # ---------- reading ----------
    @app.get("/api/state")
    def state() -> dict:
        d = demo()
        contracts = contracts_view(d.store)
        approved = {c["id"] for c in contracts if c["state"] == "approved"}
        return {"worker": supervisor.status() if supervisor else {"supervised": False},
                "faults": faults.list_persistent(), "world": world_state(), "contracts": contracts,
                "contracts_ready": all(op in approved for op in ("inventory.reserve", "payments.charge",
                                                                  "github.create_issue", "email.send")),
                "busy": jobs.busy(), "scenarios": list(SCENARIOS), "intake_available": llm() is not None}

    @app.get("/api/runs")
    def runs(limit: int = 20) -> list[dict]:
        return [run_view(r) for r in demo().ledger.list_runs(min(max(limit, 1), 50))]

    @app.get("/api/runs/{run_id}")
    def run(run_id: str) -> dict:
        try:
            return run_detail(demo().ledger, run_id)
        except LedgerError:
            raise HTTPException(404, f"no run called '{run_id}'")

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str) -> dict:
        found = jobs.get(job_id)
        if not found:
            raise HTTPException(404, "no such job")
        return found

    # ---------- doing ----------
    @app.post("/api/scenarios/{name}/run", dependencies=[Depends(limited)])
    def run_scenario_endpoint(name: str) -> dict:
        if name not in SCENARIOS:
            raise HTTPException(404, f"unknown scenario. Choose one of: {', '.join(SCENARIOS)}")
        d = demo()
        try:
            require_contracts(d.store)

            def work() -> dict:
                kwargs = {"external_worker": supervisor.status} if (name == "worker_crash" and supervisor) else {}
                return scenario_dict(run_scenario(name, d, **kwargs))
            return jobs.submit(f"scenario:{name}", work)
        except MissingContracts as exc:
            raise HTTPException(409, str(exc))
        except JobBusy as exc:
            raise HTTPException(409, str(exc))

    @app.post("/api/orders", dependencies=[Depends(limited)])
    def place_order(body: OrderBody) -> dict:
        d = demo()
        try:
            require_contracts(d.store)
            skus = {row["sku"] for row in world_state()["stock"]}
            if body.sku not in skus:
                raise HTTPException(400, f"unknown product. Choose one of: {', '.join(sorted(skus))}")

            def work() -> dict:
                for operation, mode in FAULT_CHOICES.get(body.problem or "", []):
                    faults.arm_persistent(operation, mode)
                req = d.new_request("web", body.create_issue, sku=body.sku, qty=body.qty,
                                    amount_cents=body.amount_cents, customer_email=body.customer_email,
                                    notes=body.notes, notify_customer=body.notify_customer,
                                    approved_by=(body.pre_approve_by or "").strip() or None)
                outcome = d.agent.start(req)
                return {"order_ref": req.order_ref, "run_id": outcome.run_id, "status": outcome.status,
                        "steps": outcome.steps, "message": outcome.message}
            return jobs.submit("order", work)
        except MissingContracts as exc:
            raise HTTPException(409, str(exc))
        except JobBusy as exc:
            raise HTTPException(409, str(exc))

    @app.post("/api/runs/{run_id}/approve", dependencies=[Depends(limited)])
    def approve(run_id: str, body: ByBody) -> dict:
        try:
            outcome = demo().agent.resume(run_id, body.by)
        except LedgerError as exc:
            raise HTTPException(400, str(exc))
        return {"run_id": run_id, "status": outcome.status, "message": outcome.message}

    @app.post("/api/runs/{run_id}/override", dependencies=[Depends(limited)])
    def override(run_id: str, body: OverrideBody) -> dict:
        try:
            demo().ledger.grant_override(run_id, body.effect_id, body.by)
        except LedgerError as exc:
            raise HTTPException(400, str(exc))
        return {"run_id": run_id, "queued": True}

    @app.post("/api/runs/{run_id}/verify", dependencies=[Depends(limited)])
    def verify(run_id: str) -> dict:
        d = demo()
        try:
            verification = Verifier(d.ledger, run_operation).verify_run(run_id)
        except LedgerError:
            raise HTTPException(404, f"no run called '{run_id}'")
        return build_report(d.ledger, run_id, verification)

    @app.post("/api/worker/run-once", dependencies=[Depends(limited)])
    def worker_once() -> dict:
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        env.pop("UNDOABLE_FAULTS", None)
        done = subprocess.run([sys.executable, "-m", "app.worker", "--once"], cwd=ROOT, env=env,
                              capture_output=True, text=True, timeout=120)
        return {"exit_code": done.returncode, "output": (done.stdout + done.stderr).strip()[-600:]}

    @app.post("/api/faults", dependencies=[Depends(limited)])
    def arm_fault(body: FaultBody) -> dict:
        if body.operation not in OPERATIONS:
            raise HTTPException(400, "unknown operation")
        faults.arm_persistent(body.operation, body.mode, body.times)
        return {"faults": faults.list_persistent()}

    @app.delete("/api/faults", dependencies=[Depends(limited)])
    def clear_faults() -> dict:
        faults.clear_persistent()
        return {"faults": []}

    @app.post("/api/intake", dependencies=[Depends(limited)])
    def intake(body: IntakeBody) -> dict:
        model = llm()
        if model is None:
            raise HTTPException(503, "Reading orders in plain language is not set up on this server.")
        try:
            req = parse_order_text(body.text, model, known_skus=[r["sku"] for r in world_state()["stock"]])
        except IntakeError as exc:
            raise HTTPException(422, str(exc))
        return req.model_dump(exclude={"order_ref", "approved_by"})

    @app.post("/api/reset", dependencies=[Depends(limited)])
    def reset(x_admin_token: str | None = Header(default=None)) -> dict:
        expected = os.environ.get("DEMO_ADMIN_TOKEN")
        if expected and x_admin_token != expected:
            raise HTTPException(403, "This server needs the admin token to reset the demo.")
        if jobs.busy():
            raise HTTPException(409, "A job is still running. Try again in a moment.")
        reset_world()
        demo().ledger.clear_all()
        return {"reset": True}

    return app
