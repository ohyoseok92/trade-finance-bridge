from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any, Callable

from cryptography.fernet import Fernet, InvalidToken


class QueueFullError(RuntimeError):
    pass


class JobManager:
    def __init__(
        self,
        workers: int,
        queue_size: int,
        ttl_seconds: int = 1800,
        redis_url: str = "",
        encryption_key: str = "",
        production: bool = False,
    ) -> None:
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="bank-job")
        self.capacity = threading.BoundedSemaphore(queue_size)
        self.ttl = ttl_seconds
        self.production = production
        self.redis = self._connect_redis(redis_url)
        self.fernet = Fernet(self._fernet_key(encryption_key))
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    def submit(self, owner_id: str, function: Callable[..., dict[str, Any]], *args: Any) -> str:
        if not self.capacity.acquire(blocking=False):
            raise QueueFullError("비동기 작업 대기열이 가득 찼습니다.")
        self._cleanup()
        job_id = uuid.uuid4().hex
        self._save({
            "job_id": job_id,
            "owner_id": owner_id,
            "status": "queued",
            "created_at": time.time(),
            "expires_at": time.time() + self.ttl,
        })
        context = copy_context()
        self.executor.submit(context.run, self._run, job_id, function, args)
        return job_id

    def get(self, job_id: str, owner_id: str) -> dict[str, Any] | None:
        self._cleanup()
        job = self._load(job_id)
        if not job:
            return None
        if job["owner_id"] != owner_id:
            raise PermissionError("다른 사용자에게 귀속된 작업입니다.")
        return {key: value for key, value in job.items() if key not in {"owner_id", "expires_at"}}

    def _run(self, job_id: str, function: Callable[..., dict[str, Any]], args: tuple[Any, ...]) -> None:
        try:
            job = self._load(job_id) or {"job_id": job_id, "owner_id": "unknown"}
            job.update({"status": "running", "started_at": time.time()})
            self._save(job)
            result = function(*args)
            job.update({"status": "completed", "result": result, "finished_at": time.time()})
            self._save(job)
        except Exception as exc:
            job = self._load(job_id) or {"job_id": job_id, "owner_id": "unknown"}
            job.update({
                "status": "failed",
                "error": exc.__class__.__name__,
                "finished_at": time.time(),
            })
            self._save(job)
        finally:
            self.capacity.release()

    def _cleanup(self) -> None:
        if self.redis:
            return
        now = time.time()
        with self._lock:
            expired = [job_id for job_id, job in self._jobs.items() if job["expires_at"] < now]
            for job_id in expired:
                self._jobs.pop(job_id, None)

    def _save(self, job: dict[str, Any]) -> None:
        if self.redis:
            try:
                payload = self.fernet.encrypt(json.dumps(job, ensure_ascii=False).encode("utf-8"))
                self.redis.setex(f"trade-finance:job:{job['job_id']}", self.ttl, payload)
                return
            except Exception:
                if self.production:
                    raise
                self.redis = None
        with self._lock:
            self._jobs[job["job_id"]] = job

    def _load(self, job_id: str) -> dict[str, Any] | None:
        if self.redis:
            try:
                payload = self.redis.get(f"trade-finance:job:{job_id}")
                return json.loads(self.fernet.decrypt(payload).decode("utf-8")) if payload else None
            except InvalidToken as exc:
                raise RuntimeError("작업 상태 무결성 검증에 실패했습니다.") from exc
            except Exception:
                if self.production:
                    raise
                self.redis = None
        with self._lock:
            value = self._jobs.get(job_id)
            return json.loads(json.dumps(value, ensure_ascii=False)) if value else None

    def _connect_redis(self, url: str):
        if not url:
            return None
        try:
            import redis

            client = redis.Redis.from_url(url, decode_responses=False, socket_timeout=3)
            client.ping()
            return client
        except Exception:
            if self.production:
                raise
            return None

    @staticmethod
    def _fernet_key(value: str) -> bytes:
        if not value:
            return Fernet.generate_key()
        raw = value.encode("utf-8")
        try:
            Fernet(raw)
            return raw
        except ValueError:
            return base64.urlsafe_b64encode(hashlib.sha256(raw).digest())
