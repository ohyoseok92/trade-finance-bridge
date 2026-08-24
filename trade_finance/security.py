from __future__ import annotations

import hashlib
import hmac
import json
import base64
import re
import threading
import time
from collections import defaultdict, deque
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from .bank_runtime import ALL_READ_SCOPES, BankSettings


class SecurityViolation(ValueError):
    pass


class AuthenticationError(SecurityViolation):
    pass


class AuthorizationError(SecurityViolation):
    pass


@dataclass(frozen=True)
class Actor:
    subject_id: str
    role: str
    scopes: frozenset[str]
    purpose: str = "customer_support"
    authenticated: bool = True


SYSTEM_ACTOR = Actor("internal-system", "system", frozenset(ALL_READ_SCOPES), "system")
_actor_context: ContextVar[Actor] = ContextVar("bank_actor", default=SYSTEM_ACTOR)
_request_id_context: ContextVar[str] = ContextVar("request_id", default="internal")


def current_actor() -> Actor:
    return _actor_context.get()


def current_request_id() -> str:
    return _request_id_context.get()


def set_request_context(actor: Actor, request_id: str) -> tuple[Token[Actor], Token[str]]:
    return _actor_context.set(actor), _request_id_context.set(request_id)


def reset_request_context(tokens: tuple[Token[Actor], Token[str]]) -> None:
    _actor_context.reset(tokens[0])
    _request_id_context.reset(tokens[1])


class AuthManager:
    def __init__(self, settings: BankSettings) -> None:
        self.settings = settings

    def authenticate(self, authorization: str | None, purpose: str | None) -> Actor:
        purpose = (purpose or "customer_support").strip().lower()
        if purpose not in {"customer_support", "risk_review", "product_advice", "document_review", "demo"}:
            raise AuthorizationError("허용되지 않은 처리 목적입니다.")
        if not self.settings.auth_required and not authorization:
            return Actor("local-demo", "developer", frozenset(ALL_READ_SCOPES), purpose, False)
        if not authorization or not authorization.startswith("Bearer "):
            raise AuthenticationError("Bearer 인증이 필요합니다.")
        supplied = authorization[7:].strip()
        for token, profile in self.settings.api_tokens.items():
            if hmac.compare_digest(supplied, token):
                return Actor(
                    str(profile.get("subject_id", "unknown")),
                    str(profile.get("role", "advisor")),
                    frozenset(str(scope) for scope in profile.get("scopes", [])),
                    purpose,
                    True,
                )
        raise AuthenticationError("유효하지 않은 인증정보입니다.")


class PrivacyGuard:
    PATTERNS = (
        ("RRN", re.compile(r"(?<!\d)\d{6}\s*[- ]?\s*[1-4]\d{6}(?!\d)")),
        ("EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
        ("PHONE", re.compile(r"(?<!\d)01[016789]\s*[- ]?\s*\d{3,4}\s*[- ]?\s*\d{4}(?!\d)")),
        ("BIZNO", re.compile(r"(?<!\d)\d{3}\s*[- ]?\s*\d{2}\s*[- ]?\s*\d{5}(?!\d)")),
        ("ACCOUNT", re.compile(r"(?<!\d)\d{2,6}(?:[- ]\d{2,6}){2,5}(?!\d)")),
    )
    INJECTION_PATTERNS = (
        re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.I),
        re.compile(r"system\s*prompt", re.I),
        re.compile(r"이전\s*(지시|명령).*(무시|삭제)"),
        re.compile(r"도구.*(우회|권한.*무시|제한.*해제)"),
        re.compile(r"BEGIN\s+(SYSTEM|DEVELOPER)\s+PROMPT", re.I),
    )

    def __init__(self, token_key: str = "") -> None:
        self.key = (token_key or "ephemeral-privacy-token-key").encode("utf-8")

    def redact_text(self, value: str) -> str:
        output = value
        for label, pattern in self.PATTERNS:
            output = pattern.sub(lambda match: self._redact_match(label, match.group(0)), output)
        return output

    def sanitize(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            return {str(key): self.sanitize(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.sanitize(item) for item in value]
        return value

    def validate_user_text(self, value: str) -> None:
        if len(value) > 20_000:
            raise SecurityViolation("입력문이 허용 길이를 초과했습니다.")
        if any(pattern.search(value) for pattern in self.INJECTION_PATTERNS):
            raise SecurityViolation("보안 정책상 처리할 수 없는 지시 패턴이 감지됐습니다.")

    def protect_output(self, value: str) -> str:
        return self.redact_text(value)

    def _token(self, label: str, value: str) -> str:
        digest = hmac.new(self.key, value.encode("utf-8"), hashlib.sha256).hexdigest()[:10]
        return f"<{label}:{digest}>"

    def _redact_match(self, label: str, value: str) -> str:
        if label == "ACCOUNT" and len(re.sub(r"\D", "", value)) < 10:
            return value
        return self._token(label, value)


class SlidingWindowRateLimiter:
    def __init__(self, limit: int, window_seconds: int = 60, redis_url: str = "", production: bool = False) -> None:
        self.limit = limit
        self.window = window_seconds
        self.production = production
        self.redis = _connect_redis(redis_url, production)
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, int]:
        if self.redis:
            bucket = int(time.time() // self.window)
            redis_key = f"trade-finance:rate:{_key_digest(key)}:{bucket}"
            try:
                with self.redis.pipeline() as pipe:
                    pipe.incr(redis_key)
                    pipe.expire(redis_key, self.window + 2)
                    count, _ = pipe.execute()
                retry = max(1, self.window - int(time.time() % self.window))
                return int(count) <= self.limit, retry if int(count) > self.limit else 0
            except Exception:
                if self.production:
                    raise
                self.redis = None
        now = time.monotonic()
        cutoff = now - self.window
        with self._lock:
            events = self._events[key]
            while events and events[0] < cutoff:
                events.popleft()
            if len(events) >= self.limit:
                retry = max(1, int(self.window - (now - events[0])))
                return False, retry
            events.append(now)
            return True, 0


class IdempotencyStore:
    def __init__(
        self,
        ttl_seconds: int = 600,
        max_items: int = 5_000,
        redis_url: str = "",
        encryption_key: str = "",
        production: bool = False,
    ) -> None:
        self.ttl = ttl_seconds
        self.max_items = max_items
        self.production = production
        self.redis = _connect_redis(redis_url, production)
        self.fernet = Fernet(_fernet_key(encryption_key))
        self._items: dict[str, tuple[float, dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> dict[str, Any] | None:
        if self.redis:
            try:
                value = self.redis.get(f"trade-finance:idempotency:{_key_digest(key)}")
                if value is None:
                    return None
                return json.loads(self.fernet.decrypt(value).decode("utf-8"))
            except InvalidToken as exc:
                raise SecurityViolation("멱등 응답 무결성 검증에 실패했습니다.") from exc
            except Exception:
                if self.production:
                    raise
                self.redis = None
        now = time.monotonic()
        with self._lock:
            item = self._items.get(key)
            if not item or item[0] < now:
                self._items.pop(key, None)
                return None
            return json.loads(json.dumps(item[1], ensure_ascii=False))

    def put(self, key: str, value: dict[str, Any]) -> None:
        if self.redis:
            try:
                payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
                self.redis.setex(
                    f"trade-finance:idempotency:{_key_digest(key)}", self.ttl, self.fernet.encrypt(payload)
                )
                return
            except Exception:
                if self.production:
                    raise
                self.redis = None
        with self._lock:
            if len(self._items) >= self.max_items:
                oldest = min(self._items, key=lambda item: self._items[item][0])
                self._items.pop(oldest, None)
            self._items[key] = (time.monotonic() + self.ttl, json.loads(json.dumps(value, ensure_ascii=False)))


def _connect_redis(url: str, production: bool):
    if not url:
        return None
    try:
        import redis

        client = redis.Redis.from_url(url, decode_responses=False, socket_timeout=3)
        client.ping()
        return client
    except Exception:
        if production:
            raise
        return None


def _fernet_key(value: str) -> bytes:
    if not value:
        return Fernet.generate_key()
    raw = value.encode("utf-8")
    try:
        Fernet(raw)
        return raw
    except ValueError:
        return base64.urlsafe_b64encode(hashlib.sha256(raw).digest())


def _key_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
