"""Encrypted copies of OpsTend's own state.

A **recovery kit** is a key pair. Its private half is the recovery code: shown once and
kept by the person, never by OpsTend. The cluster keeps only the public half, so it can
write new copies by itself that nobody can open without the code: not a node that holds
a copy, not somebody who steals one.

A copy holds the replicated state, the data key that opens the stored secrets and the
cluster's certificate authority: whoever opens it controls the fleet. That is why it is
only ever stored encrypted.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import secrets
from datetime import UTC, datetime
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

FORMAT = "opstend-state-1"
INFO = b"opstend state archive v1"
# Letters and digits that are hard to confuse (no I, L, O, U).
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
MAX_ARCHIVE = 256 * 1024 * 1024
DAMAGED = "the copy is damaged"
# Notes the running cluster keeps for itself, also about the copies: not decisions.
RUNNING_NOTES = frozenset(
    {
        "audit.large",
        "placement",
        "incidents",
        "notifications.sent",
        "zorec.selection",
        "disaster.latest",
    }
)
# What is read from the fleet again and again; it does not make a new copy necessary.
OBSERVED = frozenset(
    {
        "job_commands",  # which running commands to ask for; no part of a copy at all
        "guest",
        "host",
        "update",
        "client",
        "device",
        "network",
        "bridge",
        "firewall",
        "service",
        "finding",
        "app_update",
        "app_notes",
        "candidate",
        "tunnel",
    }
)


class ArchiveError(ValueError):
    """The copy or the code cannot be used; the text says why."""


def _public_hex(private: X25519PrivateKey) -> str:
    return private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def _check(raw: bytes) -> bytes:
    return hashlib.sha256(b"opstend recovery code" + raw).digest()[:3]


def _encode(data: bytes) -> str:
    number, bits = int.from_bytes(data, "big"), len(data) * 8
    length = (bits + 4) // 5
    return "".join(ALPHABET[(number >> (5 * i)) & 31] for i in reversed(range(length)))


def _decode(text: str, size: int) -> bytes:
    number = 0
    for char in text:
        number = number * 32 + ALPHABET.index(char)
    return number.to_bytes(size, "big")


def new_kit() -> tuple[str, str]:
    """(the recovery code, shown once; the public key the cluster keeps)."""
    raw = secrets.token_bytes(32)
    text = _encode(raw + _check(raw))
    code = "-".join(text[i : i + 4] for i in range(0, len(text), 4))
    return code, _public_hex(X25519PrivateKey.from_private_bytes(raw))


def _private_key(code: str) -> X25519PrivateKey:
    text = "".join(c for c in code.upper() if c.isalnum())
    text = text.translate(str.maketrans("ILO", "110"))  # what people type by mistake
    try:
        data = _decode(text, 35) if len(text) == 56 else b""
    except (ValueError, OverflowError):
        data = b""
    if not data or not secrets.compare_digest(_check(data[:32]), data[32:]):
        raise ArchiveError("this is not a recovery code, or a character is wrong")
    return X25519PrivateKey.from_private_bytes(data[:32])


def public_of(code: str) -> str:
    """The public key a recovery code belongs to (what the cluster keeps)."""
    return _public_hex(_private_key(code))


def _key(shared: bytes, header: bytes) -> bytes:
    salt = hashlib.sha256(header).digest()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=INFO).derive(shared)


def seal(payload: dict[str, Any], public_hex: str) -> bytes:
    """One line of readable facts, then the encrypted state."""
    recipient = X25519PublicKey.from_public_bytes(bytes.fromhex(public_hex))
    ephemeral = X25519PrivateKey.generate()
    nonce = secrets.token_bytes(12)
    facts = {
        "format": FORMAT,
        "cluster": payload["cluster"],
        "version": payload["version"],
        "created": payload["created"],
        "kit": public_hex,
        "ephemeral": _public_hex(ephemeral),
        "nonce": base64.b64encode(nonce).decode(),
    }
    header = json.dumps(facts, sort_keys=True).encode()
    body = gzip.compress(json.dumps(payload, separators=(",", ":")).encode(), mtime=0)
    key = _key(ephemeral.exchange(recipient), header)
    return header + b"\n" + AESGCM(key).encrypt(nonce, body, header)


def facts(blob: bytes) -> dict[str, Any]:
    """What a copy says about itself without the code."""
    if len(blob) > MAX_ARCHIVE:
        raise ArchiveError("the file is too large to be a copy of OpsTend's state")
    line = blob.split(b"\n", 1)[0]
    try:
        found = json.loads(line)
        if found["format"] != FORMAT:
            raise ArchiveError("this copy was written by a different version of OpsTend")
        return dict(found)
    except (ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, ArchiveError):
            raise
        raise ArchiveError("this is not a copy of OpsTend's state") from exc


def open_copy(blob: bytes, code: str) -> dict[str, Any]:
    described = facts(blob)
    private = _private_key(code)
    if _public_hex(private) != described["kit"]:
        raise ArchiveError("this recovery code belongs to another recovery kit than this copy")
    header, _, body = blob.partition(b"\n")
    try:
        ephemeral = X25519PublicKey.from_public_bytes(bytes.fromhex(described["ephemeral"]))
        key = _key(private.exchange(ephemeral), header)
        data = AESGCM(key).decrypt(base64.b64decode(described["nonce"]), body, header)
        payload = json.loads(gzip.decompress(data))
    except (InvalidTag, ValueError, KeyError, OSError) as exc:
        raise ArchiveError(DAMAGED) from exc
    return dict(payload)


def payload(
    dump: dict[str, Any],
    *,
    cluster: str,
    version: str,
    term: int,
    index: int,
    history: int = 0,
    voters: list[str],
    ca_certificate: bytes,
    ca_key: bytes,
    data_key: bytes,
    more_keys: list[bytes] | None = None,
    audit: dict[str, Any] | None = None,
    # OpsTend's authority for web certificates, where a person turned it on.
    web_ca_key: bytes | None = None,
) -> dict[str, Any]:
    return {
        "cluster": cluster,
        "version": version,
        "created": datetime.now(UTC).isoformat(),
        "term": term,
        "index": index,
        "history": history,
        "voters": voters,
        "state": dump,
        "ca_certificate": ca_certificate.decode(),
        "ca_key": ca_key.decode(),
        **({"web_ca_key": web_ca_key.decode()} if web_ca_key else {}),
        "data_key": base64.b64encode(data_key).decode(),
        "more_keys": [base64.b64encode(k).decode() for k in more_keys or []],
        "audit": audit or {},
    }


def fingerprint(dump: dict[str, Any]) -> str:
    """Changes when something changes that a person or the cluster decided; not when the
    fleet is merely read again.
    """
    docs = {k: v for k, v in dump["docs"].items() if k not in OBSERVED and k != "node"}
    nodes = {
        key: [doc.get(f) for f in ("name", "address", "site", "labels", "voter")]
        for key, doc in dump["docs"].get("node", {}).items()
    }
    meta = {k: v for k, v in dump["meta"].items() if k not in RUNNING_NOTES}
    text = json.dumps([docs, nodes, meta], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()
