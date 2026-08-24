from __future__ import annotations

import argparse
import asyncio
import os
import re
import threading
import time
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from trade_finance import TradeFinanceOrchestrator
from trade_finance.audit import get_audit_logger
from trade_finance.bank_runtime import BankSettings
from trade_finance.job_queue import JobManager, QueueFullError
from trade_finance.security import (
    AuthManager,
    AuthenticationError,
    AuthorizationError,
    IdempotencyStore,
    SecurityViolation,
    SlidingWindowRateLimiter,
    current_actor,
    reset_request_context,
    set_request_context,
)


ROOT = Path(__file__).resolve().parent
APP_FILE = ROOT / "agent_app.html"
SETTINGS = BankSettings.from_env()
ORCHESTRATOR = TradeFinanceOrchestrator(settings=SETTINGS)
AUTH = AuthManager(SETTINGS)
AUDIT = get_audit_logger(SETTINGS)
RATE_LIMITER = SlidingWindowRateLimiter(
    SETTINGS.rate_limit_per_minute, redis_url=SETTINGS.redis_url, production=SETTINGS.production
)
IDEMPOTENCY = IdempotencyStore(
    redis_url=SETTINGS.redis_url,
    encryption_key=SETTINGS.session_encryption_key,
    production=SETTINGS.production,
)
JOBS = JobManager(
    SETTINGS.job_workers,
    SETTINGS.job_queue_size,
    redis_url=SETTINGS.redis_url,
    encryption_key=SETTINGS.session_encryption_key,
    production=SETTINGS.production,
)
CONCURRENCY = asyncio.Semaphore(SETTINGS.max_concurrent_requests)
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{8,100}$")


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.counters: dict[str, int] = defaultdict(int)
        self.total_duration_ms = 0.0

    def increment(self, key: str) -> None:
        with self._lock:
            self.counters[key] += 1

    def observe(self, duration_ms: float) -> None:
        with self._lock:
            self.counters["requests_completed"] += 1
            self.total_duration_ms += duration_ms

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            completed = self.counters.get("requests_completed", 0)
            return {
                **self.counters,
                "average_duration_ms": round(self.total_duration_ms / completed, 2) if completed else 0,
            }


METRICS = Metrics()


class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    transaction: dict[str, Any] = Field(default_factory=dict)
    session_id: str | None = Field(default=None, max_length=100)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=20_000)
    transaction: dict[str, Any] | None = None
    session_id: str | None = Field(default=None, max_length=100)


class ResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(min_length=8, max_length=100)


app = FastAPI(
    title="KB Trade Finance Agent",
    docs_url=None if SETTINGS.production else "/docs",
    redoc_url=None,
    openapi_url=None if SETTINGS.production else "/openapi.json",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(SETTINGS.allowed_origins),
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID", "X-Request-Purpose"],
)


@app.middleware("http")
async def bank_security_middleware(request: Request, call_next):
    started = time.perf_counter()
    raw_request_id = request.headers.get("X-Request-ID", "")
    request_id = raw_request_id if REQUEST_ID_PATTERN.match(raw_request_id) else uuid.uuid4().hex
    actor = None
    context_tokens = None
    acquired = False
    try:
        length = int(request.headers.get("content-length", "0") or 0)
        if length > SETTINGS.max_request_bytes:
            raise SecurityViolation("요청 본문이 허용 크기를 초과했습니다.")
        if request.url.path.startswith("/api/") and request.url.path != "/api/health":
            actor = AUTH.authenticate(
                request.headers.get("Authorization"), request.headers.get("X-Request-Purpose")
            )
            allowed, retry_after = RATE_LIMITER.allow(f"{actor.subject_id}:{request.url.path}")
            if not allowed:
                METRICS.increment("rate_limited")
                return _error(429, "요청 한도를 초과했습니다.", request_id, {"Retry-After": str(retry_after)})
        else:
            actor = AUTH.authenticate(None, "demo") if not SETTINGS.auth_required else None
        if actor:
            context_tokens = set_request_context(actor, request_id)
            _record_audit("request.start", actor, request_id, "started", path=request.url.path, method=request.method)
        try:
            await asyncio.wait_for(CONCURRENCY.acquire(), timeout=2)
            acquired = True
        except TimeoutError:
            METRICS.increment("concurrency_rejected")
            return _error(503, "현재 요청이 많습니다. 잠시 후 다시 시도해 주세요.", request_id)
        response = await call_next(request)
        if actor:
            outcome = "success" if response.status_code < 400 else "rejected"
            _record_audit("request.finish", actor, request_id, outcome, path=request.url.path, status=response.status_code)
    except AuthenticationError as exc:
        response = _error(401, str(exc), request_id, {"WWW-Authenticate": "Bearer"})
    except AuthorizationError as exc:
        response = _error(403, str(exc), request_id)
    except SecurityViolation as exc:
        response = _error(400, str(exc), request_id)
    except Exception as exc:
        METRICS.increment("server_errors")
        if actor:
            _record_audit(
                "request.finish", actor, request_id, "error",
                path=request.url.path, error_type=exc.__class__.__name__,
            )
        response = _error(500, "요청 처리 중 오류가 발생했습니다.", request_id)
    finally:
        if acquired:
            CONCURRENCY.release()
        if context_tokens:
            reset_request_context(context_tokens)
    duration = (time.perf_counter() - started) * 1000
    METRICS.observe(duration)
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        **ORCHESTRATOR.health(),
        "server": "fastapi-asgi",
        "audit_integrity": AUDIT.verify(),
    }


@app.get("/api/metrics")
async def metrics() -> dict[str, Any]:
    if "metrics:read" not in current_actor().scopes:
        raise HTTPException(status_code=403, detail="지표 조회 권한이 없습니다.")
    return METRICS.snapshot()


@app.post("/api/analyze")
async def analyze(payload: AnalyzeRequest, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> dict[str, Any]:
    cache_key = _idempotency_key(idempotency_key, "/api/analyze")
    if cache_key and (cached := IDEMPOTENCY.get(cache_key)):
        return cached
    result = await _bounded_call(ORCHESTRATOR.analyze, payload.transaction, payload.session_id)
    if cache_key:
        IDEMPOTENCY.put(cache_key, result)
    return result


@app.post("/api/chat")
async def chat(payload: ChatRequest, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> dict[str, Any]:
    cache_key = _idempotency_key(idempotency_key, "/api/chat")
    if cache_key and (cached := IDEMPOTENCY.get(cache_key)):
        return cached
    result = await _bounded_call(ORCHESTRATOR.chat, payload.message, payload.session_id, payload.transaction)
    if cache_key:
        IDEMPOTENCY.put(cache_key, result)
    return result


@app.post("/api/reset")
async def reset(payload: ResetRequest) -> dict[str, str]:
    await _bounded_call(ORCHESTRATOR.reset, payload.session_id)
    return {"status": "reset"}


@app.post("/api/jobs/analyze", status_code=202)
async def submit_analysis_job(payload: AnalyzeRequest) -> dict[str, str]:
    if "jobs:write" not in current_actor().scopes:
        raise HTTPException(status_code=403, detail="작업 생성 권한이 없습니다.")
    try:
        job_id = JOBS.submit(current_actor().subject_id, ORCHESTRATOR.analyze, payload.transaction, payload.session_id)
    except QueueFullError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"job_id": job_id, "status": "queued"}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str) -> dict[str, Any]:
    job = JOBS.get(job_id, current_actor().subject_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    return job


@app.get("/")
@app.get("/app")
@app.get("/agent_app.html")
async def frontend() -> FileResponse:
    return FileResponse(APP_FILE, media_type="text/html", headers={"Cache-Control": "no-store"})


async def _bounded_call(function, *args):
    try:
        return await asyncio.wait_for(
            run_in_threadpool(function, *args), timeout=SETTINGS.request_timeout_seconds
        )
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail="분석 제한시간을 초과했습니다.") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _idempotency_key(value: str | None, path: str) -> str | None:
    if not value:
        return None
    if not re.fullmatch(r"[A-Za-z0-9._:-]{8,100}", value):
        raise HTTPException(status_code=400, detail="멱등키 형식이 올바르지 않습니다.")
    return f"{current_actor().subject_id}:{path}:{value}"


def _error(status: int, message: str, request_id: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message, "request_id": request_id}, headers=headers)


def _record_audit(event: str, actor, request_id: str, outcome: str, **fields: Any) -> None:
    try:
        AUDIT.record(event, actor, request_id, outcome, None, **fields)
    except OSError:
        METRICS.increment("audit_write_errors")
        if SETTINGS.production:
            raise


def main() -> None:
    parser = argparse.ArgumentParser(description="수출입 금융 브릿지 은행형 ASGI 서버")
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument("--workers", type=int, default=int(os.environ.get("WEB_WORKERS", "1")))
    args = parser.parse_args()
    if args.workers > 1 and not SETTINGS.redis_url:
        raise RuntimeError("다중 웹 워커에는 REDIS_URL이 필요합니다.")
    uvicorn.run("server:app", host=args.host, port=args.port, workers=args.workers, access_log=not SETTINGS.production)


if __name__ == "__main__":
    main()
