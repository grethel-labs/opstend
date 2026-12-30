"""An entry that does not see which address a request comes from: names limited to address
ranges answer nobody there, everything else goes on (`opstend.entry.callers`)."""

import json

import pytest

from opstend.core.models import Publication
from opstend.core.store import Store
from opstend.entry import caddy, callers, service
from opstend.workloads import backends, relocate_job
from opstend.workloads.backends import Can
from opstend.workloads.models import Workload
from test_entry_service import CATALOG, EDGE, HOME, World, app, entry
from test_restricted_nodes import cluster  # noqa: F401 - a fixture

BLIND = ["proxmox-lxc", "libvirt-vm", "proxmox-vm", "later"]
RANGE = "192.168.0.0/16"


def running(runtime: str, workload_id: str = "entry", host_id: str = EDGE) -> dict:
    return entry(workload_id, host_id) | {"runtime": runtime}


def world(*entries: dict) -> World:
    """Two published names: media is open to everyone, only is limited to a range."""
    w = World(*entries, app("media", HOME), app("only", HOME))
    for name, workload, access in (("media", "media", []), ("only", "only", [RANGE])):
        doc = w.new(workload, f"{name}.example.org", access=access)["document"]
        w.store.put("publication", doc["id"], doc | {"state": "live"})
    return w


def answers(document: dict, name: str) -> str:
    """What a request for this name meets first: "closed", "asked for its address", "open"."""
    routes = document["apps"]["http"]["servers"]["entry"]["routes"]
    route = next(r for r in routes if r.get("match", [{}])[0].get("host") == [name])
    first = route["handle"][0]["routes"][0]
    if "remote_ip" in json.dumps(route):
        return "asked for its address"
    return "closed" if first.get("terminal") and "match" not in first else "open"


@pytest.mark.parametrize("runtime", ["", "podman"])
def test_an_entry_that_sees_who_asks_checks_the_address(runtime):
    want = world(running(runtime)).desired()
    assert answers(want.configs["entry"], "only.example.org") == "asked for its address"
    assert not want.problems


@pytest.mark.parametrize("runtime", BLIND)
def test_a_limited_name_answers_nobody_where_the_entry_is_blind(runtime):
    seeing, blind = world(entry()), world(running(runtime))
    want = blind.desired()
    assert answers(want.configs["entry"], "only.example.org") == "closed"
    assert caddy.CLOSED_TEXT.strip() in json.dumps(want.configs["entry"])
    assert answers(want.configs["entry"], "media.example.org") == "open"
    # The rest of the configuration is what it is elsewhere.
    before = seeing.desired().configs["entry"]
    assert json.dumps(caddy.closed(before), sort_keys=True) == json.dumps(
        want.configs["entry"], sort_keys=True
    )
    assert list(want.problems) == ["pub-only-example-org"]
    said = want.problems["pub-only-example-org"]
    assert "nobody can open only.example.org through Public entry" in said
    for way in ("on a server with Podman", "sign in instead", "remove the limit"):
        assert way in said


def test_an_entry_behind_a_forwarder_is_blind():
    doc = entry()
    doc["network"]["egress"] = "none"
    assert answers(world(doc).desired().configs["entry"], "only.example.org") == "closed"


def test_of_two_entries_only_the_blind_one_closes_the_name():
    second = running("libvirt-vm", "second", HOME) | {"name": "Second entry"}
    want = world(entry("entry"), second).desired()
    assert answers(want.configs["entry"], "only.example.org") == "asked for its address"
    assert answers(want.configs["second"], "only.example.org") == "closed"
    said = want.problems["pub-only-example-org"]
    assert "open only.example.org through Second entry" in said and "Public entry" not in said


def test_limits_cannot_be_made_there_but_the_ways_out_stay_open():
    w = world(running("libvirt-vm"))
    limited = Publication.model_validate(w.stored("pub-only-example-org"))
    assert service.plan_problem(w.store, CATALOG, limited)
    new = w.new("media", "new.example.org", access=[RANGE])["document"]
    assert service.plan_problem(w.store, CATALOG, Publication.model_validate(new))
    unlimited = limited.model_copy(update={"access": []})
    assert not service.plan_problem(w.store, CATALOG, unlimited)


async def test_a_limited_name_can_be_given_a_sign_in_or_other_paths_first():
    """Neither is refused or taken back because the limit does not work."""
    w = world(running("libvirt-vm"))
    p = {
        "publication": "pub-only-example-org",
        "sign_in": {"mode": "none"},
        "paths": [],
        "access": [],
    }
    for action in ("publication.sign_in", "publication.paths", "publication.access"):
        await service.run(w.ctx, action, p)
        assert await service.verify(w.ctx, action, p, {})
    assert not w.desired().problems


def test_the_way_to_opstend_itself_is_named():
    w = world(running("libvirt-vm"))
    limited = Publication.model_validate(w.stored("pub-only-example-org"))
    w.store.put("node", "a", {"id": "a", "address": "192.168.1.21"})
    found = service.entries(w.store, CATALOG)
    said = callers.problem(w.store, limited, found, "192.168.1.21:8443")
    assert "OpsTend itself is still reached at https://192.168.1.21:8443." in said
    assert "itself" not in callers.problem(w.store, limited, found, "192.168.1.99:8443")


def test_it_is_said_among_the_findings_too():
    w = world(running("libvirt-vm"))
    [finding] = callers.notices(w.store, service.entries(w.store, CATALOG))
    assert finding.title == "Nobody can open only.example.org through Public entry"
    w = world(entry())
    assert not callers.notices(w.store, service.entries(w.store, CATALOG))


@pytest.mark.parametrize("runtime", ["proxmox-vm", "libvirt-vm"])
def test_an_entry_with_limited_names_does_not_move_where_it_is_blind(runtime):
    w = world(entry())
    moving = Workload.model_validate(w.store.get("workload", "entry"))
    said = relocate_job.refusal(moving, runtime, {runtime: ""}, None, w.store)
    assert "only.example.org" in said and "media.example.org" not in said
    w.store.delete("publication", "pub-only-example-org")
    assert "address ranges" not in relocate_job.refusal(
        moving, runtime, {runtime: ""}, None, w.store
    )


def test_an_entry_never_moves_into_a_proxmox_container():
    moving = Workload.model_validate(entry())
    said = relocate_job.refusal(moving, "proxmox-lxc", {"proxmox-lxc": ""}, None, Store(":memory:"))
    assert "never loads its configuration" in said
    other = Workload.model_validate(app("media", HOME))
    assert not callers.move_problem(Store(":memory:"), other, "proxmox-lxc")


def _sent(document: dict, container: str = "entry-server") -> tuple[list[str], bytes]:
    return ["podman", "exec", "-i", container, "caddy", "reload"], json.dumps(document).encode()


def test_the_node_closes_what_a_leader_of_an_earlier_version_leaves_open():
    w = world(running("libvirt-vm"))
    earlier = world(entry()).desired().configs["entry"]
    argv, data = _sent(earlier)
    got = json.loads(callers.kept_closed(w.store, argv, data))
    assert answers(got, "only.example.org") == "closed"
    assert answers(got, "media.example.org") == "open"
    # What a leader of this version sends stays as it is.
    argv, data = _sent(w.desired().configs["entry"])
    assert json.loads(callers.kept_closed(w.store, argv, data)) == json.loads(data)


@pytest.mark.parametrize(
    ("argv", "data"),
    [
        (_sent({}, "media-web")[0], b"{}"),
        (["podman", "exec", "-i", "entry-server", "sh"], b"{}"),
        (["podman", "exec", "-i", "entry-server", "caddy", "validate"], b"not json"),
        (["podman", "ps"], None),
    ],
    ids=["another container", "another program", "no configuration", "no input"],
)
def test_the_node_changes_nothing_else(argv, data):
    assert callers.kept_closed(world(running("libvirt-vm")).store, argv, data) == data


def test_the_node_leaves_an_entry_that_sees_who_asks_alone():
    w = world(entry())
    argv, data = _sent(w.desired().configs["entry"])
    assert callers.kept_closed(w.store, argv, data) == data


def test_commands_of_the_leader_go_through_that_check(cluster, monkeypatch):  # noqa: F811
    from opstend import agent

    rt, as_node, _ = cluster
    got: list[bytes | None] = []

    async def run(self, argv, input_data=None, **kw):
        got.append(input_data)
        return agent.Result(list(argv), 0, "", "")

    monkeypatch.setattr(agent.AgentRunner, "run", run)
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:nas"])
    monkeypatch.setattr(rt, "before_exec", lambda argv, data: b"closed")
    body = {"argv": ["podman", "exec", "-i", "entry-server", "caddy", "reload"], "stdin": "e30="}
    assert as_node("node-nas").post("/cluster/exec", json=body).status_code == 200
    assert got == [b"closed"]


def test_what_each_runtime_says():
    """Seen on real servers: with Podman the caller's address, elsewhere the server's."""
    for runtime in backends.RUNTIMES:
        w = Workload.model_validate(entry() | {"runtime": runtime})
        assert bool(backends.why_not(w, Can.SEE_CALLERS)) is (runtime != "podman"), runtime
        assert bool(backends.why_not(w, Can.SERVE_ENTRY)) is (runtime == "proxmox-lxc"), runtime
