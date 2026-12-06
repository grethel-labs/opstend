"""Joining over the web port: the joining node reads the port's certificate once, pins
every request to it and sends nothing until the cluster CA from the token has vouched for
that certificate. A real TLS server answers, so the pinning itself is exercised.
"""

import asyncio
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI, HTTPException

from opstend import webtls
from opstend.cluster.enrollment import ClusterCA, EnrollmentError, check_web_certificate
from opstend.cluster.node import Identity


def certificate(folder: Path, name: str) -> tuple[Path, Path]:
    cert, key = webtls.make(["127.0.0.1"])
    (folder / f"{name}.crt").write_bytes(cert)
    (folder / f"{name}.key").write_bytes(key)
    return folder / f"{name}.crt", folder / f"{name}.key"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Server:
    """A web port with a certificate, a proof for some certificate, and a join route."""

    def __init__(self, cert: Path, key: Path, ca: ClusterCA, vouched: Path | None) -> None:
        self.joins: list[dict] = []
        app = FastAPI()
        if vouched is not None:

            @app.get("/api/cluster/web-proof")
            async def proof() -> dict[str, str]:
                return {
                    "ca": ca.cert_pem.decode(),
                    "signature": ca.sign_web_certificate(vouched.read_bytes()),
                }

        @app.post("/api/cluster/join")
        async def join(body: dict) -> dict:
            self.joins.append(body)
            raise HTTPException(403, "seen")

        self.port = free_port()
        self.server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=self.port,
                log_level="warning",
                ssl_certfile=str(cert),
                ssl_keyfile=str(key),
            )
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> "Server":
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                return self
            time.sleep(0.02)
        raise RuntimeError("the test server did not start")

    def __exit__(self, *_: object) -> None:
        self.server.should_exit = True
        self.thread.join(5)


def token(ca: ClusterCA, port: int) -> str:
    return ca.issue_token(address=f"127.0.0.1:{port}").token


def join(tmp_path: Path, code: str) -> None:
    asyncio.run(Identity(tmp_path / "joining").join(code, "node-new", {"name": "new"}))


def test_the_request_goes_only_to_a_certificate_the_cluster_vouches_for(tmp_path):
    ca = ClusterCA.create("home")
    cert, key = certificate(tmp_path, "web")
    with (
        Server(cert, key, ca, vouched=cert) as server,
        pytest.raises(EnrollmentError, match="seen"),
    ):
        join(tmp_path, token(ca, server.port))
    assert len(server.joins) == 1
    said = server.joins[0]["node"]
    # What the node says about itself, and which sealed formats it can open.
    assert {k: v for k, v in said.items() if k != "sealing"} == {"name": "new"}
    assert "p256" in said["sealing"]["opens"]


def test_a_machine_in_between_learns_nothing(tmp_path):
    ca = ClusterCA.create("home")
    real, _ = certificate(tmp_path, "real")
    cert, key = certificate(tmp_path, "between")
    # It can replay the real node's proof, but that proof is for another certificate.
    with (
        Server(cert, key, ca, vouched=real) as server,
        pytest.raises(EnrollmentError, match="does not vouch"),
    ):
        join(tmp_path, token(ca, server.port))
    assert server.joins == []
    # Or it vouches for itself with a CA of its own: the token names another CA.
    own = ClusterCA.create("home")
    with (
        Server(cert, key, own, vouched=cert) as server,
        pytest.raises(EnrollmentError, match="does not match the token"),
    ):
        join(tmp_path, token(ca, server.port))
    assert server.joins == []


def test_a_cluster_that_cannot_vouch_is_named(tmp_path):
    ca = ClusterCA.create("home")
    cert, key = certificate(tmp_path, "web")
    with (
        Server(cert, key, ca, vouched=None) as server,
        pytest.raises(EnrollmentError, match="update it first"),
    ):
        join(tmp_path, token(ca, server.port))
    assert server.joins == []


def test_a_signature_covers_exactly_one_certificate(tmp_path):
    ca = ClusterCA.create("home")
    one, _ = certificate(tmp_path, "one")
    two, _ = certificate(tmp_path, "two")
    signature = ca.sign_web_certificate(one.read_bytes())
    check_web_certificate(ca.cert_pem, one.read_bytes(), signature)
    for cert, by, said in (
        (two.read_bytes(), ca, signature),
        (one.read_bytes(), ClusterCA.create("home"), signature),
        (one.read_bytes(), ca, "not a signature"),
    ):
        with pytest.raises(EnrollmentError):
            check_web_certificate(by.cert_pem, cert, said)
