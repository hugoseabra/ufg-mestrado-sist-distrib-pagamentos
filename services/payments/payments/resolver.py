"""Resolver of pending payments.

A separate process that sweeps payments left PENDING (the service died
between the bank and the ledger) or UNKNOWN (the bank did not answer in
time) and asks the bank, by key, what really happened (D12). It also asks the
bank about the holds of AUTHORIZED payments: a hold the bank let expire,
because the app never captured, ends the payment EXPIRED (D18).
"""

from paycore.contracts import PaymentView
from paycore.ports import LedgerPort
from payments.orchestrator import PaymentOrchestrator


class PendingResolver:
    """Settles stuck payments through the same orchestrator that started them."""

    def __init__(self, ledger: LedgerPort, orchestrator: PaymentOrchestrator) -> None:
        """Receive the ledger to query and the orchestrator that records the outcome."""
        self._ledger = ledger
        self._orchestrator = orchestrator

    async def run_once(self, older_than_s: float = 30.0) -> list[PaymentView]:
        """Settle every payment stuck for more than ``older_than_s``; return their new state.

        A payment whose bank cannot answer the status query stays as it was;
        the next sweep, or the reconciliation, will try again.
        """
        settled = []
        for payment in await self._ledger.authorized(older_than_s):
            checked = await self._orchestrator.check_hold(payment)
            if checked.state is not payment.state:
                settled.append(checked)
        for stuck in await self._ledger.stuck(older_than_s):
            settled.append(
                await self._orchestrator.settle(
                    stuck.payment_id, stuck.idempotency_key, stuck.card_token, stuck.amount_cents
                )
            )
        return settled
