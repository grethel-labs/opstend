"""`opstend reach-probe` also says whether an address takes a TCP connection."""

import socket

import pytest

from opstend import reach


def _listening(address: str) -> tuple[socket.socket, int]:
    s = socket.socket()
    s.bind((address, 0))
    s.listen()
    return s, s.getsockname()[1]


def test_a_target_that_takes_the_connection_is_reached_and_gets_no_bytes(monkeypatch):
    # The test has only loopback to listen on, which the probe itself refuses.
    monkeypatch.setattr(reach, "_off_limits", lambda ip: False)
    server, port = _listening("127.0.0.1")
    with server:
        wanted = reach.Request.model_validate({"targets": [{"address": "127.0.0.1", "port": port}]})
        assert reach.answer(wanted) == {f"127.0.0.1:{port}": ""}
        client, _ = server.accept()
        with client:
            assert client.recv(1) == b""
    closed = reach.Request.model_validate({"targets": [{"address": "127.0.0.1", "port": port}]})
    assert reach.answer(closed) == {f"127.0.0.1:{port}": "refused"}


@pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254", "0.0.0.0", "224.0.0.1"])
def test_the_machine_itself_and_its_link_are_never_asked(address):
    with pytest.raises(ValueError):
        reach.Request.model_validate({"targets": [{"address": address, "port": 80}]})
