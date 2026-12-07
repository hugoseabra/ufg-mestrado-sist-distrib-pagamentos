"""The five ledger nodes (PostgreSQL + Patroni) as the container scenarios see them.

Node ``pgN`` answers on host ports ``PG_BASE+N`` (PostgreSQL) and ``REST_BASE+N``
(Patroni). The commands that stop, start, kill or cut a node off the network
are templates, so the same scenarios drive containers or local processes.
"""

import asyncio
import os
import shlex
import subprocess
import time

import asyncpg
import httpx

NODES = [f"pg{i}" for i in range(1, 6)]
PG_BASE = int(os.environ.get("SCENARIO_PG_PORT_BASE", "5550"))
REST_BASE = int(os.environ.get("SCENARIO_REST_PORT_BASE", "8020"))
NODE_CMD = os.environ.get("SCENARIO_NODE_CMD", "docker {action} ledger-{node}")
PARTITION_CMD = os.environ.get(
    "SCENARIO_PARTITION_CMD", "docker network {action} payments_default ledger-{node}"
)
DATABASE = os.environ.get("SCENARIO_LEDGER_DB", "postgres")


def dsn(node: str) -> str:
    """Connection string of one node."""
    return f"postgresql://postgres:postgres@localhost:{PG_BASE + int(node[2:])}/{DATABASE}"


def rest(node: str) -> str:
    """Patroni REST URL of one node."""
    return f"http://localhost:{REST_BASE + int(node[2:])}"


def control(action: str, node: str) -> None:
    """``stop``, ``start`` or ``kill`` one node."""
    subprocess.run(
        shlex.split(NODE_CMD.format(action=action, node=node)), check=True, capture_output=True
    )


def partition(action: str, node: str) -> None:
    """``disconnect`` one node from the others, or ``connect`` it back."""
    subprocess.run(
        shlex.split(PARTITION_CMD.format(action=action, node=node)), check=True, capture_output=True
    )


def primary(timeout_s: float = 40.0, exclude: frozenset[str] = frozenset()) -> str:
    """The node holding the leader lock."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for node in NODES:
            if node in exclude:
                continue
            try:
                if httpx.get(f"{rest(node)}/primary", timeout=1).status_code == 200:
                    return node
            except httpx.HTTPError:
                pass
        time.sleep(0.5)
    raise TimeoutError("no primary elected")


def wait_all_running(timeout_s: float = 90.0) -> None:
    """Wait until the five nodes answer healthy."""
    deadline = time.monotonic() + timeout_s
    pending = set(NODES)
    while pending and time.monotonic() < deadline:
        for node in list(pending):
            try:
                if httpx.get(f"{rest(node)}/health", timeout=1).status_code == 200:
                    pending.discard(node)
            except httpx.HTTPError:
                pass
        time.sleep(0.5)
    if pending:
        raise TimeoutError(f"nodes not back: {sorted(pending)}")


def restore_all() -> None:
    """Reconnect and start every node, then wait for them."""
    for node in NODES:
        try:
            partition("connect", node)
        except subprocess.CalledProcessError:
            pass  # already connected
        control("start", node)
    wait_all_running()


async def entries_on(node: str) -> list[tuple] | None:
    """The entries of one node, in log order; ``None`` if it does not answer."""
    try:
        conn = await asyncpg.connect(dsn(node), timeout=3)
    except (TimeoutError, OSError, asyncpg.PostgresError):
        return None
    try:
        rows = await conn.fetch(
            "SELECT seq, transaction_id, account_id, direction, amount_cents FROM entries"
            " ORDER BY seq"
        )
        return [tuple(r) for r in rows]
    finally:
        await conn.close()


async def nodes_with(transaction_prefix: str, timeout_s: float = 10.0) -> int:
    """How many nodes hold entries of a transaction, once replication caught up."""
    deadline = time.monotonic() + timeout_s
    while True:
        count = 0
        for node in NODES:
            rows = await entries_on(node)
            if rows and any(r[1].startswith(transaction_prefix) for r in rows):
                count += 1
        if count >= 3 or time.monotonic() > deadline:
            return count
        await asyncio.sleep(0.3)


def available() -> bool:
    """Whether the ledger nodes answer at all (the scenario is skipped otherwise)."""
    for node in NODES:
        try:
            httpx.get(f"{rest(node)}/health", timeout=1)
            return True
        except httpx.HTTPError:
            continue
    return False
