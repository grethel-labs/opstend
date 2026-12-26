"""Secrets by id: in OpenBao, or sealed in the replicated state as OpsTend's own access data.

**OpenBao holds the secrets of applications and services.** OpsTend keeps only its own
access data built in: what it needs to sign people in, reach and change hosts, notify, restore backups,
and open or restore OpenBao (`bootstrap`, `ACCESS_DATA`). So repairing or restoring
OpenBao never needs OpenBao, and there is one place for every other secret.

OpsTend's own access data is stored as AES-256-GCM ciphertext under kind ``secret``
(``sealed``). The data key exists only on cluster
nodes that keep the cluster's data (``<data_dir>/cluster/data.key``, 0600). A joining
node receives it encrypted to its own key pair, so a party that relays the join exchange
learns nothing. With a node that can open it, the encryption is hybrid: ECDH P-256 and
ML-KEM-768 both feed the key (see ``seal_for``), so a recording of the join stays closed
even to somebody who can later break elliptic curves.

The key can be replaced (see ``cluster.datakey``). Each ciphertext names its key, and
a node keeps older or announced keys beside the current one (``cluster/keys/``) for as
long as something still needs them.

Plain values never enter jobs, logs, the audit trail, Zorec context or API
responses; jobs refer to secrets by id.

Every other secret lives in OpenBao (see `opstend.secretstore`): its document here
keeps only where it is (``held``, ``path``). A fleet updated from a version that sealed
the secrets of applications here keeps them readable until the job that moves them into
OpenBao has run; nothing new goes there once OpenBao fills the slot.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import json
import logging
import os
import re
import secrets as pysecrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, mlkem
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from opstend.core.store import DATA_KEY_META
from opstend.i18n import said, tr

INFO = b"opstend data key v1"
HELD_OUTSIDE = "openbao"

log = logging.getLogger("opstend.secrets")

# OpsTend's own access data, by owner (exact, or a prefix ending in "/"), and what OpsTend
# needs it for while OpenBao is down. The secrets of the application that runs OpenBao
# belong here too (`secretstore.providers`). Everything else lives in OpenBao.
ACCESS_DATA: dict[str, str] = {
    "secrets": "open OpenBao",  # its AppRole, the unseal key shares
    "offsite": "restore OpenBao",  # storage outside the fleet with OpenBao's backups
    "backups": "restore backups",  # the passwords of backup repositories, OpenBao's among them
    "integration/": "reach hosts",  # Proxmox tokens
    "vpn/": "reach hosts",  # the VPN hub's key
    "network_source/": "reach hosts",  # routers and switches the network map reads
    "notifications": "notify",  # tokens, the key of approval links, Web Push
    "identity": "sign in",  # the sign-in provider's client secret
    "user/": "sign in",  # second factors
}


def access_purpose(owner: str) -> str | None:
    """What OpsTend needs this owner's secrets for while OpenBao is down, or None when
    they live in OpenBao.
    """
    for key, purpose in ACCESS_DATA.items():
        if owner == key or (key.endswith("/") and owner.startswith(key)):
            return purpose
    return None


def bootstrap(owner: str) -> bool:
    """Whether a secret of this owner is OpsTend's own access data."""
    return access_purpose(owner) is not None


def outside_path(secret_id: str, owner: str) -> str:
    """Where a secret lives in OpenBao: an application's under ``apps/<id>/`` (nodes read
    there, see `secretstore.automatic`), a service's under ``services/<owner>/``, which
    only OpsTend reads.
    """
    if owner.startswith("workload/"):
        return f"apps/{owner.removeprefix('workload/')}/{secret_id}"
    return f"services/{owner}/{secret_id}"


# Store kinds of what somebody typed for a job that waits for approval, sealed with the data
# key (`Vault.inside`) and dropped when the job ends.
SETTINGS_WAITING = "settings_waiting"
SIGN_IN_WAITING = "vault_setup"
WAITING_KINDS = (SETTINGS_WAITING, SIGN_IN_WAITING)


def sealed_here(store: Any) -> list[dict[str, Any]]:
    """The secrets sealed with the data key (not those held in OpenBao)."""
    return [d for d in store.list("secret") if "sealed" in d]


def keys_in_use(store: Any) -> set[str | None]:
    """The ids of the keys something in this copy of the data is sealed with, also what a
    waiting job keeps. None: sealed before keys had names."""
    waiting = [d for kind in WAITING_KINDS for d in store.list(kind)]
    return {d.get("sealed", {}).get("kid") for d in [*sealed_here(store), *waiting]}


# Replicated meta: {"current": id, "next": id | null, "rotated_at": …, "by": …}.
# Absent until the key was replaced for the first time.
META = DATA_KEY_META
KEY_ID = re.compile(r"[0-9a-f]{16}")


def key_id(key: bytes) -> str:
    """A name for a key that tells nothing about it."""
    return hashlib.sha256(b"opstend data key id" + key).hexdigest()[:16]


class MissingKey(RuntimeError):
    """This node does not (yet) have the key a secret was sealed with."""


class NotReady(MissingKey):
    """OpenBao, where the secret belongs, is not set up yet; the text says why."""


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
#
# Two formats. The receiver says which ones it can open (`offer`); the sender uses the
# best of those it can make itself, so nodes of different versions keep working together
# during a rolling update.
#
# * ``p256`` (format 1): ECDH P-256 with an ephemeral key, HKDF-SHA256, AES-256-GCM.
# * ``p256+mlkem768`` (format 2): the same ECDH share combined with ML-KEM-768
#   (FIPS 203). Both shared secrets go into one HKDF, as in X-Wing and in the TLS group
#   X25519MLKEM768: the key stays secret as long as either of the two holds.
#
# Format 1 is still made for receivers that do not offer format 2 (nodes of an earlier
# version, or a `cryptography` build without ML-KEM) and still opened for answers from
# such senders. It can be dropped once no supported version needs it.

CLASSIC = "p256"
HYBRID = "p256+mlkem768"
INFO_HYBRID = b"opstend sealed v2 p256+mlkem768"


def _derive(shared: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=INFO).derive(shared)


def _framed(*parts: bytes) -> bytes:
    """Each part with its length in front, so that no two inputs give the same bytes."""
    return b"".join(len(part).to_bytes(4, "big") + part for part in parts)


def _combine(
    kem_secret: bytes, ecdh_secret: bytes, kem_ct: bytes, epk: bytes, ec_pub: bytes, kem_pub: bytes
) -> bytes:
    """The hybrid key: HKDF-SHA256 over both shared secrets (ML-KEM first, as in X-Wing
    and X25519MLKEM768). The salt binds every public value of both exchanges - the
    ciphertext of ML-KEM, the ephemeral and the recipient's EC key, the recipient's
    ML-KEM key - so a sealed value cannot be moved to another recipient or mixed with
    parts of another one.
    """
    salt = hashlib.sha256(_framed(INFO_HYBRID, kem_ct, epk, ec_pub, kem_pub)).digest()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=INFO_HYBRID).derive(
        kem_secret + ecdh_secret
    )


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


@functools.cache
def hybrid_available() -> bool:
    """Whether this installation can use ML-KEM-768 (a `cryptography` built with it)."""
    try:
        mlkem.MLKEM768PrivateKey.generate()
    except (ImportError, UnsupportedAlgorithm):
        return False
    return True


def offer() -> tuple[dict[str, Any], mlkem.MLKEM768PrivateKey | None]:
    """What a node about to receive sealed data sends along: the formats it can open
    and, for the hybrid one, a fresh ML-KEM-768 public key. Returns the offer and the
    matching private key (None without ML-KEM), which the node keeps only in memory
    until it has opened the answer.
    """
    if not hybrid_available():
        return {"opens": [CLASSIC]}, None
    kem = mlkem.MLKEM768PrivateKey.generate()
    return {"opens": [CLASSIC, HYBRID], "mlkem768": _b64(kem.public_key().public_bytes_raw())}, kem


def _offered_kem(offered: Any) -> mlkem.MLKEM768PublicKey | None:
    """The receiver's ML-KEM key if it offers the hybrid format and this node can use it."""
    if not isinstance(offered, dict) or HYBRID not in (offered.get("opens") or []):
        return None
    if not hybrid_available():
        return None
    try:
        return mlkem.MLKEM768PublicKey.from_public_bytes(_unb64(str(offered.get("mlkem768"))))
    except ValueError:
        # A node that says it can open the format but sends no usable key: format 1.
        log.warning("the ML-KEM key offered for sealed data cannot be read; using format 1")
        return None


def seal_for(public_key_pem: bytes, data: bytes, offered: Any = None) -> dict[str, Any]:
    """Encrypt `data` so only the holder of the matching private key can read it.

    `offered` is what the receiver sent with `offer()`. If it can open the hybrid format,
    that is used; otherwise (nothing offered, an earlier version) format 1.
    """
    recipient = serialization.load_pem_public_key(public_key_pem)
    if not isinstance(recipient, ec.EllipticCurvePublicKey):
        raise ValueError("an EC public key is required")
    ephemeral = ec.generate_private_key(recipient.curve)
    ecdh_secret = ephemeral.exchange(ec.ECDH(), recipient)
    nonce = pysecrets.token_bytes(12)
    epk = ephemeral.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    kem_pub = _offered_kem(offered)
    if kem_pub is None:
        return {
            "epk": epk.decode(),
            "nonce": _b64(nonce),
            "ct": _b64(AESGCM(_derive(ecdh_secret)).encrypt(nonce, data, INFO)),
        }
    kem_secret, kem_ct = kem_pub.encapsulate()
    key = _combine(
        kem_secret,
        ecdh_secret,
        kem_ct,
        _point(ephemeral.public_key()),
        _point(recipient),
        kem_pub.public_bytes_raw(),
    )
    return {
        "v": 2,
        "alg": HYBRID,
        "epk": epk.decode(),
        "kem_ct": _b64(kem_ct),
        "nonce": _b64(nonce),
        "ct": _b64(AESGCM(key).encrypt(nonce, data, INFO_HYBRID)),
    }


def open_sealed(
    private_key: ec.EllipticCurvePrivateKey,
    sealed: dict[str, Any],
    kem_key: mlkem.MLKEM768PrivateKey | None = None,
) -> bytes:
    """Open what `seal_for` made. `kem_key` is the private key from `offer()`; it is
    needed for the hybrid format. A changed value fails (AES-GCM) instead of opening.
    """
    epk = serialization.load_pem_public_key(str(sealed["epk"]).encode())
    if not isinstance(epk, ec.EllipticCurvePublicKey):
        raise ValueError("invalid sealed data")
    ecdh_secret = private_key.exchange(ec.ECDH(), epk)
    nonce, ct = _unb64(sealed["nonce"]), _unb64(sealed["ct"])
    version = sealed.get("v", 1)
    if version == 1:
        # Format 1: from a node that predates format 2, or for a receiver without ML-KEM.
        return AESGCM(_derive(ecdh_secret)).decrypt(nonce, ct, INFO)
    if version != 2 or sealed.get("alg") != HYBRID:
        raise ValueError("unknown format of sealed data")
    if kem_key is None:
        raise ValueError("this needs the ML-KEM key that was offered for it")
    kem_ct = _unb64(sealed["kem_ct"])
    key = _combine(
        kem_key.decapsulate(kem_ct),
        ecdh_secret,
        kem_ct,
        _point(epk),
        _point(private_key.public_key()),
        kem_key.public_key().public_bytes_raw(),
    )
    return AESGCM(key).decrypt(nonce, ct, INFO_HYBRID)


# --- the store ------------------------------------------------------------------------


class Vault:
    """Secrets by id. Values are encrypted with the data key and bound to their id.

    `main` is the file of the key in use (``data.key``); other keys live in ``keys/``
    beside it. Without it (the demo, tests) keys stay in memory.
    """

    def __init__(self, store: Any, key: DataKey, main: Path | None = None) -> None:
        self.store = store
        # Where a secret goes: the runtime sets this to a function giving OpenBao's
        # client for an owner, None for OpsTend's own access data, or raising NotReady
        # while OpenBao is not set up yet. `reading=True` asks for a secret held there
        # already. Without it (tests) everything is sealed here.
        self.outside: Callable[..., Any] | None = None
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
        """Build the replicated document; the caller writes it through Raft. A secret goes
        to OpenBao unless it is OpsTend's own access data; while OpenBao is not set up yet
        this raises `NotReady`, which says why.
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
        """Sealed with the data key: OpsTend's own access data, and the way back of the
        job that moved the secrets of an updated fleet into OpenBao.
        """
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
            self._not_while_restored()
            client = self.outside(doc["owner"], reading=True) if self.outside else None
            if client is None:
                raise MissingKey(
                    tr("This secret is in OpenBao, and OpsTend has no way into it right now.")
                )
            try:
                return str(client.read(doc["path"]))
            except KeyError:
                raise
            except RuntimeError as exc:  # unreachable, sealed, refused
                raise MissingKey(
                    tr(
                        "This secret is in OpenBao, which cannot give it now: {reason}",
                        reason=said(exc),
                    )
                ) from exc
        return self.open(secret_id, doc["sealed"])

    def _not_while_restored(self) -> None:
        """Between a restore of OpenBao and the writing back of what is younger than its
        backup, a value there may be the old one: nothing takes it."""
        from opstend import secrets_carry

        if secrets_carry.pending(self.store):
            raise MissingKey(
                tr("OpenBao is being restored right now. Try again when that job has ended.")
            )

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
        self._not_while_restored()
        client = self.outside(doc["owner"], reading=True) if self.outside else None
        if client is None:
            raise MissingKey(
                tr("This secret is in OpenBao, and OpsTend has no way into it right now.")
            )
        if not client.exists(doc["path"]):
            raise MissingKey(tr("This secret is missing in OpenBao."))

    def discard(self, secret_id: str) -> None:
        """Delete a secret's value where it is held: in OpenBao every version of it; a
        value sealed here goes with its document, which the caller deletes through Raft
        once this returned. Raises when OpenBao cannot be reached, so the document stays
        and the caller tries again.
        """
        doc = self.store.get("secret", secret_id)
        if doc is None or doc.get("held") != HELD_OUTSIDE:
            return
        client = self.outside(doc["owner"]) if self.outside else None
        if client is None:
            raise MissingKey(
                tr("This secret is in OpenBao, and OpsTend has no way into it right now.")
            )
        client.delete(doc["path"])
        if doc.get("was"):  # moved from a sandbox: its earlier place (`workloads.refile`)
            client.delete(doc["was"])

    def describe(self) -> list[dict[str, Any]]:
        """Metadata only, never values."""
        return [{k: v for k, v in d.items() if k != "sealed"} for d in self.store.list("secret")]
