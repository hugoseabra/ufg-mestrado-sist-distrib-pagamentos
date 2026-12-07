#!/usr/bin/env python3
"""The replicated ledger as local processes, with a real network cut (Linux, root).

Five PostgreSQL nodes under Patroni and three etcd members run on one host.
Each node runs as its own Unix user, so the firewall can tell which node sent
a packet. Every TCP connection on the loopback is tagged with the node that
opened it and the node it goes to; cutting a node off drops every packet of
the connections that cross the cut, in both directions. The processes stay
alive: only the network between them is gone, as with
``docker network disconnect``.

Usage (run with the Python that has Patroni installed)::

    cluster.py up | down | status
    cluster.py stop | start | kill <node>
    cluster.py disconnect | connect <node>      # one node alone
    cluster.py split <node> [<node> ...]        # these nodes on one side, the rest on the other
    cluster.py heal
    cluster.py sql <node> "<statement>"         # run on the node itself, through its Unix socket

Environment: ``LOCAL_DIR`` (default ``/tmp/ledger-local``), ``ETCD_BIN``,
``PATRONI_BIN``, ``PG_BIN_DIR``.
"""

import json
import os
import pathlib
import pwd
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(os.environ.get("LOCAL_DIR", "/tmp/ledger-local"))
ETCD_BIN = os.environ.get("ETCD_BIN", shutil.which("etcd") or "etcd")
_BESIDE = pathlib.Path(sys.executable).parent / "patroni"  # same virtual environment
PATRONI_BIN = os.environ.get(
    "PATRONI_BIN", str(_BESIDE) if _BESIDE.exists() else shutil.which("patroni") or "patroni"
)
PG_BIN_DIR = os.environ.get("PG_BIN_DIR", "/usr/lib/postgresql/16/bin")
BASE_CONFIG = pathlib.Path(__file__).resolve().parents[1] / "rehearsal" / "patroni.yml"

NODES = [f"pg{i}" for i in range(1, 6)]
ETCD_CLIENT_PORTS = [21379, 22379, 23379]
MARK_CHAIN = "LEDGER_MARK"  # mangle: tags each new connection with (from node, to node)
CUT_CHAIN = "LEDGER_CUT"  # filter: drops the connections that cross the current cut


def index(node: str) -> int:
    """``pg3`` -> 3; fails on anything that is not one of the five nodes."""
    if node not in NODES:
        raise SystemExit(f"unknown node {node!r}: expected one of {', '.join(NODES)}")
    return int(node[2:])


def user(node: str) -> str:
    """Unix user that runs the node."""
    return f"pgnode{index(node)}"


def pg_port(node: str) -> int:
    """PostgreSQL port of the node."""
    return 5540 + index(node)


def rest_port(node: str) -> int:
    """Patroni REST port of the node."""
    return 8010 + index(node)


def node_dir(node: str) -> pathlib.Path:
    """Directory that holds the node's data, socket, configuration and log."""
    return ROOT / node


def run(*command: str, check: bool = True) -> subprocess.CompletedProcess:
    """Run a command quietly."""
    return subprocess.run(command, check=check, capture_output=True, text=True)


def iptables(*args: str, table: str = "filter", check: bool = True) -> bool:
    """Run one iptables command; ``True`` when it succeeded."""
    return run("iptables", "-t", table, *args, check=check).returncode == 0


# --- network: tags and cuts -------------------------------------------------


def install_tags() -> None:
    """Tag every new loopback connection with its two ends (idempotent).

    The mark is ``0xFT``: F is the node that opened the connection (by Unix
    user), T the node it goes to (by port); 0 is everything else (etcd, the
    services, the tests).
    """
    for chain, table in ((MARK_CHAIN, "mangle"), (CUT_CHAIN, "filter")):
        iptables("-N", chain, table=table, check=False)
    iptables("-F", MARK_CHAIN, table="mangle")
    jump = ("OUTPUT", "-o", "lo", "-p", "tcp", "--syn", "-j", MARK_CHAIN)
    if not iptables("-C", *jump, table="mangle", check=False):
        iptables("-A", *jump, table="mangle")
    if not iptables("-C", "OUTPUT", "-o", "lo", "-j", CUT_CHAIN, check=False):
        iptables("-I", "OUTPUT", "-o", "lo", "-j", CUT_CHAIN)
    for node in NODES:
        i = index(node)
        iptables(
            "-A", MARK_CHAIN, "-m", "owner", "--uid-owner", user(node),
            "-j", "CONNMARK", "--set-xmark", f"0x{i}0/0xf0", table="mangle",
        )  # fmt: skip
        iptables(
            "-A", MARK_CHAIN, "-p", "tcp", "-m", "multiport",
            "--dports", f"{pg_port(node)},{rest_port(node)}",
            "-j", "CONNMARK", "--set-xmark", f"0x0{i}/0x0f", table="mangle",
        )  # fmt: skip


def _cut_rules(node: str) -> list[tuple[str, ...]]:
    """Rules that drop what ``node`` opened towards others and what others opened towards it."""
    i = index(node)
    return [
        ("-m", "connmark", "--mark", f"0x{i}{i}/0xff", "-j", "RETURN"),
        ("-m", "connmark", "--mark", f"0x{i}0/0xf0", "-j", "DROP"),
        ("-m", "connmark", "--mark", f"0x0{i}/0x0f", "-j", "DROP"),
    ]


def disconnect(node: str) -> None:
    """Cut one node off from everything else."""
    for rule in _cut_rules(node):
        if not iptables("-C", CUT_CHAIN, *rule, check=False):
            iptables("-A", CUT_CHAIN, *rule)


def connect(node: str) -> None:
    """Give one node its network back."""
    for rule in _cut_rules(node):
        while iptables("-D", CUT_CHAIN, *rule, check=False):
            pass


def split(side: list[str]) -> None:
    """Partition in two: ``side`` keeps talking among itself, and so does the rest."""
    heal()
    for a in side:
        for b in side:
            mark = f"0x{index(a)}{index(b)}/0xff"
            iptables("-A", CUT_CHAIN, "-m", "connmark", "--mark", mark, "-j", "RETURN")
    for node in side:
        for rule in _cut_rules(node)[1:]:
            iptables("-A", CUT_CHAIN, *rule)


def heal() -> None:
    """Remove every cut."""
    iptables("-N", CUT_CHAIN, check=False)
    iptables("-F", CUT_CHAIN)


# --- processes ---------------------------------------------------------------


def _pids(node: str, pattern: str | None = None) -> list[int]:
    """Processes of the node's user (optionally only those matching ``pattern``)."""
    args = ["pgrep", "-u", user(node)]
    if pattern:
        args += ["-f", pattern]
    return [int(p) for p in run(*args, check=False).stdout.split()]


def start(node: str) -> None:
    """Start Patroni for the node, unless it is already running."""
    if _pids(node, "patroni"):
        return
    home = node_dir(node)
    account = pwd.getpwnam(user(node))
    with open(home / "patroni.log", "a") as log:
        subprocess.Popen(
            [PATRONI_BIN, str(home / "patroni.yml")],
            cwd=home,
            user=account.pw_uid,
            group=account.pw_gid,
            extra_groups=[],
            env={"HOME": str(home), "PATH": f"{PG_BIN_DIR}:/usr/bin:/bin", "LANG": "C.UTF-8"},
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def stop(node: str, timeout_s: float = 30.0) -> None:
    """Stop the node cleanly (Patroni stops PostgreSQL)."""
    for pid in _pids(node, "patroni"):
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout_s
    while _pids(node) and time.monotonic() < deadline:
        time.sleep(0.3)
    kill(node)


def kill(node: str) -> None:
    """Kill every process of the node at once (``kill -9``)."""
    for pid in _pids(node):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def sql(node: str, statement: str) -> subprocess.CompletedProcess:
    """Run ``statement`` on the node itself: as its user, through its Unix socket."""
    account = pwd.getpwnam(user(node))
    return subprocess.run(
        [
            f"{PG_BIN_DIR}/psql",
            "-h",
            str(node_dir(node) / "sock"),
            "-p",
            str(pg_port(node)),
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-Atc",
            statement,
        ],  # fmt: skip
        user=account.pw_uid,
        group=account.pw_gid,
        extra_groups=[],
        cwd="/",
        env={"PGPASSWORD": "postgres", "PGCONNECT_TIMEOUT": "3", "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=15,
    )


def _get(url: str) -> tuple[int, dict]:
    """GET a Patroni REST route; status 0 when the node does not answer."""
    try:
        with urllib.request.urlopen(url, timeout=1) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")
    except (OSError, ValueError):
        return 0, {}


def status() -> list[tuple[str, str, str]]:
    """``(node, role, state)`` of each node, as its Patroni reports it."""
    rows = []
    for node in NODES:
        code, body = _get(f"http://127.0.0.1:{rest_port(node)}/patroni")
        rows.append(
            (node, body.get("role", "-"), body.get("state", "-") if code else "unreachable")
        )
    return rows


# --- bring up, tear down -----------------------------------------------------


def _node_config(node: str, base: dict) -> dict:
    """Patroni configuration of one node: the shared file plus its own addresses."""
    home = node_dir(node)
    config = json.loads(json.dumps(base))  # deep copy
    config["name"] = node
    config["etcd3"] = {"hosts": ",".join(f"127.0.0.1:{p}" for p in ETCD_CLIENT_PORTS)}
    config["restapi"] = {
        "listen": f"127.0.0.1:{rest_port(node)}",
        "connect_address": f"127.0.0.1:{rest_port(node)}",
    }
    # Each node reaches its own PostgreSQL through a Unix socket, so every TCP
    # connection it opens goes to another node and can be cut.
    config["bootstrap"]["pg_hba"] = [
        "local all all md5",
        "local replication all md5",
        *config["bootstrap"]["pg_hba"],
    ]
    config["postgresql"].update(
        listen=f"127.0.0.1:{pg_port(node)}",
        connect_address=f"127.0.0.1:{pg_port(node)}",
        data_dir=str(home / "data"),
        bin_dir=PG_BIN_DIR,
        pgpass=str(home / "pgpass"),
        use_unix_socket=True,
        use_unix_socket_repl=True,
        parameters={"unix_socket_directories": str(home / "sock")},
    )
    return config


def up() -> None:
    """Start etcd, tag the network and start the five nodes; wait for 1 leader + 4 replicas."""
    import yaml  # ships with Patroni

    if os.geteuid() != 0:
        raise SystemExit("run as root: the nodes are separate users and the cut uses iptables")
    base = yaml.safe_load(BASE_CONFIG.read_text())
    ROOT.mkdir(parents=True, exist_ok=True)
    ROOT.chmod(0o755)
    for node in NODES:
        if run("id", user(node), check=False).returncode != 0:
            run("useradd", "--system", "--no-create-home", "--shell", "/bin/bash", user(node))
    install_tags()
    heal()

    peers = ",".join(f"e{i}=http://127.0.0.1:{p + 1}" for i, p in enumerate(ETCD_CLIENT_PORTS, 1))
    for i, port in enumerate(ETCD_CLIENT_PORTS, 1):
        if run("pgrep", "-f", f"etcd --name e{i} --data-dir {ROOT}", check=False).stdout:
            continue
        with open(ROOT / f"etcd{i}.log", "a") as log:
            subprocess.Popen(
                [
                    ETCD_BIN,
                    "--name",
                    f"e{i}",
                    "--data-dir",
                    str(ROOT / f"etcd{i}"),
                    "--listen-client-urls",
                    f"http://127.0.0.1:{port}",
                    "--advertise-client-urls",
                    f"http://127.0.0.1:{port}",
                    "--listen-peer-urls",
                    f"http://127.0.0.1:{port + 1}",
                    "--initial-advertise-peer-urls",
                    f"http://127.0.0.1:{port + 1}",
                    "--initial-cluster",
                    peers,
                    "--initial-cluster-state",
                    "new",
                ],  # fmt: skip
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

    for node in NODES:
        home = node_dir(node)
        (home / "sock").mkdir(parents=True, exist_ok=True)
        (home / "patroni.yml").write_text(yaml.safe_dump(_node_config(node, base)))
        run("chown", "-R", f"{user(node)}:{user(node)}", str(home))
        home.chmod(0o755)
        (home / "sock").chmod(0o755)

    start(NODES[0])  # the first node initializes the cluster; the others copy it
    _wait(lambda: any(role == "primary" for _, role, _ in status()), "a primary", 60)
    for node in NODES[1:]:
        start(node)
    _wait(
        lambda: (
            sorted(role for _, role, state in status() if state in ("running", "streaming"))
            == ["primary"] + ["replica"] * 4
        ),
        "1 primary and 4 replicas",
        180,
    )
    show()


def down() -> None:
    """Stop the nodes and etcd, remove the cuts and the data."""
    heal()
    for node in NODES:
        if run("id", user(node), check=False).returncode == 0:
            kill(node)
    run("pkill", "-f", f"etcd --name e. --data-dir {ROOT}", check=False)
    time.sleep(1)
    shutil.rmtree(ROOT, ignore_errors=True)


def _wait(condition, what: str, timeout_s: float) -> None:
    """Poll ``condition`` until it holds."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(1)
    raise SystemExit(f"timed out waiting for {what}: {status()}")


def show() -> None:
    """Print the role and state of each node and the current cuts."""
    for node, role, state in status():
        print(f"{node}  {role:<8} {state}")
    cuts = run("iptables", "-S", CUT_CHAIN, check=False).stdout.count("DROP")
    print(f"network: {'cut (' + str(cuts) + ' drop rules)' if cuts else 'whole'}")


def main(argv: list[str]) -> int:
    """Dispatch the command line."""
    if not argv:
        print(__doc__)
        return 2
    action, args = argv[0], argv[1:]
    if action == "up":
        up()
    elif action == "down":
        down()
    elif action == "status":
        show()
    elif action in ("stop", "start", "kill", "disconnect", "connect") and len(args) == 1:
        {"stop": stop, "start": start, "kill": kill, "disconnect": disconnect, "connect": connect}[
            action
        ](args[0])
    elif action == "split" and args:
        split(args)
    elif action == "heal":
        heal()
    elif action == "sql" and len(args) == 2:
        done = sql(args[0], args[1])
        sys.stdout.write(done.stdout)
        sys.stderr.write(done.stderr)
        return done.returncode
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
