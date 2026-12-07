"""Container entry point of the gateway.

Environment: ``PAYMENTS_URL`` and ``API_KEYS`` (comma separated).
"""

import json
import os

from gateway.api import create_app
from paycore import tracing
from paycore.http import make_client

tracing.init("gateway")

app = create_app(
    payments=make_client(
        os.environ["PAYMENTS_URL"], timeout_s=float(os.environ.get("PAYMENTS_TIMEOUT_S", "10"))
    ),
    api_keys={key.strip() for key in os.environ["API_KEYS"].split(",") if key.strip()},
    regions={
        name: make_client(url, timeout_s=10)
        for name, url in json.loads(os.environ.get("REGION_GATEWAYS", "{}")).items()
    },
)
tracing.instrument(app)
