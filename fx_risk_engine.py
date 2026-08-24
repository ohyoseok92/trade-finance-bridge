"""환율 시계열 기반 환리스크와 헤지 지표 계산."""

from __future__ import annotations
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional

import numpy as np

ECOS_BASE = "https://ecos.bok.or.kr/api"

STAT_USDKRW = "731Y001"
ITEM_USDKRW = "0000001"
STAT_BASE_RATE = "722Y001"
ITEM_BASE_RATE = "0101000"

CURRENCY_SPECS = {
    "USD": {"spot": 1380.0, "daily_vol": 0.0050, "ecos_item": "0000001", "ecos_scale": 1.0, "reference_rate": 0.045},
    "EUR": {"spot": 1495.0, "daily_vol": 0.0057, "ecos_item": "0000003", "ecos_scale": 1.0, "reference_rate": 0.025},
    "JPY": {"spot": 9.20, "daily_vol": 0.0062, "ecos_item": "0000002", "ecos_scale": 0.01, "reference_rate": 0.005},
    "CNY": {"spot": 190.0, "daily_vol": 0.0038, "ecos_item": "0000053", "ecos_scale": 1.0, "reference_rate": 0.030},
}

US_TREASURY_XML = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"

TRADING_DAYS = 252
Z_95 = 1.645


@dataclass
class MarketData:
    spot: float
    rates: np.ndarray
    i_krw: float
    i_usd: float
    source: str
    asof: str = ""
    currency: str = "USD"
    rate_source: str = "REFERENCE"
    foreign_rate_asof: str = ""
    foreign_rate_url: str = ""


def _ecos_url(stat: str, item: str, start: str, end: str, freq="D") -> str:
    key = os.environ.get("ECOS_API_KEY", "")
    return (f"{ECOS_BASE}/StatisticSearch/{key}/json/kr/1/1000/"
            f"{stat}/{freq}/{start}/{end}/{item}")


def fetch_ecos_series(stat: str, item: str, days: int = 400,
                      freq="D", timeout=12, min_points: int = 30) -> Optional[np.ndarray]:
    """ECOS 시계열 조회. 실패하면 None."""
    if os.environ.get("ECOS_API_KEY", "") in ("", "여기에_발급받은_ECOS_인증키"):
        return None
    end = dt.date.today()
    start = end - dt.timedelta(days=days)
    fmt = "%Y%m%d" if freq == "D" else "%Y%m"
    url = _ecos_url(stat, item, start.strftime(fmt), end.strftime(fmt), freq)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "KB-Trade-Finance-Bridge/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as response:
            js = json.loads(response.read().decode("utf-8"))
        rows = js.get("StatisticSearch", {}).get("row", [])
        vals = [float(x["DATA_VALUE"]) for x in rows if x.get("DATA_VALUE")]
        return np.array(vals) if len(vals) >= min_points else None
    except Exception as e:
        print(f"  [ECOS] {stat} 조회 실패 → 폴백 사용 ({e.__class__.__name__})",
              file=sys.stderr)
        return None


def parse_us_treasury_3m(xml_payload: bytes) -> tuple[str, float] | None:
    root = ET.fromstring(xml_payload)
    observations: list[tuple[str, float]] = []
    for entry in root.iter():
        if entry.tag.rsplit("}", 1)[-1] != "entry":
            continue
        values = {child.tag.rsplit("}", 1)[-1]: child.text for child in entry.iter()}
        date_value = values.get("NEW_DATE")
        rate_value = values.get("BC_3MONTH")
        if date_value and rate_value:
            observations.append((date_value[:10], float(rate_value) / 100))
    return max(observations, key=lambda item: item[0]) if observations else None


@lru_cache(maxsize=1)
def fetch_us_treasury_3m(timeout: int = 12) -> tuple[str, float] | None:
    """미 재무부 일별 명목 수익률 곡선에서 최신 3개월 금리를 조회한다."""
    params = urllib.parse.urlencode({
        "data": "daily_treasury_yield_curve",
        "field_tdr_date_value": dt.date.today().year,
    })
    request = urllib.request.Request(
        f"{US_TREASURY_XML}?{params}",
        headers={"User-Agent": "KB-Trade-Finance-Bridge/1.0", "Accept": "application/xml"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return parse_us_treasury_3m(response.read())
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ET.ParseError, ValueError):
        return None


def _sample_series(n=300, spot=1380.0, daily_vol=0.005, seed=7) -> np.ndarray:
    """실데이터 조회 실패 시 사용하는 합성 환율 시계열."""
    rng = np.random.default_rng(seed)
    rets = rng.normal(0, daily_vol, n)
    path = spot * np.exp(np.cumsum(rets))
    return path


def get_market_data(currency: str = "USD") -> MarketData:
    """실데이터 우선, 실패 시 샘플로 자동 폴백."""
    currency = currency.upper()
    if currency not in CURRENCY_SPECS:
        raise ValueError(f"지원하지 않는 통화입니다: {currency}")
    spec = CURRENCY_SPECS[currency]
    foreign_rate = fetch_us_treasury_3m() if currency == "USD" else None
    i_foreign = foreign_rate[1] if foreign_rate else float(spec["reference_rate"])
    foreign_asof = foreign_rate[0] if foreign_rate else ""
    foreign_source = "US_TREASURY_3M" if foreign_rate else "REFERENCE"
    series = fetch_ecos_series(STAT_USDKRW, spec["ecos_item"])
    if series is not None:
        series = series * float(spec.get("ecos_scale", 1.0))
        spot = float(series[-1])
        base_rates = fetch_ecos_series(
            STAT_BASE_RATE, ITEM_BASE_RATE, days=730, freq="M", min_points=1
        )
        i_krw = float(base_rates[-1] / 100) if base_rates is not None else 0.032
        base_source = "ECOS" if base_rates is not None else "REFERENCE"
        return MarketData(spot, series, i_krw, i_foreign, "ECOS",
                          asof=dt.date.today().isoformat(), currency=currency,
                          rate_source=f"{base_source}+{foreign_source}",
                          foreign_rate_asof=foreign_asof,
                          foreign_rate_url=US_TREASURY_XML if foreign_rate else "")
    series = _sample_series(spot=spec["spot"], daily_vol=spec["daily_vol"])
    return MarketData(float(series[-1]), series, 0.032, i_foreign, "SAMPLE",
                      asof=dt.date.today().isoformat(), currency=currency,
                      rate_source=f"REFERENCE+{foreign_source}",
                      foreign_rate_asof=foreign_asof,
                      foreign_rate_url=US_TREASURY_XML if foreign_rate else "")


def log_returns(series: np.ndarray) -> np.ndarray:
    return np.diff(np.log(series))


def ewma_volatility(series: np.ndarray, lam: float = 0.94) -> float:
    """
    RiskMetrics EWMA. 일간 변동성(σ_daily) 반환.
    σ²_t = (1-λ) Σ λ^k r²_{t-1-k}
    """
    r = log_returns(series)
    r2 = r[::-1] ** 2
    w = (1 - lam) * lam ** np.arange(len(r2))
    var_daily = np.sum(w * r2)
    return float(np.sqrt(var_daily))


def annualize_vol(sigma_daily: float) -> float:
    return sigma_daily * np.sqrt(TRADING_DAYS)


def simulate_gbm(spot: float, sigma_daily: float, horizon_days: int,
                 n_sims: int = 50_000, drift: float = 0.0,
                 seed: int = 42) -> np.ndarray:
    """기하 브라운 운동 몬테카를로. 만기 환율 배열 반환."""
    rng = np.random.default_rng(seed)
    T = horizon_days
    z = rng.standard_normal(n_sims)
    st = spot * np.exp((drift - 0.5 * sigma_daily**2) * T
                       + sigma_daily * np.sqrt(T) * z)
    return st


def simulate_bootstrap(series: np.ndarray, spot: float, horizon_days: int,
                       n_sims: int = 50_000, seed: int = 42) -> np.ndarray:
    """
    히스토리컬 부트스트랩. 과거 일간 로그수익률을 복원추출해
    horizon_days 만큼 누적 → 원/달러의 fat tail을 자연 반영.
    """
    r = log_returns(series)
    rng = np.random.default_rng(seed)
    draws = rng.choice(r, size=(n_sims, horizon_days), replace=True)
    cum = draws.sum(axis=1)
    return spot * np.exp(cum)


@dataclass
class RiskMetrics:
    expected: float
    current: float
    var95: float
    es975: float
    loss_var: float
    dist: np.ndarray = field(repr=False, default=None)


def receipt_distribution(fx_dist: np.ndarray, notional_fx: float,
                         spot: float, direction: str = "export") -> RiskMetrics:
    """
    만기 환율 분포 → 원화 금액 분포 → 리스크 지표.
    direction: 'export'(수취) | 'import'(지급)
    수출은 환율 하락이 손실, 수입은 환율 상승이 손실.
    """
    krw = fx_dist * notional_fx
    current = spot * notional_fx
    expected = float(np.mean(krw))

    if direction == "export":
        var_level = float(np.percentile(krw, 5))
        tail = krw[krw <= var_level]
    else:
        var_level = float(np.percentile(krw, 95))
        tail = krw[krw >= var_level]

    es = float(np.mean(tail)) if len(tail) else var_level
    loss = current - var_level if direction == "export" else var_level - current
    return RiskMetrics(expected, current, var_level, es, abs(loss), krw)


def cip_forward(spot: float, i_krw: float, i_usd: float,
                horizon_days: int) -> float:
    """F = S · (1 + i_krw·T) / (1 + i_usd·T), T는 연환산."""
    T = horizon_days / 365.0
    return spot * (1 + i_krw * T) / (1 + i_usd * T)


@dataclass
class HedgeResult:
    ratio_minvar: float
    ratio_target: Optional[float]
    forward: float
    table: dict


def _blend(fx_dist: np.ndarray, notional_fx: float, forward: float,
           h: float, direction: str) -> np.ndarray:
    """헤지비율 h: h만큼 선물환 확정, 나머지는 시장 노출."""
    hedged = forward * notional_fx * h
    open_leg = fx_dist * notional_fx * (1 - h)
    return hedged + open_leg


def optimize_hedge(fx_dist: np.ndarray, notional_fx: float, spot: float,
                   forward: float, direction: str = "export",
                   loss_limit_krw: Optional[float] = None) -> HedgeResult:
    """
    - 분산최소 비율: 수취액 분산을 최소화하는 h
    - 목표 비율: 최악5% 손실이 loss_limit 이내가 되는 최소 h
    """
    hs = np.linspace(0, 1, 101)
    current = spot * notional_fx

    variances, worst_losses = [], []
    for h in hs:
        blend = _blend(fx_dist, notional_fx, forward, h, direction)
        variances.append(np.var(blend))
        if direction == "export":
            worst = current - np.percentile(blend, 5)
        else:
            worst = np.percentile(blend, 95) - current
        worst_losses.append(max(worst, 0))

    variances = np.array(variances)
    worst_losses = np.array(worst_losses)

    ratio_minvar = float(hs[int(np.argmin(variances))])

    ratio_target = None
    if loss_limit_krw is not None:
        ok = np.where(worst_losses <= loss_limit_krw)[0]
        if len(ok):
            ratio_target = float(hs[ok[0]])
        else:
            ratio_target = 1.0

    table = {}
    for h in (0.0, ratio_target if ratio_target is not None else 0.62, 1.0):
        blend = _blend(fx_dist, notional_fx, forward, h, direction)
        table[round(h, 2)] = {
            "expected": float(np.mean(blend)),
            "worst5": float(np.percentile(blend, 5) if direction == "export"
                            else np.percentile(blend, 95)),
            "std": float(np.std(blend)),
        }

    return HedgeResult(ratio_minvar, ratio_target, forward, table)


@dataclass
class FxRiskReport:
    direction: str
    notional_fx: float
    horizon_days: int
    market: MarketData
    sigma_daily: float
    sigma_annual: float
    metrics_mc: RiskMetrics
    metrics_bs: RiskMetrics
    forward: float
    hedge: HedgeResult


def run(notional_fx: float = 500_000,
        horizon_days: int = 138,
        direction: str = "export",
        loss_limit_krw: Optional[float] = 20_000_000,
        currency: str = "USD",
        n_sims: int = 20_000) -> FxRiskReport:
    if notional_fx <= 0:
        raise ValueError("거래 금액은 0보다 커야 합니다.")
    if horizon_days <= 0 or horizon_days > 730:
        raise ValueError("결제 기간은 1~730일이어야 합니다.")
    if direction not in {"export", "import"}:
        raise ValueError("거래 방향은 export 또는 import여야 합니다.")

    md = get_market_data(currency)
    sig_d = ewma_volatility(md.rates)
    sig_a = annualize_vol(sig_d)

    mc = simulate_gbm(md.spot, sig_d, horizon_days, n_sims=n_sims)
    bs = simulate_bootstrap(md.rates, md.spot, horizon_days, n_sims=n_sims)

    m_mc = receipt_distribution(mc, notional_fx, md.spot, direction)
    m_bs = receipt_distribution(bs, notional_fx, md.spot, direction)

    fwd = cip_forward(md.spot, md.i_krw, md.i_usd, horizon_days)
    hedge = optimize_hedge(mc, notional_fx, md.spot, fwd, direction,
                           loss_limit_krw)

    return FxRiskReport(direction, notional_fx, horizon_days, md,
                        sig_d, sig_a, m_mc, m_bs, fwd, hedge)


def _won(x: float) -> str:
    return f"{x/1e8:.2f}억" if abs(x) >= 1e8 else f"{x/1e4:,.0f}만원"


def print_report(rep: FxRiskReport):
    md = rep.market
    tag = "실데이터(ECOS)" if md.source == "ECOS" else "샘플 데이터(폴백)"
    print("=" * 58)
    print(f" 환리스크 리포트   [{tag}]   기준일 {md.asof}")
    print("=" * 58)
    print(f" 거래방향        {'수출(수취)' if rep.direction=='export' else '수입(지급)'}")
    print(f" 노출규모        {md.currency} {rep.notional_fx:,.0f}")
    print(f" 결제일까지      {rep.horizon_days}일")
    print(f" 현재 현물환율   {md.spot:,.2f} 원/달러")
    print("-" * 58)
    print(f" EWMA 일간변동성 {rep.sigma_daily*100:.3f}%  (연 {rep.sigma_annual*100:.1f}%)")
    print(f" CIP 이론선물환  {rep.forward:,.2f} 원/달러")
    print("-" * 58)
    print(" [몬테카를로]")
    print(f"   기대 수취액   {_won(rep.metrics_mc.expected)}")
    print(f"   현재 기준액   {_won(rep.metrics_mc.current)}")
    print(f"   VaR(95%)      {_won(rep.metrics_mc.var95)}   (손실 {_won(rep.metrics_mc.loss_var)})")
    print(f"   ES(97.5%)     {_won(rep.metrics_mc.es975)}")
    print(" [히스토리컬 부트스트랩]")
    print(f"   VaR(95%)      {_won(rep.metrics_bs.var95)}   (손실 {_won(rep.metrics_bs.loss_var)})")
    print("-" * 58)
    h = rep.hedge
    print(" [헤지 최적화]")
    print(f"   분산최소 비율        {h.ratio_minvar*100:.0f}%")
    if h.ratio_target is not None:
        print(f"   손실한도 충족 최소   {h.ratio_target*100:.0f}%")
    print(f"   {'비율':>6} | {'기대수취':>10} | {'최악5%':>10} | {'표준편차':>9}")
    for r, v in h.table.items():
        print(f"   {r*100:>5.0f}% | {_won(v['expected']):>10} | "
              f"{_won(v['worst5']):>10} | {v['std']/1e4:>7,.0f}만")
    print("=" * 58)


if __name__ == "__main__":
    report = run(notional_fx=500_000, horizon_days=138,
                 direction="export", loss_limit_krw=20_000_000)
    print_report(report)
