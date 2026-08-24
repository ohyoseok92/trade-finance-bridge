from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from typing import Any, Callable

from .http_client import get_json


PARTNER_CODES = {"vn": 704, "cn": 156, "us": 842, "jp": 392, "id": 360, "de": 276}
HS_CODES = {
    "자동차부품": "8708",
    "전자부품": "85",
    "기계류": "84",
    "화장품": "3304",
    "식품·농수산": "16",
    "섬유·의류": "61",
}


class UNComtradeClient:
    preview_url = "https://comtradeapi.un.org/public/v1/preview/C/A/HS"
    subscribed_url = "https://comtradeapi.un.org/data/v1/get/C/A/HS"
    source_url = "https://comtrade.un.org/"

    def __init__(self, fetcher: Callable[..., Any] = get_json, timeout: float = 20.0) -> None:
        self.fetcher = fetcher
        self.timeout = timeout
        self.api_key = os.environ.get("COMTRADE_API_KEY", "")

    def annual_trade(self, country: str, item: str, direction: str) -> dict[str, Any]:
        years = [date.today().year - offset for offset in range(1, 5)]
        common_params = {
            "reporterCode": 410,
            "cmdCode": HS_CODES.get(item, "TOTAL"),
            "flowCode": "X" if direction == "export" else "M",
            "partnerCode": PARTNER_CODES[country.lower()],
            "partner2Code": 0,
            "customsCode": "C00",
            "motCode": 0,
            "maxRecords": 500,
        }
        if self.api_key:
            common_params["subscription-key"] = self.api_key
        url = self.subscribed_url if self.api_key else self.preview_url

        def fetch_year(year: int) -> tuple[int, list[dict[str, Any]]]:
            payload = self.fetcher(
                url,
                params={**common_params, "period": year},
                timeout=self.timeout,
                retries=1,
            )
            return year, payload.get("data", []) if isinstance(payload, dict) else []

        rows: list[dict[str, Any]] = []
        failed_years: list[int] = []
        with ThreadPoolExecutor(max_workers=len(years)) as executor:
            futures = {executor.submit(fetch_year, year): year for year in years}
            for future in as_completed(futures):
                try:
                    _, year_rows = future.result()
                    rows.extend(year_rows)
                except Exception:
                    failed_years.append(futures[future])
        by_year: dict[int, float] = {}
        for row in rows:
            period = row.get("period") or row.get("refYear")
            value = row.get("primaryValue")
            if value is None:
                value = row.get("TradeValue") or row.get("tradeValue")
            if period is None or value is None:
                continue
            year = int(str(period)[:4])
            by_year[year] = by_year.get(year, 0.0) + float(value)
        history = [{"year": year, "value_usd": round(by_year[year], 2)} for year in sorted(by_year, reverse=True)]
        if not history:
            raise RuntimeError("UN Comtrade에서 해당 거래의 연간 통계를 찾지 못했습니다.")
        latest = history[0]
        previous = history[1] if len(history) > 1 else None
        yoy = None
        if previous and previous["value_usd"]:
            yoy = round((latest["value_usd"] / previous["value_usd"] - 1) * 100, 2)
        return {
            "latest_year": latest["year"],
            "latest_value_usd": latest["value_usd"],
            "yoy_pct": yoy,
            "history": history,
            "hs_code": HS_CODES.get(item, "TOTAL"),
            "flow": "수출" if direction == "export" else "수입",
            "source": "UN Comtrade",
            "source_url": self.source_url,
            "access": "subscription" if self.api_key else "public-preview",
            "failed_periods": sorted(failed_years, reverse=True),
        }
