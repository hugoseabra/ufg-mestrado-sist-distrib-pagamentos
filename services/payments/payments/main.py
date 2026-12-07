"""Container entry point of the payment service.

Environment: ``LEDGER_URL``, ``BANK_URL``, ``BANK_TIMEOUT_S`` and ``FAULTS_ENABLED``.
"""

import os

from paycore import tracing
from paycore.http import make_client
from paycore.locks import EtcdLocks
from payments.adapters import HttpBankProvider, HttpLedger
from payments.api import create_app
from payments.fraud import HttpFraud
from payments.orchestrator import PaymentOrchestrator
from payments.resolver import PendingResolver

tracing.init("payments")

_ledger = HttpLedger(
    make_client(
        os.environ["LEDGER_URL"], timeout_s=float(os.environ.get("LEDGER_HTTP_TIMEOUT_S", "10"))
    )
)
_orchestrator = PaymentOrchestrator(
    ledger=_ledger,
    provider=(
        HttpBankProvider(
            make_client(os.environ["INTEGRATION_URL"]),
            timeout_s=float(os.environ.get("BANK_TIMEOUT_S", "2.0")),
            prefix="/provider",
        )
        if os.environ.get("INTEGRATION_URL")
        else HttpBankProvider(
            make_client(os.environ["BANK_URL"]),
            timeout_s=float(os.environ.get("BANK_TIMEOUT_S", "2.0")),
        )
    ),
    fraud=(
        HttpFraud(
            make_client(os.environ["ANTIFRAUD_URL"]),
            timeout_s=float(os.environ.get("ANTIFRAUD_TIMEOUT_S", "0.3")),
            fail_open_max_cents=int(os.environ.get("ANTIFRAUD_FAIL_OPEN_MAX_CENTS", "10000")),
        )
        if os.environ.get("ANTIFRAUD_URL")
        else None
    ),
    locks=(
        EtcdLocks(os.environ["ETCD_ENDPOINTS"].split(","))
        if os.environ.get("ETCD_ENDPOINTS")
        else None
    ),
    lock_ttl_s=float(os.environ.get("LOCK_TTL_S", "5")),
)
_orchestrator.region = os.environ.get("REGION", "a")
_orchestrator.quote_secret = os.environ.get("QUOTE_SECRET", "quote-secret")
_orchestrator.quote_ttl_s = float(os.environ.get("QUOTE_TTL_S", "60"))
app = create_app(_orchestrator, resolver=PendingResolver(_ledger, _orchestrator))
tracing.instrument(app)
