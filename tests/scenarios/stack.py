"""Connection settings and handles of the container level."""

import asyncio
import json
import os
import subprocess
import time
from dataclasses import dataclass

import httpx

from paysdk.client import PaymentsClient

GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://localhost:8080")
BANK_URL = os.environ.get("BANK_URL", "http://localhost:8090")
LEDGER_DSN = os.environ.get(
    "SCENARIO_LEDGER_DSN",
    "postgresql://postgres:postgres@localhost:5551,localhost:5552,localhost:5553,"
    "localhost:5554,localhost:5555/postgres?target_session_attrs=read-write",
)
API_KEY = os.environ.get("SCENARIO_API_KEY", "test-merchant-key")


@dataclass
class Stack:
    """Handles a container scenario needs."""

    sdk: PaymentsClient
    gateway: httpx.AsyncClient
    bank: httpx.AsyncClient
    ledger_dsn: str


COMPOSE_FILE = os.environ.get("SCENARIO_COMPOSE_FILE", "infra/compose/docker-compose.yml")
PAYMENTS_REPLICAS = int(os.environ.get("SCENARIO_PAYMENTS_REPLICAS", "2"))
# For runs without Docker (processes on the host): comma-separated payments URLs.
PAYMENTS_URLS = [u for u in os.environ.get("SCENARIO_PAYMENTS_URLS", "").split(",") if u]

_IN_CONTAINER = """
import json, sys, urllib.request
method, path, body = sys.argv[1], sys.argv[2], sys.argv[3]
req = urllib.request.Request("http://localhost:8000" + path, method=method,
    data=body.encode() if body else None, headers={"content-type": "application/json"})
try:
    with urllib.request.urlopen(req, timeout=30) as r:
        print(r.status); print(r.read().decode())
except urllib.error.HTTPError as e:
    print(e.code); print(e.read().decode())
"""


def payments_control(
    method: str, path: str, body: dict | None = None, replicas: list[int] | None = None
) -> list[tuple[int, str]]:
    """Call an internal route on payments replicas (they have no port on the host).

    Returns ``(status, body)`` per replica. Uses ``docker compose exec`` unless
    ``SCENARIO_PAYMENTS_URLS`` points straight at the processes.
    """
    payload = json.dumps(body) if body is not None else ""
    if PAYMENTS_URLS:
        urls = [PAYMENTS_URLS[i - 1] for i in (replicas or range(1, len(PAYMENTS_URLS) + 1))]
        out = []
        for url in urls:
            response = httpx.request(
                method,
                url + path,
                content=payload or None,
                timeout=30,
                headers={"content-type": "application/json"},
            )
            out.append((response.status_code, response.text))
        return out
    out = []
    for index in replicas or range(1, PAYMENTS_REPLICAS + 1):
        done = _exec_when_up(index, method, path, payload)
        status, _, text = done.stdout.partition("\n")
        out.append((int(status), text))
    return out


def _exec_when_up(
    index: int, method: str, path: str, payload: str, timeout_s: float = 40.0
) -> subprocess.CompletedProcess:
    """Run the call inside one payments replica, waiting while it restarts.

    A scenario that crashes a replica on purpose (a breakpoint) leaves it
    restarting for a few seconds; ``docker compose exec`` fails meanwhile.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return _exec(index, method, path, payload)
        except subprocess.CalledProcessError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


def _exec(index: int, method: str, path: str, payload: str) -> subprocess.CompletedProcess:
    """One ``docker compose exec`` of the in-container client."""
    done = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            COMPOSE_FILE,
            "exec",
            "-T",
            "--index",
            str(index),
            "payments",
            "python",
            "-c",
            _IN_CONTAINER,
            method,
            path,
            payload,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return done


KAFKA_EXTERNAL = os.environ.get("SCENARIO_KAFKA", "localhost:9094")
NOTIFICATIONS_URL = os.environ.get("SCENARIO_NOTIFICATIONS_URL", "http://localhost:8092")
VIEWS_URL = os.environ.get("SCENARIO_VIEWS_URL", "http://localhost:8093")
ANTIFRAUD_URL = os.environ.get("SCENARIO_ANTIFRAUD_URL", "http://localhost:8091")


async def eventually(check, timeout_s: float = 20.0, every_s: float = 0.3):
    """Call the async ``check`` until it returns something truthy, or fail after ``timeout_s``."""
    deadline = time.monotonic() + timeout_s
    while True:
        result = await check()
        if result:
            return result
        if time.monotonic() > deadline:
            raise AssertionError(f"condition not met in {timeout_s}s: last value {result!r}")
        await asyncio.sleep(every_s)
