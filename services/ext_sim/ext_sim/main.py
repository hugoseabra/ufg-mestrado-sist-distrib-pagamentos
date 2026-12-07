"""Container entry point of the external simulator. Environment: ``BANK_DB``."""

import os

from ext_sim.api import create_app
from ext_sim.bank import Bank

app = create_app(Bank(os.environ.get("BANK_DB", "/data/bank.db")))
