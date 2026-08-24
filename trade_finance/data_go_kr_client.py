from __future__ import annotations

import os
import urllib.parse
from typing import Any, Callable

from .http_client import get_json


class DataGoKrClient:
    endpoint = "https://apis.data.go.kr/B410001/kotra_nationalInformation/natnInfo/natnInfo"
    source_url = "https://www.data.go.kr/data/15034830/openapi.do"

    def __init__(self, fetcher: Callable[..., Any] = get_json, timeout: float = 10.0) -> None:
        self.fetcher = fetcher
        self.timeout = timeout
        self.api_key = os.environ.get("DATA_GO_KR_API_KEY", "").strip()
        self.url = os.environ.get("DATA_GO_KR_KOTRA_URL", self.endpoint).strip() or self.endpoint

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def country_info(self, country: str) -> dict[str, Any]:
        if not self.configured:
            raise RuntimeError("DATA_GO_KR_API_KEY가 설정되지 않았습니다.")
        payload = self.fetcher(
            self.url,
            params={
                "serviceKey": urllib.parse.unquote(self.api_key),
                "type": "json",
                "isoWd2CntCd": country.upper(),
            },
            timeout=self.timeout,
            retries=1,
        )
        response = payload.get("response", payload) if isinstance(payload, dict) else {}
        header = response.get("header", {}) if isinstance(response, dict) else {}
        result_code = str(header.get("resultCode", header.get("resultCd", "00")))
        if result_code not in {"0", "00", "0000", "NORMAL_CODE"}:
            message = header.get("resultMsg") or header.get("resultMessage") or "공공데이터포털 응답 오류"
            raise RuntimeError(str(message))
        body = response.get("body", response) if isinstance(response, dict) else {}
        records = _extract_records(body)
        return {
            "country_code": country.lower(),
            "record_count": len(records),
            "highlights": [_project_record(record) for record in records[:5]],
            "source": "공공데이터포털 KOTRA 국가정보",
            "source_url": self.source_url,
            "data_mode": "live",
        }


def _extract_records(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if not isinstance(value, dict):
        return []
    for key in ("items", "item", "data", "list", "result"):
        if key not in value:
            continue
        candidate = value[key]
        if isinstance(candidate, dict) and "item" in candidate:
            candidate = candidate["item"]
        records = _extract_records(candidate)
        if records:
            return records
        if isinstance(candidate, dict):
            return [candidate]
    scalar_values = [item for item in value.values() if not isinstance(item, (dict, list))]
    return [value] if scalar_values else []


def _project_record(record: dict[str, Any]) -> dict[str, str]:
    aliases = {
        "title": ("title", "sj", "infoTitle", "natnInfoSj", "menuNm"),
        "category": ("category", "ctgryNm", "clNm", "infoType", "menuType"),
        "content": ("content", "cn", "cntnt", "natnInfoCn", "summary"),
        "updated_at": ("updatedAt", "updtDt", "regDt", "wrtDt"),
    }
    output: dict[str, str] = {}
    for target, keys in aliases.items():
        value = next((record.get(key) for key in keys if record.get(key) not in (None, "")), None)
        if value is not None:
            output[target] = " ".join(str(value).split())[:500]
    if not output:
        for key, value in record.items():
            if isinstance(value, (str, int, float)) and value not in (None, ""):
                output[str(key)] = " ".join(str(value).split())[:200]
            if len(output) == 4:
                break
    return output
