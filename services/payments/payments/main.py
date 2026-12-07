"""Container entry point of the payment service.

Environment: ``LEDGER_URL``, ``BANK_URL``, ``BANK_TIMEOUT_S`` and ``FAULTS_ENABLED``.
"""

import os

from paycore.http import make_client
from payments.adapters import HttpBankProvider, HttpLedger
from payments.api import create_app
from payments.orchestrator import PaymentOrchestrator
from payments.resolver import PendingResolver

_ledger = HttpLedger(make_client(os.environ["LEDGER_URL"]))
_orchestrator = PaymentOrchestrator(
    ledger=_ledger,
    provider=HttpBankProvider(
        make_client(os.environ["BANK_URL"]),
        timeout_s=float(os.environ.get("BANK_TIMEOUT_S", "2.0")),
    ),
)
app = create_app(_orchestrator, resolver=PendingResolver(_ledger, _orchestrator))
