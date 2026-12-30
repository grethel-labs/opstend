"""#1024: a forwarder for an application with internet access in a Proxmox container
follows what is published."""

from types import SimpleNamespace

import pytest

from opstend.adapters.runner import Result
from opstend.entry import passed, service
from opstend.workloads import manager
from opstend.workloads.guest_forward import OPSTEND
from test_entry_service import EDGE, HOME, World, app, entry, in_a_container

GUEST = "192.168.1.90"
PORT = app("media", HOME)["services"][0]["ports"][0]["container"]


@pytest.fixture(autouse=True)
def guests(monkeypatch):
    """Its container runs at GUEST; the forwarders run once they were made."""

    class Backend:
        def units(self, w):
            return [w.container(s.name) for s in w.services]

        async def states(self, runner, names, **kw):
            state = SimpleNamespace(addresses={"eth0": GUEST}, running=True)
            return dict.fromkeys(names, state)

    monkeypatch.setattr(passed, "backend_for", lambda *a, **k: Backend())


def world(app_host=HOME, *extra):
    return World(entry(), in_a_container("media", app_host, "internet"), *extra)


async def withdraw(w: World, p: dict) -> None:
    await service.run(w.ctx, "publication.withdraw", p)


def forwarder_runs(w: World):
    name = f"media-in-{PORT}"
    return [
        (host, argv)
        for host, argv, _ in w.hosts.calls
        if argv[:2] == ["podman", "run"] and name in argv
    ]


def networks_of(argv):
    return [argv[i + 1] for i, x in enumerate(argv) if x == "--network"]


async def test_an_entry_beside_it_shares_a_network_and_nothing_is_opened_on_the_server():
    w = world(EDGE)
    await w.publish()
    ((host, argv),) = forwarder_runs(w)
    assert host == EDGE and "--publish" not in argv
    assert networks_of(argv)[0] == "opstend-wl-media-gin"
    want = w.desired()
    assert not want.rules.get(EDGE) or not want.rules[EDGE].guards, "no port, so no guard"
    assert want.routes["entry"][0].upstream == f"media-in-{PORT}:{PORT}"
    assert not service.stale(w.store, w.ctx.adapters())


async def test_an_entry_elsewhere_gets_a_port_that_is_open_to_it_alone():
    w = world()
    await w.publish()
    ((host, argv),) = forwarder_runs(w)
    assert host == HOME and f"192.168.1.21:{PORT}:{PORT}/tcp" in argv
    (secret,) = [data for _, a, data in w.hosts.calls if a[:3] == ["podman", "secret", "create"]]
    assert b"acl fleet src 192.168.1.20" in secret and b"reject unless fleet" in secret
    (guarded,) = w.desired().rules[HOME].guards
    assert (guarded.port, guarded.sources) == (PORT, ("192.168.1.20",))
    order = [a[-1] if a[-1] == "entry-apply" else a[1] for h, a, _ in w.hosts.calls if h == HOME]
    assert order.index("entry-apply") < order.index("run"), "closed before anything listens"


async def test_a_port_meant_for_the_local_network_is_guarded_too():
    w = world()
    doc = w.store.get("workload", "media")
    doc["services"][0]["ports"][0]["exposure"] = "lan"
    w.store.put("workload", "media", doc)
    await w.publish()
    assert [g.port for g in w.desired().rules[HOME].guards] == [PORT]


async def test_nothing_is_made_for_an_application_that_is_not_published():
    w = world()
    await service.sync(w.ctx)
    assert not forwarder_runs(w) and not passed.made(w.store)


async def test_withdrawing_takes_the_forwarder_and_its_network_away():
    w = world()
    p = (await w.publish())["p"]
    await withdraw(w, p)
    removed = [a for h, a, _ in w.hosts.calls if h == HOME]
    assert ["podman", "rm", "-f", "--time", "0", f"media-in-{PORT}"] in removed
    assert ["podman", "network", "rm", "-f", "opstend-wl-media-gin"] in removed
    gone = removed.index(["podman", "network", "rm", "-f", "opstend-wl-media-gin"])
    # The host's rules name the guest for this network; its subnet may go to another one.
    assert [OPSTEND, "isolate"] in removed[gone:]
    assert passed.made(w.store) == {} and not service.stale(w.store, w.ctx.adapters())


async def test_what_a_host_that_was_away_still_has_is_taken_away_later():
    w = world()
    p = (await w.publish())["p"]
    plain, away = w.hosts.run, {"on": True}

    async def run(argv, **kw):
        if away["on"] and w.hosts.host == HOME:
            raise ConnectionError("away")
        return await plain(argv, **kw)

    w.hosts.run = run
    await withdraw(w, p)
    assert list(passed.made(w.store)) == [f"{HOME}/media"]
    assert service.stale(w.store, w.ctx.adapters())
    away["on"] = False
    await service.sync(w.ctx)
    assert passed.made(w.store) == {} and not service.stale(w.store, w.ctx.adapters())


async def test_a_port_another_application_listens_on_is_refused_by_name():
    w = world(HOME, app("other", HOME))
    with pytest.raises(Exception, match=f"Port {PORT} of .* is used by Other"):
        await w.publish()
    assert not forwarder_runs(w)


async def test_a_forwarder_that_is_gone_is_made_again():
    w = world()
    await w.publish()
    assert await passed.converge(w.ctx, w.desired().forwarders) == {}
    assert len(forwarder_runs(w)) == 1, "as noted: no host is asked"

    class Gone:
        def units(self, app):
            return [app.container(s.name) for s in app.services]

        async def states(self, runner, names, **kw):
            state = SimpleNamespace(addresses={"eth0": GUEST}, running=True)
            return {n: state for n in names if "-in-" not in n}

    passed.backend_for = lambda *a, **k: Gone()
    await passed.converge(w.ctx, w.desired().forwarders, look="media")
    assert len(forwarder_runs(w)) == 2


def test_the_interruption_is_not_claimed_where_no_job_replaces_forwarders():
    from opstend.workloads.models import Workload

    w = Workload.model_validate(in_a_container("media", HOME, "internet"))
    assert manager.interruption(w) == ""


async def test_one_entry_beside_it_and_one_elsewhere_both_get_in():
    w = World(entry(), entry("entry-2", HOME), in_a_container("media", HOME, "internet"))
    plain = w.hosts.run

    async def run(argv, **kw):
        if argv[:3] == ["podman", "network", "ls"]:
            return Result(list(argv), 0, "opstend-link-entry-2-media\n", "")
        if argv[:3] == ["podman", "network", "inspect"] and "Subnets" in argv[4]:
            return Result(list(argv), 0, "10.89.3.0/24 \n", "")
        return await plain(argv, **kw)

    w.hosts.run = run
    p = (await w.publish())["p"]
    ((_, argv),) = forwarder_runs(w)
    assert "--publish" in argv and "opstend-link-entry-2-media" in networks_of(argv)
    (secret,) = [d for _, a, d in w.hosts.calls if a[:3] == ["podman", "secret", "create"]]
    assert b"acl fleet src 192.168.1.20 10.89.3.0/24" in secret
    made = [a[-1] for _, a, _ in w.hosts.calls if a[:3] == ["podman", "network", "create"]]
    assert made.index("opstend-link-entry-2-media") < made.index("opstend-wl-media-gin")
    await withdraw(w, p)
    assert passed.made(w.store) == {}


async def test_a_tcp_port_is_let_through_to_the_forwarding_host_alone():
    from test_entry_forward import l4, l4_world

    w = l4_world()
    doc = in_a_container("media", HOME, "internet")
    w.store.put("workload", "media", doc)
    from opstend.entry.endpoint import Endpoint

    port = doc["services"][0]["ports"][0]["container"]
    at = Endpoint(kind="workload", workload="media", service="web", port=port)
    await service.run(w.ctx, "publication.publish", l4(w, public_port=25565, endpoint=at))
    ((host, argv),) = forwarder_runs(w)
    assert host == HOME and "--publish" in argv
    assert w.desired().forwarders[f"{HOME}/media"][port].sources == ("203.0.113.7",)


async def test_without_an_address_of_the_entry_nothing_is_opened():
    w = World(
        entry(),
        in_a_container("media", HOME, "internet"),
        hosts=((EDGE, "edge.lan"), (HOME, "192.168.1.21")),
    )
    with pytest.raises(Exception, match="No IPv4 address of the entry is known"):
        await w.publish()
    assert not forwarder_runs(w)


def test_no_forwarder_listens_without_a_list_of_who_may():
    from opstend.workloads import guest_forward
    from opstend.workloads.models import Workload

    w = Workload.model_validate(in_a_container("media", HOME, "internet"))
    way = guest_forward.Way("web", PORT, GUEST, PORT)
    with pytest.raises(ValueError, match="nothing is opened"):
        guest_forward.forward_plan(
            w, "192.168.1.21", [way], passed={PORT: guest_forward.Passed(publish=True)}
        )


def live(w: World, p: dict) -> None:
    """A publication that is stored as live, as one from before the update."""
    w.store.put("publication", p["publication"], {**p["document"], "state": "live"})


@pytest.mark.parametrize("protocol", ["http", "tcp"])
async def test_a_publication_from_before_never_closes_the_port_another_application_has(protocol):
    from test_entry_forward import l4, l4_world

    if protocol == "http":
        w = world(HOME, app("other", HOME))
        live(w, p=w.new())
    else:
        from opstend.entry.endpoint import Endpoint

        w = l4_world()
        w.store.put("workload", "media", in_a_container("media", HOME, "internet"))
        w.store.put("workload", "other", app("other", HOME))
        at = Endpoint(kind="workload", workload="media", service="web", port=PORT)
        live(w, p=l4(w, public_port=25565, endpoint=at))
    want = w.desired()
    (why,) = want.problems.values()
    assert "is used by Other" in str(why)
    assert not want.forwarders and not want.forwards.get(EDGE)
    assert not (want.rules.get(HOME) and want.rules[HOME].guards)


async def test_a_new_publication_does_not_take_the_port_of_a_forwarder_that_runs():
    w = world(HOME)
    await w.publish()
    w.store.put("workload", "aaa", {**in_a_container("aaa", HOME, "internet"), "id": "aaa"})
    with pytest.raises(Exception, match="is used by Media"):
        await service.run(w.ctx, "publication.publish", w.new("aaa", "aaa.example.org"))
    assert list(w.desired().forwarders) == [f"{HOME}/media"]
    assert list(passed.made(w.store)) == [f"{HOME}/media"]


async def test_published_while_its_container_is_stopped_the_way_is_made_once_it_runs():
    w = world()
    there = {"guest": False}

    class Guest:
        def units(self, app):
            return [app.container(s.name) for s in app.services]

        async def states(self, runner, names, **kw):
            state = SimpleNamespace(addresses={"eth0": GUEST}, running=True)
            return dict.fromkeys(names, state) if there["guest"] else {}

    passed.backend_for = lambda *a, **k: Guest()
    await w.publish()
    assert not forwarder_runs(w) and not passed.made(w.store)
    there["guest"] = True
    # What the round that looks after forwarders does (`Runtime._mend`).
    assert await passed.converge(w.ctx, w.desired().forwarders, look="media") == {}
    assert len(forwarder_runs(w)) == 1 and passed.made(w.store)


async def test_the_note_stays_while_the_hosts_rules_could_not_be_updated():
    w = world()
    p = (await w.publish())["p"]
    plain, broken = w.hosts.run, {"on": True}

    async def run(argv, **kw):
        if broken["on"] and argv == [OPSTEND, "isolate"]:
            return Result(list(argv), 1, "", "nft failed")
        return await plain(argv, **kw)

    w.hosts.run = run
    await withdraw(w, p)
    assert list(passed.made(w.store)) == [f"{HOME}/media"]
    broken["on"] = False
    await service.sync(w.ctx)
    assert passed.made(w.store) == {}


def breaking(w: World, when):
    plain = w.hosts.run

    async def run(argv, **kw):
        if when(w.hosts.host, argv):
            raise ConnectionError("away")
        return await plain(argv, **kw)

    w.hosts.run = run
    return lambda: setattr(w.hosts, "run", plain)


async def unfinished_elsewhere() -> World:
    """media is published, and its host does not get its forwarder made."""
    w = world(HOME, app("other", EDGE))
    await w.publish()
    await w.ctx.write({"op": "delete", "kind": passed.MADE, "id": f"{HOME}/media"})
    breaking(w, lambda host, argv: host == HOME and argv[:2] == ["podman", "run"])
    return w


OTHER = {"workload_id": "other", "hostname": "other.example.org"}


async def test_a_forwarder_that_cannot_be_made_does_not_stop_another_publication():
    w = await unfinished_elsewhere()
    p = (await w.publish(**OTHER))["p"]
    assert w.stored(p["publication"])["state"] == "live"
    assert service.stale(w.store, w.ctx.adapters()), "and it is tried again"
    await service.run(w.ctx, "publication.access", {**p, "access": ["10.0.0.0/8"]})
    assert w.stored(p["publication"])["access"] == ["10.0.0.0/8"]


async def test_it_still_stops_the_publication_it_belongs_to():
    w = await unfinished_elsewhere()
    with pytest.raises(service.EntryError, match="forwarding on"):
        await service.run(
            w.ctx,
            "publication.access",
            {"publication": "pub-media-example-org", "access": ["10.0.0.0/8"]},
        )
    assert w.stored()["access"] == []


async def test_a_link_network_on_an_entry_that_is_away_stops_no_withdrawal_elsewhere():
    far = "linux:far"
    hosts = ((EDGE, "192.168.1.20"), (HOME, "192.168.1.21"), (far, "192.168.1.22"))
    w = World(
        entry(),
        entry("entry-2", far),
        in_a_container("media", far, "internet"),
        app("other", HOME),
        hosts=hosts,
    )
    w.hosts.split = True
    await w.publish()
    p = (await w.publish(**OTHER))["p"]
    breaking(w, lambda host, argv: host == far)
    with pytest.raises(service.EntryError, match="may still be served by"):
        await withdraw(w, p)
    assert w.stored(p["publication"])["state"] == "withdrawn"
    assert "other.example.org" not in w.hosts.per_host[EDGE], "the reachable entry let go"


async def test_its_read_back_does_not_fail_for_the_forwarder_of_another_application():
    w = await unfinished_elsewhere()
    p = (await w.publish(**OTHER))["p"]
    for action, extra in (
        ("publication.access", {"access": ["10.0.0.0/8"]}),
        ("publication.paths", {"paths": []}),
    ):
        step = {**p, **extra}
        result = await service.run(w.ctx, action, step)
        assert await service.verify(w.ctx, action, step, result), action
    result = await service.run(w.ctx, "entry.apply", {})  # loads the entry all the same
    with pytest.raises(service.EntryError, match="not yet set on"):
        await service.verify(w.ctx, "entry.apply", {}, result)


async def test_a_forwarder_left_unfinished_elsewhere_does_not_fail_the_read_back():
    w = await unfinished_elsewhere()
    p = (await w.publish(**OTHER))["p"]
    await w.ctx.write({"op": "put", "kind": passed.MADE, "id": f"{HOME}/media",
                       "data": {"key": f"{HOME}/media", "ports": {}, "address": None}})  # fmt: skip
    step = {**p, "access": ["10.0.0.0/8"]}
    result = await service.run(w.ctx, "publication.access", step)
    assert await service.verify(w.ctx, "publication.access", step, result)
