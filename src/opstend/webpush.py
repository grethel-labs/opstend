"""Web Push: notifications in the browsers of people who asked for them.

Standards, without a library of their own: messages are encrypted for the browser as
RFC 8291 describes (ECDH on P-256, HKDF, `aes128gcm` from RFC 8188), and OpsTend
identifies itself to the browser's push service with VAPID (RFC 8292): a short JWT
signed with ES256 by a key pair of the cluster. The push service (Google, Mozilla,
Apple) sees only the encrypted message, never what it says.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF, HKDFExpand

from opstend.cluster import addresses

KIND = addresses.PUSH  # store: one per browser
VAPID_SECRET = "webpush-vapid"  # noqa: S105 - the id of a secret: the cluster's private key
RECORD_SIZE = 4096
TTL = 24 * 3600  # a message the browser does not fetch within a day is dropped


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def encrypt(
    plaintext: bytes,
    ua_public: bytes,
    auth_secret: bytes,
    *,
    sender: ec.EllipticCurvePrivateKey | None = None,
    salt: bytes | None = None,
) -> bytes:
    """The body of a push message (RFC 8291 section 3.4, one record)."""
    if len(plaintext) > RECORD_SIZE - 17 - 86:
        raise ValueError("message too long for one record")
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(16)
    receiver = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    as_public = _point(sender.public_key())
    shared = sender.exchange(ec.ECDH(), receiver)
    key_info = b"WebPush: info\x00" + ua_public + as_public
    ikm = _hkdf(auth_secret, shared, key_info, 32)
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()  # HKDF-Extract
    cek = HKDFExpand(hashes.SHA256(), 16, b"Content-Encoding: aes128gcm\x00").derive(prk)
    nonce = HKDFExpand(hashes.SHA256(), 12, b"Content-Encoding: nonce\x00").derive(prk)
    record = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    header = salt + struct.pack("!IB", RECORD_SIZE, len(as_public)) + as_public
    return header + record


def new_key() -> str:
    """A VAPID private key, as PEM text (kept as a secret of the cluster)."""
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


def _key(pem: str) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key(pem.encode(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ValueError("not an EC key")
    return key


def public_key(pem: str) -> str:
    """What browsers need to subscribe (`applicationServerKey`), base64url."""
    return b64(_point(_key(pem).public_key()))


def vapid(pem: str, endpoint: str, contact: str, now: float | None = None) -> str:
    """The `Authorization` header for one push service (RFC 8292 section 3)."""
    parts = urlsplit(endpoint)
    claims = {
        "aud": f"{parts.scheme}://{parts.netloc}",
        "exp": int((now or time.time()) + 12 * 3600),
        "sub": contact,
    }
    head = b64(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64(json.dumps(claims, separators=(",", ":")).encode())
    key = _key(pem)
    r, s = decode_dss_signature(key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())))
    token = f"{head}.{body}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return f"vapid t={token}, k={public_key(pem)}"


@dataclass(frozen=True)
class Subscription:
    endpoint: str
    p256dh: str
    auth: str
    user: str
    origin: str  # the app's own address, as the browser saw it: VAPID's contact

    @property
    def id(self) -> str:
        return hashlib.sha256(self.endpoint.encode()).hexdigest()[:32]

    @classmethod
    def of(cls, doc: dict[str, Any]) -> Subscription:
        return cls(doc["endpoint"], doc["p256dh"], doc["auth"], doc["user"], doc["origin"])


class Gone(Exception):
    """The browser unsubscribed or the subscription expired; forget it."""


async def send(
    sub: Subscription,
    message: dict[str, Any],
    pem: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Send one message (`title`, `body`, `url`, `urgent`); raises Gone or RuntimeError."""
    payload = json.dumps(
        {"title": message["title"][:120], "body": message["body"][:600], "url": message["url"]},
        ensure_ascii=False,
    ).encode()
    body = encrypt(payload, unb64(sub.p256dh), unb64(sub.auth))
    headers = {
        "authorization": vapid(pem, sub.endpoint, sub.origin),
        "content-encoding": "aes128gcm",
        "content-type": "application/octet-stream",
        "ttl": str(TTL),
        "urgency": "high" if message.get("urgent") else "normal",
    }
    try:
        async with httpx.AsyncClient(timeout=15, transport=transport) as client:
            response = await client.post(sub.endpoint, content=body, headers=headers)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"push service not reachable ({type(exc).__name__})") from exc
    if response.status_code in (404, 410):
        raise Gone(sub.endpoint)
    if response.status_code >= 300:
        raise RuntimeError(f"push service answered {response.status_code}")
