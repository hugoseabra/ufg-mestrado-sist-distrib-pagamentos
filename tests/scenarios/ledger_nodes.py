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
# The compose file publishes Patroni on "<prefix>1" to "<prefix>5" and reads the same variable.
REST_BASE = int(
    os.environ.get(
        "SCENARIO_REST_PORT_BASE", os.environ.get("LEDGER_REST_PORT_PREFIX", "802") + "0"
    )
)
NODE_CMD = os.environ.get("SCENARIO_NODE_CMD", "docker {action} ledger-{node}")
PARTITION_CMD = os.environ.get(
    "SCENARIO_PARTITION_CMD", "docker network {action} payments_default ledger-{node}"
)
DATABASE = os.environ.get("SCENARIO_LEDGER_DB", "postgres")
# Two-sided cut (a group of nodes on one side, everything else on the other) and
# SQL run on a node itself, which still works when the node is cut off. There is
# no default: without these the two-sided scenario is skipped.
SPLIT_CMD = os.environ.get("SCENARIO_SPLIT_CMD", "")
HEAL_CMD = os.environ.get("SCENARIO_HEAL_CMD", "")
NODE_SQL_CMD = os.environ.get("SCENARIO_NODE_SQL_CMD", "")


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


def can_split() -> bool:
    """Whether this environment can cut the network in two sides."""
    return bool(SPLIT_CMD and HEAL_CMD and NODE_SQL_CMD)


def split(side: list[str]) -> None:
    """Cut the network in two: ``side`` on one side, every other node and service on the other."""
    subprocess.run(
        shlex.split(SPLIT_CMD.format(nodes=" ".join(side))), check=True, capture_output=True
    )


def heal() -> None:
    """Remove the two-sided cut."""
    subprocess.run(shlex.split(HEAL_CMD), check=True, capture_output=True)


def sql_on(node: str, statement: str) -> subprocess.CompletedProcess:
    """Run ``statement`` on the node itself (not over the network); never raises."""
    command = NODE_SQL_CMD.format(node=node, sql=shlex.quote(statement))
    return subprocess.run(shlex.split(command), capture_output=True, text=True)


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
    if HEAL_CMD:
        heal()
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


async def replication_flowing(timeout_s: float = 120.0) -> None:
    """Wait until every replica replays WAL written now on the primary.

    A replica cut off and reconnected can look healthy and hold the same
    entries while its WAL receiver still sits on a dead connection; it only
    notices after ``wal_receiver_timeout``. Writing a WAL switch on the primary
    and waiting for every replica to replay past it proves the stream works.
    """
    deadline = time.monotonic() + timeout_s
    leader = primary(timeout_s=timeout_s)
    conn = await asyncpg.connect(dsn(leader), timeout=5)
    try:
        await conn.execute("SELECT pg_switch_wal()")
        target = await conn.fetchval("SELECT pg_current_wal_lsn()")
    finally:
        await conn.close()
    pending = [n for n in NODES if n != leader]
    while pending:
        for node in list(pending):
            try:
                replica = await asyncpg.connect(dsn(node), timeout=3)
                try:
                    done = await replica.fetchval(
                        "SELECT pg_last_wal_replay_lsn() >= $1::pg_lsn", target
                    )
                finally:
                    await replica.close()
            except (TimeoutError, OSError, asyncpg.PostgresError):
                done = False
            if done:
                pending.remove(node)
        if pending and time.monotonic() > deadline:
            raise TimeoutError(f"replicas not streaming from {leader}: {pending}")
        await asyncio.sleep(0.5)


def available() -> bool:
    """Whether the ledger nodes answer at all (the scenario is skipped otherwise)."""
    for node in NODES:
        try:
            httpx.get(f"{rest(node)}/health", timeout=1)
            return True
        except httpx.HTTPError:
            continue
    return False
