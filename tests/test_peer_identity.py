"""A node counts only as the one whose certificate it shows."""

from __future__ import annotations

import socket
import ssl
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from opstend.cluster.consensus import VoteRequest
from opstend.cluster.enrollment import key_pem, make_csr, new_key
from opstend.cluster.node import Identity
from opstend.cluster.transport import HttpTransport


@pytest.fixture
def identity(tmp_path):
    found = Identity(tmp_path / "a", post_quantum=False)
    found.bootstrap("test", "node-a", ["127.0.0.1"])
    return found


def server_context(identity: Identity, tmp_path, node_id: str, names: list[str]):
    """A server with a certificate of this cluster for `node_id`, naming `names` too."""
    key = new_key()
    cert, keyfile = tmp_path / f"{node_id}.crt", tmp_path / f"{node_id}.key"
    cert.write_bytes(identity.ca().sign(make_csr(key, node_id, names)))
    keyfile.write_bytes(key_pem(key))
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=str(identity.path("ca.crt")))
    ctx.load_cert_chain(str(cert), str(keyfile))
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


@contextmanager
def listening(ctx: ssl.SSLContext):
    """Accepts one connection after the other and remembers who showed a certificate."""
    seen: list[bytes] = []
    server = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                raw, _ = server.accept()
            except OSError:
                return
            try:
                with ctx.wrap_socket(raw, server_side=True) as tls:
                    seen.append(tls.getpeercert(binary_form=True))
                    tls.recv(1)
            except OSError:
                pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield server.getsockname()[1], seen
    finally:
        server.close()


def connect(ctx: ssl.SSLContext, port: int) -> None:
    with (
        socket.create_connection(("127.0.0.1", port), timeout=5) as raw,
        ctx.wrap_socket(raw, server_hostname="127.0.0.1") as tls,
    ):
        tls.sendall(b"x")


def test_the_node_that_was_asked_is_accepted(identity, tmp_path):
    with listening(server_context(identity, tmp_path, "node-b", ["127.0.0.1"])) as (port, _):
        connect(identity.client_context("node-b"), port)


def test_another_node_at_that_address_is_refused_before_it_sees_our_certificate(identity, tmp_path):
    with (
        listening(server_context(identity, tmp_path, "node-c", ["127.0.0.1"])) as (port, seen),
        pytest.raises(ssl.SSLCertVerificationError),
    ):
        connect(identity.client_context("node-b"), port)
    assert not seen


def test_a_name_added_to_a_certificate_does_not_make_it_another_node(identity, tmp_path):
    with (
        listening(server_context(identity, tmp_path, "node-c", ["node-b"])) as (port, _),
        pytest.raises(ssl.SSLCertVerificationError, match="node-c"),
    ):
        connect(identity.client_context("node-b"), port)


def test_the_certificate_of_a_removed_node_is_refused(identity, tmp_path):
    later = datetime.now(UTC) + timedelta(minutes=1)
    identity.revoked = lambda peer: peer.node_id == "node-b" and peer.issued <= later
    with (
        listening(server_context(identity, tmp_path, "node-b", [])) as (port, _),
        pytest.raises(ssl.SSLCertVerificationError),
    ):
        connect(identity.client_context("node-b"), port)


def test_a_node_id_too_long_for_a_host_name_is_still_checked(identity, tmp_path):
    long = "node-" + "x" * 59  # 64, the longest a certificate takes; a label ends at 63
    other = "node-" + "y" * 59
    with listening(server_context(identity, tmp_path, long, [])) as (port, _):
        connect(identity.client_context(long), port)
        with pytest.raises(ssl.SSLCertVerificationError):
            connect(identity.client_context(other), port)


async def test_the_answer_of_another_node_is_no_answer(identity, tmp_path, caplog):
    with listening(server_context(identity, tmp_path, "node-c", ["127.0.0.1"])) as (port, _):
        url = f"https://127.0.0.1:{port}"
        transport = HttpTransport({"node-b": url}, identity.client_context)
        for _ in range(2):
            with pytest.raises(Exception, match="node-b"):
                await transport.vote("node-b", VoteRequest(1, "node-a", 0, 0))
    said = [r.getMessage() for r in caplog.records if r.name == "opstend.cluster"]
    assert len(said) == 1, said


async def test_a_removed_node_learns_it_when_it_asks_before_an_election(monkeypatch):
    said = []
    transport = HttpTransport({}, lambda _: ssl.create_default_context(), refused=said.append)

    async def refused(peer, path, body):
        return httpx.Response(403, json={"detail": "gone"})

    monkeypatch.setattr(transport, "_send", refused)
    assert await transport.pre_vote("node-b", VoteRequest(1, "node-a", 0, 0)) is None
    assert said == ["gone"]


async def test_an_earlier_version_is_not_in_the_way_of_asking(monkeypatch):
    transport = HttpTransport({}, lambda _: ssl.create_default_context())

    async def unknown(peer, path, body):
        return httpx.Response(404)

    monkeypatch.setattr(transport, "_send", unknown)
    answer = await transport.pre_vote("node-b", VoteRequest(3, "node-a", 0, 0))
    assert answer is not None and answer.granted and answer.term == 2


def _unchecked() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


@pytest.mark.parametrize("handed", [None, False, _unchecked()], ids=["none", "false", "unchecked"])
async def test_the_transport_never_talks_without_checking_the_certificate(handed):
    transport = HttpTransport({"node-b": "https://192.0.2.1:47471"}, lambda _: handed)
    with pytest.raises(TypeError, match="certificate checked"):
        transport._client("node-b")
    assert not transport.contexts()
