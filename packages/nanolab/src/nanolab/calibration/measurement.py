"""Open-loop Poisson arrivals and cohort-based latency measurements."""

import asyncio
import math
import random
import statistics as st
import time
from pathlib import Path

import httpx

from nanolab.tasks.one_shot.statistics import quantile


def summarize(rows: list[dict], planned: int, duration: float, slo_ms: float) -> dict:
    """Keep unsuccessful requests separate from measured physical completions."""
    good = [
        r
        for r in rows
        if r["status"] == 200
        and all(
            isinstance(r.get(k), (float, int)) and math.isfinite(r[k]) and r[k] >= 0
            for k in ("service_ms", "io_ms", "response_ms")
        )
    ]
    reasons = []
    if len(good) != planned:
        reasons.append("unsuccessful requests")
    if len(good) < 20:
        reasons.append("too few completions for tails")
    lag = quantile([r["lag_ms"] for r in rows], 0.95) if rows else 0
    if lag > max(10, 100 * duration / max(planned, 1)):
        reasons.append("generator scheduling lag")
    result = {
        "requests": planned,
        "success": len(good),
        "offered_rps": planned / duration,
        "invalid_reasons": reasons,
        "generator_lag_p95_ms": lag,
        "tail_sample_warning": len(good) < 200,
    }
    for column, name in [("service_ms", "service"), ("response_ms", "response")]:
        values = [r[column] for r in good]
        result[f"{name}_mean_ms"] = st.mean(values) if values else None
        result[f"{name}_variance_ms2"] = (
            st.variance(values) if len(values) > 1 else None
        )
        for p in (25, 50, 95):
            result[f"{name}_p{p}_ms"] = quantile(values, p / 100) if values else None
    result["slo_violation_fraction"] = (
        sum(r["response_ms"] > slo_ms for r in good) / len(good) if good else None
    )
    return result


async def invoke(
    client: httpx.AsyncClient, url: str, payload: dict, scheduled: float
) -> dict:
    """Retain local scheduling lag and every terminal HTTP outcome."""
    start = time.monotonic()
    row: dict = {
        "scheduled": scheduled,
        "sent": start,
        "lag_ms": max(0, start - scheduled) * 1000,
    }
    try:
        response = await client.post(url, json={"input": payload})
        row.update(
            status=response.status_code, response_ms=(time.monotonic() - start) * 1000
        )
        row["rejection_reason"] = response.headers.get("X-Queue-Reject-Reason")
        try:
            body = response.json()
        except ValueError:
            row["error"] = response.text[:1000]
            return row
        if not isinstance(body, dict):
            raise ValueError("invocation response is not a JSON object")
        row["execution_id"] = body.get("executionId")
        output = body.get("output")
        row["output"] = output
        if response.status_code == 200 and isinstance(output, dict):
            row.update(
                {key: output[key] for key in ("service_ms", "io_ms") if key in output}
            )
        elif response.status_code != 200:
            row["error"] = body
    except (httpx.HTTPError, ValueError) as error:
        row.update(
            status=0, response_ms=(time.monotonic() - start) * 1000, error=str(error)
        )
    return row


async def arrivals(
    client: httpx.AsyncClient,
    url: str,
    payload: dict,
    rate: float,
    duration: float,
    seed: int,
    evidence: Path,
) -> list[dict]:
    """Send on an independent Poisson clock and drain all scheduled requests."""
    import json

    rng = random.Random(seed)  # nosec B311: reproducible arrivals
    start = time.monotonic()
    tasks = []
    arrival = rng.expovariate(rate)
    with evidence.open("w") as stream:

        async def one(scheduled):
            row = await invoke(client, url, payload, scheduled)
            stream.write(json.dumps(row) + "\n")
            stream.flush()
            return row

        while arrival < duration:
            scheduled = start + arrival
            await asyncio.sleep(max(0, scheduled - time.monotonic()))
            tasks.append(asyncio.create_task(one(scheduled)))
            arrival += rng.expovariate(rate)
        await asyncio.sleep(max(0, start + duration - time.monotonic()))
        return await asyncio.gather(*tasks)
