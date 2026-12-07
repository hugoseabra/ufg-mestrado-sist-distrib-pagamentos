"""The simulated bank is idempotent per key, like a real issuer (D4)."""

from ext_sim.bank import Bank

CARD = "4111111111111111"


def _bank(balance: int = 10_000) -> tuple[Bank, str]:
    """A bank with one funded card; returns the bank and the card token."""
    bank = Bank()
    bank.open_account(CARD, balance)
    return bank, bank.tokenize(CARD)


def test_same_key_returns_same_hold_and_reserves_once():
    """Repeating an authorization with its key reserves once and returns the same hold."""
    bank, token = _bank()

    first = bank.authorize("K1", token, 4_000)
    second = bank.authorize("K1", token, 4_000)

    assert first == second
    assert bank.account(CARD).available_cents == 6_000


def test_same_key_capture_debits_once():
    """Repeating a capture with its key debits once."""
    bank, token = _bank()
    hold = bank.authorize("K1", token, 4_000).reference

    assert bank.capture("K2", hold, 4_000) == bank.capture("K2", hold, 4_000)
    assert bank.account(CARD).balance_cents == 6_000


def test_lookup_returns_result_or_none():
    """The issuer answers a status query by key; an unknown key is None."""
    bank, token = _bank()
    result = bank.authorize("K1", token, 4_000)

    assert bank.lookup("K1") == result
    assert bank.lookup("never-sent") is None


def test_declined_is_also_remembered():
    """A refusal is a result too: repeating it does not try again."""
    bank, token = _bank(balance=3_000)

    assert not bank.authorize("K1", token, 4_000).approved
    bank.open_account("5555555555554444", 0)  # unrelated change
    assert bank.lookup("K1") is not None
