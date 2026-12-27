"""What a ufw lets through is named in the job and takes a person's approval (#944)."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from opstend import actions
from opstend.workloads import host_ufw
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import NetworkPolicy, Opens


def app(egress="internet", runtime="podman"):
    w = load_builtin()["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})
    w.network = NetworkPolicy(egress=egress)
    w.runtime = runtime
    return w


def test_what_an_application_needs_is_its_own_ports_and_its_way_out():
    assert host_ufw.opening(app()) == Opens(ports=["3001/tcp"], out=True)
    assert host_ufw.opening(app("none")) == Opens(ports=["3001/tcp"], out=False)


def test_the_job_says_what_is_opened_and_for_whom():
    said = host_ufw.text("server1", app(), Opens(ports=["3001/tcp"], out=True))
    assert said == (
        "ufw on server1 is opened for Kuma: name resolution, its way out to the internet, "
        "and these ports for everyone who reaches server1: 3001/tcp."
    )
    assert host_ufw.text("server1", app("none"), Opens()) == (
        "ufw on server1 is opened for Kuma: name resolution."
    )


@pytest.mark.parametrize(
    ("job", "granted"),
    [
        ({"approved_by": "anna"}, True),
        ({"approved_by": "policy"}, False),
        ({"approved_by": None}, False),
        (None, False),
    ],
)
def test_only_a_person_opens_and_only_what_the_application_has(job, granted):
    asked = {"ports": ["3001/tcp", "22/tcp"], "out": True}
    found = host_ufw.granted(job, app(), asked)
    assert found == (Opens(ports=["3001/tcp"], out=True) if granted else None)
    closed = host_ufw.granted({"approved_by": "anna"}, app("none"), asked)
    assert closed == Opens(ports=["3001/tcp"], out=False), "never more than the application has"


@pytest.mark.parametrize(
    ("firewall", "runtime", "asked"),
    [("ufw", "podman", True), ("", "podman", False), ("firewalld", "podman", False),
     ("ufw", "libvirt-vm", False)],
)  # fmt: skip
async def test_it_is_asked_for_only_where_containers_run_behind_a_ufw(
    monkeypatch, firewall, runtime, asked
):
    async def said(side, **request):
        assert request["action"] == "look"
        return {"firewall": firewall}

    monkeypatch.setattr(host_ufw.guest_reach, "side_of", lambda rt, host: (None, None))
    monkeypatch.setattr(host_ufw.guest_reach, "ask", said)
    found = await host_ufw.needed(SimpleNamespace(), app(runtime=runtime), "linux:a")
    assert (found is not None) == asked
    json.dumps(found.model_dump() if found else None)


def fleet(*apps):
    store = SimpleNamespace(list=lambda kind: [a.model_dump(mode="json") for a in apps])
    return SimpleNamespace(store=store)


def installed(name, opens=None, host="linux:a", state="running"):
    w = app()
    return w.model_copy(update={"id": name, "name": name, "host_id": host,
                                "state": state, "opens": opens})  # fmt: skip


def behind_ufw(monkeypatch, firewall="ufw"):
    async def said(side, **request):
        return {"firewall": firewall}

    monkeypatch.setattr(host_ufw.guest_reach, "side_of", lambda rt, host: (None, None))
    monkeypatch.setattr(host_ufw.guest_reach, "ask", said)


async def test_one_job_per_host_covers_the_applications_nothing_was_opened_for(monkeypatch):
    behind_ufw(monkeypatch)
    all_of_it = host_ufw.opening(app())
    rt = fleet(
        installed("old"),
        installed("done", opens=all_of_it),
        installed("new-port", opens=Opens(out=True)),
        installed("gone", state="removed"),
        installed("elsewhere", host="linux:b"),
    )
    found = await host_ufw.pending(rt, "linux:a")
    assert found == {"old": all_of_it.model_dump(), "new-port": all_of_it.model_dump()}
    behind_ufw(monkeypatch, firewall="")
    assert await host_ufw.pending(rt, "linux:a") == {}


async def test_the_notice_says_what_does_not_work(monkeypatch):
    behind_ufw(monkeypatch)
    said = await host_ufw.closed(SimpleNamespace(), installed("Kuma"), "server1")
    assert said == (
        "ufw on server1 keeps Kuma shut in, unless rules of your own say otherwise: it "
        "cannot resolve names or reach the internet, and other computers do not reach "
        "these ports: 3001/tcp."
    )
    assert await host_ufw.closed(SimpleNamespace(), installed("x", host_ufw.opening(app())),
                                 "server1") == ""  # fmt: skip
    behind_ufw(monkeypatch, firewall="")
    assert await host_ufw.closed(SimpleNamespace(), installed("x"), "server1") == ""


def test_the_job_names_the_port_the_host_holds_not_the_containers():
    w = installed("Kuma")
    w.host_ports = {"3001/tcp": 20000}
    said = host_ufw.text("server1", w, host_ufw.opening(w))
    assert said.endswith("everyone who reaches server1: 20000/tcp.")
    assert host_ufw.opening(w).ports == ["3001/tcp"], "the rule stays on the container's"


async def test_the_notice_names_it_too_and_says_when_your_own_rule_keeps_it_shut(monkeypatch):
    behind_ufw(monkeypatch)
    w = installed("Kuma")
    w.host_ports = {"3001/tcp": 20000}
    assert "20000/tcp" in await host_ufw.closed(SimpleNamespace(), w, "server1")

    async def said(side, **request):
        return {"firewall": "ufw", "kept_closed": ["3001/tcp", "names"]}

    monkeypatch.setattr(host_ufw.guest_reach, "ask", said)
    w.opens = host_ufw.opening(w)
    assert await host_ufw.closed(SimpleNamespace(), w, "server1") == (
        "A ufw rule of your own on server1 keeps this closed for Kuma: 20000/tcp, name "
        "resolution. OpsTend leaves your rule as it is."
    )


class Records:
    def __init__(self, job, *apps):
        self.docs = {("job", "j1"): job}
        self.docs |= {("workload", a.id): a.model_dump(mode="json") for a in apps}

    def get(self, kind, key):
        return self.docs.get((kind, key))

    def list(self, kind):
        return [d for (k, _), d in self.docs.items() if k == kind and d]


def carrying_out(job, *apps, answer=None, fails=False):
    """The real backend's step, on a host that only records what it is told."""
    told = []

    async def run(argv, **kw):
        told.append(json.loads(kw["input_data"]))
        if fails:
            raise RuntimeError("ERROR: could not update running firewall")
        return SimpleNamespace(stdout=json.dumps(answer or {}))

    saved = {}

    async def save(doc):
        saved[doc["id"]] = doc.get("opens")

    backend = SimpleNamespace(
        linux={"linux:a": SimpleNamespace(runner=SimpleNamespace(run=run))},
        store=Records(job, *apps),
        _save_workload=save,
    )
    params = {"host": "linux:a", "job": "j1",
              "apps": {a.id: host_ufw.opening(a).model_dump() for a in apps}}  # fmt: skip
    return actions.LiveBackend._app_firewall(backend, params), told, saved


async def test_the_one_job_of_a_host_opens_records_and_says_what_stays_shut():
    step, told, saved = carrying_out(
        {"approved_by": "anna"}, installed("web"), answer={"kept_closed": ["3001/tcp"]}
    )
    result = await step
    assert [t["action"] for t in told] == ["allow"]
    assert saved["web"] == {"ports": ["3001/tcp"], "out": True}
    assert "keeps this closed for web: 3001/tcp" in result["summary"]
    assert "host.app_firewall" in actions.WITH_JOB, "the step has to know who approved"


async def test_a_firewall_that_refuses_fails_the_job_and_records_nothing():
    step, _told, saved = carrying_out({"approved_by": "anna"}, installed("web"), fails=True)
    with pytest.raises(RuntimeError, match="could not update"):
        await step
    assert saved == {}


async def test_the_one_job_without_a_person_opens_nothing_and_is_not_a_success():
    step, told, saved = carrying_out({"approved_by": "policy"}, installed("web"))
    with pytest.raises(RuntimeError, match="person"):
        await step
    assert told == [] and saved == {}


async def test_a_deployment_records_the_approval_only_when_it_held():
    sent = []

    async def run(argv, **kw):
        sent.append(json.loads(kw["input_data"]))
        return SimpleNamespace(stdout="{}")

    runner = SimpleNamespace(run=run)
    w = installed("web")
    asked = host_ufw.opening(w).model_dump()
    grant = host_ufw.Grant({"approved_by": "anna"}, w, asked)
    assert w.opens == host_ufw.opening(w), "the plan opens it"
    doc: dict = {}
    await grant.failed(runner)
    assert doc == {} and sent == [{"action": "revoke", "workload": "web"}]
    grant.held(doc)
    assert doc["opens"] == asked
    sent.clear()
    before = installed("web", opens=Opens(ports=["3001/tcp"], out=False))
    again = host_ufw.Grant({"approved_by": "anna"}, before, asked)
    await again.failed(runner)
    assert sent == [{"action": "allow", "workload": "web", "release": ["3001/tcp"], "out": False}]
    none = host_ufw.Grant({"approved_by": "policy"}, installed("web"), asked)
    sent.clear()
    await none.failed(runner)
    doc = {}
    none.held(doc)
    assert doc == {} and sent == []


@pytest.mark.parametrize("action", ["workload.move", "workload.restore", "workload.recover"])
def test_a_job_that_takes_it_to_another_host_says_what_opens_there(action):
    w = installed("web", opens=host_ufw.opening(app()))
    other = {"id": "linux:b", "name": "server2"}
    docs = {("workload", "web"): w.model_dump(mode="json"), ("host", "linux:b"): other}
    store = SimpleNamespace(get=lambda kind, key: docs.get((kind, key)), list=lambda kind: [])
    said = actions.goes_elsewhere(store, {"workload": "web", "host": "linux:b"}, "Move it")
    assert str(said).startswith("Move it. Where ufw is active on server2, it is opened there")
    assert "3001/tcp" in str(said)
    assert actions.goes_elsewhere(store, {"workload": "web", "host": "linux:a"}, "x") == "x"
    assert actions.goes_elsewhere(store, {"workload": "web"}, "x") == "x"


def test_a_person_reads_the_opening_in_the_deployment_step_before_approving():
    w = installed("web")
    docs = {("workload", "web"): w.model_dump(mode="json")}
    store = SimpleNamespace(get=lambda kind, key: docs.get((kind, key)), list=lambda kind: [])
    asked = {"workload": "web", "host": "linux:a", "opens": host_ufw.opening(w).model_dump()}
    said = str(actions._and_passed_on(store, asked, "Deploy web"))
    assert said.startswith("Deploy web. ufw on ") and "is opened for web" in said
    assert "3001/tcp" in said
    del asked["opens"]
    assert actions._and_passed_on(store, asked, "Deploy web") == "Deploy web"


async def test_the_page_is_told_whether_there_is_anything_to_open(monkeypatch):
    behind_ufw(monkeypatch)
    rt = SimpleNamespace()
    found = await host_ufw.notice(rt, installed("web"), "server1")
    assert found["open"] and found["closed"]

    async def said(side, **request):
        return {"firewall": "ufw", "kept_closed": ["3001/tcp"]}

    monkeypatch.setattr(host_ufw.guest_reach, "ask", said)
    found = await host_ufw.notice(rt, installed("web", host_ufw.opening(app())), "server1")
    assert found["closed"] and not found["open"], "only a rule of your own keeps it shut"


async def test_a_host_that_does_not_answer_does_not_hold_the_page(monkeypatch):
    async def never(side, **request):
        await asyncio.sleep(3600)

    monkeypatch.setattr(host_ufw.guest_reach, "side_of", lambda rt, host: (None, None))
    monkeypatch.setattr(host_ufw.guest_reach, "ask", never)
    monkeypatch.setattr(host_ufw, "NOTICE_WAIT_S", 0.05)
    found = await asyncio.wait_for(
        host_ufw.notice(SimpleNamespace(), installed("web"), "server1"), 5
    )
    assert found == {"closed": "", "open": False}


async def test_a_host_name_from_the_address_bar_cannot_add_lines_to_the_log(monkeypatch, caplog):
    def nowhere(rt, host_id):
        raise LookupError(f"no host {host_id}")

    monkeypatch.setattr(host_ufw.guest_reach, "side_of", nowhere)
    with caplog.at_level("INFO", "opstend.ufw"):
        assert await host_ufw._look(None, app(), "linux:a\nforged line") is None
    assert "forged line" in caplog.text
    assert "\n" not in caplog.records[-1].getMessage()
