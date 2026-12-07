"""Reconciliation between the ledger and the providers' settlement (D12, D16).

Recovery across administrative domains: our ledger and the provider's report
are compared, one day at a time, by the operation's key. The day is a cut of
the ledger's log, never a time of day. Every divergence is classified and
compensated by a new ledger transaction; nothing already posted is edited.

- missing_there: the ledger has a capture the provider never settled: reversed.
- missing_here: the provider settled something the ledger never recorded:
  parked in a suspense account for a person to look at.
- amount: both have it with different amounts: the difference is posted.
- open payments (PENDING, UNKNOWN) are settled first, by asking the provider.
"""

import json
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel

from paycore.contracts import Direction, Posting
from paycore.ports import LedgerPort

CLEARING = "clearing:bank"
SUSPENSE = "suspense:reconciliation"


class Divergence(BaseModel):
    """One line that does not match."""

    kind: str
    key: str
    ours_cents: int | None = None
    theirs_cents: int | None = None
    compensation: str | None = None


class ReconciliationReport(BaseModel):
    """What one run found and did."""

    day: str
    from_seq: int
    to_seq: int
    matched: int
    divergences: list[Divergence]
    open_settled: int


class SettlementSource(Protocol):
    """Where the providers' settlement report comes from."""

    async def settlement(self) -> list[dict]:
        """Rows ``{key, kind, reference, amount_cents}``."""
        ...


class Resolver(Protocol):
    """Settles payments left PENDING or UNKNOWN."""

    async def run_once(self, older_than_s: float = 30.0) -> list:
        """Settle what is stuck; return what changed."""
        ...


class ReportStore(Protocol):
    """Where reports are kept (a folder locally, S3 on AWS)."""

    def save(self, name: str, content: str) -> str:
        """Store ``content`` under ``name``; return where it went."""
        ...


class FolderReportStore:
    """Reports as files in a folder."""

    def __init__(self, folder: str) -> None:
        """Create the folder if needed."""
        self._folder = Path(folder)
        self._folder.mkdir(parents=True, exist_ok=True)

    def save(self, name: str, content: str) -> str:
        """Write the file; never overwrite an earlier report (D12)."""
        path = self._folder / name
        counter = 1
        while path.exists():
            path = self._folder / f"{path.stem.split('.')[0]}.{counter}{path.suffix}"
            counter += 1
        path.write_text(content)
        return str(path)


class Reconciler:
    """Runs the reconciliation of one day."""

    def __init__(
        self,
        ledger: LedgerPort,
        settlement: SettlementSource,
        reports: ReportStore,
        resolver: Resolver | None = None,
    ) -> None:
        """Wire the two sides, the report store and the resolver of open payments."""
        self._ledger = ledger
        self._settlement = settlement
        self._reports = reports
        self._resolver = resolver

    async def run(self, day: str) -> ReconciliationReport:
        """Close ``day`` (if not yet), compare, compensate and store the report."""
        open_settled = 0
        if self._resolver is not None:
            open_settled = len(await self._resolver.run_once(older_than_s=0))
        cut = await self._ledger.close_day(day)
        ours = {c.key: c for c in await self._ledger.captures(cut.from_seq, cut.to_seq)}
        # Captures recorded on any day: a provider row for another day is not missing.
        known = {c.key for c in await self._ledger.captures(1, 2**62)}
        report_rows = await self._settlement.settlement()
        theirs = {r["key"]: r for r in report_rows if r["kind"] == "capture"}

        divergences: list[Divergence] = []
        matched = 0
        for key, capture in ours.items():
            row = theirs.get(key)
            if row is None:
                divergences.append(
                    await self._reverse(day, key, capture.merchant_id, capture.amount_cents)
                )
            elif row["amount_cents"] != capture.amount_cents:
                divergences.append(
                    await self._adjust(
                        day, key, capture.merchant_id, capture.amount_cents, row["amount_cents"]
                    )
                )
            else:
                matched += 1
        for key, row in theirs.items():
            if key not in ours and key not in known:
                divergences.append(await self._park(day, key, row["amount_cents"]))

        report = ReconciliationReport(
            day=day,
            from_seq=cut.from_seq,
            to_seq=cut.to_seq,
            matched=matched,
            divergences=divergences,
            open_settled=open_settled,
        )
        self._reports.save(f"reconciliation-{day}.json", report.model_dump_json(indent=2))
        return report

    async def _post(self, day: str, key: str, postings: list[Posting]) -> str:
        """Post one compensation, once per day and key."""
        transaction_id = f"recon:{day}:{key}"
        return await self._ledger.post_transfer(transaction_id, transaction_id, postings)

    async def _reverse(self, day: str, key: str, merchant: str, amount: int) -> Divergence:
        """We captured, they never settled: take it back from the merchant."""
        tx = await self._post(day, key, _pair(f"merchant:{merchant}", CLEARING, amount))
        return Divergence(kind="missing_there", key=key, ours_cents=amount, compensation=tx)

    async def _adjust(
        self, day: str, key: str, merchant: str, ours: int, theirs: int
    ) -> Divergence:
        """Both have it, amounts differ: post the difference."""
        delta = theirs - ours
        debit, credit = (
            (CLEARING, f"merchant:{merchant}")
            if delta > 0
            else (
                f"merchant:{merchant}",
                CLEARING,
            )
        )
        tx = await self._post(day, key, _pair(debit, credit, abs(delta)))
        return Divergence(
            kind="amount", key=key, ours_cents=ours, theirs_cents=theirs, compensation=tx
        )

    async def _park(self, day: str, key: str, amount: int) -> Divergence:
        """They settled something we never recorded: hold it in suspense."""
        tx = await self._post(day, key, _pair(CLEARING, SUSPENSE, amount))
        return Divergence(kind="missing_here", key=key, theirs_cents=amount, compensation=tx)


def _pair(debit: str, credit: str, amount: int) -> list[Posting]:
    """A two-line balanced transaction."""
    return [
        Posting(account_id=debit, direction=Direction.DEBIT, amount_cents=amount),
        Posting(account_id=credit, direction=Direction.CREDIT, amount_cents=amount),
    ]


def dumps(report: ReconciliationReport) -> str:
    """The report as JSON text."""
    return json.dumps(report.model_dump(), indent=2)
