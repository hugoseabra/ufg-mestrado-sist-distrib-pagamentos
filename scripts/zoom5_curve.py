#!/usr/bin/env python3
"""Zoom 5 through the real gateway: measure R at several utilizations and compare with the formula.

Each request goes client -> gateway -> payments over HTTP; payments serves it on
one M/M/1 server with mean service time S. The HTTP path adds a fixed cost that
is not part of the queue, so the script first measures it at low load
(R = S + overhead when nobody waits) and then compares every point with
``S / (1 - U) + overhead``.

Usage::

    zoom5_curve.py [--gateway URL] [--service-s 0.02] [--points 0.3,0.5,0.7,0.8,0.9]
                   [--scale 1.0] [--out reports/zoom5.json]

``--scale`` multiplies the number of requests per point (use 0.2 for a quick look).
"""

import argparse
import asyncio
import json
import pathlib

import httpx

from paycore.load import run_load

CALIBRATION_U = 0.05  # almost no waiting: what is left over S is the HTTP path


def requests_for(utilization: float, scale: float) -> int:
    """More requests near saturation, where the mean converges slowly."""
    return max(200, int(scale * 900 / (1 - utilization)))


async def measure(gateway: str, api_key: str, service_s: float, points: list[float], scale: float):
    """Run the calibration and one load per point; return the rows."""
    limits = httpx.Limits(max_connections=400, max_keepalive_connections=400)
    async with httpx.AsyncClient(base_url=gateway, timeout=60, limits=limits) as client:
        headers = {"X-Api-Key": api_key}

        async def work() -> None:
            (await client.get("/work", headers=headers)).raise_for_status()

        calm = await run_load(
            work, rate_per_s=CALIBRATION_U / service_s, requests=int(300 * scale) or 60, seed=1
        )
        overhead_s = calm.mean_s - service_s / (1 - CALIBRATION_U)
        print(f"overhead of the HTTP path: {overhead_s * 1000:.2f} ms (measured at U = 0.05)")
        rows = []
        for index, utilization in enumerate(points):
            result = await run_load(
                work,
                rate_per_s=utilization / service_s,
                requests=requests_for(utilization, scale),
                seed=10 + index,
            )
            formula_s = service_s / (1 - utilization)
            rows.append(
                {
                    "utilization": utilization,
                    "requests": result.requests,
                    "measured_ms": result.mean_s * 1000,
                    "p95_ms": result.p95_s * 1000,
                    "formula_ms": formula_s * 1000,
                    "predicted_ms": (formula_s + overhead_s) * 1000,
                }
            )
            row = rows[-1]
            off = (row["measured_ms"] / row["predicted_ms"] - 1) * 100
            print(
                f"U = {utilization:.2f}  n = {row['requests']:>5}"
                f"  measured {row['measured_ms']:7.1f} ms"
                f"   S/(1-U) = {row['formula_ms']:6.1f} ms"
                f"   + overhead = {row['predicted_ms']:6.1f} ms   ({off:+.0f}%)"
            )
    return {"service_ms": service_s * 1000, "overhead_ms": overhead_s * 1000, "points": rows}


def main() -> None:
    """Parse the command line, measure, print and save."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--gateway", default="http://localhost:8080")
    parser.add_argument("--api-key", default="test-merchant-key")
    parser.add_argument("--service-s", type=float, default=0.02)
    parser.add_argument("--points", default="0.3,0.5,0.7,0.8,0.9")
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--out", default="reports/zoom5.json")
    args = parser.parse_args()
    points = [float(p) for p in args.points.split(",")]
    data = asyncio.run(measure(args.gateway, args.api_key, args.service_s, points, args.scale))
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2))
    print(f"saved {out}")


if __name__ == "__main__":
    main()
