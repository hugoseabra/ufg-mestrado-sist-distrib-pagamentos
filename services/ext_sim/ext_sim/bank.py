"""Simulated issuing bank.

Stands for an organisation outside our administrative domain. It owns the
cardholder balance and the holds, kept in SQLite, and applies its own rule:
available balance = balance - active holds.
"""

import sqlite3
import threading
import uuid
from dataclasses import dataclass

from paycore.contracts import ProviderResult
from paycore.errors import NotFoundError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    card_number TEXT PRIMARY KEY,
    balance_cents INTEGER NOT NULL CHECK (balance_cents >= 0)
);
CREATE TABLE IF NOT EXISTS tokens (
    token TEXT PRIMARY KEY,
    card_number TEXT NOT NULL REFERENCES accounts (card_number)
);
CREATE TABLE IF NOT EXISTS holds (
    hold_id TEXT PRIMARY KEY,
    card_number TEXT NOT NULL REFERENCES accounts (card_number),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'CAPTURED', 'RELEASED'))
);
CREATE TABLE IF NOT EXISTS operations (
    key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    result TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class AccountSnapshot:
    """Balance of one account as the bank sees it."""

    card_number: str
    balance_cents: int
    held_cents: int

    @property
    def available_cents(self) -> int:
        """Balance the cardholder can still spend."""
        return self.balance_cents - self.held_cents


class Bank:
    """Issuing bank with balances and holds stored in SQLite."""

    def __init__(self, db_path: str = ":memory:") -> None:
        """Open the database at ``db_path`` and create the tables."""
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.executescript(_SCHEMA)
        self._lock = threading.Lock()

    def open_account(self, card_number: str, balance_cents: int) -> None:
        """Create a cardholder account with an opening balance."""
        with self._db:
            self._db.execute("INSERT INTO accounts VALUES (?, ?)", (card_number, balance_cents))

    def tokenize(self, card_number: str) -> str:
        """Exchange a card number for a token, as the token vault does."""
        self.account(card_number)
        token = f"tok_{uuid.uuid4().hex}"
        with self._db:
            self._db.execute("INSERT INTO tokens VALUES (?, ?)", (token, card_number))
        return token

    def account(self, card_number: str) -> AccountSnapshot:
        """Return the balance and the active holds of one account."""
        row = self._db.execute(
            "SELECT balance_cents FROM accounts WHERE card_number = ?", (card_number,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"account {card_number}")
        held = self._db.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM holds"
            " WHERE card_number = ? AND status = 'ACTIVE'",
            (card_number,),
        ).fetchone()[0]
        return AccountSnapshot(card_number=card_number, balance_cents=row[0], held_cents=held)

    def accounts(self) -> list[AccountSnapshot]:
        """Return a snapshot of every account."""
        rows = self._db.execute("SELECT card_number FROM accounts").fetchall()
        return [self.account(card_number) for (card_number,) in rows]

    def lookup(self, key: str) -> ProviderResult | None:
        """Answer what the operation sent with ``key`` produced; ``None`` if never received."""
        row = self._db.execute("SELECT result FROM operations WHERE key = ?", (key,)).fetchone()
        return None if row is None else ProviderResult.model_validate_json(row[0])

    def authorize(self, key: str, card_token: str, amount_cents: int) -> ProviderResult:
        """Reserve ``amount_cents`` without debiting, once per ``key``."""
        with self._lock:
            if (done := self.lookup(key)) is not None:
                return done
            card_number = self._card_of(card_token)
            if self.account(card_number).available_cents < amount_cents:
                return self._remember(
                    key, "authorize", ProviderResult(approved=False, reason="insufficient_funds")
                )
            hold_id = f"hold_{uuid.uuid4().hex}"
            result = ProviderResult(approved=True, reference=hold_id)
            with self._db:
                self._db.execute(
                    "INSERT INTO holds VALUES (?, ?, ?, 'ACTIVE')",
                    (hold_id, card_number, amount_cents),
                )
                self._insert_operation(key, "authorize", result)
            return result

    def capture(self, key: str, hold_id: str, amount_cents: int) -> ProviderResult:
        """Debit an active hold once per ``key``; debit and end of hold happen together."""
        with self._lock:
            if (done := self.lookup(key)) is not None:
                return done
            return self._capture(key, hold_id, amount_cents)

    def _capture(self, key: str, hold_id: str, amount_cents: int) -> ProviderResult:
        """Apply a capture not seen before."""
        row = self._db.execute(
            "SELECT card_number, amount_cents, status FROM holds WHERE hold_id = ?", (hold_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"hold {hold_id}")
        card_number, held_cents, status = row
        if status != "ACTIVE":
            return self._remember(
                key,
                "capture",
                ProviderResult(approved=False, reference=hold_id, reason="hold_not_active"),
            )
        if amount_cents > held_cents:
            return self._remember(
                key,
                "capture",
                ProviderResult(approved=False, reference=hold_id, reason="amount_above_hold"),
            )
        result = ProviderResult(approved=True, reference=hold_id)
        with self._db:
            self._db.execute(
                "UPDATE accounts SET balance_cents = balance_cents - ? WHERE card_number = ?",
                (amount_cents, card_number),
            )
            self._db.execute("UPDATE holds SET status = 'CAPTURED' WHERE hold_id = ?", (hold_id,))
            self._insert_operation(key, "capture", result)
        return result

    def _remember(self, key: str, kind: str, result: ProviderResult) -> ProviderResult:
        """Store a result that changed no balance, so a repetition gets the same answer."""
        with self._db:
            self._insert_operation(key, kind, result)
        return result

    def _insert_operation(self, key: str, kind: str, result: ProviderResult) -> None:
        """Record what ``key`` produced, inside the caller's transaction."""
        self._db.execute(
            "INSERT INTO operations VALUES (?, ?, ?)", (key, kind, result.model_dump_json())
        )

    def _card_of(self, card_token: str) -> str:
        """Resolve a token to its card number."""
        row = self._db.execute(
            "SELECT card_number FROM tokens WHERE token = ?", (card_token,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"token {card_token}")
        return row[0]
