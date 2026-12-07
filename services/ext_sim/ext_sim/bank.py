"""Simulated issuing bank.

Stands for an organisation outside our administrative domain. It owns the
cardholder balance and the holds, kept in SQLite, and applies its own rules:

- available balance = balance - active holds;
- a hold is valid for ``hold_ttl_s`` seconds; past that it expires and the
  amount is available again (D18);
- every operation is idempotent per key: a repeated key returns the stored
  answer (D4).

The bank has its own clock, which a test can move forward to make holds
expire without waiting.
"""

import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass

from paycore.contracts import ProviderResult
from paycore.errors import NotFoundError

DEFAULT_HOLD_TTL_S = 7 * 24 * 3600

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
    captured_cents INTEGER NOT NULL DEFAULT 0,
    refunded_cents INTEGER NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'CAPTURED', 'RELEASED'))
);
CREATE TABLE IF NOT EXISTS operations (
    key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    result TEXT NOT NULL,
    amount_cents INTEGER NOT NULL DEFAULT 0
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


@dataclass(frozen=True)
class HoldSnapshot:
    """One hold as the bank sees it; ``EXPIRED`` is computed from the bank's clock."""

    hold_id: str
    amount_cents: int
    captured_cents: int
    expires_at: float
    status: str


class Bank:
    """Issuing bank with balances and holds stored in SQLite."""

    def __init__(self, db_path: str = ":memory:", hold_ttl_s: float = DEFAULT_HOLD_TTL_S) -> None:
        """Open the database at ``db_path`` and create the tables."""
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.executescript(_SCHEMA)
        self._lock = threading.Lock()
        self.hold_ttl_s = hold_ttl_s
        self._clock_offset_s = 0.0

    # The bank's clock -------------------------------------------------------

    def now(self) -> float:
        """The bank's own time; tests may have moved it forward."""
        return time.time() + self._clock_offset_s

    def advance_clock(self, seconds: float) -> None:
        """Move the bank's clock forward, so holds expire without waiting."""
        self._clock_offset_s += seconds

    # Accounts ----------------------------------------------------------------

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
        """Return the balance and the active (not expired) holds of one account."""
        row = self._db.execute(
            "SELECT balance_cents FROM accounts WHERE card_number = ?", (card_number,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"account {card_number}")
        held = self._db.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM holds"
            " WHERE card_number = ? AND status = 'ACTIVE' AND expires_at > ?",
            (card_number, self.now()),
        ).fetchone()[0]
        return AccountSnapshot(card_number=card_number, balance_cents=row[0], held_cents=held)

    def accounts(self) -> list[AccountSnapshot]:
        """Return a snapshot of every account."""
        rows = self._db.execute("SELECT card_number FROM accounts").fetchall()
        return [self.account(card_number) for (card_number,) in rows]

    def hold(self, hold_id: str) -> HoldSnapshot:
        """Return one hold; an active hold past its validity reads as ``EXPIRED``."""
        row = self._db.execute(
            "SELECT amount_cents, captured_cents, expires_at, status FROM holds WHERE hold_id = ?",
            (hold_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"hold {hold_id}")
        amount, captured, expires_at, status = row
        if status == "ACTIVE" and expires_at <= self.now():
            status = "EXPIRED"
        return HoldSnapshot(hold_id, amount, captured, expires_at, status)

    # Operations, each idempotent per key ---------------------------------------

    def lookup(self, key: str) -> ProviderResult | None:
        """Answer what the operation sent with ``key`` produced; ``None`` if never received."""
        row = self._db.execute("SELECT result FROM operations WHERE key = ?", (key,)).fetchone()
        return None if row is None else ProviderResult.model_validate_json(row[0])

    def authorize(self, key: str, card_token: str, amount_cents: int) -> ProviderResult:
        """Reserve ``amount_cents`` without debiting, valid for ``hold_ttl_s``, once per key."""
        with self._lock:
            if (done := self.lookup(key)) is not None:
                return done
            card_number = self._card_of(card_token)
            if self.account(card_number).available_cents < amount_cents:
                return self._remember(
                    key, "authorize", ProviderResult(approved=False, reason="insufficient_funds")
                )
            hold_id = f"hold_{uuid.uuid4().hex}"
            expires_at = self.now() + self.hold_ttl_s
            result = ProviderResult(approved=True, reference=hold_id, expires_at=expires_at)
            with self._db:
                self._db.execute(
                    "INSERT INTO holds (hold_id, card_number, amount_cents, expires_at, status)"
                    " VALUES (?, ?, ?, ?, 'ACTIVE')",
                    (hold_id, card_number, amount_cents, expires_at),
                )
                self._insert_operation(key, "authorize", result)
            return result

    def capture(self, key: str, hold_id: str, amount_cents: int) -> ProviderResult:
        """Debit up to the held amount, once per key; the rest of the hold is released."""
        with self._lock:
            if (done := self.lookup(key)) is not None:
                return done
            hold = self.hold(hold_id)
            refusal = self._refusal(hold, amount_cents)
            if refusal is not None:
                return self._remember(key, "capture", refusal)
            card_number = self._card_of_hold(hold_id)
            result = ProviderResult(approved=True, reference=hold_id)
            with self._db:
                self._db.execute(
                    "UPDATE accounts SET balance_cents = balance_cents - ? WHERE card_number = ?",
                    (amount_cents, card_number),
                )
                self._db.execute(
                    "UPDATE holds SET status = 'CAPTURED', captured_cents = ? WHERE hold_id = ?",
                    (amount_cents, hold_id),
                )
                self._insert_operation(key, "capture", result, amount_cents)
            return result

    def release(self, key: str, hold_id: str) -> ProviderResult:
        """Cancel an active hold, once per key: the whole amount is available again."""
        with self._lock:
            if (done := self.lookup(key)) is not None:
                return done
            hold = self.hold(hold_id)
            if hold.status != "ACTIVE":
                return self._remember(
                    key,
                    "release",
                    ProviderResult(approved=False, reference=hold_id, reason="hold_not_active"),
                )
            result = ProviderResult(approved=True, reference=hold_id)
            with self._db:
                self._db.execute(
                    "UPDATE holds SET status = 'RELEASED' WHERE hold_id = ?", (hold_id,)
                )
                self._insert_operation(key, "release", result)
            return result

    def refund(self, key: str, hold_id: str, amount_cents: int) -> ProviderResult:
        """Give back up to the captured amount of a hold, once per key."""
        with self._lock:
            if (done := self.lookup(key)) is not None:
                return done
            hold = self.hold(hold_id)
            refunded = self._db.execute(
                "SELECT refunded_cents FROM holds WHERE hold_id = ?", (hold_id,)
            ).fetchone()[0]
            if hold.status != "CAPTURED" or amount_cents > hold.captured_cents - refunded:
                return self._remember(
                    key,
                    "refund",
                    ProviderResult(
                        approved=False, reference=hold_id, reason="amount_above_captured"
                    ),
                )
            result = ProviderResult(approved=True, reference=hold_id)
            with self._db:
                self._db.execute(
                    "UPDATE accounts SET balance_cents = balance_cents + ? WHERE card_number = ?",
                    (amount_cents, self._card_of_hold(hold_id)),
                )
                self._db.execute(
                    "UPDATE holds SET refunded_cents = refunded_cents + ? WHERE hold_id = ?",
                    (amount_cents, hold_id),
                )
                self._insert_operation(key, "refund", result, amount_cents)
            return result

    def transfer(
        self, key: str, card_token: str, amount_cents: int, approve: bool
    ) -> ProviderResult:
        """Settle an instant transfer (a local method), once per key: debit now or refuse."""
        with self._lock:
            if (done := self.lookup(key)) is not None:
                return done
            card_number = self._card_of(card_token)
            reference = f"trf_{uuid.uuid4().hex}"
            if not approve or self.account(card_number).available_cents < amount_cents:
                return self._remember(
                    key, "transfer", ProviderResult(approved=False, reason="transfer_refused")
                )
            result = ProviderResult(approved=True, reference=reference)
            with self._db:
                self._db.execute(
                    "UPDATE accounts SET balance_cents = balance_cents - ? WHERE card_number = ?",
                    (amount_cents, card_number),
                )
                self._insert_operation(key, "transfer", result, amount_cents)
            return result

    def settlement(self) -> list[dict]:
        """The day's settlement report: every money movement the bank applied."""
        rows = self._db.execute(
            "SELECT key, kind, result, amount_cents FROM operations"
            " WHERE kind IN ('capture', 'refund', 'transfer') ORDER BY rowid"
        ).fetchall()
        report = []
        for key, kind, result, amount in rows:
            parsed = ProviderResult.model_validate_json(result)
            if parsed.approved:
                report.append(
                    {
                        "key": key,
                        "kind": kind,
                        "reference": parsed.reference,
                        "amount_cents": amount,
                    }
                )
        return report

    # Helpers -----------------------------------------------------------------

    @staticmethod
    def _refusal(hold: HoldSnapshot, amount_cents: int) -> ProviderResult | None:
        """Why a capture cannot be applied to ``hold``, or ``None`` if it can."""
        if hold.status == "EXPIRED":
            return ProviderResult(approved=False, reference=hold.hold_id, reason="hold_expired")
        if hold.status != "ACTIVE":
            return ProviderResult(approved=False, reference=hold.hold_id, reason="hold_not_active")
        if amount_cents > hold.amount_cents:
            return ProviderResult(
                approved=False, reference=hold.hold_id, reason="amount_above_hold"
            )
        return None

    def _remember(self, key: str, kind: str, result: ProviderResult) -> ProviderResult:
        """Store a result that changed no balance, so a repetition gets the same answer."""
        with self._db:
            self._insert_operation(key, kind, result)
        return result

    def _insert_operation(
        self, key: str, kind: str, result: ProviderResult, amount_cents: int = 0
    ) -> None:
        """Record what ``key`` produced, inside the caller's transaction."""
        self._db.execute(
            "INSERT INTO operations VALUES (?, ?, ?, ?)",
            (key, kind, result.model_dump_json(), amount_cents),
        )

    def _card_of(self, card_token: str) -> str:
        """Resolve a token to its card number."""
        row = self._db.execute(
            "SELECT card_number FROM tokens WHERE token = ?", (card_token,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"token {card_token}")
        return row[0]

    def _card_of_hold(self, hold_id: str) -> str:
        """The card a hold belongs to."""
        return self._db.execute(
            "SELECT card_number FROM holds WHERE hold_id = ?", (hold_id,)
        ).fetchone()[0]
