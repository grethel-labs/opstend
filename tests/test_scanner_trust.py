"""The scanner's own trust: approved by digest, signed by upstream, never taken on
Trivy's word (opstend.security.scanner_trust)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from opstend.core.models import Severity
from opstend.security import images
from opstend.security import scanner_trust as trust

NEW = trust.load_policy(operator=Path("/nonexistent"))
ENTRY = NEW.approved[-1]


class Upstream:
    """Stands for Sigstore's verifier: accepts the shipped bundles for the real identity
    (the signature maths is Sigstore's; here it is the policy around it that is tested)."""

    def __init__(self, identity: str | None = None) -> None:
        self.identity = identity or trust.identity(ENTRY.version)

    def verify_dsse(self, bundle, policy):
        assert policy._identity == self.identity
        assert policy._issuer._value == trust.ISSUER
        envelope = json.loads(bundle.to_json())["dsseEnvelope"]
        return envelope["payloadType"], base64.b64decode(envelope["payload"])


def test_the_pin_is_an_approved_platform_manifest_with_a_shipped_proof():
    status = trust.assess(images.TRIVY, policy=NEW, verifier=Upstream())
    assert (status.state, status.version, status.architecture) == ("verified", "0.77.0", "amd64")
    assert status.identity.endswith("reusable-release.yaml@refs/tags/v0.77.0")
    assert trust.pinned(images.TRIVY) == ENTRY.platforms["amd64"]
    assert set(ENTRY.platforms) == {"amd64", "arm64", "ppc64le", "s390x"}


def test_an_unknown_digest_is_refused():
    status = trust.assess("docker.io/aquasec/trivy@sha256:" + "0" * 64, policy=NEW)
    assert status.state == "unapproved" and not status.usable
    assert trust.assess("docker.io/aquasec/trivy:latest", policy=NEW).state == "unapproved"


def test_a_revoked_digest_is_refused_even_with_a_valid_proof():
    pol = trust.Policy(NEW.approved, {ENTRY.platforms["amd64"]: "upstream incident"})
    status = trust.assess(images.TRIVY, policy=pol, verifier=Upstream())
    assert status.state == "revoked" and status.reason == "upstream incident"
    by_index = trust.Policy(NEW.approved, {ENTRY.index: "index withdrawn"})
    assert trust.assess(images.TRIVY, policy=by_index, verifier=Upstream()).state == "revoked"
    finding = trust.findings_for(status, {"linux:a": ENTRY.platforms["amd64"]})[0]
    assert finding.severity == Severity.HIGH and "linux:a" in finding.detail


def test_the_operator_can_revoke_without_a_release(tmp_path):
    mine = tmp_path / "scanner-policy.json"
    mine.write_text(json.dumps({"revoked": {ENTRY.platforms["amd64"]: "lab"}, "x": 1}))
    assert trust.load_policy(operator=mine).revoked[ENTRY.platforms["amd64"]] == "lab"
    mine.write_text("not json")
    assert trust.load_policy(operator=mine).revoked == {}


def test_a_signature_by_another_identity_is_not_a_proof():
    status = trust.assess(images.TRIVY, policy=NEW, verifier=Upstream("https://example.org/x"))
    assert status.state == "unverified"


def test_an_index_that_is_not_the_approved_one_is_not_a_proof():
    raw, bundles = trust.shipped(ENTRY.index)
    other = json.loads(raw)
    other["manifests"][0]["digest"] = "sha256:" + "1" * 64
    status = trust.assess(
        images.TRIVY,
        policy=NEW,
        verifier=Upstream(),
        evidence=(json.dumps(other).encode(), bundles),
    )
    assert status.state == "unverified" and "approved digest" in status.reason


def test_a_statement_about_another_digest_is_not_a_proof():
    raw, bundles = trust.shipped(ENTRY.index)
    wrong = trust.Approved(ENTRY.version, ENTRY.index, ENTRY.platforms)

    class Other(Upstream):
        def verify_dsse(self, bundle, policy):
            kind, payload = super().verify_dsse(bundle, policy)
            statement = json.loads(payload)
            statement["subject"][0]["digest"]["sha256"] = "2" * 64
            return kind, json.dumps(statement).encode()

    with pytest.raises(trust.ProofError, match="another digest"):
        trust.prove(wrong, raw, bundles, Other())
    with pytest.raises(trust.ProofError):
        trust.prove(wrong, raw, [], Upstream())


def test_a_proof_that_cannot_be_checked_is_stale_for_a_while_then_unverified():
    class Offline:
        def verify_dsse(self, *_):
            raise OSError("no route to the trust root")

    now = datetime.now(UTC)
    before = {"digest": ENTRY.platforms["amd64"], "checked": (now - timedelta(days=3)).isoformat()}
    stale = trust.assess(images.TRIVY, policy=NEW, verifier=Offline(), before=before, now=now)
    # a failure inside the verifier is a failed proof; a failure to even get one is stale
    assert stale.state == "unverified"

    def broken():
        raise OSError("no trust root")

    import opstend.security.scanner_trust as module

    module._verifier, saved = broken, module._verifier
    try:
        stale = trust.assess(images.TRIVY, policy=NEW, before=before, now=now)
        assert stale.state == "stale" and stale.usable and stale.checked == before["checked"]
        old = {**before, "checked": (now - timedelta(days=30)).isoformat()}
        assert trust.assess(images.TRIVY, policy=NEW, before=old, now=now).state == "unverified"
        assert trust.assess(images.TRIVY, policy=NEW, now=now).state == "unverified"
    finally:
        module._verifier = saved
    assert trust.findings_for(stale)[0].severity == Severity.LOW


def test_a_node_with_another_scanner_is_a_finding():
    status = trust.assess(images.TRIVY, policy=NEW, verifier=Upstream())
    assert trust.mismatches(status, {"a": status.digest}) == []
    found = trust.mismatches(status, {"a": status.digest, "b": "sha256:" + "3" * 64})
    assert len(found) == 1 and "b (" in found[0].detail and "a (" not in found[0].detail


def test_the_signed_index_leads_to_the_inventory_by_digests_only():
    raw, _ = trust.shipped(ENTRY.index)
    assert "sha256:" + hashlib.sha256(raw).hexdigest() == ENTRY.index
    spdx = {
        "predicate": {
            "packages": [
                {"name": "musl", "versionInfo": "1.2.5-r9",
                 "externalRefs": [{"referenceType": "purl", "referenceLocator": "pkg:apk/alpine/musl@1.2.5-r9"}]},
                {"name": "x", "externalRefs": []},
            ]
        }
    }  # fmt: skip
    items = trust.packages(spdx)
    assert items == [
        {"purl": "pkg:apk/alpine/musl@1.2.5-r9", "name": "musl", "version": "1.2.5-r9"}
    ]
    bom = trust.cyclonedx(ENTRY, items)
    assert bom["bomFormat"] == "CycloneDX" and bom["components"][0]["purl"] == items[0]["purl"]


def test_a_candidate_needs_a_version_and_digest():
    with pytest.raises(trust.ProofError):
        asyncio.run(trust.candidate("latest", "sha256:" + "0" * 64))
    with pytest.raises(trust.ProofError):
        asyncio.run(trust.candidate("0.77.0", "nothing"))


async def test_a_revoked_scanner_runs_nothing_not_even_the_image_checks(monkeypatch, tmp_path):
    """The gate comes before every use of the scanner (checks of secrets and configuration
    included), and what was known stays unknown, not clean."""
    from opstend.security import fleet, images

    ran: list[str] = []

    async def spy(*a, **k):
        ran.append("check_images")
        raise AssertionError("the scanner must not run")

    monkeypatch.setattr(images, "check_images", spy)
    pol = trust.Policy(NEW.approved, {ENTRY.platforms["amd64"]: "revoked in the test"})
    monkeypatch.setattr(trust, "load_policy", lambda *a, **k: pol)

    class Rt:
        pass

    from opstend.adapters.linux import Linux
    from opstend.config import Config
    from opstend.runtime import Runtime
    from test_vulnerability_data import Machine

    runtime = Runtime(Config(), demo=True, demo_delay=0.0)
    runtime.demo = False
    runtime.machines = {"linux:pi": Linux("linux:pi", "10.0.0.9", Machine())}
    for kind in ("workload", "host"):
        for doc in runtime.store.list(kind):
            runtime.store.delete(kind, doc["id"])
    runtime.store.put("workload", "blog", {"id": "blog", "name": "Blog", "state": "running",
        "host_id": "linux:pi", "services": [{"name": "web", "image": "docker.io/library/ghost:5", "ports": []}]})  # fmt: skip
    done = await fleet.collect(runtime, object(), only=None)  # type: ignore[arg-type]
    assert not ran
    assert ("workload/blog", "vulnerability") in done.unknown
    assert ("workload/blog", "configuration") in done.unknown
    assert any(f.target == "scanner/trivy" and "revoked" in f.title for f in done.findings)
