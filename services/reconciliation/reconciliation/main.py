"""Container entry point of reconciliation.

Environment: ``LEDGER_URL``, ``INTEGRATION_URL``, ``PAYMENTS_URL``, ``REPORTS_DIR``.
"""

import os

from paycore import tracing
from paycore.http import make_client
from payments.adapters import HttpLedger
from reconciliation.api import HttpResolver, HttpSettlement, create_app
from reconciliation.reconciler import FolderReportStore, Reconciler

tracing.init("reconciliation")

app = create_app(
    Reconciler(
        HttpLedger(make_client(os.environ["LEDGER_URL"], timeout_s=30)),
        HttpSettlement(make_client(os.environ["INTEGRATION_URL"], timeout_s=30)),
        FolderReportStore(os.environ.get("REPORTS_DIR", "/reports")),
        HttpResolver(make_client(os.environ["PAYMENTS_URL"], timeout_s=30)),
    )
)
tracing.instrument(app)
