"""The web app's certificate names the addresses programs use, so that AI clients on
`/mcp` can verify it.
"""

import contextlib
import ssl
import stat

from opstend import webtls


def test_the_certificate_names_addresses_and_names_once_each():
    pem, _ = webtls.make(["node-a", "10.0.0.5", "10.0.0.5", "::1", "0.0.0.0", "fe80::1", ""])
    assert webtls.names(pem) == ["node-a", "10.0.0.5", "::1"]
    assert webtls.covers(pem, "10.0.0.5") and webtls.covers(pem, "NODE-A")
    assert webtls.covers(pem, "[::1]")
    assert not webtls.covers(pem, "10.0.0.6") and not webtls.covers(pem, "node-b")


def test_a_program_that_trusts_it_accepts_it_for_a_named_address(tmp_path):
    webtls.write(tmp_path, ["127.0.0.1"])
    assert stat.S_IMODE((tmp_path / "tls.key").stat().st_mode) == 0o640
    assert stat.S_IMODE((tmp_path / "tls.crt").stat().st_mode) == 0o644
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(tmp_path / "tls.crt", tmp_path / "tls.key")
    client = ssl.create_default_context(cafile=str(tmp_path / "tls.crt"))
    # A handshake in memory, verified for the address.
    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    c = client.wrap_bio(to_client, to_server, server_hostname="127.0.0.1")
    s = server.wrap_bio(to_server, to_client, server_side=True)
    for _ in range(5):
        for side in (c, s):
            with contextlib.suppress(ssl.SSLWantReadError):
                side.do_handshake()
    assert c.getpeercert()["subjectAltName"] == (("IP Address", "127.0.0.1"),)


def test_renewing_keeps_who_may_read_the_files(tmp_path):
    webtls.write(tmp_path, ["a"])
    (tmp_path / "tls.key").chmod(0o600)
    old = webtls.fingerprint((tmp_path / "tls.crt").read_bytes())
    webtls.write(tmp_path, ["a", "192.0.2.4"])
    assert stat.S_IMODE((tmp_path / "tls.key").stat().st_mode) == 0o600
    assert webtls.fingerprint((tmp_path / "tls.crt").read_bytes()) != old
    assert not list(tmp_path.glob(".*part"))
