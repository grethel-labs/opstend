"""Encrypted secrets in the replicated state.

Workload passwords, API keys for AI providers and similar values are stored as
AES-256-GCM ciphertext under kind ``secret``. The data key exists only on cluster
nodes that keep the cluster's data (``<data_dir>/cluster/data.key``, 0600). A joining
node receives it encrypted to its own key pair (ECDH P-256 + HKDF + AES-GCM), so a
party that relays the join exchange learns nothing.

The key can be replaced (see ``cluster.datakey``). Each ciphertext names its key, and
a node keeps older or announced keys beside the current one (``cluster/keys/``) for as
long as something still needs them.

Plain values never enter jobs, logs, the audit trail, Zorec context or API
responses; jobs refer to secrets by id.

When OpenBao fills the secrets slot (see `opstend.secretstore`), the secrets of
applications live there instead: their document here keeps only where they are
(``held``, ``path``). OpsTend's own secrets - among them the way into OpenBao - always
stay here, so nothing needed to reach OpenBao is only inside it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets as pysecrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from opstend.core.store import DATA_KEY_META
from opstend.i18n import tr

INFO = b"opstend data key v1"
HELD_OUTSIDE = "openbao"


def outside_path(secret_id: str, owner: str) -> str:
    """Where a secret of an application lives in OpenBao."""
    return f"apps/{owner.removeprefix('workload/')}/{secret_id}"


def sealed_here(store: Any) -> list[dict[str, Any]]:
    """The secrets sealed with the data key (not those held in OpenBao)."""
    return [d for d in store.list("secret") if "sealed" in d]


# Replicated meta: {"current": id, "next": id | null, "rotated_at": …, "by": …}.
# Absent until the key was replaced for the first time.
META = DATA_KEY_META
KEY_ID = re.compile(r"[0-9a-f]{16}")


def key_id(key: bytes) -> str:
    """A name for a key that tells nothing about it."""
    return hashlib.sha256(b"opstend data key id" + key).hexdigest()[:16]


class MissingKey(RuntimeError):
    """This node does not (yet) have the key a secret was sealed with."""


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _unb64(text: str) -> bytes:
    return base64.b64decode(text)


@dataclass
class DataKey:
    key: bytes

    @classmethod
    def generate(cls) -> DataKey:
        return cls(AESGCM.generate_key(bit_length=256))

    @classmethod
    def load_or_create(cls, path: Path) -> DataKey:
        if path.exists():
            return cls(path.read_bytes())
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        key = cls.generate()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(key.key)
        return key

    @property
    def id(self) -> str:
        return key_id(self.key)

    def save(self, path: Path) -> None:
        """Replace the file in one step: there is never half a key on disk."""
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        part = path.with_name(f".{path.name}.part")
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(self.key)
            fh.flush()
            os.fsync(fh.fileno())
        part.replace(path)

    def encrypt(self, value: str, context: str) -> dict[str, str]:
        nonce = pysecrets.token_bytes(12)
        ct = AESGCM(self.key).encrypt(nonce, value.encode(), context.encode())
        return {"nonce": _b64(nonce), "ct": _b64(ct), "kid": self.id}

    def decrypt(self, sealed: dict[str, str], context: str) -> str:
        return (
            AESGCM(self.key)
            .decrypt(_unb64(sealed["nonce"]), _unb64(sealed["ct"]), context.encode())
            .decode()
        )


# --- key transport for joining nodes ------------------------------------------------


def _derive(shared: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=INFO).derive(shared)


def seal_for(public_key_pem: bytes, data: bytes) -> dict[str, str]:
    """Encrypt `data` so only the holder of the matching private key can read it."""
    recipient = serialization.load_pem_public_key(public_key_pem)
    if not isinstance(recipient, ec.EllipticCurvePublicKey):
        raise ValueError("an EC public key is required")
    ephemeral = ec.generate_private_key(recipient.curve)
    key = _derive(ephemeral.exchange(ec.ECDH(), recipient))
    nonce = pysecrets.token_bytes(12)
    epk = ephemeral.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return {
        "epk": epk.decode(),
        "nonce": _b64(nonce),
        "ct": _b64(AESGCM(key).encrypt(nonce, data, INFO)),
    }


def open_sealed(private_key: ec.EllipticCurvePrivateKey, sealed: dict[str, str]) -> bytes:
    epk = serialization.load_pem_public_key(sealed["epk"].encode())
    if not isinstance(epk, ec.EllipticCurvePublicKey):
        raise ValueError("invalid sealed data")
    key = _derive(private_key.exchange(ec.ECDH(), epk))
    return AESGCM(key).decrypt(_unb64(sealed["nonce"]), _unb64(sealed["ct"]), INFO)


# --- the store ------------------------------------------------------------------------


class Vault:
    """Secrets by id. Values are encrypted with the data key and bound to their id.

    `main` is the file of the key in use (``data.key``); other keys live in ``keys/``
    beside it. Without it (the demo, tests) keys stay in memory.
    """

    def __init__(self, store: Any, key: DataKey, main: Path | None = None) -> None:
        self.store = store
        # Where the secrets of applications go instead, if anywhere: the runtime sets
        # this to a function giving OpenBao's client for an owner, or None.
        self.outside: Callable[[str], Any] | None = None
        self.reset(key, main)

    def reset(self, key: DataKey, main: Path | None = None) -> None:
        """Start over with exactly this key, and any further ones kept beside `main`."""
        self.main = main
        self._own = key
        self.ring: dict[str, DataKey] = {key.id: key}
        folder = self._folder
        if folder is not None and folder.is_dir():
            for path in folder.iterdir():
                if KEY_ID.fullmatch(path.name):
                    found = DataKey(path.read_bytes())
                    if found.id == path.name:
                        self.ring[found.id] = found

    @property
    def _folder(self) -> Path | None:
        return None if self.main is None else self.main.with_name("keys")

    def state(self) -> dict[str, Any]:
        return dict(json.loads(self.store.meta(META) or "{}"))

    @property
    def key(self) -> DataKey:
        """The key new secrets are sealed with: the cluster's current one, once this
        node has it.
        """
        return self.ring.get(str(self.state().get("current", "")), self._own)

    def add(self, key: DataKey) -> None:
        """Keep another key, on disk before it is used anywhere."""
        if self._folder is not None:
            key.save(self._folder / key.id)
        self.ring[key.id] = key

    def use(self, kid: str) -> None:
        """Make `kid` the key in `data.key`; the previous one stays beside it."""
        chosen = self.ring[kid]
        if chosen.id == self._own.id:
            return
        if self._folder is not None:
            self._own.save(self._folder / self._own.id)
        if self.main is not None:
            chosen.save(self.main)
        self._own = chosen
        if self._folder is not None:  # now in data.key; no second copy
            (self._folder / chosen.id).unlink(missing_ok=True)

    def forget(self, kid: str) -> None:
        """Drop a key nothing needs any more. Never the one in `data.key`."""
        if kid == self._own.id:
            return
        self.ring.pop(kid, None)
        if self._folder is not None:
            (self._folder / kid).unlink(missing_ok=True)

    def seal(self, secret_id: str, value: str, label: str, owner: str) -> dict[str, Any]:
        """Build the replicated document; the caller writes it through Raft. A secret of
        an application goes to OpenBao when it fills the secrets slot.
        """
        if not value:
            raise ValueError("empty secret")
        client = self.outside(owner) if self.outside else None
        if client is not None:
            path = outside_path(secret_id, owner)
            client.write(path, value)
            return {
                "id": secret_id,
                "label": label,
                "owner": owner,
                "updated_at": datetime.now(UTC).isoformat(),
                "held": HELD_OUTSIDE,
                "path": path,
            }
        return self.inside(secret_id, value, label, owner)

    def inside(self, secret_id: str, value: str, label: str, owner: str) -> dict[str, Any]:
        """Sealed with the data key, whatever fills the slot."""
        if not value:
            raise ValueError("empty secret")
        return {
            "id": secret_id,
            "label": label,
            "owner": owner,
            "updated_at": datetime.now(UTC).isoformat(),
            "sealed": self.key.encrypt(value, f"secret:{secret_id}"),
        }

    def open(self, secret_id: str, sealed: dict[str, str]) -> str:
        kid = sealed.get("kid")
        # What was sealed before keys had names is tried with every key.
        wanted = [self.ring[kid]] if kid in self.ring else ([] if kid else list(self.ring.values()))
        for key in wanted:
            try:
                return key.decrypt(sealed, f"secret:{secret_id}")
            except InvalidTag:
                continue
        raise MissingKey(
            tr("This node does not have the key for this secret. Try again in a moment.")
        )

    def reveal(self, secret_id: str) -> str:
        doc = self.store.get("secret", secret_id)
        if doc is None:
            raise KeyError(f"secret {secret_id} not found")
        if doc.get("held") == HELD_OUTSIDE:
            client = self.outside(doc["owner"]) if self.outside else None
            if client is None:
                raise MissingKey(
                    tr("This secret is in OpenBao, and OpsTend has no way into it right now.")
                )
            return str(client.read(doc["path"]))
        return self.open(secret_id, doc["sealed"])

    def check(self, secret_id: str) -> None:
        """Raise if the secret cannot be read now. A secret in OpenBao is asked about,
        not read: its value then goes straight to the node that needs it.
        """
        doc = self.store.get("secret", secret_id)
        if doc is None:
            raise KeyError(f"secret {secret_id} not found")
        if doc.get("held") != HELD_OUTSIDE:
            self.open(secret_id, doc["sealed"])
            return
        client = self.outside(doc["owner"]) if self.outside else None
        if client is None:
            raise MissingKey(
                tr("This secret is in OpenBao, and OpsTend has no way into it right now.")
            )
        if not client.exists(doc["path"]):
            raise MissingKey(tr("This secret is missing in OpenBao."))

    def describe(self) -> list[dict[str, Any]]:
        """Metadata only, never values."""
        return [{k: v for k, v in d.items() if k != "sealed"} for d in self.store.list("secret")]
