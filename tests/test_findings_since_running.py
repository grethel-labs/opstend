"""A finding the running image has too is told as that, and only new ones disturb (#1160)."""

import pytest

from opstend.core.store import Store
from opstend.security import candidates, imagechecks
from opstend.workloads import updates
from test_image_checks import Host, fresh, rt, workload  # noqa: F401

OLD = "docker.io/acme/app@sha256:" + "0" * 64
NEW = "docker.io/acme/app@sha256:" + "a" * 64
OFFER = "docker.io/acme/app:2@sha256:" + "a" * 64


def secret(location="opt/venv/lib/python3.15/site-packages/lib-2.1.0/a.py", rule="gcp", **more):
    return {"rule": rule, "title": "T", "severity": "CRITICAL", "location": location, **more}


def stored(offered, running, config=(), running_config=(), error=""):
    store = Store()
    service = {"name": "app", "image": OLD.replace("@", ":1@")}
    store.put("workload", "w1", {"id": "w1", "services": [service]})
    check = {"ref": NEW, "image_id": "b" * 64, "secrets": offered, "config": list(config)}
    had = {"ref": OLD, "secrets": running, "config": list(running_config), "error": error}
    doc = {"checks": {OFFER: check}}
    if running is not None:
        doc["running"] = {"app": had}
    store.put("app_update", "w1", doc)
    return store


P = {"workload": "w1", "images": {"app": OFFER}}


def noted(store):
    return [(f["rule"], f["where"]) for f in candidates.installed_findings(store, P)]


def test_the_same_finding_across_versions_is_not_new():
    older = secret("opt/venv/lib/python3.14/site-packages/lib-2.0.3/a.py")
    store = stored([secret()], [older])
    assert noted(store) == []
    [line] = candidates.described(store, P)
    assert "running image" in line and "not known" in line and "critical" in line.lower()
    assert "no embedded secrets" not in line


@pytest.mark.parametrize(
    "offered, running",
    [
        (secret(), None),  # the running image was not checked
        (secret(rule="aws"), secret()),
        (secret("opt/b.py"), secret("opt/a.py")),
        (secret("opt/sha1.py"), secret("opt/sha256.py")),
        (secret(count="3"), secret(count="2")),  # one more in the same file
        (secret(count="2"), secret()),
        (secret(imagechecks.CONFIGURATION), secret(imagechecks.CONFIGURATION)),
    ],
)
def test_what_could_be_something_else_is_new(offered, running):
    store = stored([offered], None if running is None else [running])
    assert len(noted(store)) == 1
    assert "not new" not in " ".join(candidates.described(store, P))


def test_fewer_hits_in_the_same_file_are_not_new():
    assert noted(stored([secret(count="2")], [secret(count="3")])) == []


def test_a_failed_check_of_the_running_image_or_one_of_another_image_counts_for_nothing():
    assert noted(stored([secret()], [secret()], error="timeout"))
    store = stored([secret()], [secret()])
    w = store.get("workload", "w1")
    w["services"][0]["image"] = "docker.io/acme/app:1@sha256:" + "9" * 64
    store.put("workload", "w1", w)
    assert noted(store)


def test_settings_of_the_running_image_are_told_apart_too():
    old = {"id": "DS-0002", "title": "root", "severity": "HIGH"}
    new = {"id": "DS-0017", "title": "update", "severity": "HIGH"}
    store = stored([], [], config=[old, new], running_config=[old])
    lines = " ".join(candidates.described(store, P))
    assert "DS-0017" in lines and "DS-0002" in lines
    assert [r for r, _ in noted(store)] == ["DS-0017"]
    assert "as in the running image" in lines.lower()


def test_the_report_counts_the_hits_of_a_rule_in_a_file():
    found = {"RuleID": "gcp", "Severity": "CRITICAL", "Title": "T"}
    raw = {
        "Results": [
            {"Target": "a.py", "Secrets": [found, found]},
            {"Target": "b.py", "Secrets": [found]},
        ]
    }
    assert [s.get("count") for s in imagechecks.reduce(raw)["secrets"]] == ["2", None]


def test_the_check_of_the_running_image_stays_across_looks():
    had = {"ref": OLD, "secrets": []}
    taken = {"ref": NEW, "secrets": []}
    previous = updates.AppUpdates.model_validate(
        {"id": "w1", "checks": {OFFER: taken}, "running": {"app": had, "db": had}}
    )
    kept = candidates.carried(previous, {"app": NEW, "db": OLD})
    assert kept["app"].ref == NEW, "installed meanwhile: its check as an offer is used"
    assert kept["db"].ref == OLD


async def test_the_running_image_is_read_once_per_digest(rt, monkeypatch):  # noqa: F811
    read = []

    async def check(_rt, _runner, ref, arch, _workload):
        read.append(ref)
        return candidates.ImageCheck(ref=ref, arch=arch)

    monkeypatch.setattr(candidates, "_check", check)
    w = workload("w1", OLD.replace("@", ":1@")) | {"host_id": "linux:a"}
    rt.store.put("workload", "w1", w)
    rt.machines[w["host_id"]] = type("M", (), {"runner": Host()})()
    rt.store.put(
        "app_update",
        "w1",
        {"id": "w1", "adapter_digests": {"docker.io/acme/app:2": "sha256:" + "a" * 64}},
    )
    await candidates.check_offer(rt, "w1")
    await candidates.check_offer(rt, "w1")
    assert read == [OLD, NEW]
    [had] = rt.store.get("app_update", "w1")["running"].values()
    assert had["ref"] == OLD


def test_a_service_account_named_without_a_key_is_said_as_that():
    def found(rule):
        return {"RuleID": rule, "Severity": "CRITICAL", "Title": "Google (GCP) Service-account"}

    named = {"Target": "doc.py", "Secrets": [found("gcp-service-account")]}
    keyed = {"Target": "key.json", "Secrets": [found("gcp-service-account"), found("private-key")]}
    secrets = imagechecks.reduce({"Results": [named, keyed]})["secrets"]
    assert [(s["location"], s.get("keyless")) for s in secrets if s["rule"].startswith("gcp")] == [
        ("doc.py", "yes"),
        ("key.json", None),
    ]
    store = stored([s for s in secrets if s["location"] == "doc.py"], [])
    [line] = candidates.described(store, P)
    assert "no private key found" in line and "critical" in line
    [noted_one] = candidates.installed_findings(store, P)
    assert noted_one["keyless"] == "yes"
    checks = imagechecks.from_report({"image_id": "c" * 64, "secrets": secrets})
    titles = [f.title for f in imagechecks.secret_findings(checks, "workload/w1", NEW)]
    assert sum("no private key found" in t for t in titles) == 1
