from __future__ import annotations

import argparse
import asyncio
import statistics
import time
import uuid
from collections import Counter

import httpx


PAYLOAD = {
    "transaction": {
        "biz_type": "sme",
        "direction": "export",
        "country": "vn",
        "item": "자동차부품",
        "payment_term": "tt",
        "amount": 100_000,
        "currency": "USD",
        "horizon_days": 30,
    }
}


async def main() -> None:
    parser = argparse.ArgumentParser(description="은행형 API 동시접속 스모크 부하 시험")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--token", default="")
    args = parser.parse_args()
    semaphore = asyncio.Semaphore(args.concurrency)
    statuses: Counter[str] = Counter()
    latencies: list[float] = []

    headers = {"X-Request-Purpose": "risk_review"}
    if args.token:
        headers["Authorization"] = f"Bearer {args.token}"

    async with httpx.AsyncClient(base_url=args.url, timeout=120) as client:
        async def run_one(index: int) -> None:
            async with semaphore:
                started = time.perf_counter()
                try:
                    response = await client.post(
                        "/api/analyze",
                        json=PAYLOAD,
                        headers={
                            **headers,
                            "X-Request-ID": f"load-{index}-{uuid.uuid4().hex[:12]}",
                            "Idempotency-Key": f"load-{index}-{uuid.uuid4().hex}",
                        },
                    )
                    statuses[str(response.status_code)] += 1
                except Exception as exc:
                    statuses[exc.__class__.__name__] += 1
                finally:
                    latencies.append((time.perf_counter() - started) * 1000)

        wall_started = time.perf_counter()
        await asyncio.gather(*(run_one(index) for index in range(args.requests)))
        wall = time.perf_counter() - wall_started

    ordered = sorted(latencies)
    percentile = lambda fraction: ordered[min(len(ordered) - 1, int(len(ordered) * fraction))]
    print(f"requests={args.requests} concurrency={args.concurrency} wall_seconds={wall:.2f}")
    print(f"throughput_rps={args.requests / wall:.2f} statuses={dict(statuses)}")
    print(
        f"latency_ms mean={statistics.mean(latencies):.1f} "
        f"p50={percentile(0.50):.1f} p95={percentile(0.95):.1f} p99={percentile(0.99):.1f}"
    )


if __name__ == "__main__":
    asyncio.run(main())
