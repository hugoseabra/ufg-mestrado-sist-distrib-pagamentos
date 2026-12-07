"""Container entry point of the antifraud.

Environment: ``VALKEY_URL``, ``FRAUD_MAX_AMOUNT_CENTS``, ``FRAUD_VELOCITY_LIMIT``,
``FRAUD_BLOCKLIST`` (comma separated), ``FAULTS_ENABLED``.
"""

import os

from antifraud.api import create_app
from antifraud.rules import Rules
from paycore import tracing
from paycore.runner import counters_from_env

tracing.init("antifraud")

app = create_app(
    Rules(
        counters_from_env(),
        max_amount_cents=int(os.environ.get("FRAUD_MAX_AMOUNT_CENTS", "500000")),
        velocity_limit=int(os.environ.get("FRAUD_VELOCITY_LIMIT", "5")),
        blocklist=frozenset(
            item for item in os.environ.get("FRAUD_BLOCKLIST", "").split(",") if item
        ),
    )
)
tracing.instrument(app)
