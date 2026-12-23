"""Passwords an application is given only as a hash (`hash` on a setting).

Software that compares a password can often keep a hash of it instead: Vaultwarden takes
an Argon2 PHC string as its ADMIN_TOKEN. A person still types the password; OpsTend keeps
it sealed like every secret and makes the hash when it hands the secret to the host, so
neither the container's environment nor the host's secret store holds the password.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.workloads.models import Workload

# The numbers Bitwarden uses for itself, which Vaultwarden's own `hash` command offers first.
ITERATIONS, LANES, MEMORY_KIB, LENGTH = 3, 4, 64 * 1024, 32
PREFIX = "$argon2"  # a value that is a hash already is passed on as it is


def variables(w: Workload) -> frozenset[str]:
    """The secret variables of the application that carry a hash."""
    out: set[str] = set()
    for s in (w.definition or {}).get("settings") or []:
        if s.get("hash"):
            out |= {t["env"] for t in [s, *(s.get("also") or [])] if t.get("env")}
    return frozenset(out)


def argon2id(value: str, secret_id: str) -> str:
    """The PHC string of a password. The salt comes from the id of the stored secret, which
    has a random part of its own: each installation and each new password has another
    one, and the same secret gives the same hash each time it is handed over."""
    if value.startswith(PREFIX):
        return value
    salt = hashlib.sha256(b"opstend argon2id salt\0" + secret_id.encode()).digest()[:16]
    try:
        kdf = Argon2id(
            salt=salt, length=LENGTH, iterations=ITERATIONS, lanes=LANES, memory_cost=MEMORY_KIB
        )
        return kdf.derive_phc_encoded(value.encode())
    except UnsupportedAlgorithm:
        raise RuntimeError(
            tr(
                "This application takes its password only as an Argon2 hash, and OpenSSL on "
                "the leading node cannot make one (it needs version 3.2 or newer)."
            )
        ) from None
