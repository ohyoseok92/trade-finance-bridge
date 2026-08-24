from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .bank_runtime import BankSettings
from .security import Actor


class AuditLogger:
    """Append-only HMAC hash-chain audit log. Payloads are hashed, never stored raw."""

    def __init__(self, path: Path, key: str) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.key = (key or os.urandom(32).hex()).encode("utf-8")
        self._lock = threading.Lock()
        self._previous = self._load_tail_hash()

    def record(
        self,
        event: str,
        actor: Actor,
        request_id: str,
        outcome: str,
        payload: Any = None,
        **fields: Any,
    ) -> dict[str, Any]:
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        with self._lock:
            entry = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "event": event,
                "request_id": request_id,
                "subject_id": actor.subject_id,
                "role": actor.role,
                "purpose": actor.purpose,
                "outcome": outcome,
                "payload_sha256": hashlib.sha256(payload_json.encode("utf-8")).hexdigest(),
                "previous_hash": self._previous,
                **fields,
            }
            canonical = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            entry_hash = hmac.new(self.key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
            entry["entry_hash"] = entry_hash
            line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line)
                stream.flush()
                os.fsync(stream.fileno())
            self._previous = entry_hash
        return entry

    def verify(self) -> bool:
        with self._lock:
            previous = "0" * 64
            if not self.path.exists():
                return True
            for raw in self.path.read_text(encoding="utf-8").splitlines():
                entry = json.loads(raw)
                actual = entry.pop("entry_hash")
                if entry.get("previous_hash") != previous:
                    return False
                canonical = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                expected = hmac.new(self.key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(actual, expected):
                    return False
                previous = actual
            return True

    def _load_tail_hash(self) -> str:
        if not self.path.exists():
            return "0" * 64
        lines = self.path.read_text(encoding="utf-8").splitlines()
        if not lines:
            return "0" * 64
        try:
            return str(json.loads(lines[-1]).get("entry_hash", "0" * 64))
        except json.JSONDecodeError:
            raise RuntimeError("감사로그 마지막 레코드가 손상되었습니다.")


_logger: AuditLogger | None = None
_logger_lock = threading.Lock()


def get_audit_logger(settings: BankSettings | None = None) -> AuditLogger:
    global _logger
    with _logger_lock:
        if _logger is None:
            config = settings or BankSettings.from_env()
            path = config.audit_log_path
            if not config.audit_hmac_key:
                path = path.with_name(f"{path.stem}-{os.getpid()}-{time.time_ns()}{path.suffix}")
            elif int(os.environ.get("WEB_WORKERS", "1")) > 1:
                path = path.with_name(f"{path.stem}-{os.getpid()}{path.suffix}")
            _logger = AuditLogger(path, config.audit_hmac_key)
        return _logger
