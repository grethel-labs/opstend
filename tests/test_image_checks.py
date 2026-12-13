"""Secrets embedded in images are found and reported without their values (#231)."""

import json

import pytest

from opstend import agent
from opstend.adapters.runner import Result
from opstend.security import fleet, imagechecks, images, isolated
from test_vulnerability_data import APP, rt  # noqa: F401

ID = "7" * 64
# Synthetic values: shaped like credentials, valid for nothing.
TOKEN = "ghp_" + "ZYXWVUTSRQPONMLKJIHGFEDCBA9876543210"
AWS = "AKIA" + "IOSFODNN7EXAMPLE"
STRIPE = "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc"
LONG_NAME = "x" * 40 + "/" + AWS + "-" + "y" * 40


def trivy_report():
    """The shape of Trivy 0.76's JSON for `image --input` with secret and misconfig
    scanners, as seen on a lab host: values masked in Match and Code, but in clear in
    `Layer.CreatedBy`, the history and the environment of the image configuration."""
    masked = "token = " + "*" * 40
    return {
        "ArtifactID": f"sha256:{ID}",
        "Metadata": {
            "ImageID": f"sha256:{ID}",
            "ImageConfig": {
                "config": {"Env": [f"GITHUB_TOKEN={TOKEN}"], "Labels": {"n": STRIPE}},
                "history": [{"created_by": f"ENV GITHUB_TOKEN={TOKEN}"}],
            },
        },
        "Results": [
            {"Target": f"/scan/{ID}.tar (alpine 3.20)", "Class": "os-pkgs", "Packages": []},
            {
                "Target": "/app/.env",
                "Class": "secret",
                "Secrets": [
                    {
                        "RuleID": "aws-access-key-id",
                        "Category": "AWS",
                        "Severity": "CRITICAL",
                        "Title": "AWS Access Key ID",
                        "StartLine": 1,
                        "Code": {"Lines": [{"Number": 1, "Content": f"id={AWS}", "IsCause": True}]},
                        "Match": f"AWS_ACCESS_KEY_ID={AWS}",
                        "Layer": {"CreatedBy": f"printf 'AWS_ACCESS_KEY_ID={AWS}'"},
                    }
                ],
            },
            {
                "Target": f"/srv/{LONG_NAME}",
                "Class": "secret",
                "Secrets": [
                    {
                        "RuleID": "github-pat",
                        "Severity": "CRITICAL",
                        "Match": masked,
                        "Title": "GitHub Personal Access Token",
                    }
                ],
            },
            {
                "Target": f"/scan/{ID}.tar",
                "Class": "secret",
                "Secrets": [
                    {
                        "RuleID": "github-pat",
                        "Category": "GitHub",
                        "Severity": "CRITICAL",
                        "Title": "GitHub Personal Access Token",
                        "StartLine": 67,
                        "Code": {"Lines": [{"Content": f"GITHUB_TOKEN={TOKEN}", "IsCause": True}]},
                        "Match": f"  GITHUB_TOKEN={TOKEN}",
                    }
                ],
            },
            {
                "Target": f"/scan/{ID}.tar",
                "Class": "config",
                "Misconfigurations": [
                    {
                        "ID": "DS-0031",
                        "Title": "Secrets passed via build-args or envs",
                        "Message": f'Possible exposure of secret env "GITHUB_TOKEN={TOKEN}"',
                        "Resolution": "Do not pass secrets in ENV",
                        "Severity": "CRITICAL",
                        "Status": "FAIL",
                        "CauseMetadata": {
                            "Code": {
                                "Lines": [{"IsCause": True, "Content": f"ENV GITHUB_TOKEN={TOKEN}"}]
                            }
                        },
                    }
                ],
            },
        ],
    }


@pytest.fixture(autouse=True)
def fresh():
    imagechecks._reused.clear()
    yield
    imagechecks._reused.clear()


class Host:
    def __init__(self, report=None, code=0):
        self.report, self.code, self.calls = report, code, []

    async def run(self, argv, *, check=True, timeout=None, **_):
        agent.check(argv)
        self.calls.append(list(argv))
        if argv[:3] == ["podman", "image", "exists"]:
            return Result(argv, 0, "", "")
        if argv[:3] == ["podman", "image", "inspect"]:
            return Result(argv, 0, f"sha256:{ID} linux/amd64", "")
        if argv[:2] == ["podman", "run"]:
            body = json.dumps(self.report) if self.report is not None else ""
            return Result(argv, self.code, body, f"FATAL while reading {TOKEN}")
        return Result(argv, 0, "", "")


def everything(findings):
    return json.dumps([f.model_dump(mode="json") for f in findings], default=str)


def test_the_report_keeps_the_rule_and_the_place_and_nothing_it_quoted():
    reduced = imagechecks.reduce(trivy_report())
    text = json.dumps(reduced)
    for value in (TOKEN, AWS, STRIPE, "ImageConfig", "Code", "CreatedBy"):
        assert value not in text
    assert {s["rule"] for s in reduced["secrets"]} == {"aws-access-key-id", "github-pat"}
    places = {s["location"] for s in reduced["secrets"]}
    assert "/app/.env" in places and imagechecks.CONFIGURATION in places
    assert all(len(p) < 120 for p in places), "a token used as a file name is cut"
    assert AWS not in "".join(places)
    assert reduced["image_id"] == ID
    assert reduced["config"][0] == {
        "id": "DS-0031", "title": "Secrets passed via build-args or envs", "severity": "CRITICAL",
        "resolution": "Do not pass secrets in ENV", "instruction": "ENV",
    }  # fmt: skip


async def test_the_scan_returns_only_the_reduced_report_and_never_the_raw_one():
    host = Host(trivy_report())
    done = await isolated.scan(host, images.TRIVY, images.built_ref(ID), imagechecks.CHECKS)
    assert done.ok and set(done.report) == {"image_id", "history", "secrets", "config"}
    assert TOKEN not in json.dumps(done.report)


async def test_findings_name_rule_place_and_image_but_not_the_value():
    out = await images.check_images(Host(trivy_report()), [workload("blog", "x/y:1")])
    secrets = [f for f in out.findings if f.id.startswith("sec-")]
    assert len(secrets) == 3 and {f.target for f in secrets} == {"workload/blog"}
    text = everything(out.findings)
    for value in (TOKEN, AWS, STRIPE):
        assert value not in text
    assert "github-pat" in text and "image configuration" in text and ID[:12] in text
    assert not [f for f in out.findings if f.id.startswith("gap-")] and not out.unknown


async def test_a_clean_image_and_a_failed_scan_are_not_the_same():
    clean = trivy_report()
    clean["Results"] = []
    ok = await images.check_images(Host(clean), [workload("blog", "x/y:1")])
    assert ok.findings == [] and not ok.unknown
    imagechecks._reused.clear()
    failed = await images.check_images(Host(None, code=1), [workload("blog", "x/y:1")])
    assert [f.id.startswith("gap-") for f in failed.findings] == [True]
    assert failed.unknown == {("workload/blog", "configuration")}
    assert TOKEN not in everything(failed.findings), "the scanner's messages are not copied"
    assert "Secrets and configuration" in failed.findings[0].detail


async def test_one_artifact_identity_is_read_once_for_every_application():
    imagechecks._reused.clear()
    host = Host(trivy_report())
    apps = [workload("a", "x/y:1"), workload("b", "x/z:1")]
    out = await images.check_images(host, apps)
    scans = [c for c in host.calls if c[:2] == ["podman", "run"]]
    assert len(scans) == 1, "the second image has the same ID: its result is reused"
    assert {f.target for f in out.findings if f.id.startswith("sec-")} == {
        "workload/a",
        "workload/b",
    }
    imagechecks._reused.clear()


def workload(wid, image):
    return {"id": wid, "state": "running", "services": [{"name": "app", "image": image}]}


async def test_the_fleet_checks_secrets_with_the_advisories_service_offline(rt):  # noqa: F811
    """No service at all: the vulnerability findings wait, the secrets are found."""
    rt.machine.report = trivy_report()
    rt.store.put("workload", "blog", APP)
    done = await fleet.collect(rt, None)
    assert [f.id.startswith("sec-") for f in done.findings].count(True) == 3
    assert TOKEN not in everything(done.findings)
