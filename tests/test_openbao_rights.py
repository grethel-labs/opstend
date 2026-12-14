"""`opstend openbao-rights`, the root side of giving OpsTend its rights in OpenBao once
(opstend.openbao_rights): only over OpenBao's local socket, only OpsTend's compiled
policy, and the root token never leaves the process and is revoked in any case.
"""

import contextlib
import json
import logging
import os
import pathlib
import shutil
import socket
import stat
import tempfile
import threading

import pytest

from appbao import OLD_RULES, AppBao, install
from opstend import agent, openbao, openbao_rights


@pytest.fixture
def bao(monkeypatch):
    fake = install(monkeypatch)
    fake.initialized, fake.sealed = True, False
    fake.shares, fake.threshold = ["share-0", "share-1", "share-2"], 2
    fake.policies["opstend"] = OLD_RULES
    return fake


def over_socket(bao: AppBao):
    @contextlib.contextmanager
    def connect(workload):
        yield bao.socket()

    return connect


def request(**kw) -> bytes:
    return json.dumps({"workload": "openbao", "shares": ["share-0", "share-1"], **kw}).encode()


def assert_no_secret(bao: AppBao, *texts: str) -> None:
    for text in texts:
        for root in bao.ever_root:
            assert root not in text
        assert "o" * 28 not in text and "share-0" not in text


def test_openbao_refuses_generate_root_on_the_network(bao):
    tcp = openbao.Client("https://10.0.0.5:8200", "")
    with pytest.raises(openbao.Unavailable, match="405"):
        tcp.start_root()
    with pytest.raises(openbao.Unavailable, match="405"):
        tcp.root_attempt()
    assert bao.attempt is None


def test_over_the_socket_opstend_gets_its_compiled_policy_and_the_token_is_revoked(bao, caplog):
    caplog.set_level(logging.DEBUG)
    code, answer = openbao_rights.handle(request(), over_socket(bao))
    assert code == 0, answer
    assert answer == {"done": ["start", "shares", "policy", "revoke"], "problem": "",
                      "detail": ""}  # fmt: skip
    assert bao.policies["opstend"] == openbao.OPSTEND_RULES
    assert len(bao.ever_root) == 1 and not bao.root_tokens and bao.attempt is None
    assert_no_secret(bao, json.dumps(answer), caplog.text)


@pytest.mark.parametrize(
    "extra",
    [
        {"policy": 'path "*" { capabilities = ["sudo"] }'},
        {"rules": "anything"},
        {"name": "root"},
        {"address": "https://10.0.0.9:8200"},
    ],
)
def test_the_request_cannot_name_a_policy_or_anything_else(bao, extra):
    code, answer = openbao_rights.handle(request(**extra), over_socket(bao))
    assert code == 2 and answer["problem"] == "request"
    assert bao.socket_requests == [] and bao.policies["opstend"] == OLD_RULES


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        json.dumps({"workload": "../etc", "shares": ["share-0"]}).encode(),
        json.dumps({"workload": "openbao", "shares": []}).encode(),
        json.dumps({"workload": "openbao", "shares": ["share 0; rm"]}).encode(),
        json.dumps({"workload": "openbao", "shares": ["share-0"] * 11}).encode(),
        b"x" * 20000,
    ],
)
def test_odd_requests_are_refused_without_repeating_them(bao, raw):
    code, answer = openbao_rights.handle(raw, over_socket(bao))
    assert code == 2 and answer == {"done": [], "problem": "request", "detail": ""}
    assert bao.socket_requests == []


def test_the_token_is_revoked_when_writing_the_policy_fails(bao, caplog):
    caplog.set_level(logging.DEBUG)
    bao.fail_policy_write = True
    code, answer = openbao_rights.handle(request(), over_socket(bao))
    assert code == 1 and answer["problem"] == "refused" and "storage is full" in answer["detail"]
    assert answer["done"] == ["start", "shares", "revoke"]
    assert bao.ever_root and not bao.root_tokens
    assert bao.policies["opstend"] == OLD_RULES
    assert_no_secret(bao, json.dumps(answer), caplog.text)


def test_a_token_that_cannot_be_revoked_is_said_but_not_shown(bao):
    bao.fail_revoke = True
    code, answer = openbao_rights.handle(request(), over_socket(bao))
    assert code == 1 and answer["problem"] == "revoke"
    assert answer["done"] == ["start", "shares", "policy"]
    assert_no_secret(bao, json.dumps(answer))


def test_a_policy_read_back_otherwise_counts_as_failed_and_the_token_is_revoked(bao, monkeypatch):
    monkeypatch.setattr(openbao.Client, "policy", lambda self, name: "something else")
    code, answer = openbao_rights.handle(request(), over_socket(bao))
    assert code == 1 and answer["problem"] == "different"
    assert answer["done"] == ["start", "shares", "revoke"] and not bao.root_tokens


def test_too_few_or_wrong_shares_cancel_the_attempt(bao):
    code, answer = openbao_rights.handle(request(shares=["share-0"]), over_socket(bao))
    assert code == 1 and answer["problem"] == "shares" and answer["done"] == ["start"]
    assert bao.attempt is None and not bao.ever_root
    code, answer = openbao_rights.handle(request(shares=["share-0", "wrong"]), over_socket(bao))
    assert answer["problem"] == "shares" and bao.attempt is None and not bao.ever_root


def test_an_attempt_under_way_is_left_alone_unless_asked(bao):
    bao.attempt = {"nonce": "someone-else", "otp": "x" * 28, "given": []}
    code, answer = openbao_rights.handle(request(), over_socket(bao))
    assert code == 1 and answer["problem"] == "under_way"
    assert bao.attempt["nonce"] == "someone-else"
    code, answer = openbao_rights.handle(request(restart=True), over_socket(bao))
    assert code == 0 and bao.policies["opstend"] == openbao.OPSTEND_RULES


def test_a_sealed_openbao_is_left_alone(bao):
    bao.sealed = True
    _, answer = openbao_rights.handle(request(), over_socket(bao))
    assert answer["problem"] == "sealed" and bao.attempt is None


def test_the_command_prints_only_its_answer(bao, monkeypatch, capsys):
    monkeypatch.setattr(openbao_rights, "opened", over_socket(bao))

    class Stdin:
        buffer = __import__("io").BytesIO(request())

    monkeypatch.setattr("sys.stdin", Stdin)
    assert openbao_rights.cli() == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["done"][-1] == "revoke" and err == ""
    assert_no_secret(bao, out)


def test_the_agent_runs_the_command_and_nothing_more():
    agent.check(["opstend", "openbao-rights"])
    with pytest.raises(PermissionError):
        agent.check(["opstend", "openbao-rights", "--policy", "x"])


# -- the socket ---------------------------------------------------------------------------


@pytest.fixture
def volume(monkeypatch):
    # Short: a socket's path has room for about 100 characters.
    base = pathlib.Path(tempfile.mkdtemp(prefix="ob-"))
    directory = base / "v" / "_data"
    directory.mkdir(parents=True)
    monkeypatch.setattr(openbao_rights, "VOLUMES", str(base / "v") + "/")
    monkeypatch.setattr(openbao_rights, "volume_directory", lambda workload: str(directory))
    yield directory
    shutil.rmtree(base)


def listening(path) -> socket.socket:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)
    return server


def answering(server: socket.socket, body: bytes) -> threading.Thread:
    """Answer one HTTP request on `server` with `body`."""

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                         b"Content-Length: %d\r\nConnection: close\r\n\r\n%s"
                         % (len(body), body))  # fmt: skip

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return thread


def test_the_socket_is_reached_through_the_file_that_was_checked(volume):
    path = volume / openbao_rights.SOCKET
    server = listening(path)
    try:
        with openbao_rights.opened("openbao") as transport:
            # Swapped after the check: the request still reaches the socket that was checked.
            os.unlink(path)
            other = listening(path)
            answering(other, b'{"who": "other"}')
            thread = answering(server, b'{"who": "openbao"}')
            bao = openbao.Client(openbao_rights.ADDRESS, "", transport=transport)
            assert bao.request("GET", "sys/seal-status", auth=False) == {"who": "openbao"}
            thread.join(5)
            other.close()
    finally:
        server.close()


def test_a_link_in_place_of_the_socket_is_refused(volume):
    server = listening(volume.parent / "o.sock")
    os.symlink(volume.parent / "o.sock", volume / openbao_rights.SOCKET)
    try:
        with pytest.raises(openbao_rights.Refused), openbao_rights.opened("openbao"):
            pass
    finally:
        server.close()


def test_a_file_in_place_of_the_socket_is_refused(volume):
    (volume / openbao_rights.SOCKET).write_text("x")
    with (
        pytest.raises(openbao_rights.Refused, match="not a socket"),
        openbao_rights.opened("openbao"),
    ):
        pass


def test_no_socket_is_said(volume):
    with (
        pytest.raises(openbao_rights.Refused, match="no local socket"),
        openbao_rights.opened("openbao"),
    ):
        pass


def test_a_socket_of_another_user_is_refused(volume, monkeypatch):
    server = listening(volume / openbao_rights.SOCKET)
    real = os.fstat

    def fstat(fd):
        info = real(fd)
        if stat.S_ISSOCK(info.st_mode):
            return os.stat_result((info.st_mode, *info[1:4], info.st_uid + 1, *info[5:]))
        return info

    monkeypatch.setattr(os, "fstat", fstat)
    try:
        with (
            pytest.raises(openbao_rights.Refused, match="another user"),
            openbao_rights.opened("openbao"),
        ):
            pass
    finally:
        server.close()


def test_a_volume_outside_podman_is_refused(volume, monkeypatch):
    monkeypatch.setattr(openbao_rights, "VOLUMES", "/var/lib/containers/storage/volumes/")
    with (
        pytest.raises(openbao_rights.Refused, match="Podman volume"),
        openbao_rights.opened("openbao"),
    ):
        pass


def test_the_catalog_opens_generate_root_only_on_the_local_socket():
    from opstend.workloads.catalog import load_builtin

    found = load_builtin()["openbao"]
    config = next(f.content for f in found.files if f.path == "/openbao/config/opstend.hcl")
    tcp, _, unix = config.partition('listener "unix"')
    assert 'listener "tcp"' in tcp and "disable_unauthed" not in tcp
    assert f'address      = "/openbao/data/{openbao_rights.SOCKET}"' in unix
    # OpenBao applies the mode only with user and group (tried with 2.7.3). The socket
    # belongs to OpenBao's user, like the data folder: the host agent refuses a socket
    # whose owner differs from the folder's, and under rootful Podman with userns=auto
    # container root and openbao map to different host users.
    for line in ('socket_mode  = "600"', 'socket_user  = "openbao"', 'socket_group = "openbao"'):
        assert line in unix
    assert "disable_unauthed_generate_root_endpoints = false" in unix
    assert any(v.path == "/openbao/data" for s in found.services for v in s.volumes)
