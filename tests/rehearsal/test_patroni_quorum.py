"""Phase 1 rehearsal: quorum 3 of 5 with Patroni, before the ledger moves onto it.

Needs ``make rehearsal`` (it starts the group and runs these tests). Each
test puts every node back before it ends.
"""

import asyncio
import uuid
from collections.abc import Iterator

import asyncpg
import httpx
import pytest
from patroni import NODES, copies_of, docker, dsn, primary, rest_url, wait_streaming

pytestmark = [pytest.mark.anyio, pytest.mark.rehearsal]

TABLE = "rehearsal_writes"


@pytest.fixture(autouse=True)
def all_nodes_back() -> Iterator[None]:
    """Skip without the group; every test starts and ends with the five nodes up."""
    if not any(_answers(node) for node in NODES):
        pytest.skip("Patroni group not running: use `make rehearsal`")
    for node in NODES:
        docker("start", node)
    wait_streaming(NODES)
    yield
    for node in NODES:
        docker("start", node)
    wait_streaming(NODES)


def _answers(node: str) -> bool:
    """Whether the node's Patroni REST API answers at all."""
    try:
        httpx.get(f"{rest_url(node)}/health", timeout=2)
    except httpx.HTTPError:
        return False
    return True


async def _primary_conn() -> asyncpg.Connection:
    """Connect to the current primary and make sure the table exists."""
    conn = await asyncpg.connect(dsn(primary()))
    await conn.execute(f"CREATE TABLE IF NOT EXISTS {TABLE} (marker TEXT PRIMARY KEY)")
    return conn


async def _write(conn: asyncpg.Connection, marker: str, timeout_s: float) -> None:
    """Insert one row and wait at most ``timeout_s`` for the quorum to confirm it."""
    await conn.execute(f"INSERT INTO {TABLE} VALUES ($1)", marker, timeout=timeout_s)


async def test_write_confirmed_on_three_nodes():
    """A confirmed write is on at least 3 of the 5 nodes."""
    conn = await _primary_conn()
    marker = uuid.uuid4().hex
    try:
        await _write(conn, marker, timeout_s=5)
    finally:
        await conn.close()

    assert await copies_of(TABLE, marker, NODES) >= 3


async def test_two_replicas_down_still_writes():
    """With 2 standbys stopped the remaining 3 copies still form a quorum."""
    leader = primary()
    for node in [n for n in NODES if n != leader][:2]:
        docker("stop", node)

    conn = await _primary_conn()
    try:
        await _write(conn, uuid.uuid4().hex, timeout_s=5)
    finally:
        await conn.close()


async def test_three_down_refuses_commit():
    """With 3 standbys stopped there is no quorum: the commit does not confirm."""
    conn = await _primary_conn()
    leader = primary()
    for node in [n for n in NODES if n != leader][:3]:
        docker("stop", node)

    try:
        with pytest.raises((TimeoutError, asyncio.TimeoutError)):
            await _write(conn, uuid.uuid4().hex, timeout_s=5)
    finally:
        conn.terminate()


async def test_primary_crash_elects_new_leader_without_loss():
    """The primary dies after 100 confirmed writes: a new leader has all 100."""
    batch = uuid.uuid4().hex
    conn = await _primary_conn()
    try:
        for i in range(100):
            await _write(conn, f"{batch}-{i}", timeout_s=5)
    finally:
        await conn.close()

    old = primary()
    docker("kill", old)
    new = primary(timeout_s=30, exclude={old})

    assert new != old
    conn = await asyncpg.connect(dsn(new))
    try:
        count = await conn.fetchval(
            f"SELECT count(*) FROM {TABLE} WHERE marker LIKE $1", f"{batch}-%"
        )
    finally:
        await conn.close()
    assert count == 100
