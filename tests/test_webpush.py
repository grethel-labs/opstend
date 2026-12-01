"""Web Push against the examples of its RFCs, and a message decrypted as a browser would."""

import base64
import json

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from opstend import webpush
from opstend.webpush import b64, unb64


def private(d: str) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(unb64(d), "big"), ec.SECP256R1())


def test_the_example_of_rfc_8291_comes_out_byte_for_byte():
    body = webpush.encrypt(
        b"When I grow up, I want to be a watermelon",
        unb64(
            "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
        ),
        unb64("BTBZMqHH6r4Tts7J_aSIgg"),
        sender=private("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"),
        salt=unb64("DGv6ra1nlYgDCS1FRnbzlw"),
    )
    assert b64(body) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
        "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
        "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )


class Browser:
    """The receiving side of RFC 8291, written from the RFC, not from the sender."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.auth = b"0123456789abcdef"
        self.public = self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )

    def decrypt(self, body: bytes) -> bytes:
        salt, rs, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
        assert rs == 4096
        as_public, record = body[21 : 21 + idlen], body[21 + idlen :]
        sender = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public)
        shared = self.key.exchange(ec.ECDH(), sender)
        info = b"WebPush: info\x00" + self.public + as_public
        ikm = HKDF(hashes.SHA256(), 32, self.auth, info).derive(shared)
        cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(ikm)
        nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(ikm)
        plain = AESGCM(cek).decrypt(nonce, record, None)
        assert plain.endswith(b"\x02")
        return plain[:-1]


def verify_vapid(header: str, endpoint: str) -> dict:
    """RFC 8292: `vapid t=<jwt>, k=<key>`; the JWT is ES256 by that key, for that origin."""
    fields = dict(p.strip().split("=", 1) for p in header.removeprefix("vapid ").split(","))
    head, claims, signature = fields["t"].split(".")
    assert json.loads(unb64(head)) == {"typ": "JWT", "alg": "ES256"}
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(fields["k"]))
    raw = unb64(signature)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    body = json.loads(unb64(claims))
    assert body["aud"] == "https://push.example.net"
    return body


async def test_a_message_reaches_the_browser_readable_only_by_it():
    browser, pem = Browser(), webpush.new_key()
    seen = {}

    def push_service(request: httpx.Request) -> httpx.Response:
        seen["headers"], seen["body"] = request.headers, request.content
        return httpx.Response(201)

    sub = webpush.Subscription(
        "https://push.example.net/push/abc", b64(browser.public), b64(browser.auth), "ada",
        "https://opstend.home.example",
    )  # fmt: skip
    message = {"title": "Restart Kuma?", "body": "It stopped.", "url": "https://x/#/jobs/1"}
    await webpush.send(sub, message, pem, transport=httpx.MockTransport(push_service))
    assert seen["headers"]["content-encoding"] == "aes128gcm"
    assert int(seen["headers"]["ttl"]) > 0
    claims = verify_vapid(seen["headers"]["authorization"], sub.endpoint)
    assert claims["sub"] == "https://opstend.home.example" and claims["exp"] > 0
    assert json.loads(browser.decrypt(seen["body"])) == {**message}
    assert b"Kuma" not in seen["body"]  # the push service cannot read it


async def test_a_browser_that_unsubscribed_is_forgotten():
    browser, pem = Browser(), webpush.new_key()
    sub = webpush.Subscription(
        "https://push.example.net/x", b64(browser.public), b64(browser.auth), "ada", "https://a"
    )
    gone = httpx.MockTransport(lambda r: httpx.Response(410))
    with pytest.raises(webpush.Gone):
        await webpush.send(sub, {"title": "t", "body": "b", "url": "/"}, pem, transport=gone)


def test_the_public_key_is_what_browsers_take():
    key = webpush.public_key(webpush.new_key())
    assert len(unb64(key)) == 65 and unb64(key)[0] == 4
    assert "=" not in key and base64.urlsafe_b64decode(key + "=")
