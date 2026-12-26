"""One authority for the web certificates of all nodes, and what it may vouch for (#716)."""

from __future__ import annotations

import json
import socket
import ssl
import threading

import pytest

from opstend import cli, webtls

FLEET = {
    "a": {
        "names": ["node-a1", "nas", "box.fritz.box", "10.0.3.7", "::1"],
        "network": "10.0.3.7/24",
    },
    "b": {"names": ["b.internal", "203.0.113.9"], "network": ""},
}


def test_the_fleet_scope_permits_what_the_fleet_uses_and_no_more():
    found = webtls.permitted(FLEET, "fleet")
    assert "10.0.3.0/24" in found and "internal" in found
    assert "node-a1" in found and "box.fritz.box" in found
    assert "203.0.113.9/32" in found
    assert "10.0.0.0/8" not in found and "local" not in found and "home.arpa" not in found
    # A short name of letters only could be a top-level domain.
    assert "nas" not in found and "box" not in found and "fritz.box" not in found


def test_private_and_exact_scopes():
    wide = webtls.permitted(FLEET, "private")
    assert {"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"} <= set(wide)
    assert {"home.arpa", "internal", "local"} <= set(wide)
    exact = webtls.permitted(FLEET, "exact")
    assert "10.0.3.7/32" in exact and "b.internal" in exact
    assert "10.0.3.0/24" not in exact and "internal" not in exact


@pytest.mark.parametrize(
    ("address", "network"),
    [
        ("10.0.3.7", ""),
        ("10.0.3.7", "not a network"),
        ("10.0.3.7", "10.0.3.7/8"),
        ("fd00::7", "fd00::7/48"),
        ("8.8.8.8", "8.8.8.8/24"),
    ],
)
def test_an_unknown_large_or_public_network_permits_only_the_address(address, network):
    found = webtls.permitted({"a": {"names": [address], "network": network}}, "fleet")
    whole = f"{address}/{128 if ':' in address else 32}"
    assert whole in found
    assert [n for n in found if n.startswith(address.partition(".")[0])] == [whole]


def test_allowed_follows_the_permitted_entries():
    permitted = webtls.permitted(FLEET, "fleet")
    for yes in ("10.0.3.200", "new.internal", "node-a1", "127.0.0.1", "::1", "localhost"):
        assert webtls.allowed(yes, permitted), yes
    for no in ("10.0.4.1", "8.8.8.8", "bank.example.com", "nas", "internal.example.com"):
        assert not webtls.allowed(no, permitted), no


def _served(tmp_path, cert: bytes, key: bytes, ca: bytes, asked: str) -> str:
    """Whether OpenSSL, trusting only `ca`, accepts this server certificate for `asked`."""
    (tmp_path / "c").write_bytes(cert)
    (tmp_path / "k").write_bytes(key)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(tmp_path / "c", tmp_path / "k")
    left, right = socket.socketpair()

    def serve() -> None:
        try:
            with server.wrap_socket(left, server_side=True) as tls:
                tls.recv(1)
        except OSError:
            left.close()

    thread = threading.Thread(target=serve)
    thread.start()
    try:
        client = ssl.create_default_context(cadata=ca.decode())
        client.minimum_version = ssl.TLSVersion.TLSv1_2
        with client.wrap_socket(right, server_hostname=asked):
            return ""
    except ssl.SSLCertVerificationError as exc:
        return exc.verify_message
    finally:
        right.close()
        thread.join(5)


def test_a_certificate_of_the_authority_is_accepted_only_within_its_limits(tmp_path):
    ca, ca_key = webtls.authority("home", webtls.permitted(FLEET, "fleet"))
    cert, key = webtls.issue(ca, ca_key, ["node-a1", "10.0.3.7"])
    assert _served(tmp_path, cert, key, ca, "node-a1") == ""
    assert _served(tmp_path, cert, key, ca, "10.0.3.7") == ""
    assert webtls.issued_by(cert, ca) and not webtls.issued_by(webtls.make(["a"])[0], ca)
    # `issue` leaves out what the authority may not vouch for ...
    cert, key = webtls.issue(ca, ca_key, ["node-a1", "bank.example.com", "8.8.8.8", "nas"])
    assert webtls.names(cert) == ["node-a1"]
    with pytest.raises(ValueError):
        webtls.issue(ca, ca_key, ["bank.example.com"])
    # ... and somebody holding the key cannot get around that either.
    stolen = webtls.issue(ca, ca_key, ["bank.example.com"], checked=False)
    assert _served(tmp_path, *stolen, ca, "bank.example.com") == "permitted subtree violation"


def test_only_certificates_opstend_made_itself_count_as_replaceable():
    assert webtls.made_here(webtls.make(["a", "10.0.0.1"])[0])
    ca, ca_key = webtls.authority("home", ["node-a1"])
    assert not webtls.made_here(webtls.issue(ca, ca_key, ["node-a1"])[0])
    assert not webtls.made_here(ca)
    assert not webtls.made_here(b"not a certificate")


def test_the_service_starts_with_its_own_certificate_when_the_taken_one_is_broken(tmp_path):
    own, own_key = tmp_path / "tls.crt", tmp_path / "tls.key"
    cert, key = webtls.make(["127.0.0.1"])
    own.write_bytes(cert)
    own_key.write_bytes(key)
    data = tmp_path / "data"
    (data / "web").mkdir(parents=True)
    taken, taken_key = webtls.make(["127.0.0.1"])
    (data / "web" / "tls.crt").write_bytes(taken)
    (data / "web" / "tls.key").write_bytes(taken_key)
    (data / webtls.ADOPTED).write_text(json.dumps({"replaces": webtls.fingerprint(cert)}))
    assert cli._web_files(data, own, own_key) == (
        data / "web" / "tls.crt",
        data / "web" / "tls.key",
    )
    (data / "web" / "tls.key").write_bytes(b"broken")
    assert cli._web_files(data, own, own_key) == (own, own_key)
