"""A second factor at sign-in: time-based one-time codes (RFC 6238) and recovery codes.

* The shared key is stored encrypted, like every other secret.
* A code works once: the time step it was used for is remembered, and no code of
  that step or an earlier one is accepted again.
* Recovery codes are shown once; only their scrypt hashes are kept.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
from urllib.parse import quote

import segno

PERIOD = 30
DIGITS = 6
DRIFT = 1  # steps before and after, for clocks that are a little off
RECOVERY_CODES = 10
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alikes


def new_key() -> str:
    """160 random bits, written as authenticator apps expect them."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def code_at(key: str, step: int) -> str:
    raw = base64.b32decode(key + "=" * (-len(key) % 8))
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 10**DIGITS:0{DIGITS}d}"


def matching_step(key: str, code: str, now: float, used_step: int = 0) -> int | None:
    """The time step `code` belongs to, if it is current and was not used before."""
    code = code.replace(" ", "")
    if len(code) != DIGITS or not code.isdigit():
        return None
    current = int(now // PERIOD)
    for step in range(current - DRIFT, current + DRIFT + 1):
        if step > used_step and hmac.compare_digest(code_at(key, step), code):
            return step
    return None


def uri(key: str, user: str, site: str) -> str:
    label = quote(f"OpsTend ({site}):{user}")
    return f"otpauth://totp/{label}?secret={key}&issuer=OpsTend&digits={DIGITS}&period={PERIOD}"


def qr_svg(text: str) -> str:
    """A QR code as an SVG data address; black on white, which every camera reads."""
    return str(segno.make(text, error="m").svg_data_uri(scale=5, border=3, light="#fff"))


def _normal(code: str) -> str:
    return "".join(c for c in code.lower() if c in ALPHABET)


def _hash(code: str, salt: bytes) -> str:
    return hashlib.scrypt(_normal(code).encode(), salt=salt, n=2**14, r=8, p=1).hex()


def new_recovery_codes() -> tuple[list[str], dict[str, object]]:
    """(the codes, shown once; what is stored)."""
    codes = [
        "-".join("".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(3))
        for _ in range(RECOVERY_CODES)
    ]
    salt = secrets.token_bytes(16)
    return codes, {"salt": salt.hex(), "hashes": [_hash(c, salt) for c in codes]}


def use_recovery_code(code: str, stored: dict[str, object]) -> dict[str, object] | None:
    """What remains after using `code`, or None if it is not one of them."""
    if len(_normal(code)) != 12:
        return None
    wanted = _hash(code, bytes.fromhex(str(stored["salt"])))
    hashes = [str(h) for h in stored.get("hashes", [])]  # type: ignore[attr-defined]
    for known in hashes:
        if hmac.compare_digest(known, wanted):
            return {**stored, "hashes": [h for h in hashes if h != known]}
    return None
