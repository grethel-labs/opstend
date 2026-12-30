"""An entry that does not see which address a request comes from: names limited to address
ranges answer nobody there, everything else goes on (`opstend.entry.callers`)."""

import json

import pytest

from opstend import actions
from opstend.core.host_names import name_of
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


TOLD_BY = "192.168.122.1"


def told(runtime: str = "libvirt-vm") -> dict:
    guest = {"server": "a", "forwarded": {"ports": [80, 443], "callers": TOLD_BY}}
    return running(runtime) | {"guest": guest}


def matches(document: dict, name: str) -> list:
    """What shuts this name before anything else is looked at."""
    routes = document["apps"]["http"]["servers"]["entry"]["routes"]
    route = next(r for r in routes if r.get("match", [{}])[0].get("host") == [name])
    return route["handle"][0]["routes"][0].get("match", [])


@pytest.mark.parametrize("runtime", ["proxmox-vm", "libvirt-vm"])
def test_an_entry_that_is_told_who_asks_checks_the_address(runtime):
    w = world(told(runtime))
    want = w.desired()
    config = want.configs["entry"]
    assert not want.problems and not callers.notices(w.store, service.entries(w.store, CATALOG))
    proxy, tls = config["apps"]["http"]["servers"]["entry"]["listener_wrappers"]
    # Not "REQUIRE": measured, that one believes an address whoever says it.
    assert (proxy["allow"], proxy["fallback_policy"]) == ([f"{TOLD_BY}/32"], "REJECT")
    assert tls == {"wrapper": "tls"}  # after it: the header comes ahead of TLS
    assert not matches(config, "media.example.org")


def test_a_limited_name_stays_shut_for_whatever_comes_without_word_of_who_asks():
    """Whichever address it has: the forwarder's may change, and may be inside the range."""
    shut = matches(world(told()).desired().configs["entry"], "only.example.org")
    assert {"not": [{"remote_ip": {"ranges": [RANGE]}}]} in shut
    # Any one of these is enough. The second names no address of a client at all.
    assert {"not": [{"vars": {"{http.request.local.host}": [backends.TOLD]}}]} in shut
    assert len(shut) == 2


@pytest.mark.parametrize("said", ["", None, "nonsense", "::1"])
def test_without_a_confirmed_address_the_entry_is_blind(said):
    doc = told()
    doc["guest"]["forwarded"]["callers"] = said
    config = world(doc).desired().configs["entry"]
    assert answers(config, "only.example.org") == "closed"
    assert "proxy_protocol" not in json.dumps(config)


def test_the_node_puts_in_what_a_leader_of_an_earlier_version_leaves_out():
    """Before Caddy sees it: without it every name would be gone for a moment."""
    w = world(told())
    sees = world(entry()).desired().configs["entry"]
    for earlier, only in ((sees, "asked for its address"), (caddy.closed(sees), "closed")):
        argv, data = _sent(earlier)
        got = json.loads(callers.kept_closed(w.store, argv, data))
        assert "listener_wrappers" in got["apps"]["http"]["servers"]["entry"]
        assert answers(got, "only.example.org") == only
    assert len(matches(caddy.told(sees, TOLD_BY), "only.example.org")) == 2
    argv, data = _sent(w.desired().configs["entry"])  # of this version: as it is
    assert json.loads(callers.kept_closed(w.store, argv, data)) == json.loads(data)


@pytest.mark.parametrize("told_by_server", [True, False])
def test_a_configuration_of_another_form_is_loaded_closed(told_by_server):
    """A leader of another version: never with ranges checked against the forwarder."""
    w = world(told() if told_by_server else running("libvirt-vm"))
    sees = world(entry()).desired().configs["entry"]
    servers = sees["apps"]["http"]["servers"]
    servers["renamed"] = servers.pop("entry")
    argv, data = _sent(sees)
    got = json.loads(callers.kept_closed(w.store, argv, data))
    assert got == caddy.closed(sees) != sees
    assert "remote_ip" not in json.dumps(got)
    for odd in ({"match": 5, "x": [{"match": None}]}, [1], {"apps": {"http": None}}):
        argv, data = _sent(odd)
        assert json.loads(callers.kept_closed(w.store, argv, data)) == odd


SERVER = "linux:server"  # runs the machine EDGE


def older(asked: bool = False) -> World:
    """An entry in a machine whose ports an earlier version passed on; its server has been
    updated since."""
    doc = told()
    doc["guest"]["forwarded"] = {"host": SERVER, "ports": [80, 443]} | (
        {"callers": ""} if asked else {}
    )
    w = world(doc)
    knows(w, SERVER)
    knows(w, EDGE)
    return w


def knows(w: World, host_id: str, able: bool = True) -> None:
    features = [backends.CALLERS_FEATURE] if able else []
    w.store.put("node", host_id, {"id": host_id, "host_id": host_id, "features": features})


async def test_bringing_the_entry_up_to_date_has_its_ports_passed_on_anew():
    w = older()
    [found] = service.entries(w.store, CATALOG)
    limited = Publication.model_validate(w.stored("pub-only-example-org"))
    assert "Its server can tell it now" in callers.problem(w.store, limited, [found], "")
    assert "break off for a few seconds" in actions._apply_effect(w.store)
    done = []

    async def pass_on(workload_id: str) -> None:
        done.append(workload_id)
        w.store.put("workload", workload_id, told())

    w.ctx.pass_on = pass_on
    assert service.due(w.store, CATALOG)
    await service.run(w.ctx, "entry.apply", {})
    assert await service.verify(w.ctx, "entry.apply", {}, {})
    assert done == ["entry"] and not w.desired().problems
    assert not service.due(w.store, CATALOG)
    await service.run(w.ctx, "entry.apply", {})
    assert done == ["entry"]  # once is enough
    assert "break off" not in actions._apply_effect(w.store)


async def test_ports_that_could_not_be_passed_on_anew_keep_nothing_else_back():
    w = older()

    async def pass_on(_: str) -> None:
        raise RuntimeError("the server is away")

    w.ctx.pass_on = pass_on
    with pytest.raises(service.EntryError, match="stay closed: the server is away"):
        await service.run(w.ctx, "entry.apply", {})
    assert not service.stale(w.store, CATALOG)  # the configuration was loaded all the same
    assert answers(w.desired().configs["entry"], "only.example.org") == "closed"


async def test_it_is_not_tried_for_nothing():
    w = older(asked=True)  # its server named no address: by itself only once
    [found] = service.entries(w.store, CATALOG)
    assert callers.can_be_told(w.store, found) and not callers.awaits(w.store, found)
    w = older()
    w.store.delete("publication", "pub-only-example-org")  # no name is closed for want of it
    assert not callers.awaits(w.store, found)


@pytest.mark.parametrize("behind", [SERVER, EDGE], ids=["the server", "the node in the machine"])
def test_it_waits_until_both_are_updated(behind):
    """An earlier node in the machine closes the names whatever it is sent, and the leader
    would take them for open."""
    w = older()
    knows(w, behind, False)
    [found] = service.entries(w.store, CATALOG)
    assert not callers.can_be_told(w.store, found) and not callers.awaits(w.store, found)
    limited = Publication.model_validate(w.stored("pub-only-example-org"))
    said = callers.problem(w.store, limited, [found], "")
    assert f"updated on these nodes: {name_of(w.store, behind)}." in said
    knows(w, behind)
    assert callers.can_be_told(w.store, found) and callers.awaits(w.store, found)


@pytest.mark.parametrize("runtime", ["proxmox-vm", "libvirt-vm"])
async def test_a_node_that_goes_back_a_version_closes_nothing_before_the_next_load(runtime):
    """What Caddy has loaded still checks the address, also after a restart. An earlier node
    closes the limited names when it loads, whatever it is sent (#1285)."""
    w = world(told(runtime))
    knows(w, EDGE)
    limited = Publication.model_validate(w.stored("pub-only-example-org"))
    await service.run(w.ctx, "entry.apply", {})
    open_ = w.desired().configs["entry"]
    assert not service.closed_names(w.store, CATALOG)

    knows(w, EDGE, False)
    [found] = service.entries(w.store, CATALOG)
    assert w.desired().configs["entry"] == open_ and not w.desired().problems
    assert not service.due(w.store, CATALOG), "nothing is loaded for it"
    [soon] = service.closed_names(w.store, CATALOG)
    assert soon.title == "only.example.org will be closed with the next change"
    assert name_of(w.store, EDGE) in soon.detail and soon.severity == "medium"
    # Another limited name is a change: that one would be closed, and it is said before.
    new = limited.model_copy(update={"id": "pub-new", "hostname": "new.example.org"})
    why = service.desired(w.store, CATALOG, adding=new).problems
    assert "updated on these nodes" in why["pub-new"]

    knows(w, EDGE)  # updated before anything was loaded: all is as it was
    assert not service.closed_names(w.store, CATALOG) and not service.due(w.store, CATALOG)

    knows(w, EDGE, False)
    await service.run(w.ctx, "entry.apply", {})  # now it is loaded
    want = w.desired().configs["entry"]
    assert answers(want, "only.example.org") == "closed"
    assert answers(want, "media.example.org") == "open"
    said = callers.problem(w.store, limited, [found], "")
    assert f"updated on these nodes: {name_of(w.store, EDGE)}." in said
    [finding] = service.closed_names(w.store, CATALOG)
    assert finding.title == "Nobody can open only.example.org through Public entry"
    assert finding.severity == "high"
    # Passing the ports on anew would not help: that is not proposed again and again.
    assert not callers.awaits(w.store, found) and not callers.can_be_told(w.store, found)
    assert not service.due(w.store, CATALOG)

    knows(w, EDGE)
    assert service.due(w.store, CATALOG), "loaded again without anybody asking for it"
    assert w.desired().configs["entry"] == open_
    assert not service.closed_names(w.store, CATALOG)
    await service.run(w.ctx, "entry.apply", {})
    assert not service.due(w.store, CATALOG)


async def test_what_an_earlier_node_is_sent_is_closed_already(monkeypatch):
    """So that the record says what the entry has, not what it was meant to have."""
    w = world(told())
    knows(w, EDGE)
    await service.run(w.ctx, "entry.apply", {})
    sent = []

    async def load(ctx, entry, document, sending=None):
        sent.append(answers(document, "only.example.org"))

    monkeypatch.setattr(service, "_load", load)
    knows(w, EDGE, False)
    await service.sync(w.ctx, behind=True)  # the background: it has what is stored
    assert not sent and w.desired().still
    await service.sync(w.ctx)
    assert sent == ["closed"] and not w.desired().still


def test_nothing_is_closed_where_the_node_in_the_machine_is_not_known_yet():
    w = world(told())
    assert answers(w.desired().configs["entry"], "only.example.org") != "closed"


@pytest.mark.parametrize("runtime", ["proxmox-vm", "libvirt-vm"])
def test_an_entry_with_limited_names_moves_where_its_server_tells_who_asks(runtime):
    w = world(entry())
    moving = Workload.model_validate(w.store.get("workload", "entry"))
    w.store.put("node", "n", {"id": "n", "host_id": EDGE, "features": [backends.CALLERS_FEATURE]})
    assert not callers.move_problem(w.store, moving, runtime)
    assert callers.move_problem(w.store, moving, "proxmox-lxc")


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
    assert "limited to address ranges: only.example.org. After" in said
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
