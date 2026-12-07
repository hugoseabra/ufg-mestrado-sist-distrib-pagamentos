"""Container entry point of the integration layer.

Environment: ``SIMULATOR_URL``, ``PAYMENTS_URL``, ``VALKEY_URL``, ``WEBHOOK_SECRET``,
``PROVIDER_TIMEOUT_S``, ``BREAKER_THRESHOLD``, ``BREAKER_OPEN_S``, ``ROUTES`` (JSON).
"""

import json
import os

from integration.api import create_app, webhook_secret_from_env
from integration.providers import ProviderClient
from integration.router import DEFAULT_ROUTES, ProviderRouter
from paycore import tracing
from paycore.http import make_client
from paycore.runner import counters_from_env

tracing.init("integration")

_simulator = make_client(os.environ["SIMULATOR_URL"], timeout_s=30)
_timeout = float(os.environ.get("PROVIDER_TIMEOUT_S", "2"))
_providers = {
    name: ProviderClient(name, kind, _simulator, _timeout)
    for name, kind in [
        ("bank", "card"),
        ("backup", "card"),
        ("transfer", "transfer"),
        ("transfer-backup", "transfer"),
    ]
}
app = create_app(
    ProviderRouter(
        _providers,
        json.loads(os.environ["ROUTES"]) if os.environ.get("ROUTES") else DEFAULT_ROUTES,
        breaker_threshold=int(os.environ.get("BREAKER_THRESHOLD", "3")),
        breaker_open_s=float(os.environ.get("BREAKER_OPEN_S", "5")),
    ),
    simulator=_simulator,
    payments=make_client(os.environ["PAYMENTS_URL"], timeout_s=10),
    seen=counters_from_env(),
    webhook_secret=webhook_secret_from_env(),
)
tracing.instrument(app)
