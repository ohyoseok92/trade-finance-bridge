from __future__ import annotations

from typing import Any

import numpy as np

from fx_risk_engine import run


def _histogram(values: np.ndarray, bins: int = 32) -> list[dict[str, float]]:
    counts, edges = np.histogram(values, bins=bins, density=True)
    peak = float(counts.max()) or 1.0
    return [
        {
            "value": round(float((edges[index] + edges[index + 1]) / 2), 2),
            "density": round(float(count / peak), 5),
        }
        for index, count in enumerate(counts)
    ]


def analyze_fx_risk(
    notional_fx: float,
    currency: str,
    horizon_days: int,
    direction: str,
    loss_limit_krw: float | None = None,
) -> dict[str, Any]:
    report = run(
        notional_fx=float(notional_fx),
        horizon_days=int(horizon_days),
        direction=direction,
        loss_limit_krw=loss_limit_krw,
        currency=currency,
        n_sims=12_000,
    )
    metrics = report.metrics_mc
    hedge = report.hedge
    target_ratio = hedge.ratio_target
    if target_ratio is None:
        target_ratio = 0.0 if float(notional_fx) < 50_000 else hedge.ratio_minvar

    scenarios = []
    for ratio, values in sorted(hedge.table.items()):
        scenarios.append(
            {
                "ratio": ratio,
                "expected_krw": round(values["expected"]),
                "risk_amount_krw": round(values["worst5"]),
                "standard_deviation_krw": round(values["std"]),
            }
        )

    return {
        "currency": report.market.currency,
        "direction": report.direction,
        "notional_fx": report.notional_fx,
        "horizon_days": report.horizon_days,
        "as_of": report.market.asof,
        "data_source": report.market.source,
        "rate_source": report.market.rate_source,
        "foreign_rate_as_of": report.market.foreign_rate_asof or None,
        "foreign_rate_source_url": report.market.foreign_rate_url or None,
        "krw_interest_rate_pct": round(report.market.i_krw * 100, 3),
        "foreign_interest_rate_pct": round(report.market.i_usd * 100, 3),
        "spot": round(report.market.spot, 4),
        "forward": round(report.forward, 4),
        "annual_volatility_pct": round(report.sigma_annual * 100, 2),
        "current_krw": round(metrics.current),
        "expected_krw": round(metrics.expected),
        "var95_amount_krw": round(metrics.var95),
        "var95_loss_krw": round(metrics.loss_var),
        "expected_shortfall_krw": round(metrics.es975),
        "bootstrap_var95_loss_krw": round(report.metrics_bs.loss_var),
        "recommended_hedge_ratio": round(target_ratio, 2),
        "recommended_forward_notional": round(report.notional_fx * target_ratio, 2),
        "hedge_direction": "선물환 매도" if direction == "export" else "선물환 매수",
        "small_transaction_constraint": float(notional_fx) < 50_000,
        "scenarios": scenarios,
        "distribution": _histogram(metrics.dist / 100_000_000),
        "unit": "억원",
        "methodology": ["EWMA", "Monte Carlo", "Historical Bootstrap", "CIP", "VaR/ES"],
        "rate_notice": (
            "국내금리는 ECOS 기준금리, USD 금리는 미 재무부의 최신 3개월 국채 수익률을 사용합니다. "
            "이는 은행 제시 선물환율이 아닌 CIP 비교용 이론값입니다."
            if "US_TREASURY_3M" in report.market.rate_source else
            f"국내금리는 ECOS 기준금리, {report.market.currency} 금리는 시장금리 연동 실패 또는 미지원으로 "
            "명시된 참조값을 사용합니다. 은행 제시 선물환율과 비교가 필요합니다."
        ),
    }
