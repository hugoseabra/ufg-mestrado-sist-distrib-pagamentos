"""The views' PostgreSQL keeps, per payment, the newest event by seq (D11)."""

import os
import uuid

import pytest

from read_views.projector import InMemoryViews, PaymentRow, PostgresViews

pytestmark = pytest.mark.anyio

DSN = os.environ.get("VIEWS_DSN") or os.environ.get("LEDGER_DSN")


@pytest.fixture(
    params=[
        "memory",
        pytest.param(
            "postgres",
            marks=[
                pytest.mark.postgres,
                pytest.mark.skipif(DSN is None, reason="VIEWS_DSN not set"),
            ],
        ),
    ]
)
async def views(request: pytest.FixtureRequest):
    """One views store per adapter."""
    if request.param == "memory":
        yield InMemoryViews()
        return
    store = await PostgresViews.connect(DSN)
    yield store
    await store.close()


def _row(pid: str, state: str, seq: int, captured: int = 0) -> PaymentRow:
    """A view row of one payment."""
    return PaymentRow(
        payment_id=pid,
        merchant_id=f"m-{pid}",
        state=state,
        amount_cents=4_000,
        captured_cents=captured,
        refunded_cents=0,
        last_seq=seq,
    )


async def test_older_event_does_not_overwrite_newer(views):
    """CAPTURED (seq 2) applied first; AUTHORIZED (seq 1) arriving later is ignored."""
    pid = uuid.uuid4().hex
    assert await views.upsert_if_newer(_row(pid, "CAPTURED", 2, 4_000))
    assert not await views.upsert_if_newer(_row(pid, "AUTHORIZED", 1))

    [row] = await views.payments_of(f"m-{pid}")
    assert (row.state, row.captured_cents) == ("CAPTURED", 4_000)
