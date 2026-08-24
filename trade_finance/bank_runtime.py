from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import ROOT, env_flag, load_dotenv


ALL_READ_SCOPES = (
    "analysis:read",
    "country:read",
    "product:read",
    "document:read",
    "jobs:write",
    "metrics:read",
)


@dataclass(frozen=True)
class BankSettings:
    environment: str
    auth_required: bool
    api_tokens: dict[str, dict[str, Any]]
    allowed_origins: tuple[str, ...]
    session_ttl_seconds: int
    session_encryption_key: str
    audit_hmac_key: str
    pii_token_key: str
    audit_log_path: Path
    redis_url: str
    request_timeout_seconds: int
    max_concurrent_requests: int
    max_request_bytes: int
    rate_limit_per_minute: int
    job_workers: int
    job_queue_size: int

    @property
    def production(self) -> bool:
        return self.environment == "production"

    @classmethod
    def from_env(cls) -> "BankSettings":
        load_dotenv()
        environment = os.environ.get("BANK_ENV", "development").strip().lower()
        auth_required = env_flag("BANK_AUTH_REQUIRED", environment == "production")
        api_tokens = _load_tokens()
        origins = tuple(
            value.strip()
            for value in os.environ.get(
                "BANK_ALLOWED_ORIGINS", "http://127.0.0.1:8000,http://127.0.0.1:8765"
            ).split(",")
            if value.strip()
        )
        settings = cls(
            environment=environment,
            auth_required=auth_required,
            api_tokens=api_tokens,
            allowed_origins=origins,
            session_ttl_seconds=int(os.environ.get("SESSION_TTL_SECONDS", "1800")),
            session_encryption_key=os.environ.get("SESSION_ENCRYPTION_KEY", ""),
            audit_hmac_key=os.environ.get("AUDIT_HMAC_KEY", ""),
            pii_token_key=os.environ.get("PII_TOKEN_KEY", ""),
            audit_log_path=Path(os.environ.get("AUDIT_LOG_PATH", str(ROOT / "runtime" / "audit.jsonl"))),
            redis_url=os.environ.get("REDIS_URL", ""),
            request_timeout_seconds=int(os.environ.get("REQUEST_TIMEOUT_SECONDS", "90")),
            max_concurrent_requests=int(os.environ.get("MAX_CONCURRENT_REQUESTS", "64")),
            max_request_bytes=int(os.environ.get("MAX_REQUEST_BYTES", str(512 * 1024))),
            rate_limit_per_minute=int(os.environ.get("RATE_LIMIT_PER_MINUTE", "60")),
            job_workers=int(os.environ.get("JOB_WORKERS", "4")),
            job_queue_size=int(os.environ.get("JOB_QUEUE_SIZE", "100")),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        errors: list[str] = []
        if self.production:
            if not self.auth_required:
                errors.append("BANK_AUTH_REQUIRED=true")
            if not self.api_tokens:
                errors.append("BANK_API_TOKEN 또는 BANK_API_TOKENS_JSON")
            if len(self.session_encryption_key) < 32:
                errors.append("SESSION_ENCRYPTION_KEY")
            if len(self.audit_hmac_key) < 32:
                errors.append("AUDIT_HMAC_KEY")
            if len(self.pii_token_key) < 32:
                errors.append("PII_TOKEN_KEY")
            if not self.redis_url:
                errors.append("REDIS_URL")
            if not env_flag("REQUIRE_LLM", False):
                errors.append("REQUIRE_LLM=true")
        if errors:
            raise RuntimeError("은행 운영모드 필수 설정 누락: " + ", ".join(errors))
        if self.max_concurrent_requests < 1 or self.job_workers < 1:
            raise RuntimeError("동시처리 설정은 1 이상이어야 합니다.")

    def public_status(self) -> dict[str, Any]:
        return {
            "environment": self.environment,
            "auth_required": self.auth_required,
            "token_count": len(self.api_tokens),
            "session_backend": "redis" if self.redis_url else "encrypted-memory",
            "session_key_persistent": bool(self.session_encryption_key),
            "audit_key_persistent": bool(self.audit_hmac_key),
            "pii_token_key_persistent": bool(self.pii_token_key),
            "max_concurrent_requests": self.max_concurrent_requests,
            "rate_limit_per_minute": self.rate_limit_per_minute,
        }


def _load_tokens() -> dict[str, dict[str, Any]]:
    raw = os.environ.get("BANK_API_TOKENS_JSON", "").strip()
    if raw:
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise RuntimeError("BANK_API_TOKENS_JSON은 객체여야 합니다.")
        return value
    token = os.environ.get("BANK_API_TOKEN", "").strip()
    if not token:
        return {}
    return {
        token: {
            "subject_id": os.environ.get("BANK_API_SUBJECT", "bank-user"),
            "role": os.environ.get("BANK_API_ROLE", "advisor"),
            "scopes": list(ALL_READ_SCOPES),
        }
    }
