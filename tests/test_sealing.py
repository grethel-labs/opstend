"""Handing keys to another node: the hybrid format (ECDH P-256 + ML-KEM-768), the older
format that nodes of earlier versions still send and expect, and how the two meet.
"""

import base64
import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography import x509
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.testclient import TestClient

from opstend import secrets
from opstend.cluster import node as cluster_node
from opstend.cluster.enrollment import ClusterCA, make_csr, new_key
from opstend.secrets import CLASSIC, HYBRID, offer, open_sealed, seal_for
from wired import followed

pytestmark = pytest.mark.skipif(
    not secrets.hybrid_available(), reason="this cryptography build has no ML-KEM"
)

DATA = b"the cluster's data key, 32 bytes"


def receiver() -> tuple[ec.EllipticCurvePrivateKey, bytes]:
    key = new_key()
    pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return key, pem


def flip(text: str, at: int = 5) -> str:
    raw = bytearray(base64.b64decode(text))
    raw[at] ^= 1
    return base64.b64encode(bytes(raw)).decode()


def test_the_hybrid_format_opens_only_with_both_keys():
    key, pem = receiver()
    offered, kem = offer()
    assert offered["opens"] == [CLASSIC, HYBRID] and kem is not None
    sealed = seal_for(pem, DATA, offered)
    assert sealed["v"] == 2 and sealed["alg"] == HYBRID
    assert open_sealed(key, sealed, kem) == DATA
    with pytest.raises(ValueError, match="ML-KEM"):
        open_sealed(key, sealed)  # the EC key alone is not enough
    _, other_kem = offer()
    with pytest.raises(InvalidTag):
        open_sealed(key, sealed, other_kem)
    with pytest.raises(InvalidTag):
        open_sealed(new_key(), sealed, kem)


def test_a_changed_hybrid_value_is_refused():
    key, pem = receiver()
    offered, kem = offer()
    sealed = seal_for(pem, DATA, offered)
    other = seal_for(pem, DATA, offered)
    for changed in (
        {**sealed, "ct": flip(sealed["ct"])},
        {**sealed, "kem_ct": flip(sealed["kem_ct"])},
        {**sealed, "nonce": flip(sealed["nonce"], 0)},
        {**sealed, "epk": other["epk"]},  # parts of another sealed value
        {**sealed, "kem_ct": other["kem_ct"]},
    ):
        with pytest.raises((InvalidTag, ValueError)):
            open_sealed(key, changed, kem)
    with pytest.raises(ValueError, match="unknown format"):
        open_sealed(key, {**sealed, "v": 3}, kem)
    # Calling it format 1 does not open it either.
    with pytest.raises(InvalidTag):
        open_sealed(key, {k: v for k, v in sealed.items() if k not in ("v", "alg")}, kem)


# Made by OpsTend 1.0.0 (format 1) for the key below; a node must still open it.
FORMAT_1_KEY = ec.derive_private_key(
    int.from_bytes(b"opstend 1.0.0 format test vector"), ec.SECP256R1()
)
FORMAT_1 = {
    "epk": "-----BEGIN PUBLIC KEY-----\n"
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEIhxn5lDR69ma5XSOpw+kp4ymh9Yd\n"
    "sr37RDMOITiIj7k+CoZ3X7eQq+b+SyKY7OJbhfgXzERMAMAlkOlNoonq8w==\n"
    "-----END PUBLIC KEY-----\n",
    "nonce": "7h+Zin3Hq/esp8kB",
    "ct": "eTgELF/gei7r0X9tc6LcstCnqPN2N5kv5eoXJ7ZYFOhWTy5QLrK8dsoqshTxQxw+",
}


def test_the_format_of_earlier_versions_still_opens():
    assert open_sealed(FORMAT_1_KEY, FORMAT_1) == b"data key sealed by OpsTend 1.0.0"
    _, kem = offer()  # a new node that offered the hybrid format to an older one
    assert open_sealed(FORMAT_1_KEY, FORMAT_1, kem) == b"data key sealed by OpsTend 1.0.0"
    with pytest.raises(InvalidTag):
        open_sealed(FORMAT_1_KEY, {**FORMAT_1, "ct": flip(FORMAT_1["ct"])})


def test_mixed_versions_agree_on_a_format(monkeypatch):
    key, pem = receiver()
    # An older receiver offers nothing: it gets the format it knows.
    old = seal_for(pem, DATA)
    assert "v" not in old and set(old) == {"epk", "nonce", "ct"}
    assert open_sealed(key, old) == DATA
    # A receiver that can open only format 1 (no ML-KEM in its build).
    assert "v" not in seal_for(pem, DATA, {"opens": [CLASSIC]})
    # A key that cannot be read is not used.
    assert "v" not in seal_for(pem, DATA, {"opens": [CLASSIC, HYBRID], "mlkem768": "AAAA"})
    # A sender without ML-KEM falls back to format 1, which the new receiver opens.
    offered, kem = offer()
    monkeypatch.setattr(secrets, "hybrid_available", lambda: False)
    assert offer() == ({"opens": [CLASSIC]}, None)
    fallback = seal_for(pem, DATA, offered)
    assert "v" not in fallback and open_sealed(key, fallback, kem) == DATA


def test_the_join_answer_is_hybrid_only_for_a_node_that_offers_it(tmp_path):
    """Through the real join endpoint: a new node offers the hybrid format and gets it;
    a node of an earlier version sends no offer and gets format 1.
    """
    from opstend.cluster.consensus import Role as RaftRole
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True)
    me = rt.config.node.id
    rt.raft.voters, rt.raft.role, rt.raft.leader_id = [me], RaftRole.LEADER, me

    async def propose(command, timeout=5.0):
        return rt.store.apply(followed(command))

    rt.raft.propose = propose
    ca = ClusterCA.create("test")

    class Voter:
        def ca(self):
            return ca

    rt.identity = Voter()
    app = FastAPI()
    cluster_node.web_routes(app, rt)
    web = TestClient(app)

    def join(name: str, sealing: dict | None):
        secret = f"secret for {name}".encode()
        digest = sha256(secret).hexdigest()
        rt.store.put(
            "join_token",
            digest,
            {
                "secret": secret.hex(),
                "expires": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            },
        )
        key = new_key()
        csr = make_csr(key, f"node-{name}", ["192.0.2.9"])
        info = {"name": name, "address": "192.0.2.9"}
        if sealing is not None:
            info["sealing"] = sealing
        answer = web.post(
            "/api/cluster/join",
            json={
                "csr": csr.decode(),
                "token_hash": digest,
                "proof": ClusterCA.proof(secret, csr, info),
                "node": info,
            },
        )
        assert answer.status_code == 200, answer.text
        data = answer.json()
        x509.load_pem_x509_certificate(data["cert"].encode())
        return key, data["data_key"]

    offered, kem = offer()
    rt.store.set_meta("followed_addresses", json.dumps({"node-new": "192.0.2.77"}))
    key, sealed = join("new", offered)
    # Joined anew (removed, or replaced): where it was followed to before says nothing.
    assert rt.store.meta("followed_addresses") == "{}"
    assert sealed["v"] == 2
    assert open_sealed(key, sealed, kem) == rt.vault.key.key
    key, sealed = join("old", None)
    assert "v" not in sealed
    assert open_sealed(key, sealed) == rt.vault.key.key
    # Taking the offer out breaks the proof: it cannot be stripped on the way.
    secret = b"secret for stripped"
    digest = sha256(secret).hexdigest()
    rt.store.put(
        "join_token",
        digest,
        {"secret": secret.hex(), "expires": (datetime.now(UTC) + timedelta(minutes=5)).isoformat()},
    )
    csr = make_csr(new_key(), "node-stripped", [])
    said = {"name": "stripped", "sealing": offered}
    stripped = web.post(
        "/api/cluster/join",
        json={
            "csr": csr.decode(),
            "token_hash": digest,
            "proof": ClusterCA.proof(secret, csr, said),
            "node": {"name": "stripped"},
        },
    )
    assert stripped.status_code == 403
