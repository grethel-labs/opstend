"""How the public entry fits into the rest: its container, its place on a host, the
network graph, the root command, and `opstend apply`.
"""

import asyncio
import io
import json

import httpx
import pytest
from pydantic import ValidationError

from opstend import cli
from opstend.api.app import build_app
from opstend.client import Client
from opstend.config import Config
from opstend.core.models import Host, Platform, Publication
from opstend.declare import apply as engine
from opstend.declare.schema import File
from opstend.entry import caddy, hostside, service
from opstend.network import graph
from opstend.runtime import Runtime
from opstend.workloads import isolation
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import WorkloadState
from opstend.workloads.plan import isolation_summary, podman_plan, port_conflicts

CATALOG = load_builtin()
HOST = Host(id="linux:edge", name="edge", platform=Platform.LINUX, address="192.168.1.20")


def entry(workload_id="entry", **settings):
    w = CATALOG["caddy"].instantiate(workload_id, "Public entry", dict(settings), {})
    w.host_id, w.state = HOST.id, WorkloadState.RUNNING
    return w


def argv_of(w):
    plan = podman_plan(w, w.bind(HOST.address), [])
    return next(c.argv for c in plan if c.argv[:2] == ["podman", "create"] or "run" in c.argv[:2])


# --- the container ----------------------------------------------------------------------


def test_the_image_is_pinned_and_the_entry_fills_the_slot():
    adapter = CATALOG["caddy"]
    assert [str(s) for s in adapter.provides] == ["public-entry"]
    assert adapter.services[0].image == "docker.io/library/caddy:2.11.9-alpine"
    assert [(p.container, str(p.exposure)) for p in adapter.services[0].ports] == [
        (80, "public"),
        (443, "public"),
    ]
    kept = {v.name: v.backup for v in adapter.services[0].volumes}
    assert kept == {"data": True, "config": True, "logs": False}, "certificates are in the backup"


def test_caddy_runs_sealed_with_one_added_right_for_ports_80_and_443():
    argv = argv_of(entry())
    assert "--cap-drop=ALL" in argv and "--read-only" in argv
    added = [a for a in argv if a.startswith("--cap-add")]
    assert any("NET_BIND_SERVICE" in a for a in added)
    assert not any("NET_ADMIN" in a or "SYS_ADMIN" in a for a in added)
    assert "--privileged" not in argv and not any(a.startswith("--network=host") for a in argv)
    # Every address of the host: the tunnel of a VPN and the local network alike.
    published = [argv[i + 1] for i, a in enumerate(argv) if a == "--publish"]
    assert published == ["0.0.0.0:80:80/tcp", "0.0.0.0:443:443/tcp"]
    assert argv[-5:] == ["caddy", "run", "--config", "/etc/caddy/opstend.json", "--resume"]
    other = argv_of(CATALOG["whoami"].instantiate("who", "Who", {}, {}))
    assert not any("NET_BIND_SERVICE" in a for a in other), "nobody else gets it"


def test_the_first_configuration_is_the_one_opstend_generates_for_no_name():
    w = entry(acme_root="-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----")
    files = {f["path"]: f["content"] for f in w.files}
    assert files["/etc/caddy/opstend.json"] == caddy.text(caddy.config([]))
    assert service.options_of(w).acme_roots
    assert "MIIB" in files["/etc/caddy/acme-roots.pem"]
    assert json.loads(files["/etc/caddy/opstend.json"])["admin"] == {"listen": caddy.ADMIN}


def test_ports_80_and_443_are_taken_once_per_host():
    first, second = entry(), entry("entry-2")
    web = CATALOG["whoami"].instantiate("who", "Who", {}, {})
    web.host_id, web.state = HOST.id, WorkloadState.RUNNING
    web.services[0].ports[0].container = 80
    assert port_conflicts(second, HOST, [first]), "two entries on one host"
    # The entry listens on every address: beside it, port 80 is published on another port.
    assert not port_conflicts(web, HOST, [first])
    assert port_conflicts(first, HOST, [web])
    elsewhere = entry("entry-2")
    elsewhere.host_id = "linux:other"
    assert not port_conflicts(first, HOST, [elsewhere])


def test_the_summary_says_plainly_who_reaches_what():
    said = " ".join(str(x["text"]) for x in isolation_summary(entry(), HOST.address))
    assert "This is the public entry" in said and "internet if your router forwards" in said
    app = CATALOG["whoami"].instantiate("who", "Who", {}, {})
    app.services[0].ports[0].exposure = "public"
    alone = " ".join(str(x["text"]) for x in isolation_summary(app, HOST.address))
    assert "nothing is published: reachable from the local network only" in alone
    assert "Reachable from the internet through HTTPS" not in alone
    live = isolation_summary(app, HOST.address, published=["who.example.org"])
    assert "who.example.org. Its port is open to the entry only." in " ".join(
        str(x["text"]) for x in live
    )
    app.services[0].ports[0].exposure = "lan"
    both = isolation_summary(app, HOST.address, published=["who.example.org"])
    assert "and from the local network" in " ".join(str(x["text"]) for x in both)


# --- the network graph ----------------------------------------------------------------


def test_only_live_entries_that_opstend_serves_appear_in_the_graph():
    def pub(name, **kw):
        fields = {"id": name, "hostname": f"{name}.example.org", "service_id": f"wl-{name}",
                  "proxy_host": "linux:edge", "target": "192.168.1.21:80", "public": True}  # fmt: skip
        return Publication.model_validate({**fields, **kw})

    g = graph.build(
        devices=[], clients=[], networks=[], firewall=[], hosts=[HOST], guests=[], bridges=[],
        publications=[pub("live"), pub("gone", state="withdrawn"), pub("own", proxy_host="")],
    )  # fmt: skip
    assert [e.label for e in g.edges if e.kind == "publish"] == ["live.example.org"]


# --- the root command -------------------------------------------------------------------


def test_the_root_command_takes_rules_on_stdin_and_nothing_else(monkeypatch, capsys):
    rules = hostside.HostRules(guards=[hostside.Guard(address="192.168.1.21", port=80)])
    seen = []
    monkeypatch.setattr(hostside, "apply", lambda r: seen.append(r) or "done")
    monkeypatch.setattr("sys.stdin", io.StringIO(rules.model_dump_json()))
    assert cli.main(["entry-apply"]) == 0 and seen == [rules]
    assert "done" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO('{"guards": [{"address": "x; drop", "port": 1}]}'))
    with pytest.raises(ValidationError):
        cli.main(["entry-apply"])
    assert len(seen) == 1


def test_the_way_out_also_leads_to_the_entrys_own_host_and_nowhere_else_there():
    """Found in the lab: a certificate authority that listens on the entry's own host
    was out of reach, because a packet to the host itself is never passed on."""
    networks = isolation.parse_networks([
        {"name": "opstend-wl-entry", "network_interface": "podman4",
         "labels": {"opstend.workload": "entry"}},
        {"name": "opstend-wl-blog", "network_interface": "podman5",
         "labels": {"opstend.workload": "blog"}},
    ])  # fmt: skip
    rules = hostside.HostRules(
        reach=[hostside.Reach(network="opstend-wl-entry", address="192.168.1.30", port=9000)]
    )
    text = isolation.rules(networks, rules)
    to_host, through = text.split("chain forward")
    to_host = to_host.split("chain input")[1]
    way = 'iifname "podman4" ip daddr 192.168.1.30 tcp dport 9000 accept'
    closed = 'iifname { "podman4", "podman5" } drop'
    assert way in to_host and to_host.index(way) < to_host.index(closed)
    onward = (
        'iifname "podman4" meta l4proto tcp ct original ip daddr 192.168.1.30 '
        "ct original proto-dst 9000 accept"
    )
    assert onward in through and through.index(onward) < through.index("10.0.0.0/8")
    # One address and one port for the entry's network; everything else stays closed.
    assert text.count("accept") - isolation.rules(networks).count("accept") == 2
    assert "podman5" not in way and '"podman5" ip daddr' not in text


# --- opstend apply ----------------------------------------------------------------------

BASE = {"opstend": "opstend/v1"}


def test_the_file_takes_an_entry_or_a_proxy_of_your_own_and_full_host_names():
    file = File.model_validate({
        **BASE,
        "public_entry": {"hosts": ["edge-01"], "acme_email": "ops@example.org"},
        "publications": [{"hostname": "status.example.org", "app": "kuma"}],
    })  # fmt: skip
    assert file.public_entry.hosts == ["edge-01"] and file.publications[0].certificate == "acme"
    for wrong in (
        {"public_entry": {"hosts": ["a"], "external": True}},
        {"public_entry": {"hosts": ["a", "b", "c"]}},
        {"public_entry": {"hosts": ["a"], "forward_auth": True}},
        {"public_entry": {"hosts": ["a"], "image": "registry.example.org/caddy:2"}},
        {"publications": [{"hostname": "*.example.org", "app": "kuma"}]},
        {"publications": [{"hostname": "Status.example.org", "app": "kuma"}]},
        {"publications": [{"hostname": "a.example.org", "app": "kuma", "certificate": "none"}]},
    ):
        with pytest.raises(ValidationError):
            File.model_validate({**BASE, **wrong})


async def test_apply_publishes_what_is_missing_and_then_changes_nothing(tmp_path):
    file = File.model_validate({
        **BASE,
        "public_entry": {"hosts": ["edge-01"]},
        "publications": [
            {"hostname": "status.workshop.example", "app": "kuma"},
            {"hostname": "kuma.workshop.example", "app": "kuma", "access": ["192.168.1.0/24"],
             "certificate": "internal"},
            {"hostname": "push.workshop.example", "app": "kuma"},
        ],
    })  # fmt: skip
    rt = Runtime(Config(), demo=True, demo_delay=0.01)
    app = build_app(rt)
    await rt.start()
    try:
        async with Client("http://test", transport=httpx.ASGITransport(app=app)) as api:
            await api.session()
            first = await engine.plan(api, file, tmp_path)
            assert [(c.section, c.name, c.op) for c in first] == [
                ("public_entry", "edge-01", "unchanged"),
                ("publications", "status.workshop.example", "unchanged"),
                ("publications", "kuma.workshop.example", "create"),
                ("publications", "push.workshop.example", "differs"),
            ]
            assert "not replaced" in first[3].detail, "a name is never moved by a file"
            assert await asyncio.wait_for(engine.apply(api, first, lambda _: None), 60) == 1
            again = await engine.plan(api, file, tmp_path)
            assert [c.op for c in again][:3] == ["unchanged"] * 3
        made = rt.store.get("publication", "pub-kuma-workshop-example")
        assert made["state"] == "live" and made["access"] == ["192.168.1.0/24"]
        assert made["certificate"] == "internal"
    finally:
        await rt.stop()


async def test_apply_sets_the_entry_up_or_names_a_proxy_of_your_own(tmp_path):
    rt = Runtime(Config(), demo=True, demo_delay=0.01)
    app = build_app(rt)
    await rt.start()
    try:
        async with Client("http://test", transport=httpx.ASGITransport(app=app)) as api:
            await api.session()
            second = File.model_validate({
                **BASE,
                "public_entry": {"hosts": ["edge-01", "nuc-c"],
                                 "public_addresses": ["203.0.113.10"]},
            })  # fmt: skip
            changes = await engine.plan(api, second, tmp_path)
            assert [(c.name, c.op) for c in changes] == [
                ("edge-01", "unchanged"),
                ("nuc-c", "create"),
            ]
            assert "Let's Encrypt" in changes[1].detail
            assert await asyncio.wait_for(engine.apply(api, changes, lambda _: None), 60) == 1
            assert len(service.entries(rt.store, dict(rt.adapters()))) == 2
            # An image of your own in the file: the running entries are switched to it,
            # and leaving the line out afterwards changes nothing.
            mine = "registry.example.org/ops/caddy@sha256:" + "c4" * 32
            hosts = {"hosts": ["edge-01", "nuc-c"]}
            chosen = File.model_validate({**BASE, "public_entry": {**hosts, "image": mine}})
            changes = await engine.plan(api, chosen, tmp_path)
            assert [(c.name, c.op) for c in changes] == [("edge-01", "move"), ("nuc-c", "move")]
            assert mine in changes[0].detail
            assert await asyncio.wait_for(engine.apply(api, changes, lambda _: None), 60) == 2
            found = service.entries(rt.store, dict(rt.adapters()))
            assert [e.services[0].image for e in found] == [mine, mine]
            assert [c.op for c in await engine.plan(api, chosen, tmp_path)] == ["unchanged"] * 2
            silent = File.model_validate({**BASE, "public_entry": hosts})
            assert [c.op for c in await engine.plan(api, silent, tmp_path)] == ["unchanged"] * 2
            back = File.model_validate({**BASE, "public_entry": {**hosts, "image": ""}})
            assert [c.op for c in await engine.plan(api, back, tmp_path)] == ["move", "move"]
            own = File.model_validate({**BASE, "public_entry": {"external": True}})
            [change] = await engine.plan(api, own, tmp_path)
            assert change.op == "create"
            with pytest.raises(Exception, match="Remove it first"):
                await engine.apply(api, [change], lambda _: None)
            for entry in service.entries(rt.store, dict(rt.adapters())):
                rt.store.delete("workload", entry.id)
            [change] = await engine.plan(api, own, tmp_path)
            # The change is a job: `apply` approves it and waits, so that it holds here.
            assert await asyncio.wait_for(engine.apply(api, [change], lambda _: None), 60) == 1
            assert (await api.get("/api/public-entry"))["provider"] == "external"
            assert [c.op for c in await engine.plan(api, own, tmp_path)] == ["unchanged"]
    finally:
        await rt.stop()
