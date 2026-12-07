"""Fig. 8.21: no resend strategy is always right; with the key, resending always is."""

from fig821 import CLIENT_STRATEGIES, SERVER_STRATEGIES, Outcome, table

# The table as printed in the book: rows are client strategies, columns the six crash cases.
BOOK = {
    "always": ["DUP", "OK", "OK", "DUP", "DUP", "OK"],
    "never": ["OK", "ZERO", "ZERO", "OK", "OK", "ZERO"],
    "only when ACKed": ["DUP", "OK", "ZERO", "DUP", "OK", "ZERO"],
    "only when not ACKed": ["OK", "ZERO", "OK", "OK", "DUP", "OK"],
}
CASES = SERVER_STRATEGIES["M->P"] + SERVER_STRATEGIES["P->M"]


def test_model_reproduces_the_book_table():
    """The model gives exactly the outcomes of Fig. 8.21."""
    result = table()

    for client in CLIENT_STRATEGIES:
        assert [result[client, case].value for case in CASES] == BOOK[client], client


def test_fig_8_21_no_strategy_is_always_right():
    """Without a key, every client strategy loses or duplicates in some crash case."""
    result = table()

    for client in CLIENT_STRATEGIES:
        assert any(result[client, case] is not Outcome.OK for case in CASES), client


def test_with_the_key_always_resending_is_always_right():
    """With an idempotency key the server drops the duplicate: resending always is exactly once."""
    result = table(with_key=True)

    assert all(result["always", case] is Outcome.OK for case in CASES)
