"""The multi-host DSN of the ledger is split so every node is asked at once."""

from ledger.postgres import single_host_dsns


def test_one_dsn_per_host_keeps_credentials_database_and_options():
    """Three hosts become three DSNs with the same user, database and options."""
    dsn = "postgresql://u:p@h1:5551,h2:5552,h3:5553/ledger?target_session_attrs=read-write"
    assert single_host_dsns(dsn) == [
        "postgresql://u:p@h1:5551/ledger?target_session_attrs=read-write",
        "postgresql://u:p@h2:5552/ledger?target_session_attrs=read-write",
        "postgresql://u:p@h3:5553/ledger?target_session_attrs=read-write",
    ]


def test_single_host_and_socket_dsns_are_left_alone():
    """A DSN with one host, or with a Unix socket, comes back unchanged."""
    assert single_host_dsns("postgresql://u:p@localhost:55432/ledger") == [
        "postgresql://u:p@localhost:55432/ledger"
    ]
    socket = "postgresql://postgres@/ledger?host=/tmp/pg&port=55432"
    assert single_host_dsns(socket) == [socket]
