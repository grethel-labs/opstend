"""The memory limit a person chose for a service of an application (#1225)."""

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from opstend import agent, agent_rules, diagnosis
from opstend.adapters.runner import Result
from opstend.ai_tools import bridge
from opstend.ai_tools import catalog as catalog_tools
from opstend.api.app import build_app
from opstend.api.auth import Role, Session
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import catalog, configure, holdback, redefine, sizing
from opstend.workloads.backends.podman import PODMAN
from opstend.workloads.backup_ops import restored
from opstend.workloads.backups import Backup
from opstend.workloads.models import Workload


def installed() -> tuple[Workload, catalog.Adapter]:
    adapter = catalog.load_builtin()["paperless"]
    w = adapter.instantiate("docs", "Docs", {}, {s.name: s.name for s in adapter.settings})
    return w, adapter


def limits(w: Workload) -> dict[str, int]:
    return {s.name: s.memory_mb for s in w.services}


def test_a_chosen_limit_is_the_service_s_and_counts_for_the_application():
    w, adapter = installed()
    before, total = limits(w), w.resources.memory_mb
    chosen = sizing.changed(w, adapter, {"web": 3072})
    target = sizing.sized(w, adapter, chosen)
    assert target.memory == {"web": 3072}
    assert limits(target) == before | {"web": 3072}
    assert target.resources.memory_mb == total + 3072 - before["web"]
    assert limits(w) == before and not w.memory, "the application itself is not touched"
    again = sizing.sized(target, adapter, sizing.changed(target, adapter, {"web": None}))
    assert limits(again) == before and again.memory == {}
    assert again.resources.memory_mb == total


@pytest.mark.parametrize(
    "wanted",
    [{"nobody": 100}, {"web": 31}, {"web": 10**9}, {"web": None}, {}],
)
def test_what_cannot_be_chosen_is_refused(wanted):
    w, adapter = installed()
    with pytest.raises(ValueError):
        sizing.changed(w, adapter, wanted)


def test_a_restore_keeps_today_s_choice():
    w, adapter = installed()
    then = w.model_copy(deep=True)
    record = Backup(
        id="b" * 12,
        workload_id="docs",
        name="Docs",
        host_id="linux:a",
        stored_on="linux:b",
        node_id="n",
        workload=then.model_dump(),
    )
    today = sizing.sized(w, adapter, {"web": 3072})
    back = restored(today, record)
    assert back.memory == {"web": 3072} and limits(back) == limits(today)
    assert back.resources.memory_mb == today.resources.memory_mb
    earlier = Backup(
        id="c" * 12,
        workload_id="docs",
        name="Docs",
        host_id="linux:a",
        stored_on="linux:b",
        node_id="n",
        workload=today.model_dump(),
    )
    reset = restored(w, earlier)
    assert reset.memory == {} and limits(reset) == limits(w), "a reset since stays a reset"


def newer(adapter: catalog.Adapter, service: str, memory_mb: int) -> catalog.Adapter:
    """The adapter's next version, which suggests another limit for one service."""
    old = {s.name: s.memory_mb for s in adapter.services}[service]
    out = adapter.model_copy(deep=True, update={"version": "99.0.0"})
    next(s for s in out.services if s.name == service).memory_mb = memory_mb
    out.resources.memory_mb += memory_mb - old
    return out


@pytest.mark.parametrize("known", [True, False], ids=["base known", "base unknown"])
def test_an_adapter_update_keeps_the_choice_and_says_a_higher_suggestion(known):
    w, adapter = installed()
    before = limits(w)
    chosen = sizing.sized(w, adapter, {"web": 768})
    then = newer(adapter, "web", 4096)
    base = adapter if known else None
    target, notes = redefine.rebuilt(chosen, then, base)
    assert target.memory == {"web": 768} and limits(target)["web"] == 768
    if known:
        assert target.resources.memory_mb == then.resources.memory_mb + 768 - 4096
    else:
        assert target.resources.memory_mb >= chosen.resources.memory_mb
    lines, _, _ = redefine.describe(chosen, target, notes, base, then)
    [line] = [x for x in lines if "4096" in x]
    assert "768" in line and "web" in line
    assert limits(w) == before


def test_a_restore_leaves_the_limits_nobody_chose_as_they_were_then():
    w, adapter = installed()
    today = sizing.sized(w, adapter, {"web": 3072})
    then = w.model_copy(deep=True)  # of an older version, which suggested less for broker
    next(s for s in then.services if s.name == "broker").memory_mb = 111
    record = Backup(
        id="d" * 12,
        workload_id="docs",
        name="Docs",
        host_id="linux:a",
        stored_on="linux:b",
        node_id="n",
        workload=then.model_dump(),
    )
    back = restored(today, record)
    assert limits(back) == limits(then) | {"web": 3072} and back.memory == {"web": 3072}


def test_a_job_changes_only_what_it_asked_for_whatever_happened_since():
    w, adapter = installed()
    since = sizing.sized(w, adapter, {"web": 768})  # after the job was prepared
    after = configure.reconfigured(since, adapter, {}, {}, None, {"broker": 64})
    assert after.memory == {"web": 768, "broker": 64}
    assert limits(after) == limits(w) | {"web": 768, "broker": 64}
    reset = configure.reconfigured(after, adapter, {}, {}, None, {"web": None})
    assert reset.memory == {"broker": 64} and limits(reset)["web"] == limits(w)["web"]


def test_the_finished_job_says_the_new_limits_first():
    w, adapter = installed()
    after = sizing.sized(w, adapter, {"broker": 256})
    assert sizing.said(w, after, "The backup stayed here.") == (
        "broker now has at most 256 MB. The backup stayed here."
    )
    assert sizing.said(w, w, "The backup stayed here.") == "The backup stayed here."


def test_a_change_that_only_lowers_the_memory_names_the_likely_reason_of_its_failure():
    w, adapter = installed()
    low = sizing.sized(w, adapter, {"web": 128})
    assert sizing.suspected(w, low) == (
        "web was given at most 128 MB: it may have run out of memory."
    )
    assert sizing.suspected(low, w) == "", "more memory is not the reason"
    other = low.model_copy(deep=True, update={"settings": {"PAPERLESS_URL": "x"}})
    assert sizing.suspected(w, other) == "", "something else changed too"


@pytest.mark.parametrize("chosen", [True, False], ids=["chosen", "the adapter's"])
def test_running_out_of_memory_names_the_chosen_limit_and_offers_the_suggested_one(chosen):
    w, adapter = installed()
    suggested = limits(w)["web"]
    w.definition = adapter.definition()
    if chosen:
        w = sizing.sized(w, adapter, {"web": 96})
    w.state = "failed"
    unit = {"running": False, "out_of_memory": True, "status": "exited", "restarts": 3}
    found = diagnosis.application(w.model_dump(mode="json"), units={"docs-web": unit})
    [cause] = [c for c in found["causes"] if c["kind"] == "out_of_memory"]
    said = cause["next_step"] + " ".join(f["text"] for f in found["facts"])
    assert ("96 MB" in said and f"{suggested} MB" in said) is chosen


class _Says:
    """A host that answers `podman stats` with these lines."""

    def __init__(self, out: str, code: int = 0) -> None:
        self.out, self.code, self.asked = out, code, []

    async def run(self, argv, **kwargs):
        self.asked.append(argv)
        return Result(argv, self.code, self.out, "")


def test_what_a_service_uses_now_is_read_from_its_host():
    host = _Says(
        "docs-web\t1.5GB / 4GB\ndocs-broker\t52.43MB / 512MB\nother\t1GB / 2GB\ndocs-x\t-- / --\n"
    )
    w, _ = installed()
    used = asyncio.run(PODMAN.memory_used(host, w))
    # A MB begun counts: 52.43 MB is a little over 50.
    assert used["web"] == 1431 and used["broker"] == 51 and set(used) == {"web", "broker"}
    agent_rules.check(host.asked[0][0], host.asked[0][1:])
    assert asyncio.run(PODMAN.memory_used(_Says("", code=125), w)) == {}


def test_very_little_is_not_nothing_and_a_reading_of_nothing_is_no_reading():
    w, _ = installed()
    host = _Says("docs-web\t196.6kB / 4GB\ndocs-broker\t0B / 512MB\n")
    assert asyncio.run(PODMAN.memory_used(host, w)) == {"web": 1}


def test_lowering_below_what_is_used_is_warned_with_the_number(client, monkeypatch):
    async def used(self, runner, w):
        return {"app": 300}

    monkeypatch.setattr(type(PODMAN), "memory_used", used)
    monkeypatch.setattr(client.rt, "host_runner", lambda host_id: _Says(""))
    effect = ask(client, memory={"app": 128}).json()["steps"][0]["effect"]
    assert "300 MB" in effect and "384 MB" in effect
    assert "300 MB" not in ask(client, memory={"app": 1024}).json()["steps"][0]["effect"]
    monkeypatch.delattr(type(PODMAN), "memory_used")  # a runtime that cannot say
    effect = ask(client, memory={"app": 128}).json()["steps"][0]["effect"]
    assert "suggests 384 MB" in effect and "300 MB" not in effect


def test_a_kill_inside_a_running_service_names_the_chosen_limit():
    """As seen on Podman: the process is killed, the container started again at once and
    says nothing of it; the machine's own record of what it ended does."""
    w, adapter = installed()
    w.definition = adapter.definition()
    w = sizing.sized(w, adapter, {"broker": 32})
    w.state = "running"
    later = time.strftime("%Y-%m-%d %H:%M:%S +0000 UTC", time.gmtime(time.time() + 1))
    unit = {"running": True, "status": "running", "restarts": 0, "out_of_memory": None,
            "started": later}  # fmt: skip
    event = {
        "at": int(time.time()),
        "name": "redis-server",
        "of": {"kind": "container", "name": "docs-broker"},
    }
    doc = w.model_dump(mode="json")
    found = diagnosis.application(doc, units={"docs-broker": unit}, memory=[event])
    [cause] = [c for c in found["causes"] if c["kind"] == "out_of_memory"]
    said = cause["text"] + cause["next_step"]
    assert "docs-broker" in said and "128 MB" in said
    event["at"] -= 30 * 86400  # long ago: nothing says it is at hand
    assert not diagnosis.application(doc, units={"docs-broker": unit}, memory=[event])["causes"]


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        c.headers["x-csrf-token"] = c.get("/api/session", headers={"accept-language": "en"}).json()[
            "csrf"
        ]
        c.headers["accept-language"] = "en"
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def ask(client, app="kuma", **body):
    return client.post(f"/api/workloads/{app}/settings", json=body)


def test_the_page_prepares_a_job_that_says_old_and_new(client):
    asked = ask(client, memory={"app": 1024})
    assert asked.status_code == 200, asked.text
    [step] = asked.json()["steps"]
    assert step["action"] == "workload.configure" and step["params"]["memory"] == {"app": 1024}
    assert "384 MB → 1024 MB" in step["effect"]
    assert client.rt.store.get("workload", "kuma").get("memory") is None
    client.post(f"/api/jobs/{asked.json()['id']}/approve", json={})
    for _ in range(100):
        if client.get(f"/api/jobs/{asked.json()['id']}").json()["job"]["state"] == "succeeded":
            break
        time.sleep(0.05)
    doc = client.rt.store.get("workload", "kuma")
    assert doc["memory"] == {"app": 1024} and doc["services"][0]["memory_mb"] == 1024
    assert doc["resources"]["memory_mb"] == 1024
    back = ask(client, memory={"app": None})
    assert back.json()["steps"][0]["params"]["memory"] == {
        "app": None
    }  # what was asked for, merged when it runs


@pytest.mark.parametrize(
    ("body", "status", "heard"),
    [
        ({"memory": {"app": 10}}, 422, "at least 32 MB"),
        ({"memory": {"web": 512}}, 422, "no service"),
        ({"memory": {"app": 384}}, 409, "Nothing would change"),
        ({"memory": {"app": 100_000}}, 409, "free"),
    ],
)
def test_what_the_server_cannot_give_is_said(client, body, status, heard):
    said = ask(client, **body)
    assert said.status_code == status, said.text
    assert heard in said.text


def test_an_application_in_a_machine_of_its_own_says_why_not(client):
    doc = client.rt.store.get("workload", "kuma") | {"runtime": "libvirt-vm"}
    client.rt.store.put("workload", "kuma", doc)
    said = ask(client, memory={"app": 1024})
    assert said.status_code == 409 and "machine of its own" in said.text


def test_an_older_node_holds_it_back(client, monkeypatch):
    monkeypatch.setattr(holdback, "old_nodes", lambda _rt, feature: ["nas"] if feature else [])
    said = ask(client, memory={"app": 1024})
    assert said.status_code == 409 and "nas" in said.text


def test_no_room_to_try_it_beside_the_running_one_is_said_before(client):
    host = next(h for h in client.rt.fleet().hosts() if h.id == "linux:nuc-c")
    free = int(host.capacity.memory_mb * 0.85) - 6100
    # The copy runs beside the application as it is now: the new limit has to be free.
    fits = ask(client, memory={"app": 384 + free * 2 // 3})
    assert fits.status_code == 200 and "untried" not in fits.json()["steps"][0]["params"]
    client.post(f"/api/jobs/{fits.json()['id']}/reject", json={})
    wanted = free + 100  # fits in place of the old limit, its copy does not fit beside it
    said = ask(client, memory={"app": wanted})
    assert said.status_code == 409 and "without" in said.text, said.text
    assert said.json()["no_room"] is True
    alone = ask(client, memory={"app": wanted}, allow_without_trial=True)
    assert alone.status_code == 200, alone.text
    assert "changed without a trial" in alone.json()["steps"][0]["effect"]
    assert alone.json()["reason"] == "A backup first. If the change fails, it goes back."
    params = alone.json()["steps"][0]["params"]
    assert (
        params["untried"] is True
        and params["no_room"] is True
        and params["approved_by_a_person"] is True
    )


def test_an_ai_program_cannot_choose_a_memory_limit(client):
    tool = catalog_tools.BY_NAME["prepare_application_settings"]
    assert "memory" not in tool.params and "memory" not in tool.description.lower()
    jobs = len(client.rt.engine.list())
    asked = {"id": "kuma", "settings": {}, "memory": {"app": 1024}}
    for session in (
        Session("", "ai:x", "x", Role.ADMIN, "", 0, lang="en", ai=True),
        Session("", "demo", "Demo", Role.ADMIN, "", 0, lang="en"),  # Zorec's tool call
    ):
        with pytest.raises(bridge.ToolError):
            asyncio.run(bridge.call(client.app, session, tool, dict(asked), "en"))
    assert len(client.rt.engine.list()) == jobs


def test_no_room_and_less_memory_than_it_uses_is_refused_with_the_number(client, monkeypatch):
    async def used(self, runner, w):
        return {"app": 300}

    monkeypatch.setattr(type(PODMAN), "memory_used", used)
    monkeypatch.setattr(client.rt, "host_runner", lambda host_id: _Says(""))
    host = next(h for h in client.rt.fleet().hosts() if h.id == "linux:nuc-c")
    free = int(host.capacity.memory_mb * 0.85) - 6100
    # An application so large that no copy fits, and then given too little.
    doc = client.rt.store.get("workload", "kuma")
    doc["services"][0]["memory_mb"] = free * 2
    doc["resources"]["memory_mb"] = free * 2
    client.rt.store.put("workload", "kuma", doc)
    said = ask(client, memory={"app": free + 100}, allow_without_trial=True)
    assert said.status_code == 200, said.text
    client.post(f"/api/jobs/{said.json()['id']}/reject", json={})

    async def much(self, runner, w):
        return {"app": free + 200}

    monkeypatch.setattr(type(PODMAN), "memory_used", much)
    said = ask(client, memory={"app": free + 100}, allow_without_trial=True)
    assert said.status_code == 409 and f"{free + 200} MB" in said.text, said.text


@pytest.mark.parametrize("mb, lower", [(128, True), (1024, False)])
def test_the_preview_of_less_memory_does_not_promise_to_go_on_unproven(client, mb, lower):
    doc = client.rt.store.get("workload", "kuma")
    doc["runtime"] = "proxmox-lxc"
    client.rt.store.put("workload", "kuma", doc)
    asked = ask(client, memory={"app": mb})
    assert asked.status_code == 200, asked.text
    said = asked.json()["reason"] + asked.json()["steps"][0]["effect"]
    assert ("nothing is changed" in said) is lower
    assert not lower or "also changed if it does not pass" not in said


def test_without_room_a_limit_below_the_suggested_but_above_what_it_uses_is_taken(
    client, monkeypatch
):
    """Suggested 384 MB, 300 in use, 350 asked: what is used is known, and 350 holds it."""

    async def used(self, runner, w):
        return {"app": 300}

    monkeypatch.setattr(type(PODMAN), "memory_used", used)
    monkeypatch.setattr(client.rt, "host_runner", lambda host_id: _Says(""))
    host = next(h for h in client.rt.fleet().hosts() if h.id == "linux:nuc-c")
    doc = client.rt.store.get("workload", "kuma")
    large = host.capacity.memory_mb * 2  # no copy fits beside it
    doc["services"][0]["memory_mb"] = doc["resources"]["memory_mb"] = large
    client.rt.store.put("workload", "kuma", doc)
    said = ask(client, memory={"app": 350}, allow_without_trial=True)
    assert said.status_code == 200, said.text
    assert said.json()["steps"][0]["params"]["no_room"] is True
    assert "memory_used" not in said.json()["steps"][0]["params"]


class _SaysBoth:
    """A host where `podman stats` and OpsTend's own memory command each answer."""

    def __init__(self, stats, facts, refuse=None):
        self.stats, self.facts, self.refuse, self.asked = stats, facts, refuse, []

    async def run(self, argv, **_kw):
        self.asked.append(argv)
        if argv[0] == "podman":
            return Result(argv, 0, self.stats, "")
        if self.refuse:
            raise self.refuse
        return Result(argv, 0, self.facts, "")


def _facts(**own):
    groups = [{"kind": "container", "name": name, "own_mb": mb} for name, mb in own.items()]
    groups.append({"kind": "service", "name": "docs-web", "own_mb": 9999})
    return json.dumps({"format": 1, "groups": groups})


def test_shared_memory_counts_to_what_a_service_uses():
    w, _ = installed()
    host = _SaysBoth(
        "docs-web\t200MB / 4GB\ndocs-broker\t49.15kB / 512MB\n",
        _facts(**{"docs-web": 100, "docs-broker": 301, "other": 5000}),
    )
    assert asyncio.run(PODMAN.memory_used(host, w)) == {"web": 191, "broker": 301}
    agent.check(host.asked[-1])


@pytest.mark.parametrize(
    "facts, refuse",
    [
        ("", None),
        ("no json", None),
        ('{"format": 1, "groups": [{"kind": "container", "name": "docs-web"}]}', None),
        ("", PermissionError("opstend is not allowed through the agent")),
        ("", TimeoutError()),
    ],
)
def test_a_host_that_cannot_say_leaves_what_podman_counts(facts, refuse):
    w, _ = installed()
    host = _SaysBoth("docs-web\t200MB / 4GB\n", facts, refuse)
    assert asyncio.run(PODMAN.memory_used(host, w)) == {"web": 191}
