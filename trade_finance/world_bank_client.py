from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable

from .http_client import get_json


COUNTRY_ISO3 = {"vn": "VNM", "cn": "CHN", "us": "USA", "jp": "JPN", "id": "IDN", "de": "DEU"}
INDICATORS = {
    "gdp_growth": ("NY.GDP.MKTP.KD.ZG", "GDP 성장률", "%"),
    "inflation": ("FP.CPI.TOTL.ZG", "소비자물가 상승률", "%"),
    "current_account": ("BN.CAB.XOKA.GD.ZS", "경상수지/GDP", "%"),
    "reserves_months": ("FI.RES.TOTL.MO", "수입 대비 외환보유액", "개월"),
    "official_fx": ("PA.NUS.FCRF", "공식환율(달러당 현지통화)", "LCU/USD"),
}


class WorldBankClient:
    base_url = "https://api.worldbank.org/v2"
    source_url = "https://data.worldbank.org/"

    def __init__(self, fetcher: Callable[..., Any] = get_json, timeout: float = 20.0) -> None:
        self.fetcher = fetcher
        self.timeout = timeout

    def latest_indicators(self, country: str) -> dict[str, dict[str, Any]]:
        iso3 = COUNTRY_ISO3[country.lower()]
        result: dict[str, dict[str, Any]] = {}

        def fetch_indicator(key: str, code: str, label: str, unit: str) -> tuple[str, dict[str, Any] | None]:
            payload = self.fetcher(
                f"{self.base_url}/country/{iso3}/indicator/{code}",
                params={"format": "json", "mrv": 4, "per_page": 10},
                timeout=self.timeout,
                retries=0,
            )
            rows = payload[1] if isinstance(payload, list) and len(payload) > 1 else []
            values = [row for row in (rows or []) if row.get("value") is not None]
            if not values:
                return key, None
            latest = values[0]
            history = [
                {"year": str(row.get("date", "")), "value": round(float(row["value"]), 4)}
                for row in values
            ]
            return key, {
                "code": code,
                "label": label,
                "unit": unit,
                "value": round(float(latest["value"]), 4),
                "year": str(latest.get("date", "")),
                "history": history,
                "source": "World Bank Open Data",
                "source_url": f"https://data.worldbank.org/indicator/{code}?locations={iso3}",
            }
        with ThreadPoolExecutor(max_workers=len(INDICATORS)) as executor:
            futures = [
                executor.submit(fetch_indicator, key, code, label, unit)
                for key, (code, label, unit) in INDICATORS.items()
            ]
            for future in as_completed(futures):
                try:
                    key, value = future.result()
                except Exception:
                    continue
                if value:
                    result[key] = value
        if not result:
            raise RuntimeError("World Bank에서 사용 가능한 최신 지표를 찾지 못했습니다.")
        return {key: result[key] for key in INDICATORS if key in result}
