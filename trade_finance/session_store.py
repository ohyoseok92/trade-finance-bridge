from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
from contextlib import contextmanager, nullcontext
from typing import Any, Protocol

from cryptography.fernet import Fernet, InvalidToken

from .bank_runtime import BankSettings


class RawSessionBackend(Protocol):
    def get(self, key: str) -> bytes | None: ...
    def set(self, key: str, value: bytes, ttl: int) -> None: ...
    def delete(self, key: str) -> None: ...
    def lock(self, key: str): ...


class MemoryBackend:
    def __init__(self) -> None:
        self._items: dict[str, tuple[float, bytes]] = {}
        self._lock = threading.RLock()

    def get(self, key: str) -> bytes | None:
        with self._lock:
            item = self._items.get(key)
            if not item or item[0] < time.time():
                self._items.pop(key, None)
                return None
            return item[1]

    def set(self, key: str, value: bytes, ttl: int) -> None:
        with self._lock:
            self._items[key] = (time.time() + ttl, value)

    def delete(self, key: str) -> None:
        with self._lock:
            self._items.pop(key, None)

    def lock(self, key: str):
        return nullcontext()


class RedisBackend:
    def __init__(self, url: str) -> None:
        import redis

        self.client = redis.Redis.from_url(url, decode_responses=False, socket_timeout=3)
        self.client.ping()

    def get(self, key: str) -> bytes | None:
        return self.client.get(f"trade-finance:session:{key}")

    def set(self, key: str, value: bytes, ttl: int) -> None:
        self.client.setex(f"trade-finance:session:{key}", ttl, value)

    def delete(self, key: str) -> None:
        self.client.delete(f"trade-finance:session:{key}")

    @contextmanager
    def lock(self, key: str):
        lock = self.client.lock(
            f"trade-finance:session-lock:{key}", timeout=120, blocking_timeout=5
        )
        if not lock.acquire(blocking=True):
            raise TimeoutError("같은 세션의 이전 요청이 처리 중입니다.")
        try:
            yield
        finally:
            lock.release()


class EncryptedSessionStore:
    def __init__(self, settings: BankSettings) -> None:
        self.settings = settings
        self.persistent_key = bool(settings.session_encryption_key)
        self.fernet = Fernet(_fernet_key(settings.session_encryption_key))
        self.backend: RawSessionBackend
        if settings.redis_url:
            try:
                self.backend = RedisBackend(settings.redis_url)
            except Exception:
                if settings.production:
                    raise
                self.backend = MemoryBackend()
        else:
            self.backend = MemoryBackend()

    @property
    def backend_name(self) -> str:
        return "redis" if isinstance(self.backend, RedisBackend) else "encrypted-memory"

    def load(self, session_id: str, owner_id: str) -> dict[str, Any] | None:
        encrypted = self.backend.get(session_id)
        if encrypted is None:
            return None
        try:
            payload = json.loads(self.fernet.decrypt(encrypted).decode("utf-8"))
        except (InvalidToken, json.JSONDecodeError) as exc:
            raise RuntimeError("세션 데이터 무결성 검증에 실패했습니다.") from exc
        if payload.get("owner_id") != owner_id:
            raise PermissionError("다른 사용자에게 귀속된 세션입니다.")
        return payload

    def save(self, session_id: str, owner_id: str, data: dict[str, Any]) -> None:
        payload = {"owner_id": owner_id, **data, "updated_at": int(time.time())}
        encrypted = self.fernet.encrypt(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        self.backend.set(session_id, encrypted, self.settings.session_ttl_seconds)

    def delete(self, session_id: str) -> None:
        self.backend.delete(session_id)

    def lock(self, session_id: str):
        return self.backend.lock(session_id)


def _fernet_key(value: str) -> bytes:
    if not value:
        return Fernet.generate_key()
    raw = value.encode("utf-8")
    try:
        Fernet(raw)
        return raw
    except ValueError:
        return base64.urlsafe_b64encode(hashlib.sha256(raw).digest())
