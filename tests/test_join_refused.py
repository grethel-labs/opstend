"""A node that cannot join for an expected reason says so in one line (#764)."""

import argparse
import asyncio
import base64
import os
import socket
import ssl
import threading
from pathlib import Path

import pytest
import yaml

from opstend import cli
from opstend.cluster.enrollment import EnrollmentError
from opstend.cluster.node import Identity
from test_key_before_joining import Leader


def serve(folder: Path) -> argparse.Namespace:
    """`opstend serve` of a node without an identity, with a join code waiting."""
    config = folder / "opstend.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "data_dir": str(folder / "data"),
                "node": {"id": "node-far", "address": "127.0.0.1"},
                "listen": {"cluster": "127.0.0.1:0"},
                "cluster": {"join_token_file": str(folder / "join-token")},
                "updates": {"check": False},
            }
        )
    )
    return argparse.Namespace(config=str(config), listen="127.0.0.1:0", tls_cert=None, tls_key=None)


def failed_start(args: argparse.Namespace, capfd, caplog) -> str:
    """Everything said: by the web server (its own handlers) and by OpsTend (the log)."""
    with pytest.raises(SystemExit) as stopped:
        cli._serve(args, demo=False)
    assert stopped.value.code == 3  # as before: systemd starts it again
    said = capfd.readouterr()
    own = [r.getMessage() for r in caplog.records if r.name.startswith("opstend")]
    return "\n".join([said.out, said.err, *own])


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("not-a-code", "malformed join token"),
        ("opstend1." + "a" * 32 + ".abcde", "malformed join token"),  # broken in the middle
        ("opstend1." + "a" * 32 + ".YWJj", "carries no address"),
    ],
)
def test_a_code_that_does_not_work_is_one_line(tmp_path, capfd, caplog, code, reason):
    args = serve(tmp_path)
    (tmp_path / "join-token").write_text(code)
    said = failed_start(args, capfd, caplog)
    assert "Traceback" not in said
    lines = [line for line in said.splitlines() if "could not join with the code" in line]
    assert len(lines) == 1, said
    assert reason in lines[0]


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read everything")
def test_a_code_it_may_not_read_is_one_line(tmp_path, capfd, caplog):
    args = serve(tmp_path)
    code = tmp_path / "join-token"
    code.write_text("x")
    code.chmod(0)
    said = failed_start(args, capfd, caplog)
    assert "Traceback" not in said
    assert len([line for line in said.splitlines() if "may not read the join code" in line]) == 1


def test_an_unexpected_failure_keeps_its_traceback(tmp_path, capfd, caplog, monkeypatch):
    async def broken(self, *args):
        raise KeyError("something nobody expected")

    monkeypatch.setattr(Identity, "join", broken)
    args = serve(tmp_path)
    (tmp_path / "join-token").write_text("x")
    said = failed_start(args, capfd, caplog)
    assert "Traceback" in said and "something nobody expected" in said


@pytest.fixture
def listener(tmp_path):
    """A port on this machine that answers as `how` says, and the code that names it."""
    open_sockets: list[socket.socket] = []
    stop = threading.Event()

    def start(how: str) -> str:
        server = socket.create_server(("127.0.0.1", 0))
        port = server.getsockname()[1]
        if how == "closed":
            server.close()
        else:
            open_sockets.append(server)
        if how == "drops":  # presents a certificate, then closes without answering
            identity = Identity(tmp_path / "other")
            identity.bootstrap("other", "node-other", ["127.0.0.1"])
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(identity.path("node.crt"), identity.path("node.key"))

            def serve_one() -> None:
                while not stop.is_set():
                    try:
                        with tls.wrap_socket(server.accept()[0], server_side=True) as peer:
                            peer.settimeout(1)
                            peer.recv(4096)
                    except OSError:
                        continue

            server.settimeout(0.2)
            threading.Thread(target=serve_one, daemon=True).start()
        address = base64.urlsafe_b64encode(f"127.0.0.1:{port}".encode()).decode().rstrip("=")
        return f"opstend1.{'a' * 32}.YWJj.{address}"

    yield start
    stop.set()
    for server in open_sockets:
        server.close()


@pytest.mark.parametrize(
    ("how", "kind"),
    [("closed", "ConnectionRefusedError"), ("silent", "TimeoutError"), ("drops", "Error")],
)
def test_a_cluster_that_cannot_be_reached_is_one_line(
    tmp_path, capfd, caplog, monkeypatch, listener, how, kind
):
    real = ssl.get_server_certificate
    # The same call, not waiting its 15 seconds for the port that stays silent.
    monkeypatch.setattr(ssl, "get_server_certificate", lambda addr, timeout: real(addr, timeout=1))
    args = serve(tmp_path)
    (tmp_path / "join-token").write_text(listener(how))
    said = failed_start(args, capfd, caplog)
    assert "Traceback" not in said, said
    lines = [line for line in said.splitlines() if "could not join with the code" in line]
    assert len(lines) == 1, said
    assert "127.0.0.1:" in lines[0] and "cannot be reached" in lines[0] and kind in lines[0]
    assert not (tmp_path / "data" / "cluster" / "node.crt").exists()


def test_a_long_reason_from_the_other_side_is_cut(tmp_path, capfd, caplog, monkeypatch):
    async def refused(self, *args):
        raise EnrollmentError("no\n" * 5000)

    monkeypatch.setattr(Identity, "join", refused)
    args = serve(tmp_path)
    (tmp_path / "join-token").write_text("x")
    said = failed_start(args, capfd, caplog)
    (line,) = [line for line in said.splitlines() if "could not join with the code" in line]
    assert "Traceback" not in said and len(line) < 700


def test_a_used_code_is_one_line(tmp_path, capfd, caplog, monkeypatch):
    """The refusal of a real join endpoint, after the code has been used once."""
    leader = Leader(tmp_path / "leader", monkeypatch)
    code = asyncio.run(leader.rt.issue_join_token(external=True))
    first = Identity(tmp_path / "first")
    asyncio.run(first.join(code, "node-first", leader.rt.node_info("first")))
    args = serve(tmp_path)
    (tmp_path / "join-token").write_text(code)
    said = failed_start(args, capfd, caplog)
    assert "Traceback" not in said, said
    (line,) = [line for line in said.splitlines() if "could not join with the code" in line]
    assert "used or expired" in line
    assert not (tmp_path / "data" / "cluster" / "node.crt").exists()
