"""CAP, Zoom 3 and Zoom 4 against the five-node ledger (D5, D6, D7, D10, D11, D16).

Every test leaves the five nodes up and connected, whatever it broke.
"""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator

import httpx
import ledger_nodes
import pytest
from scenario_invariants import assert_replicas_agree
from stack import VIEWS_URL, Stack, eventually, payments_control

from paycore.states import PaymentState

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
async def five_nodes() -> AsyncIterator[None]:
    """Skip without the replicated ledger; put every node back afterwards.

    A node that was cut off answers its health check before its replication
    works again. The teardown waits until every replica replays new WAL and the
    five nodes hold the same entries, so the next scenario does not inherit it.
    """
    if not ledger_nodes.available():
        pytest.skip("replicated ledger not reachable")
    ledger_nodes.restore_all()
    yield
    ledger_nodes.restore_all()
    await ledger_nodes.replication_flowing(timeout_s=120)
    await assert_replicas_agree(timeout_s=120)


async def _card(stack: Stack, balance: int = 1_000_000) -> str:
    """A fresh funded card; returns its token."""
    card = f"4111{uuid.uuid4().int % 10**12:012d}"
    opened = await stack.bank.post(
        "/bank/accounts", json={"card_number": card, "balance_cents": balance}
    )
    opened.raise_for_status()
    return await stack.sdk.tokenize(card)


async def _authorized(stack: Stack, merchant: str, token: str, amount: int, key: str):
    """Authorize; while the outcome is UNKNOWN (bank answer late), resend with the same key.

    That is the client's side of the protocol (Zoom 1, D4): a capture of an
    UNKNOWN payment is refused (409), so the client settles it first.
    """
    payment = await stack.sdk.authorize(merchant, token, amount, key=key)
    for _ in range(10):
        if payment.state is not PaymentState.UNKNOWN:
            break
        await asyncio.sleep(0.5)
        payment = await stack.sdk.authorize(merchant, token, amount, key=key)
    assert payment.state is PaymentState.AUTHORIZED, payment.state
    return payment


async def _ride(stack: Stack, merchant: str) -> str:
    """Authorize and capture 10 with a fresh card; return the payment id.

    One card per ride: the antifraud declines a card past 5 authorizations
    an hour (velocity rule), and these scenarios are about the ledger.
    """
    token = await _card(stack)
    run = uuid.uuid4().hex[:10]
    payment = await _authorized(stack, merchant, token, 1_000, f"A-{run}")
    await stack.sdk.capture(payment.payment_id, 1_000, key=f"C-{run}")
    return payment.payment_id


async def _captured_on(node: str, payment_ids: list[str]) -> set[str]:
    """Which of ``payment_ids`` have their capture entries on ``node``."""
    rows = await ledger_nodes.entries_on(node) or []
    return {pid for pid in payment_ids if any(r[1] == f"{pid}:capture" for r in rows)}


async def test_primary_crash_loses_no_confirmed_write(stack: Stack, say):
    """Zoom 4: the primary dies; a new one is elected; every confirmed capture is still there."""
    merchant = f"m-{uuid.uuid4().hex[:8]}"
    confirmed = [await _ride(stack, merchant) for _ in range(20)]

    say(f"{len(confirmed)} capturas confirmadas")
    old = ledger_nodes.primary()
    say(f"derruba o primário {old} (kill -9)")
    ledger_nodes.control("kill", old)
    new = ledger_nodes.primary(exclude=frozenset({old}))
    say(f"novo primário eleito: {new}")

    assert new != old
    assert await _captured_on(new, confirmed) == set(confirmed)
    say(f"as {len(confirmed)} capturas confirmadas estão no novo primário")
    stack.sdk._retries = 8  # writes resume once the ledger reconnects to the new primary
    after = await _ride(stack, merchant)
    assert await _captured_on(new, [after]) == {after}
    say("e a plataforma voltou a escrever")


async def test_two_replicas_down_still_writes_three_down_refuses(stack: Stack, say):
    """Zoom 4: with 2 of 5 nodes down the quorum (3) remains; with 3 down writes are refused."""
    token = await _card(stack)
    merchant = f"m-{uuid.uuid4().hex[:8]}"
    leader = ledger_nodes.primary()
    replicas = [n for n in ledger_nodes.NODES if n != leader]

    for node in replicas[:2]:
        ledger_nodes.control("stop", node)
    await _ride(stack, merchant)
    say(f"{', '.join(replicas[:2])} fora: 3 de 5 no ar, a escrita confirma")

    ledger_nodes.control("stop", replicas[2])
    stack.sdk._retries = 0
    with pytest.raises(httpx.HTTPStatusError) as refused:
        await stack.sdk.authorize(merchant, token, 1_000, key=f"NOQ-{uuid.uuid4().hex}")
    assert refused.value.response.status_code == 503
    say(f"{replicas[2]} também fora: 2 de 5, a escrita é recusada (503)")


async def test_partition_minority_refuses_writes(stack: Stack, say):
    """CAP: the side with the primary and 1 replica refuses writes; reads still answer.

    Three nodes are cut off. The statement and the notifications keep
    answering (failure 5).
    """
    token = await _card(stack)
    merchant = f"m-{uuid.uuid4().hex[:8]}"
    before = await _ride(stack, merchant)
    leader = ledger_nodes.primary()
    majority = [n for n in ledger_nodes.NODES if n != leader][:3]

    for node in majority:
        ledger_nodes.partition("disconnect", node)
    say(f"{', '.join(majority)} isolados da rede: o primário {leader} fica com 1 réplica")
    stack.sdk._retries = 0
    with pytest.raises(httpx.HTTPStatusError) as refused:
        await stack.sdk.authorize(merchant, token, 1_000, key=f"CAP-{uuid.uuid4().hex}")
    assert refused.value.response.status_code == 503
    say("sem quórum (2 de 5), a escrita é recusada (503)")

    async with httpx.AsyncClient(base_url=VIEWS_URL, timeout=5) as views:
        statement = await views.get(f"/views/merchants/{merchant}")
    assert statement.status_code == 200  # reads of derived data still answer
    mailbox = await stack.bank.get("/mailbox", params={"payment_id": before})
    assert mailbox.status_code == 200
    say("o extrato e os avisos, que são dados derivados, continuam respondendo")


async def test_partition_two_sides_majority_writes_minority_refuses(stack: Stack, say):
    """CAP with the network cut in two: the majority side keeps writing, the minority refuses.

    The primary and one replica end up on one side; three replicas, etcd and the
    services on the other. No process is stopped: only the packets between the
    two sides are dropped. After the cut is healed the five nodes agree and no
    confirmed capture was lost (D5, D6).
    """
    if not ledger_nodes.can_split():
        pytest.skip("no two-sided cut in this environment (SCENARIO_SPLIT_CMD)")
    merchant = f"m-{uuid.uuid4().hex[:8]}"
    before = [await _ride(stack, merchant) for _ in range(5)]
    old = ledger_nodes.primary()
    companion = next(n for n in ledger_nodes.NODES if n != old)
    minority = [old, companion]
    majority = [n for n in ledger_nodes.NODES if n not in minority]
    say(f"antes: primário {old}, {len(before)} capturas confirmadas")

    ledger_nodes.split(minority)
    cut_at = time.monotonic()
    sides = f"{{{', '.join(minority)}}} | {{{', '.join(majority)}, etcd, serviços}}"
    say(f"rede cortada em dois: {sides}")
    alive = ledger_nodes.sql_on(companion, "SELECT 1")
    assert alive.returncode == 0
    say("nenhum processo parou: os dois lados seguem no ar, sem se enxergar")

    async def stepped_down() -> bool:
        probe = ledger_nodes.sql_on(old, "SELECT pg_is_in_recovery()")
        return probe.returncode != 0 or probe.stdout.strip() == "t"

    await eventually(stepped_down, timeout_s=45, every_s=0.5)
    say(f"lado menor: sem o etcd, {old} deixa de ser primário em {time.monotonic() - cut_at:.0f} s")
    refused = ledger_nodes.sql_on(old, "DELETE FROM entries WHERE false")
    assert refused.returncode != 0
    reason = "somente leitura" if "read-only" in refused.stderr else "não aceita conexões"
    say(f"lado menor: escrita em {old} recusada ({reason})")

    new = ledger_nodes.primary(timeout_s=60, exclude=frozenset(minority))
    assert new in majority
    say(f"lado maior: {new} eleito primário em {time.monotonic() - cut_at:.0f} s")
    stack.sdk._retries = 8  # writes resume once the ledger reconnects to the new primary
    during = [await _ride(stack, merchant) for _ in range(3)]
    assert await _captured_on(new, during) == set(during)
    say(f"lado maior: {len(during)} capturas confirmadas durante a partição")

    stale = ledger_nodes.sql_on(
        companion, f"SELECT count(*) FROM entries WHERE transaction_id = '{during[0]}:capture'"
    )
    assert stale.returncode == 0 and stale.stdout.strip() == "0"
    say(f"lado menor: {companion} ainda responde leitura, mas não vê as capturas novas")

    ledger_nodes.heal()
    healed_at = time.monotonic()
    ledger_nodes.wait_all_running()
    everything = before + during

    async def all_nodes_have_everything() -> bool:
        held = [await _captured_on(node, everything) for node in ledger_nodes.NODES]
        return all(h == set(everything) for h in held)

    await eventually(all_nodes_have_everything, timeout_s=60, every_s=0.5)
    assert ledger_nodes.primary() == new
    say(f"rede curada: {old} volta como réplica em {time.monotonic() - healed_at:.0f} s")
    say(f"os 5 nós têm as {len(everything)} capturas: nenhuma confirmada se perdeu")


async def test_primary_order_is_same_on_all_replicas(stack: Stack, say):
    """Zoom 3: 200 concurrent captures; every node has the same entries in the same order.

    One payments replica runs its clock 3 hours ahead: the clocks are only
    information, the order is the primary's log (D7, D16).
    """
    # The burst may outrun the bank's deadline on a small machine: a capture that
    # times out is resent with the same key, as any client would (D4).
    stack.sdk._retries = 8
    payments_control("POST", "/internal/clock", {"skew_s": 3 * 3600}, replicas=[1])
    say("uma réplica de payments com o relógio 3 h adiantado; 200 capturas concorrentes")
    try:
        # One merchant per payment: the per-merchant lock does not serialize them,
        # so the 200 captures really race for the log.
        authorized = [
            await _authorized(
                stack,
                f"m-{uuid.uuid4().hex[:8]}",
                await _card(stack),
                100,
                f"Z3A-{uuid.uuid4().hex}",
            )
            for _ in range(200)
        ]
        await asyncio.gather(
            *(
                stack.sdk.capture(p.payment_id, 100, key=f"Z3C-{uuid.uuid4().hex}")
                for p in authorized
            )
        )
    finally:
        payments_control("POST", "/internal/clock", {"skew_s": 0}, replicas=[1])

    await asyncio.sleep(2)  # let every standby replay
    logs = [await ledger_nodes.entries_on(node) for node in ledger_nodes.NODES]
    assert all(log == logs[0] for log in logs), "replicas disagree on the order"
    say(f"os 5 nós têm os mesmos {len(logs[0])} lançamentos, na mesma ordem")
    captured = {f"{p.payment_id}:capture" for p in authorized}
    assert len({r[1] for r in logs[0] if r[1] in captured}) == 200
