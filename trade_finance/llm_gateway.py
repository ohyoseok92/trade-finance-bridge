from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .tool_registry import TOOL_SCHEMAS, anthropic_tool_schemas
from .config import env_flag, load_dotenv


@dataclass
class LlmPlan:
    provider: str
    assistant_payload: Any
    tool_calls: list[dict[str, Any]]
    text: str
    raw_messages: list[dict[str, Any]]


def _post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int = 45) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"LLM API 오류({exc.code}): {detail}") from exc


class LlmGateway:
    def __init__(self) -> None:
        load_dotenv()
        self.openai_key = os.environ.get("OPENAI_API_KEY", "")
        self.anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "")
        self.required = env_flag("REQUIRE_LLM", False)
        self.last_error_code = ""
        self.retry_after = 0.0
        preferred = os.environ.get("LLM_PROVIDER", "").lower()
        if preferred == "anthropic" and self.anthropic_key:
            self.provider = "anthropic"
        elif preferred == "openai" and self.openai_key:
            self.provider = "openai"
        elif self.openai_key:
            self.provider = "openai"
        elif self.anthropic_key:
            self.provider = "anthropic"
        else:
            self.provider = "local"

    @property
    def available(self) -> bool:
        return self.provider != "local"

    def health(self) -> dict[str, Any]:
        blocked = self.last_error_code == "insufficient_quota" or time.monotonic() < self.retry_after
        return {
            "provider": self.provider,
            "available": self.available,
            "operational": self.available and not blocked,
            "required": self.required,
            "last_error_code": self.last_error_code or None,
            "configured": {
                "openai": bool(self.openai_key),
                "anthropic": bool(self.anthropic_key),
            },
        }

    def plan(self, system: str, history: list[dict[str, str]], user_message: str) -> LlmPlan:
        if self.last_error_code == "insufficient_quota":
            raise RuntimeError("OpenAI API 사용한도가 없어 로컬 오케스트레이터로 전환합니다.")
        if time.monotonic() < self.retry_after:
            raise RuntimeError("LLM API 재시도 대기 중이라 로컬 오케스트레이터로 전환합니다.")
        try:
            if self.provider == "openai":
                plan = self._openai_plan(system, history, user_message)
            elif self.provider == "anthropic":
                plan = self._anthropic_plan(system, history, user_message)
            else:
                raise RuntimeError("사용 가능한 LLM API 키가 없습니다.")
        except RuntimeError as exc:
            message = str(exc)
            if "insufficient_quota" in message:
                self.last_error_code = "insufficient_quota"
            elif "429" in message:
                self.last_error_code = "rate_limit"
                self.retry_after = time.monotonic() + 60
            else:
                self.last_error_code = "api_error"
                self.retry_after = time.monotonic() + 15
            raise
        self.last_error_code = ""
        self.retry_after = 0.0
        return plan

    def synthesize(self, system: str, plan: LlmPlan, tool_results: list[dict[str, Any]]) -> str:
        if plan.provider == "openai":
            messages = list(plan.raw_messages)
            messages.append(plan.assistant_payload)
            for result in tool_results:
                messages.append({
                    "role": "tool",
                    "tool_call_id": result["id"],
                    "content": json.dumps(result["result"], ensure_ascii=False),
                })
            payload = {
                "model": os.environ.get("OPENAI_MODEL", "gpt-4.1-mini"),
                "messages": messages,
                "tool_choice": "none",
                "temperature": 0.2,
            }
            data = _post(
                os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/") + "/chat/completions",
                {"Authorization": f"Bearer {self.openai_key}"},
                payload,
            )
            return data["choices"][0]["message"].get("content", "")

        messages = list(plan.raw_messages)
        messages.append({"role": "assistant", "content": plan.assistant_payload})
        messages.append({
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": item["id"], "content": json.dumps(item["result"], ensure_ascii=False)}
                for item in tool_results
            ],
        })
        data = _post(
            os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1").rstrip("/") + "/messages",
            {"x-api-key": self.anthropic_key, "anthropic-version": "2023-06-01"},
            {
                "model": os.environ.get("ANTHROPIC_MODEL", "claude-3-5-haiku-latest"),
                "max_tokens": 1200,
                "system": system,
                "messages": messages,
                "temperature": 0.2,
            },
        )
        return "\n".join(block.get("text", "") for block in data.get("content", []) if block.get("type") == "text")

    def _openai_plan(self, system: str, history: list[dict[str, str]], user_message: str) -> LlmPlan:
        messages = [{"role": "system", "content": system}, *history[-8:], {"role": "user", "content": user_message}]
        data = _post(
            os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/") + "/chat/completions",
            {"Authorization": f"Bearer {self.openai_key}"},
            {
                "model": os.environ.get("OPENAI_MODEL", "gpt-4.1-mini"),
                "messages": messages,
                "tools": TOOL_SCHEMAS,
                "tool_choice": "auto",
                "temperature": 0.1,
            },
        )
        message = data["choices"][0]["message"]
        calls = []
        for call in message.get("tool_calls", []):
            calls.append({"id": call["id"], "name": call["function"]["name"], "arguments": json.loads(call["function"]["arguments"])})
        return LlmPlan("openai", message, calls, message.get("content") or "", messages)

    def _anthropic_plan(self, system: str, history: list[dict[str, str]], user_message: str) -> LlmPlan:
        messages = [*history[-8:], {"role": "user", "content": user_message}]
        data = _post(
            os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1").rstrip("/") + "/messages",
            {"x-api-key": self.anthropic_key, "anthropic-version": "2023-06-01"},
            {
                "model": os.environ.get("ANTHROPIC_MODEL", "claude-3-5-haiku-latest"),
                "max_tokens": 1200,
                "system": system,
                "messages": messages,
                "tools": anthropic_tool_schemas(),
                "temperature": 0.1,
            },
        )
        calls, texts = [], []
        for block in data.get("content", []):
            if block.get("type") == "tool_use":
                calls.append({"id": block["id"], "name": block["name"], "arguments": block.get("input", {})})
            elif block.get("type") == "text":
                texts.append(block.get("text", ""))
        return LlmPlan("anthropic", data.get("content", []), calls, "\n".join(texts), messages)
