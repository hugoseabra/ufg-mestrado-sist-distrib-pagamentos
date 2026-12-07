"""Container entry point of the payment service.

Environment: ``LEDGER_URL`` and ``BANK_URL``.
"""

import os

from paycore.http import make_client
from payments.adapters import HttpBankProvider, HttpLedger
from payments.api import create_app
from payments.orchestrator import PaymentOrchestrator

app = create_app(
    PaymentOrchestrator(
        ledger=HttpLedger(make_client(os.environ["LEDGER_URL"])),
        provider=HttpBankProvider(make_client(os.environ["BANK_URL"])),
    )
)
