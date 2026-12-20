"""License reports of images, on request (#236)."""

import json

import pytest
from fastapi.testclient import TestClient

from opstend import agent
from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.builder.image import BuiltImage
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.security import images, isolated, licenses

ID = "5" * 64


def raw(extra=()):
    return {
        "Results": [
            {"Target": "localhost (alpine 3.20)", "Class": "os-pkgs", "Type": "alpine"},
            {
                "Target": "OS Packages",
                "Class": "license",
                "Licenses": [
                    {"Severity": "HIGH", "Category": "restricted", "PkgName": "busybox",
                     "Name": "GPL-2.0-only", "Text": "LONG LICENSE TEXT", "Confidence": 1},
                    {"Severity": "LOW", "Category": "notice", "PkgName": "musl",
                     "Name": "MIT", "Confidence": 1},
                    {"Severity": "UNKNOWN", "Category": "unknown", "PkgName": "odd",
                     "Name": "Custom-Terms", "Confidence": 0.5},
                ],
            },
            *extra,
        ]
    }  # fmt: skip


LOOSE = {
    "Target": "Loose File License(s)",
    "Class": "license-file",
    "Licenses": [{"Category": "permissive", "FilePath": "/app/LICENSE", "Name": "Apache-2.0",
                  "Confidence": 0.98, "Text": "x" * 1000}],
}  # fmt: skip


class Host:
    def __init__(self, report=None, code=0, fail=""):
        self.report, self.code, self.fail, self.calls = report, code, fail, []

    async def run(self, argv, *, check=True, timeout=None, **_):
        agent.check(argv)
        self.calls.append(list(argv))
        if argv[:3] == ["podman", "image", "exists"]:
            return Result(argv, 0, "", "")
        if argv[:3] == ["podman", "image", "inspect"]:
            return Result(argv, 0, f"sha256:{ID} linux/amd64", "")
        if argv[:2] == ["podman", "run"]:
            if self.fail == "timeout":
                return Result(argv, 124, "", "timed out")
            return Result(argv, self.code, json.dumps(self.report) if self.report else "", "")
        return Result(argv, 0, "", "")


def test_the_scanner_forms_for_licenses_are_accepted_and_the_scope_is_visible():
    plain = isolated.scan_command(images.TRIVY, licenses.PACKAGES, image_id=ID)
    wide = isolated.scan_command(images.TRIVY, licenses.EXTENDED, image_id=ID)
    agent.check(plain)
    agent.check(wide)
    assert "--license-full" not in plain and "--license-full" in wide
    assert "--network=none" in wide and plain[plain.index("--scanners") + 1] == "license"


async def test_a_report_lists_licenses_with_their_packages_and_the_unknown_ones():
    done = await licenses.report(Host(raw()), images.built_ref(ID))
    assert done["status"] == "complete" and done["image_id"] == ID
    assert done["scope"] == "packages" and done["scanner"] == images.TRIVY
    assert {(e["license"], e["package"]) for e in done["licenses"]} == {
        ("GPL-2.0-only", "busybox"), ("MIT", "musl"), ("Custom-Terms", "odd")}  # fmt: skip
    assert done["unknown"] == 1 and done["counts"]["restricted"] == 1
    assert "LONG LICENSE TEXT" not in json.dumps(done)
    assert done["policy"] is None, "nothing is judged unless a person names a policy"


async def test_the_extended_scan_says_so_and_lists_loose_files():
    done = await licenses.report(Host(raw([LOOSE])), images.built_ref(ID), extended=True)
    assert done["scope"] == "packages and loose files"
    assert any(e["file"] == "/app/LICENSE" for e in done["licenses"])
    assert "x" * 100 not in json.dumps(done)


async def test_a_policy_is_only_what_the_person_names_for_this_report():
    done = await licenses.report(Host(raw()), images.built_ref(ID), deny=["restricted"])
    assert done["policy"]["violated"] and [v["package"] for v in done["policy"]["violations"]] == [
        "busybox"
    ]
    clean = await licenses.report(Host(raw()), images.built_ref(ID), deny=["forbidden"])
    assert clean["policy"] == {"deny": ["forbidden"], "violations": [], "violated": False}
    assert licenses.invalid(["restricted", "nonsense"]) and not licenses.invalid(["notice"])


@pytest.mark.parametrize(
    ("host", "kind"),
    [(Host(fail="timeout"), "timeout"), (Host(code=1), "failed"), (Host(raw(), code=0), "")],
)
async def test_an_interrupted_or_failed_scan_is_an_incomplete_report_not_an_empty_one(host, kind):
    done = await licenses.report(host, images.built_ref(ID))
    if kind:
        assert done["status"] == "incomplete" and done["kind"] == kind and done["licenses"] == []
        assert done["reason"] and "counts" not in done
        assert done["image_id"] == ID, "even then it is bound to the image"
    else:
        assert done["status"] == "complete"


def test_the_report_is_asked_for_through_the_api_and_stored_with_the_image(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    record = BuiltImage(
        id=ID, image="localhost/opstend-built/x:1", image_id="sha256:" + ID,
        repository="https://github.com/a/b", commit="c" * 40, hosts=["linux:a"],
    )  # fmt: skip
    kept = {}

    async def save(r):
        kept["record"] = r

    monkeypatch.setattr(
        rt.images, "get", lambda i: record if i.removeprefix("sha256:") == ID else None
    )
    monkeypatch.setattr(rt.images, "runner", lambda h: Host(raw()) if h == "linux:a" else None)
    monkeypatch.setattr(rt.images, "save", save)
    with TestClient(build_app(rt)) as c:
        c.headers["x-csrf-token"] = c.get("/api/session").json()["csrf"]
        assert c.get(f"/api/images/{ID}/licenses").json()["report"] is None
        asked = c.post(f"/api/images/{ID}/licenses", json={"deny": ["restricted"]})
        assert asked.status_code == 200, asked.text
        report = asked.json()["report"]
        assert report["status"] == "complete" and report["policy"]["violated"]
        assert kept["record"].licenses == report
        assert c.post(f"/api/images/{ID}/licenses", json={"deny": ["x"]}).status_code == 422
        assert c.post("/api/images/" + "6" * 64 + "/licenses", json={}).status_code == 404
