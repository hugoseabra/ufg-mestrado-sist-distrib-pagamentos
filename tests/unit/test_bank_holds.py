"""Holds at the simulated bank: validity, release, partial capture and refund (D18)."""

from ext_sim.bank import Bank

CARD = "4111111111111111"


def _bank(ttl_s: float = 60) -> tuple[Bank, str]:
    """A bank with one card holding 100."""
    bank = Bank(hold_ttl_s=ttl_s)
    bank.open_account(CARD, 10_000)
    return bank, bank.tokenize(CARD)


def test_hold_expires_and_frees_the_amount():
    """Past its validity the hold no longer counts against the balance."""
    bank, token = _bank(ttl_s=60)
    hold = bank.authorize("K1", token, 4_000).reference
    assert bank.account(CARD).available_cents == 6_000

    bank.advance_clock(61)

    assert bank.hold(hold).status == "EXPIRED"
    assert bank.account(CARD).available_cents == 10_000


def test_capture_after_expiry_is_refused():
    """Failure 9: the capture arrives after the hold expired; the bank refuses it."""
    bank, token = _bank(ttl_s=60)
    hold = bank.authorize("K1", token, 4_000).reference
    bank.advance_clock(61)

    result = bank.capture("K2", hold, 4_000)

    assert (result.approved, result.reason) == (False, "hold_expired")
    assert bank.account(CARD).balance_cents == 10_000


def test_partial_capture_releases_the_rest():
    """Hold 40, capture 32: the card pays 32 and the other 8 are free again."""
    bank, token = _bank()
    hold = bank.authorize("K1", token, 4_000).reference

    assert bank.capture("K2", hold, 3_200).approved

    account = bank.account(CARD)
    assert (account.balance_cents, account.available_cents) == (6_800, 6_800)


def test_release_frees_the_whole_hold():
    """Cancelling the ride releases the reservation."""
    bank, token = _bank()
    hold = bank.authorize("K1", token, 4_000).reference

    assert bank.release("K2", hold).approved
    assert bank.account(CARD).available_cents == 10_000
    assert not bank.capture("K3", hold, 4_000).approved


def test_refund_up_to_the_captured_amount():
    """A refund gives money back, never more than was captured."""
    bank, token = _bank()
    hold = bank.authorize("K1", token, 4_000).reference
    bank.capture("K2", hold, 4_000)

    assert not bank.refund("K3", hold, 4_001).approved
    assert bank.refund("K4", hold, 4_000).approved
    assert bank.account(CARD).balance_cents == 10_000
