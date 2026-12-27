"""Adapter updates: a newer adapter definition reaches applications that already run.

The case from the lab: an application installed from the model service's adapter 0.1.0
got the 0.3.0 image through an image update, but kept the 0.1.0 network policy, so
its outbound proxy refused the new host the 0.3.0 adapter names (ClamAV signatures).
"""

import asyncio

import pytest
from fastapi.testclient import TestClient

from opstend import actions
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import Step
from opstend.core.models import NodeState
from opstend.core.policy import Category
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.selfmanage import app_updates as planner
from opstend.workloads import backups, redefine
from opstend.workloads.catalog import Adapter, load_builtin
from opstend.workloads.models import Workload
from opstend.workloads.update_ops import UpdateOps
from opstend.workloads.updates import AppUpdates, Failure, ImageUpdate, Interruption
from test_app_updates import Updating
from test_backups import cluster, puller, sides
from test_vulnerability_data import finish

OLD_DIGEST = "sha256:" + "1" * 64
NEW_DIGEST = "sha256:" + "3" * 64
FIX_DIGEST = "sha256:" + "4" * 64


def adapter(version="0.3.0", **changes):
    """A model service in the shape of the inference adapter, at two versions."""
    new = version != "0.1.0"
    data = {
        "id": "infer",
        "name": "Infer",
        "version": version,
        "description": "x",
        "status": "curated",
        "services": [
            {
                "name": "api",
                "image": f"ghcr.io/acme/infer:{version}@" + (NEW_DIGEST if new else OLD_DIGEST),
                "ports": [{"container": 9444, "exposure": "lan"}],
                "volumes": [
                    {"name": "models", "path": "/data/models", "backup": False},
                    {"name": "state", "path": "/data/state"},
                ],
            }
        ],
        "settings": [
            {
                "name": "model",
                "label": "Model",
                "type": "select",
                "options": ["small", "large"],
                "default": "small",
                "env": "MODELS",
            },
            {"name": "names", "label": "Names", "required": True, "env": "NAMES"},
            {
                "name": "api_key",
                "label": "Key",
                "type": "secret",
                "generate": True,
                "env": "API_KEY",
            },
            *(
                [
                    {
                        "name": "malware_scan",
                        "label": "Scan with ClamAV",
                        "type": "select",
                        "options": ["off", "on"],
                        "default": "off",
                        "env": "MALWARE_SCAN",
                    }
                ]
                if new
                else []
            ),
        ],
        "resources": {"cpus": 4, "memory_mb": 6144, "storage_gb": 10},
        "network": {
            "egress": "allowlist",
            "egress_hosts": ["huggingface.co", *(["database.clamav.net"] if new else [])],
        },
        "tests": [{"name": "API answers", "service": "api", "port": 9444, "path": "/health"}],
        "actions": [
            {
                "id": "connection",
                "label": "Connection",
                "service": "api",
                "command": ["infer", "connect"],
            }
        ],
        "update": "patch",
    }
    data.update(changes)
    return Adapter.model_validate(data)


def installed(version="0.1.0", keep_definition=True, **changes) -> Workload:
    """The application as installed from the adapter of `version`, running."""
    w = adapter(version).instantiate(
        "inf-test", "Inference test", {"names": "192.0.2.10"}, {"api_key": "inf-test-key-1"}
    )
    w.state = "running"  # type: ignore[assignment]
    w.host_id = "linux:a"
    if not keep_definition:
        w.definition = None
    for name, value in changes.items():
        setattr(w, name, value)
    return Workload.model_validate(w.model_dump())


def image_updated(w: Workload) -> Workload:
    """As on the lab machine: the image was updated to 0.3.0, the definition stayed."""
    out = w.model_copy(deep=True)
    out.services[0].image = f"ghcr.io/acme/infer:0.3.0@{NEW_DIGEST}"
    return out


# --- what is offered ---------------------------------------------------------------------


def test_the_lab_case_offers_the_new_host_and_setting_and_asks_a_person():
    w = image_updated(installed())
    offered = redefine.offer(w, adapter())
    assert offered is not None and offered.version == "0.3.0" and offered.current == "0.1.0"
    assert not offered.blocked
    assert "May also reach database.clamav.net" in offered.changes
    assert "New setting Scan with ClamAV: off" in offered.changes
    # The image already is the adapter's: nothing to pull, nothing to name.
    assert offered.images == {}
    assert offered.asks and not offered.fixes_only


def test_the_preview_names_the_exact_images():
    offered = redefine.offer(installed(), adapter())
    assert offered is not None
    assert offered.images == {"api": f"ghcr.io/acme/infer:0.3.0@{NEW_DIGEST}"}
    assert f"api: 0.1.0 ({OLD_DIGEST[:19]}) → 0.3.0 ({NEW_DIGEST[:19]})" in offered.changes


def test_nothing_is_offered_for_the_same_version_or_an_adapter_not_approved():
    w = installed("0.3.0")
    assert redefine.offer(w, adapter()) is None
    draft = adapter("0.4.0", status="draft")
    assert redefine.offer(w, draft) is None
    assert redefine.offer(installed(), adapter("0.0.9")) is None  # older


def test_only_new_digests_follow_the_rule_for_fixes():
    w = installed("0.3.0")
    fixed = adapter("0.3.1")
    fixed.services[0].image = f"ghcr.io/acme/infer:0.3.1@{FIX_DIGEST}"
    offered = redefine.offer(w, fixed)
    assert offered is not None and offered.fixes_only and not offered.asks
    rebuilt = adapter("0.3.1")
    rebuilt.services[0].image = f"ghcr.io/acme/infer:0.3.0@{FIX_DIGEST}"
    assert redefine.offer(w, rebuilt).fixes_only  # type: ignore[union-attr]
    minor = adapter("0.4.0")
    minor.services[0].image = f"ghcr.io/acme/infer:0.4.0@{FIX_DIGEST}"
    assert not redefine.offer(w, minor).fixes_only  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("change", "text"),
    [
        ({"network": {"egress": "internet"}}, "May reach the internet"),
        (
            {"network": {"egress": "allowlist", "egress_hosts": ["huggingface.co"], "lan": True}},
            "May reach devices in your local network",
        ),
        ({"devices": [{"kind": "gpu", "selector": "amd"}]}, "Asks for a device: gpu amd"),
    ],
)
def test_more_way_out_or_a_device_always_asks_a_person(change, text):
    offered = redefine.offer(installed("0.3.0"), adapter("0.3.1", **change))
    assert offered is not None and offered.asks and text in offered.changes


def test_a_new_port_or_capability_asks_a_person():
    found = adapter("0.3.1")
    found.services[0].ports.append(found.services[0].ports[0].model_copy(update={"container": 80}))
    found.services[0].capabilities = ["NET_BIND_SERVICE"]
    offered = redefine.offer(installed("0.3.0"), found)
    assert offered is not None and offered.asks
    assert "New port 80 of api, reachable in your network" in offered.changes
    assert "api gets the capability NET_BIND_SERVICE" in offered.changes


def test_starting_containers_of_its_own_asks_a_person():
    found = adapter("0.3.1")
    found.services[0].nested_containers = True
    offered = redefine.offer(installed("0.3.0"), found)
    assert offered is not None and offered.asks and not offered.fixes_only
    assert "api starts containers of its own" in offered.changes


def test_a_host_that_goes_is_said_and_does_not_ask():
    offered = redefine.offer(
        installed("0.3.0"), adapter("0.3.1", network={"egress": "allowlist", "egress_hosts": []})
    )
    assert offered is not None and not offered.asks
    assert "No longer reaches database.clamav.net, huggingface.co" in offered.changes


def test_an_adapter_that_drops_a_data_volume_is_not_installed():
    found = adapter("0.4.0")
    found.services[0].volumes = [v for v in found.services[0].volumes if v.name != "state"]
    offered = redefine.offer(installed("0.3.0"), found)
    assert offered is not None and "no longer has the volume state" in offered.blocked


def test_a_new_setting_without_a_value_blocks_and_says_what_to_do():
    found = adapter("0.4.0")
    found.settings.append(
        found.settings[1].model_copy(update={"name": "region", "label": "Region"})
    )
    offered = redefine.offer(installed("0.3.0"), found)
    assert offered is not None and "needs a value for Region" in offered.blocked
    assert "Install the application again" in offered.blocked


def test_an_image_by_tag_alone_needs_its_digest_first():
    found = adapter("0.4.0")
    found.services[0].image = "ghcr.io/acme/infer:0.4.0"
    offered = redefine.offer(installed("0.3.0"), found)
    assert offered is not None and "Look for new versions first" in offered.blocked
    known = {"ghcr.io/acme/infer:0.4.0": FIX_DIGEST}
    offered = redefine.offer(installed("0.3.0"), found, known)
    assert offered is not None and not offered.blocked
    assert offered.images == {"api": f"ghcr.io/acme/infer:0.4.0@{FIX_DIGEST}"}
    target, _ = redefine.rebuilt(installed("0.3.0"), found, None, digests=known)
    assert target.pins["api"] == f"ghcr.io/acme/infer@{FIX_DIGEST}"


def test_an_image_newer_than_the_adapters_is_kept():
    w = installed()
    w.services[0].image = f"ghcr.io/acme/infer:0.5.0@{FIX_DIGEST}"
    offered = redefine.offer(w, adapter())
    assert offered is not None and offered.images == {}
    assert any("keeps 0.5.0" in line for line in offered.changes)


# --- what is kept -----------------------------------------------------------------------


def test_settings_secrets_host_and_the_persons_own_choices_stay():
    w = installed(address="192.0.2.50/24")
    w.settings["model"] = "large"
    w.services[0].env = [e for e in w.services[0].env if e.name != "MODELS"]
    w.services[0].env.append(
        w.services[0].env[0].model_copy(update={"name": "MODELS", "value": "large"})
    )
    # A person allowed one more host and gave it more memory, against the 0.1.0 definition.
    w.network.egress_hosts = [*w.network.egress_hosts, "mirror.example.org"]
    w.resources.memory_mb = 8192
    w.services[0].ports[0].exposure = "internal"  # type: ignore[assignment]
    target, notes = redefine.rebuilt(w, adapter(), redefine.stored(w))
    assert target.adapter_version == "0.3.0" and target.definition["version"] == "0.3.0"
    assert target.settings == {"model": "large", "names": "192.0.2.10", "malware_scan": "off"}
    assert target.secrets == {"API_KEY": "inf-test-key-1"}
    assert (target.host_id, target.address) == ("linux:a", "192.0.2.50/24")
    assert target.network.egress_hosts == [
        "database.clamav.net",
        "huggingface.co",
        "mirror.example.org",
    ]
    assert target.resources.memory_mb == 8192 and target.resources.cpus == 4
    assert target.services[0].ports[0].exposure == "internal"
    env = {e.name: e.value for e in target.services[0].env}
    assert env["MALWARE_SCAN"] == "off" and env["MODELS"] == "large"
    assert [v.name for v in target.services[0].volumes] == ["models", "state"]
    assert not notes.dropped and not notes.reset


def test_a_removed_setting_is_dropped_and_one_of_another_kind_is_reset():
    w = installed("0.3.0")
    w.settings["malware_scan"] = "on"
    found = adapter("0.4.0")
    found.settings = [s for s in found.settings if s.name != "model"]
    scan = next(s for s in found.settings if s.name == "malware_scan")
    scan.type, scan.options, scan.default = "boolean", [], False  # type: ignore[assignment]
    target, notes = redefine.rebuilt(w, found, redefine.stored(w))
    assert "model" not in target.settings and notes.dropped == {"model": "small"}
    assert notes.reset == {"malware_scan": False} and target.settings["malware_scan"] == "false"
    offered = redefine.offer(w, found)
    assert offered is not None
    assert "The setting model is dropped; it was small" in offered.changes
    assert any("Scan with ClamAV takes other values now" in c for c in offered.changes)


def test_without_the_old_definition_nothing_the_application_had_is_taken_away():
    w = installed(keep_definition=False)
    w.network.egress_hosts = [*w.network.egress_hosts, "mirror.example.org"]
    w.resources.memory_mb = 1024
    target, _ = redefine.rebuilt(w, adapter(), None)
    assert {"mirror.example.org", "database.clamav.net"} <= set(target.network.egress_hosts)
    assert target.resources.memory_mb == 6144  # the larger of both
    # Once updated, it keeps the definition it runs.
    assert redefine.stored(target) == adapter()


# --- the settings of the definition it runs ---------------------------------------------


def test_the_definition_it_runs_has_only_what_it_holds():
    w = installed(keep_definition=False)
    running = redefine.definition(w, adapter())
    assert running is not None and running.version == "0.1.0"
    assert {s.name for s in running.settings} == {"model", "names", "api_key"}
    assert redefine.definition(installed(), adapter()).version == "0.1.0"  # type: ignore[union-attr]


# --- next to image updates and in self-management ---------------------------------------


def _items():
    return [
        ImageUpdate(service="api", current="a", candidate="ghcr.io/acme/infer:0.4.0", kind="major"),
        ImageUpdate(service="other", current="b", candidate="x:2", kind="patch"),
    ]


def test_an_adapter_update_covers_the_image_offers():
    offered = redefine.offer(installed(), adapter())
    assert redefine.covered(_items(), offered, curated=True) == []
    assert [i.service for i in redefine.covered(_items(), offered, curated=False)] == ["other"]
    assert len(redefine.covered(_items(), None, curated=True)) == 2


def proposals(w, offered, failed=False, lost=0):
    news = AppUpdates(id=w.id)
    if lost:
        key = redefine.failed_key(offered.version)
        news.interrupted[key] = Interruption(reason="b stayed away.", count=lost)
    if failed:
        news.failed[redefine.failed_key(offered.version)] = Failure(reason="boom")
    steps = [Step(action="workload.update", params={"workload": w.id})]
    item = {"workload": w.id, "offer": offered, "steps": steps, "curated": True}
    found = planner.propose(
        [w.model_dump(mode="json")], [news.model_dump(mode="json")], str, [item]
    )
    return [(p.category, p.ask, bool(p.steps)) for p in found]


def test_more_way_out_waits_for_a_person_and_fixes_follow_their_rule():
    w = installed()
    assert proposals(w, redefine.offer(w, adapter())) == [(Category.UPGRADE, True, True)]
    fixed = adapter("0.3.1")
    fixed.services[0].image = f"ghcr.io/acme/infer:0.3.1@{FIX_DIGEST}"
    current = installed("0.3.0")
    assert proposals(current, redefine.offer(current, fixed)) == [(Category.PATCH, False, True)]
    ask = installed("0.3.0", updates="ask")
    assert proposals(ask, redefine.offer(ask, fixed)) == [(Category.UPGRADE, True, True)]
    off = installed("0.3.0", updates="off")
    assert proposals(off, redefine.offer(off, fixed)) == []
    # One that did not work is not tried again by itself; it needs a person.
    assert proposals(current, redefine.offer(current, fixed), failed=True) == [
        (Category.UPGRADE, False, False)
    ]
    # One that could not be tried is, a few times.
    assert proposals(current, redefine.offer(current, fixed), lost=2)[0][2]
    assert proposals(current, redefine.offer(current, fixed), lost=3) == [
        (Category.UPGRADE, False, False)
    ]


# --- carrying out -----------------------------------------------------------------------


def setup(monkeypatch, **machine):
    from test_backups import operations

    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log: list[str] = []
    store = cluster(
        ("a", "home", NodeState.HEALTHY, False), ("b", "home", NodeState.HEALTHY, False)
    )
    w = installed()
    store.put("workload", w.id, w.model_dump(mode="json"))
    source, storage = sides(log)
    source.runner = Updating(log, "a", **machine)
    base = operations(log, store, source, storage, puller(log))
    ops = UpdateOps(
        **{
            k: getattr(base, k)
            for k in ("store", "write", "vault", "pull", "side", "restore_checks")
        }
    )
    doc = base.vault.seal("inf-test-key-1", "k" * 24, label="k", owner="workload/inf-test")
    store.put("secret", "inf-test-key-1", doc)
    # What the copy may reach, as each sandbox was built.
    ways: list[list[str]] = []
    built = backups.rehearsal

    def rehearsal(record, snapshot, host_id, way_out=None):
        ways.append(sorted(way_out.egress_hosts) if way_out else [])
        return built(record, snapshot, host_id, way_out)

    monkeypatch.setattr(backups, "rehearsal", rehearsal)
    return log, store, ops, ways


NEW = f"ghcr.io/acme/infer:0.3.0@{NEW_DIGEST}"


async def test_the_copy_reaches_what_the_new_definition_allows_and_then_it_switches(monkeypatch):
    _log, store, ops, ways = setup(monkeypatch)
    result = await ops.update_adapter("inf-test", adapter(), "0.3.0", {"api": NEW})
    assert result["adapter"] == "0.3.0"
    # The copy tried the new version with the new way out, never more.
    assert ways and ways[0] == ["database.clamav.net", "huggingface.co"]
    after = Workload.model_validate(store.get("workload", "inf-test"))
    assert after.adapter_version == "0.3.0" and after.state == "running"
    assert after.services[0].image == NEW
    assert {"database.clamav.net"} <= set(after.network.egress_hosts)
    assert after.settings["malware_scan"] == "off" and after.secrets == {
        "API_KEY": "inf-test-key-1"
    }
    assert "Updated to version 0.3.0 of its adapter." in after.message
    # Settings that only 0.3.0 has can be set now.
    assert {s.name for s in redefine.definition(after, adapter()).settings} >= {"malware_scan"}  # type: ignore[union-attr]


async def test_an_adapter_update_that_fails_on_the_copy_changes_nothing(monkeypatch):
    log, store, ops, _ = setup(monkeypatch, bad=NEW)
    before = store.get("workload", "inf-test")
    with pytest.raises(RuntimeError, match="did not work on a copy"):
        await ops.update_adapter("inf-test", adapter(), "0.3.0", {"api": NEW})
    after = store.get("workload", "inf-test")
    assert after["adapter_version"] == "0.1.0" and after["definition"] == before["definition"]
    assert redefine.failed_key("0.3.0") in store.get("app_update", "inf-test")["failed"]
    assert not any("rm -f --time 10 --depend inf-test-api" in x for x in log)


async def test_an_adapter_update_that_fails_for_real_goes_back(monkeypatch):
    _log, store, ops, _ = setup(monkeypatch, bad_live=NEW)
    with pytest.raises(RuntimeError, match="old version again"):
        await ops.update_adapter("inf-test", adapter(), "0.3.0", {"api": NEW})
    after = Workload.model_validate(store.get("workload", "inf-test"))
    assert after.adapter_version == "0.1.0" and after.state == "running"
    assert set(after.network.egress_hosts).isdisjoint({"database.clamav.net"})
    assert after.services[0].image.startswith("ghcr.io/acme/infer:0.1.0")


async def test_a_stale_preview_is_refused_before_anything_changes(monkeypatch):
    log, store, ops, _ = setup(monkeypatch)
    with pytest.raises(RuntimeError, match="another version of the adapter"):
        await ops.update_adapter("inf-test", adapter("0.4.0"), "0.3.0", {"api": NEW})
    other = f"ghcr.io/acme/infer:0.3.0@{FIX_DIGEST}"
    with pytest.raises(RuntimeError, match="other images than the ones approved"):
        await ops.update_adapter("inf-test", adapter(), "0.3.0", {"api": other})
    assert store.get("workload", "inf-test")["adapter_version"] == "0.1.0"
    assert not log


async def test_a_new_secret_is_made_and_removed_again_when_the_update_fails(monkeypatch):
    _log, store, ops, _ = setup(monkeypatch, bad=NEW)
    found = adapter()
    found.settings.append(
        found.settings[2].model_copy(update={"name": "admin_password", "env": "ADMIN"})
    )
    with pytest.raises(RuntimeError):
        await ops.update_adapter("inf-test", found, "0.3.0", {"api": NEW})
    # The password of its backups, made with the backup before the update, stays.
    kept = [d["id"] for d in store.list("secret")]
    assert kept == ["backups:inf-test", "inf-test-key-1"]
    _log2, store2, ops2, _ = setup(monkeypatch)
    await ops2.update_adapter("inf-test", found, "0.3.0", {"api": NEW})
    after = store2.get("workload", "inf-test")
    assert after["secrets"]["API_KEY"] == "inf-test-key-1"
    assert after["secrets"]["ADMIN"].startswith("inf-test-admin_password-")
    assert store2.get("secret", after["secrets"]["ADMIN"]) is not None


# --- through the API (demo) ---------------------------------------------------------------


def _demo_app(rt):
    """The model service as installed from an older version of the curated adapter, before
    OpsTend kept definitions; its image is already the new one (an image update)."""
    found = load_builtin()["inference"]
    older = found.model_copy(deep=True)
    older.version = "0.1.0"
    older.settings = [s for s in older.settings if s.name != "malware_scan"]
    older.network = older.network.model_copy(
        update={
            "egress_hosts": [h for h in found.network.egress_hosts if h != "database.clamav.net"]
        }
    )
    host = next(h for h in rt.store.list("host") if h.get("platform") == "linux")
    w = older.instantiate(
        "inf-test", "Inference test", {"names": host["address"]}, {"api_key": "inf-test-key"}
    )
    w.definition = None
    w.state, w.host_id, w.environment = "running", host["id"], "production"  # type: ignore[assignment]
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    return found


def test_the_lab_case_through_the_api():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        found = _demo_app(rt)
        # The setting only the newer adapter has is refused, with what to do.
        refused = client.post(
            "/api/workloads/inf-test/settings", json={"settings": {"malware_scan": "on"}}
        )
        assert refused.status_code == 409
        assert (
            f"Update the application to adapter version {found.version} first"
            in (refused.json()["detail"])
        )
        shown = client.get("/api/workloads/inf-test").json()
        assert "malware_scan" not in {s["name"] for s in shown["adapter"]["settings"]}
        assert "definition" not in shown["workload"]

        offered = client.get("/api/workloads/inf-test/updates").json()["adapter"]
        assert offered["version"] == found.version and offered["current"] == "0.1.0"
        assert "May also reach database.clamav.net" in offered["changes"]
        assert offered["asks"] and not offered["blocked"]
        listed = client.get("/api/app-updates").json()
        assert "inf-test" in {a["workload"] for a in listed}

        wrong = client.post(
            "/api/workloads/inf-test/actions", json={"action": "update", "adapter": "9.9.9"}
        )
        assert wrong.status_code == 409
        job = client.post(
            "/api/workloads/inf-test/actions", json={"action": "update", "adapter": found.version}
        ).json()
        assert job["steps"][0]["action"] == "workload.update"
        assert f"version {found.version} of its adapter" in job["steps"][0]["effect"]
        assert "May also reach database.clamav.net" in job["reason"].split(". ")
        assert finish(client, job)["state"] == "succeeded"

        after = rt.store.get("workload", "inf-test")
        assert after["adapter_version"] == found.version
        assert {"database.clamav.net"} <= set(after["network"]["egress_hosts"])
        assert after["secrets"] == {"INFERENCE_API_KEY": "inf-test-key"}
        assert client.get("/api/workloads/inf-test/updates").json()["adapter"] is None
        ok = client.post(
            "/api/workloads/inf-test/settings", json={"settings": {"malware_scan": "on"}}
        )
        assert ok.status_code == 200, ok.text


def test_a_preview_goes_stale_when_the_catalog_moves_on():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    _demo_app(rt)
    facts = actions.FACTS["workload.update"]
    params = {"workload": "inf-test", "adapter": "0.3.0", "images": {}}
    before = facts(params, rt.store)
    doc = rt.store.get("workload", "inf-test")
    doc["adapter_version"] = "0.2.0"
    rt.store.put("workload", "inf-test", doc)
    assert facts(params, rt.store) != before


# --- the model service follows ----------------------------------------------------------


async def test_the_model_service_reads_its_connection_again_after_it_was_built_again():
    from opstend import model_service
    from opstend.zorec.providers import Kind, ProviderConfig

    rt = Runtime(Config(), demo=True, demo_delay=0.0)

    async def write(command):
        rt.store.apply(command)

    rt.write = write
    _demo_app(rt)
    doc = rt.store.get("workload", "inf-test")
    ai = rt.ai.model_copy(deep=True)
    cfg = ProviderConfig(
        id="inf-test",
        label="x",
        kind=Kind.OPENAI,
        preset=model_service.PRESET,
        url="https://198.51.100.7:9444/v1",
        model="qwen3.5-4b",
    )
    ai.providers = [*ai.providers, cfg]
    await rt.save_ai(ai)
    await model_service.save(
        rt, model_service.Managed(workload="inf-test", provider="inf-test", model="qwen3.5-4b")
    )
    assert await model_service.action(rt, "model_service.follow", {"workload": "other"}) == {}
    done = await model_service.action(rt, "model_service.follow", {"workload": "inf-test"})
    assert done == {"changed": True}
    names = doc["settings"]["names"]
    assert rt.ai.provider("inf-test").url == f"https://{names}:9444/v1"  # type: ignore[union-attr]
    assert model_service.load(rt).address == f"https://{names}:9444/v1"  # type: ignore[union-attr]
    again = await model_service.action(rt, "model_service.follow", {"workload": "inf-test"})
    assert again == {"changed": False}


async def test_only_rebuilding_actions_make_the_model_service_follow():
    seen = []

    async def slot(action, p):
        seen.append((action, p["workload"]))

    await actions.follow_model_service(slot, "workload.update", {"workload": "a"})
    await actions.follow_model_service(slot, "workload.test", {"workload": "a"})
    assert seen == [("model_service.follow", "a")]


def test_the_preview_names_a_port_the_update_newly_passes_on_to_the_machine():
    """#951: the host passes it on, so the person approving has to know."""
    service = adapter("0.3.0").model_dump(mode="json")["services"][0]
    service["ports"] = [
        {"container": 9444, "exposure": "lan"},
        {"container": 7001, "exposure": "lan"},
    ]
    new = adapter("0.3.0", services=[service])
    store = Store(":memory:")
    w = installed(guest={"forwarded": True}, host_id="linux:a")
    store.put("workload", w.id, w.model_dump(mode="json"))
    store.put("adapter", new.id, new.model_dump(mode="json"))
    w.adapter = new.id
    store.put("workload", w.id, w.model_dump(mode="json"))
    step = {"workload": w.id, "adapter": "0.3.0", "images": {"api": new.services[0].image}}
    said = actions._and_new_ports(store, step, "Update.")
    assert said.startswith("Update.") and "7001" in said and "9444" not in said

    store.put("workload", w.id, w.model_dump(mode="json") | {"guest": None})
    assert actions._and_new_ports(store, step, "Update.") == "Update."
