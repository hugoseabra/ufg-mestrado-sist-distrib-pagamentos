"""Model of Fig. 8.21 (van Steen & Tanenbaum): a client asks a server to print.

The server does two things, print the text (P) and send the completion
message (M), in one of two orders, and may crash (C) at any point. After the
crash the client decides whether to resend. Every outcome is OK (printed
once), DUP (twice) or ZERO (never).
"""

from enum import StrEnum
from itertools import product


class Outcome(StrEnum):
    """How many times the text was printed."""

    OK = "OK"
    DUP = "DUP"
    ZERO = "ZERO"


SERVER_STRATEGIES = {
    # strategy: the three ways the crash can interleave with it, as in the book
    "M->P": ["MPC", "MC(P)", "C(MP)"],
    "P->M": ["PMC", "PC(M)", "C(PM)"],
}

CLIENT_STRATEGIES = ["always", "never", "only when ACKed", "only when not ACKed"]


def _before_crash(case: str) -> str:
    """The events that happened before the crash (``MC(P)`` -> ``M``)."""
    return case[: case.index("C")]


def resends(client: str, acked: bool) -> bool:
    """Whether the client reissues the request after learning the server crashed."""
    return {
        "always": True,
        "never": False,
        "only when ACKed": acked,
        "only when not ACKed": not acked,
    }[client]


def outcome(client: str, case: str, with_key: bool = False) -> Outcome:
    """Result of one client strategy against one crash case.

    With an idempotency key the server recognizes a resent request whose
    print already happened and does not print again.
    """
    done = _before_crash(case)
    printed, acked = "P" in done, "M" in done
    resent = resends(client, acked)
    if with_key:
        prints = 1 if (printed or resent) else 0
    else:
        prints = int(printed) + int(resent)
    return {0: Outcome.ZERO, 1: Outcome.OK, 2: Outcome.DUP}[prints]


def table(with_key: bool = False) -> dict[tuple[str, str], Outcome]:
    """Every (client strategy, crash case) pair and its outcome."""
    cases = [case for cases in SERVER_STRATEGIES.values() for case in cases]
    return {(c, case): outcome(c, case, with_key) for c, case in product(CLIENT_STRATEGIES, cases)}
