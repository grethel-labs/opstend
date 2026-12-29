"""Security coverage of the OpsTend versions the nodes run (opstend.security.release)."""

from __future__ import annotations

import asyncio
import hashlib
import json

import httpx
import pytest

from opstend.security import advisories, fleet, release
from opstend.updates import selfupdate
from test_vulnerability_data import KEY, FakeAdvisories, connect, open_findings, rt, service  # noqa: F401  (fixtures)


def sbom(name="openssl", version="3.0.11-1~deb12u2"):
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "components": [
            {"type": "library", "name": name, "version": version,
             "purl": f"pkg:deb/debian/{name}@{version}?distro=debian-12"},
        ],
    }  # fmt: skip


def release_files(version, python=None, web=None, tamper=None):
    files = {
        f"opstend-{version}-python.cdx.json": json.dumps(python or sbom()).encode(),
        f"opstend-{version}-web.cdx.json": json.dumps(web or sbom("zlib", "1.2.13")).encode(),
    }
    sums = "".join(f"{hashlib.sha256(v).hexdigest()}  {k}\n" for k, v in files.items())
    if tamper:
        files[tamper] = b"{}"
    files["SHA256SUMS"] = sums.encode()
    files["SHA256SUMS.sigstore.json"] = b"bundle"
    return files


def getter(by_version, calls=None):
    def get(url, limit):
        version = url.split("/download/v")[1].split("/")[0]
        if calls is not None:
            calls.append(url)
        files = by_version.get(version)
        if files is None:
            raise httpx.HTTPStatusError("404", request=None, response=None)  # type: ignore[arg-type]
        return files[url.rsplit("/", 1)[1]]

    return get


@pytest.fixture(autouse=True)
def _signed(monkeypatch):
    release._CACHE.clear()
    monkeypatch.setattr(selfupdate, "verify_signature", lambda data, bundle: None)


def client(fake):
    return advisories.Client("https://advisories.example", KEY, transport=httpx.MockTransport(fake))


NODES = [
    {"id": "n1", "name": "alpha", "version": "1.2.0", "state": "ready"},
    {"id": "n2", "name": "beta", "version": "1.1.0", "state": "ready"},
    {"id": "n3", "name": "gamma", "version": "1.2.0", "state": "ready"},
    {"id": "n4", "name": "old", "version": "0.9.0", "state": "left"},
    {"id": "n5", "name": "unknown", "version": "", "state": "ready"},
]


def test_mixed_versions_are_listed_with_their_nodes():
    assert release.versions(NODES) == {"1.1.0": ["beta"], "1.2.0": ["alpha", "gamma"]}


def test_findings_name_the_nodes_and_follow_the_data_without_a_new_release():
    fake = FakeAdvisories()
    fake.flawed = {}
    files = {"1.2.0": release_files("1.2.0"), "1.1.0": release_files("1.1.0")}
    result = asyncio.run(release.check(NODES, client(fake), get=getter(files)))
    assert [(r.version, r.evidence) for r in result.rows] == [
        ("1.1.0", "verified"), ("1.2.0", "verified")
    ]  # fmt: skip
    assert result.scanned == {"opstend/1.1.0", "opstend/1.2.0"}
    # No advisory yet: nothing found. The data changes; the release does not.
    assert not [f for f in result.findings if f.target == "opstend/1.2.0"]
    fake.flawed = {"openssl": ["CVE-2026-1000"]}
    result = asyncio.run(release.check(NODES, client(fake), get=getter(files)))
    hit = [f for f in result.findings if f.target == "opstend/1.2.0" and f.cve]
    assert hit and "alpha, gamma" in hit[0].detail
    assert any("beta" in f.detail for f in result.findings if f.target == "opstend/1.1.0" and f.cve)


def test_a_rolled_back_node_is_looked_at_by_the_version_it_runs():
    files = {"1.1.0": release_files("1.1.0")}
    nodes = [{"id": "n2", "name": "beta", "version": "1.1.0", "state": "ready"}]
    result = asyncio.run(release.check(nodes, client(FakeAdvisories()), get=getter(files)))
    assert [r.version for r in result.rows] == ["1.1.0"]


def test_missing_evidence_is_a_gap_not_clean():
    result = asyncio.run(
        release.check(
            NODES, client(FakeAdvisories()), get=getter({"1.2.0": release_files("1.2.0")})
        )
    )
    rows = {r.version: r for r in result.rows}
    assert rows["1.1.0"].evidence == "missing" and rows["1.1.0"].reason
    assert result.unknown == {"opstend/1.1.0"}
    gap = next(f for f in result.findings if f.target == "opstend/1.1.0")
    assert gap.id.startswith("gap-") and "beta" in gap.detail


def test_an_sbom_that_is_not_in_the_signed_manifest_is_refused():
    files = {"1.2.0": release_files("1.2.0", tamper="opstend-1.2.0-web.cdx.json")}
    result = asyncio.run(release.check(NODES[:1], client(FakeAdvisories()), get=getter(files)))
    assert result.rows[0].evidence == "missing" and "signed manifest" in result.rows[0].reason


def test_an_unsigned_manifest_is_refused(monkeypatch):
    def refuse(data, bundle):
        raise selfupdate.UpdateError("no valid signature")

    monkeypatch.setattr(selfupdate, "verify_signature", refuse)
    result = asyncio.run(
        release.check(
            NODES[:1], client(FakeAdvisories()), get=getter({"1.2.0": release_files("1.2.0")})
        )
    )
    assert result.rows[0].evidence == "missing" and "no valid signature" in result.rows[0].reason


def test_installed_packages_that_differ_from_the_release_are_mismatched_evidence():
    files = {"1.2.0": release_files("1.2.0")}
    own = {"n1": ("1.2.0", {"openssl": "3.0.99"})}
    result = asyncio.run(
        release.check(NODES[:1], client(FakeAdvisories()), inventories=own, get=getter(files))
    )
    assert (
        result.rows[0].evidence == "mismatched" and "openssl 3.0.99" in result.rows[0].mismatched[0]
    )
    other = asyncio.run(
        release.check(
            NODES[:1],
            client(FakeAdvisories()),
            inventories={"n1": ("1.1.0", {"openssl": "9"})},
            get=getter(files),
        )
    )
    assert other.rows[0].evidence == "verified"


def test_a_failing_service_ends_the_pass_and_evidence_is_read_once_per_version():
    fake = FakeAdvisories()
    fake.down = True
    calls: list[str] = []
    files = {"1.2.0": release_files("1.2.0")}
    with pytest.raises(advisories.Unavailable):
        asyncio.run(release.check(NODES[:1], client(fake), get=getter(files, calls)))
    fake.down = False
    asyncio.run(release.check(NODES[:1], client(fake), get=getter(files, calls)))
    assert len([c for c in calls if c.endswith("SHA256SUMS")]) == 1


def test_security_services_show_their_digests_and_whether_they_were_scanned():
    class Adapter:
        def __init__(self, provides):
            self.provides = provides

    digest = "docker.io/openbao/openbao@sha256:" + "a" * 64
    workloads = [
        {"id": "openbao", "name": "OpenBao", "adapter": "openbao", "host_id": "h1",
         "pins": {"bao": digest}, "services": [{"name": "bao", "image": "docker.io/openbao/openbao:2"}]},
        {"id": "advisories", "name": "Advisories", "adapter": "adv", "host_id": "h2",
         "services": [{"name": "api", "image": "ghcr.io/grethel-labs/advisories:0.2"}]},
        {"id": "blog", "adapter": "blog", "services": [{"name": "w", "image": "x"}]},
    ]  # fmt: skip
    adapters = {
        "openbao": Adapter(["secrets"]),
        "adv": Adapter(["vulnerability-data"]),
        "blog": Adapter([]),
    }
    rows = release.services(
        workloads, adapters, {"h1": "alpha", "h2": "beta"}, {"workload/advisories"}
    )
    assert [r["workload"] for r in rows] == ["openbao", "advisories"]
    assert rows[0]["images"][0] == {"service": "bao", "image": digest, "pinned": True}
    assert rows[0]["node"] == "alpha" and rows[0]["scanned"] is True
    assert rows[1]["scanned"] is False and rows[1]["images"][0]["pinned"] is False


async def test_a_scan_files_findings_on_the_running_version_and_shows_the_coverage(
    request, monkeypatch
):
    runtime, fake = request.getfixturevalue("rt"), request.getfixturevalue("service")
    versions = {n["version"] for n in runtime.store.list("node") if n.get("version")}
    assert versions, "the runtime has nodes with versions"
    monkeypatch.setattr(release, "verified_sboms", lambda v, get: [sbom(), sbom("zlib", "1.2.13")])
    await connect(runtime)
    done = await fleet.run(runtime)
    mine = [f for f in open_findings(runtime) if f.target.startswith("opstend/")]
    assert mine and {f.target for f in mine} <= {f"opstend/{v}" for v in versions}
    shown = fleet.shown(runtime.store)
    assert {v["version"] for v in shown["release"]["versions"]} == versions
    assert all(v["evidence"] == "verified" for v in shown["release"]["versions"])
    assert "services" in shown["release"] and done["release"] == shown["release"]
    # The service goes away: what was found stays, and the page says nothing is decided.
    fake.down = True
    await fleet.run(runtime)
    assert [f for f in open_findings(runtime) if f.target.startswith("opstend/")]
