"""Container entry point of the external simulator. Environment: ``BANK_DB``."""

import os

from ext_sim.api import create_app
from ext_sim.bank import Bank
from paycore import tracing

tracing.init("ext-sim")

app = create_app(
    Bank(
        os.environ.get("BANK_DB", "/data/bank.db"),
        hold_ttl_s=float(os.environ.get("BANK_HOLD_TTL_S", str(7 * 24 * 3600))),
    )
)
tracing.instrument(app)
