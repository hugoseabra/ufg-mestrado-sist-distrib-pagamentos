"""Helpers to drive the five-node Patroni rehearsal from the tests.

Node ``pgN`` is reachable from the host on PostgreSQL port ``5540+N`` and
Patroni REST port ``8010+N``. Reused by phase 5.
"""

import asyncio
import os
import shlex
import subprocess
import time

import asyncpg
import httpx

NODES = [f"pg{i}" for i in range(1, 6)]


def pg_port(node: str) -> int:
    """Host port of a node's PostgreSQL."""
    return 5540 + int(node[2:])


def rest_url(node: str) -> str:
    """Host URL of a node's Patroni REST API."""
    return f"http://localhost:{8010 + int(node[2:])}"


def dsn(node: str) -> str:
    """Connection string of one node."""
    return f"postgresql://postgres:postgres@localhost:{pg_port(node)}/postgres"


def primary(timeout_s: float = 30.0, exclude: set[str] = frozenset()) -> str:
    """Return the node that holds the leader lock (``GET /primary`` is 200 only there)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for node in NODES:
            if node in exclude:
                continue
            try:
                if httpx.get(f"{rest_url(node)}/primary", timeout=1).status_code == 200:
                    return node
            except httpx.HTTPError:
                pass
        time.sleep(0.5)
    raise TimeoutError("no primary elected")


def primary_dsn() -> str:
    """Connection string of the current primary."""
    return dsn(primary())


# Command that stops, starts or kills one node. Default: its container. Set
# REHEARSAL_NODE_CMD (for example "bash ctl.sh {action} {node}") to drive nodes
# running outside Docker.
NODE_CMD = os.environ.get("REHEARSAL_NODE_CMD", "docker {action} rehearsal-{node}")


def docker(action: str, node: str) -> None:
    """Stop, start or kill one node."""
    command = shlex.split(NODE_CMD.format(action=action, node=node))
    subprocess.run(command, check=True, capture_output=True)


def wait_streaming(nodes: list[str], timeout_s: float = 60.0) -> None:
    """Wait until every node in ``nodes`` reports itself running to Patroni."""
    deadline = time.monotonic() + timeout_s
    pending = set(nodes)
    while pending and time.monotonic() < deadline:
        for node in list(pending):
            try:
                state = httpx.get(f"{rest_url(node)}/health", timeout=1)
                if state.status_code == 200:
                    pending.discard(node)
            except httpx.HTTPError:
                pass
        time.sleep(0.5)
    if pending:
        raise TimeoutError(f"nodes not back: {sorted(pending)}")


async def copies_of(table: str, marker: str, nodes: list[str], wait_s: float = 5.0) -> int:
    """Count nodes where the row ``marker`` of ``table`` is visible, polling up to ``wait_s``."""
    deadline = time.monotonic() + wait_s
    while True:
        found = 0
        for node in nodes:
            try:
                conn = await asyncpg.connect(dsn(node), timeout=2)
            except (OSError, asyncpg.PostgresError):
                continue
            try:
                if await conn.fetchval(f"SELECT count(*) FROM {table} WHERE marker = $1", marker):
                    found += 1
            except asyncpg.UndefinedTableError:
                pass
            finally:
                await conn.close()
        if found >= 3 or time.monotonic() > deadline:
            return found
        await asyncio.sleep(0.3)
