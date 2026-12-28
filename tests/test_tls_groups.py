"""Which key exchange OpsTend's TLS agrees on, read from the ServerHello of real
connections to servers that use OpsTend's own contexts: the cluster port (mutual TLS)
and the web port.

The group is read from the bytes on the wire, so this works with every Python; where
Python reports the group itself (3.15 and later) the two must agree.
"""

import shutil
import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI

from opstend import tlsgroups, webtls
from opstend.cluster.node import Identity

pytestmark = pytest.mark.skipif(
    not tlsgroups.hybrid_available(), reason="this OpenSSL has no post-quantum key exchange"
)

HYBRID = "X25519MLKEM768"


PEER = "node-a"  # the node these tests' servers are


def server_hello_group(stream: bytes) -> str | None:
    """The group in the key_share of the (last) ServerHello among TLS records."""
    group = None
    i = 0
    while i + 5 <= len(stream):
        kind, length = stream[i], int.from_bytes(stream[i + 3 : i + 5])
        body, i = stream[i + 5 : i + 5 + length], i + 5 + length
        if kind != 22:  # handshake records only; the rest is encrypted
            continue
        j = 0
        while j + 4 <= len(body):
            msg_type, msg_len = body[j], int.from_bytes(body[j + 1 : j + 4])
            msg, j = body[j + 4 : j + 4 + msg_len], j + 4 + msg_len
            if msg_type != 2:  # ServerHello (a HelloRetryRequest is one, too)
                continue
            k = 2 + 32  # version, random
            k += 1 + msg[k]  # session id
            k += 2 + 1  # cipher suite, compression
            end = k + 2 + int.from_bytes(msg[k : k + 2])
            k += 2
            while k + 4 <= end:
                ext, ext_len = int.from_bytes(msg[k : k + 2]), int.from_bytes(msg[k + 2 : k + 4])
                if ext == 0x0033:  # key_share
                    number = int.from_bytes(msg[k + 4 : k + 6])
                    group = tlsgroups.GROUP_IDS.get(number, hex(number))
                k += 4 + ext_len
    return group


def connect(port: int, ctx: ssl.SSLContext) -> str | None:
    """A TLS handshake to 127.0.0.1:`port` and one request; the agreed group."""
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    conn = ctx.wrap_bio(incoming, outgoing, server_hostname=None)
    seen = b""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:

        def pump() -> None:
            nonlocal seen
            sock.sendall(outgoing.read())
            data = sock.recv(65536)
            if not data:
                raise ConnectionError("closed")
            seen += data
            incoming.write(data)

        while True:
            try:
                conn.do_handshake()
                break
            except ssl.SSLWantReadError:
                pump()
        # TLS 1.3: a refused client certificate shows only after the handshake.
        conn.write(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        while True:
            try:
                if conn.read(65536):
                    break
            except ssl.SSLWantReadError:
                pump()
    found = server_hello_group(seen)
    reported = getattr(conn, "group", None)
    if reported is not None:
        assert str(reported()).lower() == str(found).lower()
    return found


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Running:
    def __init__(self, config: uvicorn.Config) -> None:
        self.server = uvicorn.Server(config)
        self.port = config.port
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> "Running":
        self.thread.start()
        for _ in range(250):
            if self.server.started:
                return self
            time.sleep(0.02)
        raise RuntimeError("the test server did not start")

    def __exit__(self, *_: object) -> None:
        self.server.should_exit = True
        self.thread.join(5)


def app() -> FastAPI:
    found = FastAPI()

    @found.get("/")
    async def root() -> dict[str, bool]:
        return {"ok": True}

    return found


def cluster_port(identity: Identity) -> Running:
    """The cluster port as the runtime starts it."""
    config = uvicorn.Config(
        app(),
        host="127.0.0.1",
        port=free_port(),
        log_level="warning",
        lifespan="off",
        ssl_keyfile=str(identity.path("node.key")),
        ssl_certfile=str(identity.path("node.crt")),
        ssl_ca_certs=str(identity.path("ca.crt")),
        ssl_cert_reqs=ssl.CERT_REQUIRED,
    )
    tlsgroups.load_cluster(config, identity.server_context())
    return Running(config)


def web_port(folder: Path) -> Running:
    """The web port as `opstend serve` starts it."""
    cert, key = webtls.make(["127.0.0.1"])
    (folder / "web.crt").write_bytes(cert)
    (folder / "web.key").write_bytes(key)
    config = uvicorn.Config(
        app(),
        host="127.0.0.1",
        port=free_port(),
        log_level="warning",
        lifespan="off",
        ssl_certfile=str(folder / "web.crt"),
        ssl_keyfile=str(folder / "web.key"),
    )
    tlsgroups.load_public(config)
    return Running(config)


def classical_only(ctx: ssl.SSLContext) -> ssl.SSLContext:
    ctx.set_ecdh_curve("X25519")  # a client that offers nothing but X25519
    return ctx


def browser() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


@pytest.fixture
def identity(tmp_path: Path) -> Identity:
    found = Identity(tmp_path)
    found.bootstrap("test", "node-a", ["127.0.0.1"])
    return found


def test_nodes_agree_on_the_hybrid_group(identity):
    with cluster_port(identity) as server:
        assert connect(server.port, identity.client_context(PEER)) == HYBRID


def test_the_cluster_port_refuses_a_classical_only_client(identity):
    with cluster_port(identity) as server:
        client = classical_only(identity.client_context(PEER))
        if tlsgroups.enforced():
            # The server ends the handshake (an alert, or it just closes).
            with pytest.raises((ssl.SSLError, ConnectionError)):
                connect(server.port, client)
            assert connect(server.port, identity.client_context(PEER)) == HYBRID
        else:
            # This Python cannot choose groups per connection (see tlsgroups): the port
            # prefers the hybrid group but has to accept the client.
            assert connect(server.port, client) == "X25519"


def test_preferred_lets_a_classical_node_in(tmp_path):
    identity = Identity(tmp_path, post_quantum=False)
    identity.bootstrap("test", "node-a", ["127.0.0.1"])
    assert not tlsgroups.enforced(require=False)
    with cluster_port(identity) as server:
        assert connect(server.port, identity.client_context(PEER)) == HYBRID
        assert connect(server.port, classical_only(identity.client_context(PEER))) == "X25519"


def test_the_web_port_prefers_the_hybrid_group_and_keeps_older_clients(tmp_path):
    with web_port(tmp_path) as server:
        assert connect(server.port, browser()) == HYBRID
        assert connect(server.port, classical_only(browser())) == "X25519"


def test_cluster_contexts_speak_only_tls_1_3(identity):
    for ctx in (identity.server_context(), identity.client_context(PEER)):
        assert ctx.minimum_version == ssl.TLSVersion.TLSv1_3


def openssl_with_hybrid() -> str | None:
    found = shutil.which("openssl")
    if not found:
        return None
    listed = subprocess.run([found, "list", "-kem-algorithms"], capture_output=True, text=True)
    return found if "ML-KEM-768" in listed.stdout else None


@pytest.mark.skipif(openssl_with_hybrid() is None, reason="no openssl 3.5 command here")
def test_openssl_s_client_sees_the_same(identity, tmp_path):
    """What the live test recipe does by hand: `openssl s_client` against both ports."""
    tool = openssl_with_hybrid()
    assert tool is not None

    def s_client(port: int, *extra: str) -> str:
        done = subprocess.run(
            [tool, "s_client", "-connect", f"127.0.0.1:{port}", "-brief", *extra],
            input="",
            capture_output=True,
            text=True,
            timeout=20,
        )
        return done.stdout + done.stderr

    mtls = ("-cert", str(identity.path("node.crt")), "-key", str(identity.path("node.key")))
    with cluster_port(identity) as cluster, web_port(tmp_path) as web:
        assert HYBRID in s_client(cluster.port, *mtls)
        assert HYBRID in s_client(web.port)
        assert "X25519" in s_client(web.port, "-groups", "X25519")
        if tlsgroups.enforced():
            refused = s_client(cluster.port, *mtls, "-groups", "X25519")
            assert "error" in refused and "Protocol version" not in refused, refused


def test_strict_only_while_every_node_can_do_the_hybrid_group():
    able = ["fence", tlsgroups.FEATURE]
    assert tlsgroups.strict_between([able, able])
    assert not tlsgroups.strict_between([able, ["fence"]])  # e.g. a node of 1.0.0
    assert not tlsgroups.strict_between([able], configured=False)


def test_a_node_of_an_earlier_version_keeps_contact(identity):
    """A node that cannot choose groups (Python 3.13, or 1.0.0) uses OpenSSL's own list,
    which offers the hybrid group: a strict cluster port still takes it. And when a node
    without the hybrid group is in the cluster, the running port relaxes for new
    connections without a restart.
    """
    earlier = ssl.create_default_context(cafile=str(identity.path("ca.crt")))
    earlier.load_cert_chain(str(identity.path("node.crt")), str(identity.path("node.key")))
    earlier.check_hostname = False
    with cluster_port(identity) as server:
        assert connect(server.port, earlier) == HYBRID
        ctx = server.server.config.ssl
        tlsgroups.cluster(ctx, require=False)
        assert connect(server.port, classical_only(identity.client_context(PEER))) == "X25519"
        assert connect(server.port, identity.client_context(PEER)) == HYBRID


async def test_the_runtime_follows_what_the_nodes_can(tmp_path, caplog):
    from opstend.config import Config
    from opstend.runtime import FEATURES, Runtime

    assert tlsgroups.FEATURE in FEATURES
    rt = Runtime(Config(data_dir=str(tmp_path)), demo=False)
    rt.identity.bootstrap("test", rt.config.node.id, ["127.0.0.1"])
    server_ctx = rt.identity.server_context()

    class Loaded:
        ssl = server_ctx

    rt._cluster_config = Loaded()
    able = {"state": "healthy", "features": list(FEATURES)}
    rt.store.put("node", "a", {"id": "a", **able})
    rt.store.put("node", "b", {"id": "b", "name": "bee", "state": "healthy", "features": ["fence"]})
    rt.identity.post_quantum = True
    with caplog.at_level("INFO", logger="opstend"):
        await rt._tls_policy()
    assert rt.identity.post_quantum is False  # b cannot: nobody refuses it
    # Seen in the lab: the log named a setting nobody had made ("post_quantum: preferred").
    said = caplog.messages[-1]
    assert "not yet: bee" in said and "post_quantum: preferred" not in said, said
    rt.store.put("node", "b", {"id": "b", **able})
    await rt._tls_policy()
    assert rt.identity.post_quantum is True
    rt.store.put("node", "b", {"id": "b", "state": "left", "features": []})
    await rt._tls_policy()
    assert rt.identity.post_quantum is True  # a node that left does not count


def test_the_log_says_why_the_cluster_does_not_refuse_classical_groups():
    if not tlsgroups.hybrid_available():
        pytest.skip("this OpenSSL has no hybrid group")
    assert "post_quantum: preferred" in tlsgroups.describe(False)
    waiting = tlsgroups.describe(False, ["n2", "n3"])
    assert "until every node can" in waiting and "not yet: n2, n3" in waiting
    assert "preferred" not in waiting
