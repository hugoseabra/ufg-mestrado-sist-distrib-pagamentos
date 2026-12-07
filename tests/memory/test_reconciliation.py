"""Reconciliation and the day's cut (D12, D16)."""

import pytest
from harness import Platform
from invariants import assert_safety

from paycore.states import PaymentState
from payments.adapters import HttpLedger
from reconciliation.reconciler import FolderReportStore, Reconciler

pytestmark = pytest.mark.anyio

CARD = "4111111111111111"


class _Settlement:
    """The providers' report, read through the integration layer in process."""

    def __init__(self, platform: Platform) -> None:
        self._platform = platform

    async def settlement(self) -> list[dict]:
        return (await self._platform.integration.get("/provider/settlement")).json()


def _reconciler(platform: Platform, tmp_path) -> Reconciler:
    """The reconciler wired to the in-process platform."""
    return Reconciler(
        HttpLedger(platform.orchestrator._ledger._client._client),
        _Settlement(platform),
        FolderReportStore(str(tmp_path)),
        platform.resolver,
    )


async def _ride(platform: Platform, token: str, run: str, amount: int = 4_000) -> str:
    """Authorize and capture; return the payment id."""
    payment = await platform.sdk.authorize("rides", token, amount, key=f"A{run}")
    await platform.sdk.capture(payment.payment_id, amount, key=f"C{run}")
    return payment.payment_id


async def test_clean_day_matches(platform: Platform, tmp_path):
    """Every capture appears on both sides: no divergence, a report is stored."""
    platform.bank.open_account(CARD, 100_000)
    token = await platform.sdk.tokenize(CARD)
    for run in "abc":
        await _ride(platform, token, run)

    report = await _reconciler(platform, tmp_path).run("2026-12-07")

    assert (report.matched, report.divergences) == (3, [])
    assert (tmp_path / "reconciliation-2026-12-07.json").exists()


async def test_three_planted_divergences_are_found_and_compensated(platform: Platform, tmp_path):
    """A missing row, a different amount and a foreign row: all three found and compensated."""
    platform.bank.open_account(CARD, 100_000)
    token = await platform.sdk.tokenize(CARD)
    for run in "abc":
        await _ride(platform, token, run)
    vault = platform.sdk._vault
    await vault.post("/control/settlement", json={"kind": "drop", "key": "Ca"})
    await vault.post(
        "/control/settlement", json={"kind": "amount", "key": "Cb", "delta_cents": -500}
    )
    await vault.post(
        "/control/settlement", json={"kind": "extra", "key": "Cx", "amount_cents": 700}
    )

    report = await _reconciler(platform, tmp_path).run("2026-12-07")

    found = {d.kind: d for d in report.divergences}
    assert set(found) == {"missing_there", "amount", "missing_here"}
    assert (report.matched, found["amount"].theirs_cents) == (1, 3_500)
    # merchant: 3 x 40 captured, minus 40 never settled, minus 5 short paid
    assert await platform.ledger_store.balance("merchant:rides") == 12_000 - 4_000 - 500
    assert await platform.ledger_store.balance("suspense:reconciliation") == 700
    await assert_safety(platform)

    again = await _reconciler(platform, tmp_path).run("2026-12-07")
    assert await platform.ledger_store.balance("merchant:rides") == 7_500  # compensated once
    assert len(again.divergences) == 3


async def test_reconciliation_settles_unknown_payments(platform: Platform, tmp_path):
    """Failure 3, closed: an UNKNOWN payment is settled before the comparison."""
    platform.bank.open_account(CARD, 100_000)
    token = await platform.sdk.tokenize(CARD)
    platform.bank_faults.arm_mode("authorize", "lose_reply", seconds=0.5)
    unknown = await platform.sdk.authorize("rides", token, 4_000, key="U1")
    assert unknown.state is PaymentState.UNKNOWN

    report = await _reconciler(platform, tmp_path).run("2026-12-07")

    assert report.open_settled == 1
    assert (await platform.ledger_store.get_payment(unknown.payment_id)).state is (
        PaymentState.AUTHORIZED
    )


async def test_day_cut_is_a_position_in_the_log_not_a_clock(platform: Platform, tmp_path):
    """The day's cut is the log's position: the writers' clocks do not move entries.

    A capture whose writer's clock says "tomorrow" but came before the cut stays
    today; one after the cut whose clock says "yesterday" goes to the next day.
    """
    platform.bank.open_account(CARD, 100_000)
    token = await platform.sdk.tokenize(CARD)
    platform.orchestrator.clock_skew_s = 24 * 3600  # clock a day ahead
    before = await _ride(platform, token, "early")
    reconciler = _reconciler(platform, tmp_path)
    today = await reconciler.run("2026-12-07")

    platform.orchestrator.clock_skew_s = -24 * 3600  # clock a day behind
    after = await _ride(platform, token, "late")
    tomorrow = await reconciler.run("2026-12-08")

    ours_today = await platform.ledger_store.captures(today.from_seq, today.to_seq)
    ours_tomorrow = await platform.ledger_store.captures(tomorrow.from_seq, tomorrow.to_seq)
    assert [c.payment_id for c in ours_today] == [before]
    assert [c.payment_id for c in ours_tomorrow] == [after]
