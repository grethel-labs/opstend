"""The public entry at work: what the hosts are given for what is stored, the order of
the steps, and that a configuration Caddy refuses never replaces the one in use.
"""

import json
import sys
from datetime import UTC, datetime, timedelta

import pytest

from opstend.adapters.runner import Result, Runner
from opstend.core.models import Host, Platform, PublicationStatus
from opstend.core.store import Store
from opstend.entry import caddy, service
from opstend.entry.hostside import Guard, HostRules, Reach
from opstend.vpn import manager
from opstend.workloads import closeoff
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import WorkloadState

CATALOG = load_builtin()
EDGE, HOME = "linux:edge", "linux:home"
CERT = """\
* Server certificate:
*  subject: CN=media.example.org
*  start date: Nov  1 10:00:00 2026 GMT
*  expire date: Jan 30 10:00:00 2099 GMT
*  issuer: C=US; O=Let's Encrypt; CN=E7
"""


class Hosts(Runner):
    """Every host of the test: records what it is asked, and answers like the real ones."""

    def __init__(self):
        super().__init__()
        self.calls: list[tuple[str, list[str], bytes | None]] = []
        self.host = ""
        self.refuse: str | None = None  # "validate" | "reload" | "entry-apply" | "connect"
        self.serving: set[str] = set()  # names Caddy serves right now
        self.loaded: dict | None = None
        self.issues = True  # whether a certificate arrives
        self.asked: list[dict] = []  # what was to be counted
        self.counts = True
        self.looked: list[tuple[str, dict]] = []  # whose certificate was to be read, from where
        self.version = "2.11.9"  # what Caddy in the entry's container reports
        self.unreached: set[str] = set()  # names whose application the entry cannot reach
        self.limited: set[str] = set()  # names Caddy refuses outside their ranges (403)
        self.target: dict = {"found": {"check": "public", "name": "target.example.org"}}
        self.down: set[str] = set()  # address:port the entry's network does not reach
        self.stopped = False  # the entry's container: stopped, as during its backup
        self.unsaid = False  # an inspect that answers nothing about whether it runs
        self.gone = False  # the host: not reachable
        self.joined: set[str] = set()  # networks the entry's container was connected to
        # Entry hosts that fail: "attach"/"reload" host ids. What each entry serves is kept
        # per host, as a Caddy that was not reached keeps what it had.
        self.broken: set[str] = set()
        self.lost: set[str] = set()  # hosts where the reload answers nothing (it may have run)
        self.per_host: dict[str, set[str]] = {}
        self.split = False  # two entries: each answers for what it loaded itself

    def on(self, host_id: str) -> "Hosts":
        self.host = host_id
        return self

    async def run(self, argv, input_data=None, check=True, timeout=None, **_):
        self.calls.append((self.host, list(argv), input_data))

        def answer(code=0, out="", err=""):
            return Result(list(argv), code, out, err)

        if self.gone and argv[0] == "podman":
            return answer(255, err="ssh: connect to host: No route to host")

        if argv[-1] == "entry-requests":
            if not self.counts:
                return answer(1, err="no such volume")
            asked = json.loads(input_data)
            self.asked.append(asked)
            counts = {n: 7 for n in asked["names"] if n == "media.example.org"}
            return answer(out=json.dumps({"inode": 5, "offset": asked["offset"] + 100,
                                          "counts": counts}))  # fmt: skip
        if argv[-1] == "entry-certificate":
            asked = json.loads(input_data)
            self.looked.append((self.host, asked))
            if asked["trust"] and "ok" not in self.target:
                return answer(out='{"ok": true}')
            return answer(out=json.dumps(self.target))
        if argv[-1] == "entry-apply":
            if self.refuse == "entry-apply":
                return answer(1, err="nft: syntax error")
            return answer(out="ok")
        if argv[:3] == ["podman", "container", "inspect"] and "Networks" in argv[4]:
            return answer(out=" ".join(sorted({"opstend-wl-entry", *self.joined})) + "\n")
        if argv[:3] == ["podman", "container", "inspect"] and self.unsaid:
            return answer()
        if argv[:3] == ["podman", "container", "inspect"]:
            return (
                answer(125, err="Error: no such container")
                if self.stopped
                else answer(out="true\n")
            )
        if argv[:3] == ["podman", "exec", "-i"]:
            step = argv[5]
            if self.host in self.broken:
                return answer(1, err="Error: no container with name or ID")
            if self.stopped:
                return answer(125)
            if step == "version":
                return answer(out=f"v{self.version} h1:abc=\n")
            if self.refuse == step:
                return answer(1, err='Error: loading http app module: unknown field "x"')
            if step == "reload":
                self.loaded = json.loads(input_data)
                served = self.loaded["apps"]["http"]["servers"]["entry"]["routes"]
                names = {r["match"][0]["host"][0] for r in served if "match" in r}
                self.serving = names if self.issues else set()
                self.per_host[self.host] = set(self.serving)
                if self.host in self.lost:
                    raise TimeoutError("no answer")
                self.limited = {
                    r["match"][0]["host"][0]
                    for r in served
                    if "match" in r and len(r["handle"][0]["routes"]) > 1
                }
            return answer()
        if argv[:3] == ["podman", "network", "create"] and self.refuse in ("made", "full"):
            said = "network name x already used: network already exists"
            return answer(125, err=said if self.refuse == "made" else "no space left on device")
        if argv[:3] == ["podman", "network", "connect"] and self.refuse == "connect":
            return answer(125, err="Error: no container with name")
        if argv[:3] == ["podman", "network", "connect"] and argv[-1] == "entry-server":
            self.joined.add(argv[-2])
        if argv[:2] == ["podman", "run"] and "--connect-to" in argv:
            name = argv[-1].removeprefix("https://").strip("/")
            serving = self.per_host.get(self.host, set()) if self.split else self.serving
            serving = set() if self.stopped else serving  # nothing answers then
            if name in serving and name in self.limited:
                # The probe is outside the ranges: Caddy's range check answers.
                return answer(out="\n403", err=CERT)
            if name in serving:
                return answer(out="\n502" if name in self.unreached else "\n200", err=CERT)
            if self.loaded is not None and not self.issues:
                return answer(35, out="\n000", err="curl: (35) TLS alert, internal error (592)")
            return answer(out="\n421", err=CERT)
        if argv[:2] == ["podman", "run"] and argv[-1].startswith(("http://", "https://")):
            target = argv[-1].split("://")[1].strip("/")
            name = target.rpartition(":")[0]
            networks = [argv[i + 1] for i, a in enumerate(argv) if a == "--network"]
            # A container's name resolves only in a network it was joined to.
            if not name[:1].isdigit() and f"opstend-link-entry-{name.rpartition('-')[0]}" not in (
                networks
            ):
                return answer(6, out="\n000", err="curl: (6) Could not resolve host: " + name)
            if target in self.down:
                return answer(28, out="\n000", err="curl: (28) Connection timed out after 10002 ms")
            return answer(out="\n200")
        if argv[:2] == ["podman", "logs"]:
            return answer(
                out='{"level":"error","msg":"could not get certificate","identifier":'
                '"media.example.org","error":"HTTP 403 urn:ietf:params:acme:error:'
                'unauthorized - no valid A records found for media.example.org"}\n'
            )
        return answer()

    def did(self, *words: str) -> list[list[str]]:
        return [argv for _, argv, _ in self.calls if all(w in argv for w in words)]


def host(host_id: str, address: str) -> dict:
    return Host(
        id=host_id, name=host_id.split(":")[1], platform=Platform.LINUX, address=address
    ).model_dump(mode="json")


def app(workload_id: str, host_id: str, exposure: str = "public") -> dict:
    w = CATALOG["whoami"].instantiate(workload_id, workload_id.title(), {}, {})
    w.host_id, w.state = host_id, WorkloadState.RUNNING
    doc = w.model_dump(mode="json")
    doc["services"][0]["ports"][0]["exposure"] = exposure
    return doc


def entry(workload_id: str = "entry", host_id: str = EDGE, **settings) -> dict:
    values = {"public_addresses": "203.0.113.7", **settings}
    w = CATALOG["caddy"].instantiate(workload_id, "Public entry", values, {})
    w.host_id, w.state = host_id, WorkloadState.RUNNING
    return w.model_dump(mode="json")


class World:
    def __init__(self, *workloads: dict, hosts=((EDGE, "192.168.1.20"), (HOME, "192.168.1.21"))):
        self.store = Store()
        for host_id, address in hosts:
            self.store.put("host", host_id, host(host_id, address))
        for doc in workloads:
            self.store.put("workload", doc["id"], doc)
        self.hosts = Hosts()
        self.passages: list | None = None

        async def write(command):
            return self.store.apply(command)

        async def resolver(name):
            return ["203.0.113.7"], []

        world = self

        class Vpn:
            async def set_passages(self, passages):
                world.passages = passages

        self.ctx = service.Ctx(
            store=self.store,
            write=write,
            runner=self.hosts.on,
            adapters=lambda: CATALOG,
            vpn=Vpn,
            wait=0,
            resolver=resolver,
        )

    def desired(self):
        return service.desired(self.store, CATALOG)

    def new(self, workload_id="media", hostname="media.example.org", **kw) -> dict:
        from opstend.workloads.models import Workload

        w = Workload.model_validate(self.store.get("workload", workload_id))
        fields = {"access": [], "certificate": "acme", "max_upload_mb": 1024, "user": "anna"}
        doc = service.document(
            self.store, w, service="web", port=80, hostname=hostname, **{**fields, **kw}
        )
        return {"publication": doc["id"], "document": doc}

    async def publish(self, **kw) -> dict:
        p = self.new(**kw)
        result = await service.run(self.ctx, "publication.publish", p)
        return {"p": p, "result": result}

    def stored(self, pub_id="pub-media-example-org"):
        return self.store.get("publication", pub_id)


def routes(document: dict) -> dict[str, str]:
    out = {}
    for r in document["apps"]["http"]["servers"]["entry"]["routes"]:
        if "match" in r:
            proxy = r["handle"][0]["routes"][-1]["handle"][-1]
            out[r["match"][0]["host"][0]] = proxy["upstreams"][0]["dial"]
    return out


# --- what the hosts are given ---------------------------------------------------------


async def test_an_entry_in_front_of_an_application_on_another_host():
    world = World(entry(), app("media", HOME))
    await world.publish()
    want = world.desired()
    assert routes(want.configs["entry"]) == {"media.example.org": "192.168.1.21:80"}
    # The entry's network gets one way out; the application's port takes the entry only.
    assert want.rules[EDGE] == HostRules(
        reach=[Reach(network="opstend-wl-entry", address="192.168.1.21", port=80)]
    )
    assert want.rules[HOME] == HostRules(
        guards=[Guard(address="192.168.1.21", port=80, sources=("192.168.1.20",))]
    )
    assert want.links == {"entry": []} and want.passages == [] and want.problems == {}


async def test_entry_and_application_on_one_host_talk_over_a_network_of_their_own():
    world = World(entry(host_id=HOME), app("media", HOME))
    await world.publish()
    want = world.desired()
    assert routes(want.configs["entry"]) == {"media.example.org": "media-web:80"}
    link = want.links["entry"]
    assert [(c.to_workload, c.to_service, c.port, c.reason) for c in link] == [
        ("media", "web", 80, "public entry")
    ]
    # Nothing passes the host, so nobody but the entry opens the published port.
    assert want.rules[HOME] == HostRules(guards=[Guard(address="192.168.1.21", port=80)])
    network = "opstend-link-entry-media"
    assert world.hosts.did("network", "create", "--internal", network)
    assert world.hosts.did("connect", "--alias", "media-web", network, "media-web")
    assert world.hosts.did("connect", network, "entry-server")
    # The new network is closed to the host before anything is connected to it.
    steps = [argv[-1] if argv[-1] == "isolate" else argv[2] for _, argv, _ in world.hosts.calls
             if argv[-1] == "isolate" or argv[:2] == ["podman", "network"]]  # fmt: skip
    assert steps == ["create", "isolate", "connect", "connect"]
    # The path is part of the entry, so that building it again connects it again.
    kept = world.store.get("workload", "entry")["connections"]
    assert [c["to_workload"] for c in kept] == ["media"]
    # Withdrawn: both leave the network, then it goes. Never by force - Podman would
    # remove the entry and the application with it.
    await service.run(world.ctx, "publication.withdraw", {"publication": "pub-media-example-org"})
    left = [argv[2:] for _, argv, _ in world.hosts.calls
            if argv[:2] == ["podman", "network"] and argv[2] in ("disconnect", "rm")]  # fmt: skip
    assert left == [
        ["disconnect", "-f", network, "entry-server"],
        ["disconnect", "-f", network, "media-web"],
        ["rm", network],
    ]
    ends = [argv[-1] for _, argv, _ in world.hosts.calls if argv[-1] in ("isolate", network)]
    assert ends[-1] == "isolate", "no rule of the host names a network that is gone"


async def test_a_port_for_the_local_network_stays_open_to_it_when_published():
    world = World(entry(), app("media", HOME, exposure="lan"))
    await world.publish()
    want = world.desired()
    assert HOME not in want.rules, "no guard: the local network keeps reaching it"
    assert want.rules[EDGE].reach and not want.rules[EDGE].guards


def with_vpn(world: World, access="cluster"):
    world.store.put("node", "n-edge", {"id": "n-edge", "host_id": EDGE, "address": "203.0.113.7"})
    world.store.put("node", "n-hub", {"id": "n-hub", "host_id": "linux:hub",
                                      "address": "192.168.1.11"})  # fmt: skip
    world.store.put("vpn", "site", {
        "id": "site", "subnet": "10.213.0.0/24", "hub_node": "n-hub",
        "vip": "192.168.1.250/24", "endpoint": "192.168.1.250:51820", "public_key": "k",
        "networks": ["192.168.1.0/24"],
        "peers": [{"name": "edge", "public_key": "p", "address": "10.213.0.2",
                   "direction": "hub_dials", "node_id": "n-edge", "access": access}],
    })  # fmt: skip


def test_opstend_believes_forwarded_addresses_only_from_entry_tunnels():
    world = World(
        entry(), app("media", HOME),
        hosts=((EDGE, "203.0.113.7"), (HOME, "192.168.1.21"), ("linux:hub", "192.168.1.11")),
    )  # fmt: skip
    assert service.tunnel_addresses(world.store) == frozenset()  # no VPN: nobody
    with_vpn(world)
    # The entry's tunnel address only; never the hub's own address.
    assert service.tunnel_addresses(world.store) == frozenset({"10.213.0.2"})


async def test_an_entry_outside_reaches_the_application_at_home_through_the_vpn():
    world = World(
        entry(), app("media", HOME),
        hosts=((EDGE, "203.0.113.7"), (HOME, "192.168.1.21"), ("linux:hub", "192.168.1.11")),
    )  # fmt: skip
    with_vpn(world)
    await world.publish()
    want = world.desired()
    # A peer that may reach only OpsTend gets a way to this one port, and no other.
    assert want.passages == [("10.213.0.2", "192.168.1.21", 80)]
    assert world.passages == [manager.Passage(peer="10.213.0.2", target="192.168.1.21", port=80)]
    # At the application's host the requests arrive from the tunnel or from the hub.
    assert want.rules[HOME].guards == [
        Guard(address="192.168.1.21", port=80,
              sources=("10.213.0.2", "192.168.1.11", "203.0.113.7"))
    ]  # fmt: skip
    # Withdrawn: the passage and the guard go away again.
    await service.run(world.ctx, "publication.withdraw", {"publication": "pub-media-example-org"})
    assert world.passages == [] and world.desired().rules == {}


async def test_a_peer_whose_node_was_not_recorded_still_gets_its_passage():
    # Found live: an external node whose VPN peer had no node_id got no passage, so the
    # hub dropped every request of its entry and each name answered 502.
    world = World(
        entry(), app("media", HOME),
        hosts=((EDGE, "10.213.0.2"), (HOME, "192.168.1.21"), ("linux:hub", "192.168.1.11")),
    )  # fmt: skip
    with_vpn(world)
    vpn = world.store.get("vpn", "site")
    vpn["peers"][0]["node_id"] = None
    world.store.put("vpn", "site", vpn)
    world.store.put("node", "n-edge", {"id": "n-edge", "host_id": EDGE, "address": "10.213.0.2"})
    await world.publish()
    assert world.desired().passages == [("10.213.0.2", "192.168.1.21", 80)]


async def test_a_peer_with_access_to_the_network_needs_no_passage():
    world = World(
        entry(), app("media", HOME), hosts=((EDGE, "203.0.113.7"), (HOME, "192.168.1.21"))
    )
    with_vpn(world, access="network")
    await world.publish()
    assert world.desired().passages == [] and world.passages is None


async def test_an_own_authority_known_by_name_is_looked_up_for_its_single_way_out():
    world = World(
        entry(acme_directory="https://ca.home.example:9000/acme/acme/directory"),
        app("media", HOME),
    )
    assert world.desired().rules == {}, "nothing is known about the name yet"
    seen = {"ca.home.example": ["192.168.1.30", "203.0.113.9"]}

    async def resolver(name):
        return seen.get(name, ["203.0.113.7"]), []

    world.ctx.resolver = resolver
    await world.publish()
    # Only the address a sealed-in container cannot reach by itself gets a way out.
    ways = [(r.address, r.port) for r in world.desired().rules[EDGE].reach]
    assert ways == [("192.168.1.21", 80), ("192.168.1.30", 9000)]
    assert not service.stale(world.store, CATALOG)
    # The name leads elsewhere: the entry is out of date until it is told.
    seen["ca.home.example"] = ["192.168.1.31"]
    await service.observe(world.ctx, force=True)
    assert service.stale(world.store, CATALOG)
    await service.sync(world.ctx)
    assert "192.168.1.31" in [r.address for r in world.desired().rules[EDGE].reach]
    # A name that cannot be looked up for a moment keeps the way it had.
    seen["ca.home.example"] = []
    assert not await service.look_up_authority(world.ctx)
    assert service.authority_addresses(world.store) == {"ca.home.example": ["192.168.1.31"]}


async def test_an_entry_outside_reaches_an_own_authority_at_home_through_the_vpn():
    world = World(
        entry(acme_directory="https://192.168.1.30:9000/acme/acme/directory"),
        app("media", HOME),
        hosts=((EDGE, "203.0.113.7"), (HOME, "192.168.1.21"), ("linux:hub", "192.168.1.11")),
    )
    with_vpn(world)
    assert ("10.213.0.2", "192.168.1.30", 9000) in world.desired().passages


async def test_an_own_authority_in_a_private_network_gets_a_single_way_out():
    world = World(
        entry(acme_directory="https://192.168.1.30:9000/acme/acme/directory",
              acme_root="-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"),
        app("media", HOME),
    )  # fmt: skip
    want = world.desired()
    assert want.rules[EDGE].reach == [
        Reach(network="opstend-wl-entry", address="192.168.1.30", port=9000)
    ]
    issuer = {"module": "acme", "ca": "https://192.168.1.30:9000/acme/acme/directory",
              "trusted_roots_pem_files": ["/etc/caddy/acme-roots.pem"]}  # fmt: skip
    await world.publish()
    policies = world.desired().configs["entry"]["apps"]["tls"]["automation"]["policies"]
    assert policies[0]["issuers"] == [issuer]


async def test_two_entries_serve_the_same_names():
    world = World(entry(), entry("entry-2", HOME), app("media", HOME))
    await world.publish()
    want = world.desired()
    assert routes(want.configs["entry"]) == {"media.example.org": "192.168.1.21:80"}
    assert routes(want.configs["entry-2"]) == {"media.example.org": "media-web:80"}
    assert len(world.hosts.did("caddy", "reload")) == 2


async def test_what_cannot_be_served_is_left_out_and_named():
    world = World(entry(), app("media", HOME), app("wiki", HOME))
    await world.publish()
    await world.publish(workload_id="wiki", hostname="wiki.example.org")
    doc = world.store.get("workload", "wiki")
    closeoff.close(doc)
    world.store.put("workload", "wiki", doc)
    world.store.delete("workload", "media")
    want = world.desired()
    assert routes(want.configs["entry"]) == {}
    assert "closed off" in want.problems["pub-wiki-example-org"]
    assert "no longer exists" in want.problems["pub-media-example-org"]


# --- the steps and their order ----------------------------------------------------------


async def test_publishing_sets_the_firewall_before_caddy_loads_and_caddy_checks_first():
    world = World(entry(), app("media", HOME))
    done = await world.publish()
    order = [
        (where, "entry-apply" if argv[-1] == "entry-apply" else argv[5])
        for where, argv, _ in world.hosts.calls
        if argv[-1] == "entry-apply" or argv[:2] == ["podman", "exec"]
    ]
    assert order == [(EDGE, "entry-apply"), (HOME, "entry-apply"),
                     (EDGE, "validate"), (EDGE, "reload"), (EDGE, "version")]  # fmt: skip
    validate = world.hosts.did("caddy", "validate")[0]
    assert validate == ["podman", "exec", "-i", "entry-server", "caddy", "validate",
                        "--config", "-"]  # fmt: skip
    reload = world.hosts.did("caddy", "reload")[0]
    assert reload[-2:] == ["--address", "unix//tmp/caddy-admin.sock"]
    sent = next(data for _, argv, data in world.hosts.calls if "reload" in argv)
    assert sent.decode() == caddy.text(world.desired().configs["entry"]), "the exact bytes"
    rules = next(data for where, argv, data in world.hosts.calls
                 if argv[-1] == "entry-apply" and where == HOME)  # fmt: skip
    assert HostRules.model_validate_json(rules) == world.desired().rules[HOME]
    assert world.stored()["state"] == "live" and world.stored()["proxy_host"] == EDGE
    assert not service.stale(world.store, CATALOG)
    assert await service.verify(world.ctx, "publication.publish", done["p"], done["result"])
    seen = world.stored()["status"]
    assert seen["serving"] and seen["dns_ok"] and seen["requests"] == 7
    assert seen["certificate_until"].startswith("2099-01-30")
    assert "Let's Encrypt" in seen["certificate_issuer"]


async def test_an_expired_certificate_is_said_although_the_entry_still_answers(monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "CERT", CERT.replace("2099", "2020"))
    world = World(entry(), app("media", HOME))
    done = await world.publish()
    await service.verify(world.ctx, "publication.publish", done["p"], done["result"])
    seen = world.stored()["status"]
    assert seen["serving"], "Caddy goes on serving what it has"
    assert "expired on 2020-01-30" in seen["error"]
    assert not world.stored()["hsts"]


async def test_a_configuration_caddy_refuses_never_replaces_the_one_in_use():
    world = World(entry(), app("media", HOME), app("wiki", HOME))
    await world.publish()
    in_use = world.hosts.loaded
    world.hosts.refuse = "validate"
    with pytest.raises(service.EntryError) as refused:
        await world.publish(workload_id="wiki", hostname="wiki.example.org")
    assert "the one in use stays" in str(refused.value) and "unknown field" in str(refused.value)
    assert world.hosts.loaded == in_use and len(world.hosts.did("caddy", "reload")) == 1
    assert world.stored("pub-wiki-example-org") is None, "nothing half stored"
    assert world.stored()["state"] == "live"
    # The same when Caddy accepts the file but cannot load it.
    world.hosts.refuse = "reload"
    with pytest.raises(service.EntryError):
        await world.publish(workload_id="wiki", hostname="wiki.example.org")
    assert world.hosts.loaded == in_use and world.stored("pub-wiki-example-org") is None


async def test_a_stopped_entry_is_named_instead_of_no_answer():
    # #717: the entry's backup stops its container; what a person reads says that, and a
    # configuration Caddy refuses is still told with Caddy's own sentence.
    world = World(entry(), app("media", HOME))
    world.hosts.stopped = True
    with pytest.raises(service.EntryError, match="is not running") as told:
        await service.run(world.ctx, "publication.publish", world.new())
    assert "no answer" not in str(told.value)
    world.hosts.stopped, world.hosts.refuse = False, "validate"
    with pytest.raises(service.EntryError, match=r'Caddy refused.*unknown field "x"'):
        await service.run(world.ctx, "publication.publish", world.new())


async def test_caddys_answer_stays_unless_podman_says_the_entry_is_down():
    world = World(entry(), app("media", HOME))
    world.hosts.unsaid, world.hosts.refuse = True, "validate"
    with pytest.raises(service.EntryError, match=r'Caddy refused.*unknown field "x"'):
        await service.run(world.ctx, "publication.publish", world.new())


async def test_a_host_whose_firewall_cannot_be_set_stops_publishing_but_not_withdrawing():
    world = World(entry(), app("media", HOME))
    world.hosts.refuse = "entry-apply"
    with pytest.raises(service.EntryError) as stopped:
        await world.publish()
    assert "firewall" in str(stopped.value) and world.stored() is None
    assert not world.hosts.did("caddy", "reload"), "Caddy never saw the route"
    world.hosts.refuse = None
    await world.publish()
    world.hosts.refuse = "entry-apply"
    result = await service.run(
        world.ctx, "publication.withdraw", {"publication": "pub-media-example-org"}
    )
    assert world.stored()["state"] == "withdrawn" and world.hosts.serving == set()
    assert result["before"]["state"] == "live"
    # What the hosts could not be given is known: OpsTend brings it up to date later.
    assert service.stale(world.store, CATALOG)


async def test_a_name_that_gets_no_certificate_fails_the_check_with_caddys_reason():
    world = World(entry(), app("media", HOME))
    world.hosts.issues = False
    done = await world.publish()
    with pytest.raises(service.EntryError) as failed:
        await service.verify(world.ctx, "publication.publish", done["p"], done["result"])
    assert "no valid A records" in str(failed.value)
    # The job engine then takes the way back: the name is gone again, also at the entry.
    await service.undo(world.ctx, "publication.publish", done["p"], done["result"])
    assert world.stored() is None and routes(world.hosts.loaded) == {}
    assert world.desired().rules == {}


async def test_an_authority_that_cannot_be_reached_is_named_in_plain_words():
    # As Caddy logs it with its ACME server stopped (seen in the lab).
    said = (
        "[media.example.org] Obtain: [media.example.org] creating new order: fetching new nonce "
        'from server: performing request: Head "https://ca.example.org:14000/nonce-plz": dial tcp '
        "192.0.2.5:14000: connect: connection refused (ca=https://ca.example.org:14000/dir)"
    )
    world = World(entry(), app("media", HOME))
    world.hosts.issues = False
    run = world.hosts.run

    async def logs(argv, **kw):
        result = await run(argv, **kw)
        if argv[:2] == ["podman", "logs"]:
            line = {"level": "error", "identifier": "media.example.org", "error": said}
            result.stdout = json.dumps(line, separators=(",", ":")) + "\n"
        return result

    world.hosts.run = logs
    done = await world.publish()
    with pytest.raises(service.EntryError) as failed:
        await service.verify(world.ctx, "publication.publish", done["p"], done["result"])
    text = str(failed.value)
    assert (
        "The entry cannot reach the certificate authority https://ca.example.org:14000/dir" in text
    )
    assert "can then be published again" in text, "what a person can do"
    assert "connection refused" in text, "what Caddy said stays"


async def test_withdrawing_is_checked_from_the_entry_and_can_be_taken_back():
    world = World(entry(), app("media", HOME))
    await world.publish()
    p = {"publication": "pub-media-example-org"}
    result = await service.run(world.ctx, "publication.withdraw", p)
    assert routes(world.hosts.loaded) == {} and world.stored()["state"] == "withdrawn"
    assert await service.verify(world.ctx, "publication.withdraw", p, result)
    assert world.hosts.did("--connect-to", "media.example.org:443:server:443")
    assert world.desired().rules == {}, "the port is no longer kept for the entry"
    await service.undo(world.ctx, "publication.withdraw", p, result)
    assert world.stored()["state"] == "live"
    assert routes(world.hosts.loaded) == {"media.example.org": "192.168.1.21:80"}
    # A withdrawal that did not take: the name still answers, the check says no.
    result = await service.run(world.ctx, "publication.withdraw", p)
    world.hosts.serving = {"media.example.org"}
    assert not (await service._serving(world.ctx, "media.example.org", False, 0))[0]


async def test_removing_and_its_way_back():
    world = World(entry(), app("media", HOME))
    await world.publish()
    p = {"publication": "pub-media-example-org"}
    result = await service.run(world.ctx, "publication.remove", p)
    assert world.stored() is None and routes(world.hosts.loaded) == {}
    assert await service.verify(world.ctx, "publication.remove", p, result)
    await service.undo(world.ctx, "publication.remove", p, result)
    assert world.stored()["hostname"] == "media.example.org"
    assert routes(world.hosts.loaded) == {"media.example.org": "192.168.1.21:80"}
    with pytest.raises(service.EntryError):
        await service.run(world.ctx, "publication.remove", {"publication": "pub-nothing"})


async def test_a_name_is_published_once_and_never_without_an_entry():
    world = World(entry(), app("media", HOME), app("wiki", HOME))
    await world.publish()
    again = world.new(workload_id="wiki")
    again["document"]["hostname"] = "media.example.org"
    with pytest.raises(service.EntryError) as taken:
        await service.run(world.ctx, "publication.publish", again)
    assert "used by another entry" in str(taken.value)
    alone = World(app("media", HOME))
    with pytest.raises(service.EntryError) as none:
        await alone.publish()
    assert "There is no public entry" in str(none.value) and alone.stored() is None


async def test_the_entry_itself_and_a_sandbox_are_never_published():
    world = World(entry(), app("media", HOME))
    from opstend.workloads.models import Workload

    with pytest.raises(ValueError, match="itself"):
        service.document(
            world.store, Workload.model_validate(world.store.get("workload", "entry")),
            service="server", port=443, hostname="x.example.org", access=[],
            certificate="acme", max_upload_mb=1, user="anna",
        )  # fmt: skip
    doc = world.store.get("workload", "media")
    doc["environment"] = "sandbox"
    world.store.put("workload", "media", doc)
    with pytest.raises(ValueError, match="sandbox"):
        world.new()
    with pytest.raises(ValueError, match="address range"):
        World(entry(), app("media", HOME)).new(access=["everyone"])


async def test_with_a_reverse_proxy_of_your_own_opstend_only_keeps_the_list():
    world = World(app("media", HOME))
    world.store.set_meta(service.PROVIDER, "external")
    done = await world.publish()
    assert world.stored()["target"] == "192.168.1.21:80" and world.stored()["proxy_host"] == ""
    assert world.hosts.calls == [], "no host is touched"
    assert await service.verify(world.ctx, "publication.publish", done["p"], done["result"])
    assert world.desired().rules == {} and not service.stale(world.store, CATALOG)


# --- keeping up -----------------------------------------------------------------------


async def test_releasing_an_entry_takes_its_rules_from_the_hosts_first():
    world = World(entry(), app("media", HOME))
    await world.publish()
    world.hosts.calls.clear()
    await service.run(world.ctx, "entry.release", {"workload": "entry"})
    cleared = {where: HostRules.model_validate_json(data)
               for where, argv, data in world.hosts.calls if argv[-1] == "entry-apply"}  # fmt: skip
    assert cleared == {EDGE: HostRules(), HOME: HostRules()}
    assert not world.hosts.did("caddy", "reload"), "the entry that goes is not loaded again"
    assert await service.verify(world.ctx, "entry.release", {"workload": "entry"}, {})


async def test_an_application_that_moved_is_followed_and_a_failure_leaves_the_entry_stale():
    world = World(entry(), app("media", HOME))
    await world.publish()
    moved = world.store.get("workload", "media")
    moved["host_id"] = EDGE
    world.store.put("workload", "media", moved)
    assert service.stale(world.store, CATALOG)
    await service.follow(world.ctx, "media")
    assert routes(world.hosts.loaded) == {"media.example.org": "media-web:80"}
    assert not service.stale(world.store, CATALOG)
    # An application without a public entry concerns no host.
    world.store.put("workload", "wiki", app("wiki", HOME))
    world.hosts.calls.clear()
    assert await service.follow(world.ctx, "wiki") == {} and world.hosts.calls == []
    # Following never fails the job it follows; the entry then counts as out of date.
    world.hosts.refuse = "validate"
    moved["host_id"] = HOME
    world.store.put("workload", "media", moved)
    assert await service.follow(world.ctx, "media") == {}
    assert service.stale(world.store, CATALOG)
    world.hosts.refuse = None
    await service.run(world.ctx, "entry.apply", {})
    assert await service.verify(world.ctx, "entry.apply", {}, {})


async def test_hsts_is_turned_on_only_after_a_certificate_of_the_authority_was_seen():
    world = World(entry(), app("media", HOME))
    await world.publish()
    assert world.stored()["hsts"] is False
    assert "Strict-Transport-Security" not in json.dumps(world.hosts.loaded)
    assert await service.observe(world.ctx, force=True) == 1
    assert world.stored()["hsts"] is True
    assert service.stale(world.store, CATALOG), "the next load carries the header"
    await service.run(world.ctx, "entry.apply", {})
    assert "Strict-Transport-Security" in json.dumps(world.hosts.loaded)
    # Looked at a moment ago: not again.
    assert await service.observe(world.ctx) == 0


async def test_requests_are_counted_from_the_entrys_log_and_never_twice():
    world = World(entry(), app("media", HOME), app("wiki", HOME))
    done = await world.publish()
    await world.publish(workload_id="wiki", hostname="wiki.example.org")
    await service.verify(world.ctx, "publication.publish", done["p"], done["result"])
    assert world.hosts.asked[-1] == {
        "workload": "entry", "inode": 0, "offset": 0,
        "names": ["media.example.org", "wiki.example.org"],
    }  # fmt: skip
    assert world.stored()["status"]["requests"] == 7
    # The other name was not looked at, and no request for it was seen.
    assert world.stored("pub-wiki-example-org")["status"]["requests"] is None
    assert await service.observe(world.ctx, force=True) == 2
    assert world.hosts.asked[-1]["inode"] == 5 and world.hosts.asked[-1]["offset"] == 100
    assert world.stored()["status"]["requests"] == 14, "added to what was counted before"
    assert world.stored("pub-wiki-example-org")["status"]["requests"] == 0
    assert json.loads(world.store.meta(service.COUNTED)) == {"entry": {"inode": 5, "offset": 200}}
    # A host that does not answer: nothing is lost, the count goes on from where it stopped.
    world.hosts.counts = False
    await service.observe(world.ctx, force=True)
    assert world.stored()["status"]["requests"] == 14
    assert json.loads(world.store.meta(service.COUNTED))["entry"]["offset"] == 200


async def test_what_the_watch_sees_when_a_name_stops_answering():
    world = World(entry(), app("media", HOME))
    await world.publish()
    world.hosts.serving = set()
    world.hosts.issues = False

    async def elsewhere(name):
        return ["198.51.100.9"], []

    world.ctx.resolver = elsewhere
    await service.observe(world.ctx, force=True)
    seen = world.stored()["status"]
    assert seen["serving"] is False and seen["dns_ok"] is False
    # Found in the lab: the page showed the error of the connection ("TLS alert") where
    # the entry's log had the reason the certificate authority gave.
    assert seen["addresses"] == ["198.51.100.9"]
    assert "no valid A records" in seen["error"] and "TLS alert" not in seen["error"]
    assert world.stored()["hsts"] is False


async def test_a_name_whose_application_the_entry_cannot_reach_is_not_published():
    # Found live: the certificate arrived, the job said "done and confirmed", and every
    # request got 502 because the way from the entry to the application was closed.
    world = World(entry(), app("media", HOME))
    world.hosts.unreached = {"media.example.org"}
    p = world.new()
    await service.run(world.ctx, "publication.publish", p)
    with pytest.raises(service.EntryError, match="does not reach the application"):
        await service.verify(world.ctx, "publication.publish", p, {})
    assert world.stored() is None, "taken back, nothing half done stays"


async def test_the_watch_says_when_the_entry_no_longer_reaches_the_application():
    world = World(entry(), app("media", HOME))
    await world.publish()
    world.hosts.unreached = {"media.example.org"}
    await service.observe(world.ctx, force=True)
    seen = world.stored()["status"]
    assert seen["serving"] is True, "the name is still served, with its certificate"
    assert "does not reach the application" in seen["error"] and "502" in seen["error"]


async def test_a_name_limited_to_ranges_on_the_entrys_own_host_stays_published():
    # #656: the way to the application is asked where its name resolves, the network the
    # entry reaches it through; outside the ranges the entry goes on refusing.
    world = World(entry(), app("media", EDGE, exposure="lan"))
    p = world.new(access=["192.168.7.0/24"])
    await service.run(world.ctx, "publication.publish", p)
    assert await service.verify(world.ctx, "publication.publish", p, {})
    assert world.stored()["status"]["serving"] is True
    config = world.hosts.loaded["apps"]["http"]["servers"]["entry"]["routes"]
    limited = next(
        r for r in config if r.get("match", [{}])[0].get("host") == ["media.example.org"]
    )
    assert "192.168.7.0/24" in json.dumps(limited), "the limit stays in Caddy"


async def test_the_probe_is_red_when_the_entry_is_not_in_the_shared_network():
    # #656: the application answers in that network, but the entry is not part of it (its
    # container was made anew): the probe asks only where the entry itself can ask.
    world = World(entry(), app("media", EDGE, exposure="lan"))
    p = world.new(access=["192.168.7.0/24"])
    await service.run(world.ctx, "publication.publish", p)
    world.hosts.joined.clear()
    with pytest.raises(service.EntryError, match="does not reach the application"):
        await service.verify(world.ctx, "publication.publish", p, {})


@pytest.mark.parametrize("state", ["backing-up", "updating"])
async def test_a_publication_is_prepared_while_the_entry_is_backed_up_or_updated(state):
    # #717: the job waits for it, so it is not refused when it is made.
    world = World(entry(), app("media", HOME))
    doc = world.store.get("workload", "entry")
    world.store.put("workload", "entry", {**doc, "state": state})
    found = await service.checks(world.ctx, "media.example.org", "internal")
    assert not [c for c in found if c.id == "entry" and not c.ok]
    world.store.put("workload", "entry", {**doc, "state": "stopped"})
    found = await service.checks(world.ctx, "media.example.org", "internal")
    assert [c for c in found if c.id == "entry" and not c.ok], "a stopped entry is still said"


# --- reading what curl saw --------------------------------------------------------------


def test_the_probe_reads_status_certificate_and_errors():
    seen = service.parse_probe("\n200", CERT, 0)
    assert seen.serving and seen.code == 200
    assert seen.until == datetime(2099, 1, 30, 10, 0, tzinfo=UTC)
    assert seen.issuer == "C=US; O=Let's Encrypt; CN=E7"
    assert not service.parse_probe("\n421", CERT, 0).serving, "no application under the name"
    assert service.parse_probe("\n502", CERT, 0).serving, "the entry answers for the name"
    assert not service.parse_probe("\n502", CERT, 0).reached, "but not the application"
    assert not service.parse_probe("\n504", CERT, 0).reached
    assert service.parse_probe("\n200", CERT, 0).reached
    assert service.parse_probe("\n503", CERT, 0).reached, "the application's own answer"
    failed = service.parse_probe("\n000", "* connect\ncurl: (35) TLS alert, internal error", 35)
    assert not failed.serving and failed.error.startswith("curl: (35)")
    assert service.parse_probe("", "", 7).error == "curl exit 7"


def test_the_probe_runs_sealed_in_the_entrys_own_network():
    from opstend.workloads.models import Workload

    argv = service._probe_argv(Workload.model_validate(entry()), "img@sha256:1", "a.example.org")
    assert argv[:6] == ["podman", "run", "--rm", "--network", "opstend-wl-entry", "--cap-drop=ALL"]
    assert "a.example.org:443:server:443" in argv and argv[-1] == "https://a.example.org/"


def test_the_slot_says_what_fills_it():
    world = World(app("media", HOME))
    assert service.provider(world.store, CATALOG) == "none"
    world.store.set_meta(service.PROVIDER, "external")
    assert service.provider(world.store, CATALOG) == "external"
    world.store.put("workload", "entry", entry())
    assert service.provider(world.store, CATALOG) == "managed"
    removed = {**entry("old"), "state": "removed"}
    world.store.put("workload", "old", removed)
    assert [e.id for e in service.entries(world.store, CATALOG)] == ["entry"]
    assert timedelta(minutes=1) < service.CHECK_EVERY


async def test_publishing_loads_hsts_in_the_same_job_once_the_certificate_was_seen():
    """Found in the lab: the name was published, HSTS was noted, and the entry then
    counted as out of date until OpsTend brought it up to date in a job of its own."""
    world = World(entry(), app("media", HOME))
    done = await world.publish()
    assert "Strict-Transport-Security" not in json.dumps(world.hosts.loaded)
    assert await service.verify(world.ctx, "publication.publish", done["p"], done["result"])
    assert world.stored()["hsts"] is True
    assert "Strict-Transport-Security" in json.dumps(world.hosts.loaded)
    assert not service.stale(world.store, CATALOG)


async def test_an_entry_that_is_being_set_up_is_not_brought_up_to_date_yet():
    """Found in the lab: between the preview of setting the entry up and its container
    running, OpsTend tried to load a configuration and failed with "no such container"."""
    world = World({**entry(), "state": "deploying"}, app("media", HOME))
    assert service.stale(world.store, CATALOG), "nothing was given to any host yet"
    assert not service.due(world.store, CATALOG)
    assert not service.overview(world.store, CATALOG)["stale"]
    doc = world.store.get("workload", "entry")
    world.store.put("workload", "entry", {**doc, "state": "running"})
    assert service.due(world.store, CATALOG)
    await service.run(world.ctx, "entry.apply", {})
    assert not service.due(world.store, CATALOG)


async def test_when_the_last_entry_goes_no_name_is_shown_as_answering():
    """Found in the lab: for minutes after the entry was removed, its public entries
    still showed the certificate and "answers" that were seen through it."""
    world = World(entry(), app("media", HOME))
    done = await world.publish()
    await service.verify(world.ctx, "publication.publish", done["p"], done["result"])
    assert world.stored()["status"]["serving"] is True
    await service.run(world.ctx, "entry.release", {"workload": "entry"})
    after = world.stored()
    assert after["state"] == "live", "kept: the next entry serves it again"
    assert after["status"]["serving"] is None and not after["status"]["certificate_until"]
    # With an entry again, the watch does not wait for its next round to look.
    assert await service.observe(world.ctx) == 1
    assert world.stored()["status"]["serving"] is True
    assert await service.observe(world.ctx) == 0


async def test_the_path_to_an_application_names_the_dns_servers_of_a_host_behind_the_directory():
    """A host whose resolv.conf asks the Directory first: the entry's network to the
    application forwards other names to the servers the host had (`resolver`)."""
    from opstend import agent, directory_resolver

    world = World(entry(host_id=HOME), app("media", HOME))
    world.store.put("node", "node-home", {"id": "node-home", "host_id": HOME})
    world.store.put("directory", directory_resolver.APPLIED,
                    {"nodes": {}, "containers": {"node-home": ["192.0.2.1"]}})  # fmt: skip
    await world.publish()
    (argv,) = world.hosts.did("network", "create", "opstend-link-entry-media")
    assert argv[-3:] == ["--dns", "192.0.2.1", "opstend-link-entry-media"]
    assert "--internal" in argv
    agent.check(argv)


# --- #874: whether the entry reaches the target ------------------------------------------


SIGN_IN_ANSWER = "\n302"  # the sign-in answers before the target is ever asked


async def _behind_sign_in() -> "World":
    """A published name whose sign-in answers every request: only a probe of the target
    itself can say whether the entry reaches it."""
    world = World(entry(), app("media", HOME))
    await world.publish()
    original = world.hosts.run

    async def run(argv, **kw):
        if "--connect-to" in argv and argv[-1].startswith("https://media."):
            return Result(list(argv), 0, SIGN_IN_ANSWER, CERT)
        return await original(argv, **kw)

    world.hosts.run = run
    return world


def _target(world: "World") -> str:
    return world.stored()["target"]


async def test_the_watch_says_that_the_target_cannot_be_reached_behind_a_sign_in():
    world = await _behind_sign_in()
    world.hosts.down = {_target(world)}
    await service.observe(world.ctx, force=True)
    seen = world.stored()["status"]
    assert seen["serving"] is True, "the entry answers for the name (with the sign-in)"
    assert seen["target_reached"] is False and seen["target_unreached"] == "timeout"
    assert _target(world) in seen["error"] and "timed out" in seen["error"]
    assert seen["i18n"]["error"], "kept as a template, so every reader gets their language"

    world.hosts.down = set()
    await service.observe(world.ctx, force=True)
    seen = world.stored()["status"]
    assert seen["target_reached"] is True and seen["target_unreached"] == ""
    assert seen["error"] == "" and "error" not in seen["i18n"]


@pytest.mark.parametrize(
    ("code", "said", "why", "word"),
    [
        (7, "* connect to 10.0.0.9 port 80 failed: Connection refused", "refused", "refused"),
        (7, "* connect to 10.0.0.9 port 80 failed: No route to host", "no_route", "no way"),
        (28, "curl: (28) Connection timed out after 5001 ms", "timeout", "timed out"),
    ],
)
async def test_the_reason_the_target_cannot_be_reached(code, said, why, word):
    world = await _behind_sign_in()
    inner = world.hosts.run

    async def run(argv, **kw):
        if argv[:2] == ["podman", "run"] and argv[-1].startswith("http://"):
            return Result(list(argv), code, "0.000000\n000", said)
        return await inner(argv, **kw)

    world.hosts.run = run
    await service.observe(world.ctx, force=True)
    seen = world.stored()["status"]
    assert seen["target_reached"] is False and seen["target_unreached"] == why
    assert word in seen["error"]


async def test_one_lost_connection_is_not_reported():
    world = await _behind_sign_in()
    inner, asked = world.hosts.run, []

    async def run(argv, **kw):
        if argv[:2] == ["podman", "run"] and argv[-1].startswith("http://"):
            asked.append(argv)
            if len(asked) == 1:
                return Result(list(argv), 28, "0.000000\n000", "curl: (28) timed out")
        return await inner(argv, **kw)

    world.hosts.run = run
    await service.observe(world.ctx, force=True)
    assert len(asked) == 2 and world.stored()["status"]["target_reached"] is True


async def test_a_target_that_answers_slowly_was_still_reached():
    world = await _behind_sign_in()
    inner = world.hosts.run

    async def run(argv, **kw):
        if argv[:2] == ["podman", "run"] and argv[-1].startswith("http://"):
            return Result(list(argv), 28, "0.004000\n000", "curl: (28) Operation timed out")
        return await inner(argv, **kw)

    world.hosts.run = run
    await service.observe(world.ctx, force=True)
    assert world.stored()["status"]["target_reached"] is True


async def test_a_probe_that_could_not_run_says_nothing_about_the_target():
    world = await _behind_sign_in()
    inner = world.hosts.run

    async def run(argv, **kw):
        if argv[:2] == ["podman", "run"] and argv[-1].startswith("http://"):
            return Result(list(argv), 125, "", "Error: unable to find image")
        return await inner(argv, **kw)

    world.hosts.run = run
    await service.observe(world.ctx, force=True)
    seen = world.stored()["status"]
    assert seen["target_reached"] is None and seen["error"] == ""


def test_a_status_from_before_says_nothing_about_the_target():
    assert PublicationStatus.model_validate({"serving": True}).target_reached is None


@pytest.mark.parametrize(("refuse", "said"), [("made", None), ("full", "no space left")])
async def test_only_a_network_that_is_there_already_is_passed_over_in_silence(refuse, said):
    world = World(entry(host_id=HOME), app("media", HOME))
    world.hosts.refuse = refuse
    if said is None:
        await world.publish()
    else:
        with pytest.raises(Exception, match=said):
            await world.publish()
    assert not world.hosts.did("network", "create", "--ignore")


async def test_a_name_that_leads_to_another_address_at_home_is_not_fine():
    """Behind a router a public address cannot be judged; an address of the local network
    that is not the entry's can: the name leads elsewhere."""
    world = World(entry(public_addresses=""), app("media", HOME))
    world.store.put("host", EDGE, host(EDGE, "10.20.0.2"))
    await world.publish()

    async def elsewhere(name):
        return ["10.99.9.9"], []

    world.ctx.resolver = elsewhere
    await service.observe(world.ctx, force=True)
    assert world.stored()["status"]["dns_ok"] is False


async def test_a_name_that_leads_nowhere_is_offered_to_the_names_round():
    world = World(entry(), app("media", HOME))
    await world.publish()
    asked = []

    class Names:
        async def free(self, hostname):
            asked.append(hostname)

    async def nowhere(name):
        return [], []

    world.ctx.names, world.ctx.resolver = Names(), nowhere
    await service.observe(world.ctx, force=True)
    assert asked == [world.stored()["hostname"]]


# --- what is not published is served by no entry ---------------------------------------

NAME = "media.example.org"
PUB = {"publication": "pub-media-example-org"}


def two_entries() -> World:
    hosts = ((EDGE, "192.168.1.20"), (HOME, "192.168.1.21"), ("linux:far", "192.168.1.22"))
    world = World(entry(), entry("entry-2", "linux:far"), app("media", HOME), hosts=hosts)
    world.hosts.split = True
    return world


def serving(world: World) -> dict[str, bool]:
    return {h: NAME in world.hosts.per_host.get(h, set()) for h in (EDGE, "linux:far")}


@pytest.mark.parametrize("first_fails", [True, False])
async def test_publishing_that_fails_at_one_entry_leaves_the_name_at_none(first_fails):
    world = two_entries()
    await service.run(world.ctx, "entry.apply", {})
    world.hosts.broken = {EDGE if first_fails else "linux:far"}
    with pytest.raises(service.EntryError):
        await world.publish()
    assert world.stored() is None
    assert serving(world) == {EDGE: False, "linux:far": False}
    assert service.lingering(world.store, CATALOG) == {}


async def test_an_entry_that_cannot_be_reached_again_is_named_and_cleaned_later():
    # It loaded the name, and the answer was lost: nothing says it does not serve it.
    world = two_entries()
    await service.run(world.ctx, "entry.apply", {})
    world.hosts.lost = {"linux:far"}
    with pytest.raises(service.EntryError, match="may still be served by"):
        await world.publish()
    assert world.stored() is None
    assert service.lingering(world.store, CATALOG) == {NAME: ["entry-2"]}
    assert service.stale(world.store, CATALOG)
    assert world.desired().rules == {}
    world.hosts.lost = set()
    await service.retract(world.ctx)
    assert serving(world) == {EDGE: False, "linux:far": False}
    assert service.lingering(world.store, CATALOG) == {}
    assert not service.stale(world.store, CATALOG)


@pytest.mark.parametrize("action", ["publication.withdraw", "publication.remove"])
async def test_withdrawing_while_an_entry_is_away_stays_withdrawn_and_says_so(action):
    world = two_entries()
    await world.publish()
    world.hosts.broken = {EDGE}
    world.hosts.calls.clear()
    with pytest.raises(service.EntryError, match="may still be served by"):
        await service.run(world.ctx, action, dict(PUB))
    stored = world.stored()
    assert stored is None if action.endswith("remove") else stored["state"] == "withdrawn"
    assert serving(world) == {EDGE: True, "linux:far": False}, "the other one let go"
    assert service.lingering(world.store, CATALOG) == {NAME: ["entry"]}
    # The application's port stays for the entries only, as long as one may serve it.
    given = [HostRules.model_validate_json(data) for where, argv, data in world.hosts.calls
             if where == HOME and argv[-1] == "entry-apply"]  # fmt: skip
    assert given and all(r.guards for r in given)
    world.hosts.broken = set()
    world.hosts.calls.clear()
    await service.retract(world.ctx)
    assert serving(world) == {EDGE: False, "linux:far": False}
    cleared = [argv[-1] if argv[-1] == "entry-apply" else argv[5]
               for where, argv, _ in world.hosts.calls
               if (argv[-1] == "entry-apply" and where == HOME) or argv[5:6] == ["reload"]]  # fmt: skip
    assert cleared[-1] == "entry-apply", "the port is opened again after the entries let go"


async def test_what_was_recorded_by_an_earlier_version_is_not_taken_as_confirmed():
    world = two_entries()
    await world.publish()
    await service.run(world.ctx, "publication.withdraw", dict(PUB))
    old = world.desired().digests()
    del old["confirmed"]
    old["hosts"] = {}
    world.store.set_meta(service.APPLIED, json.dumps(old))
    world.store.set_meta(service.SERVES, "{}")
    # One entry still runs what it was given for the withdrawn name.
    world.hosts.per_host["linux:far"] = {NAME}
    assert service.stale(world.store, CATALOG)
    assert service.lingering(world.store, CATALOG) == {NAME: ["entry", "entry-2"]}
    world.hosts.calls.clear()
    await service.retract(world.ctx)
    assert serving(world) == {EDGE: False, "linux:far": False}
    assert service.lingering(world.store, CATALOG) == {}
    assert any(where == HOME and argv[-1] == "entry-apply" for where, argv, _ in world.hosts.calls)


async def test_a_withdrawn_name_an_entry_still_answers_for_is_tried_again():
    world = two_entries()
    await world.publish()
    result = await service.run(world.ctx, "publication.withdraw", dict(PUB))
    world.hosts.per_host["linux:far"] = {NAME}
    with pytest.raises(service.EntryError, match="still answers"):
        await service.verify(world.ctx, "publication.withdraw", PUB, result)
    assert service.lingering(world.store, CATALOG) == {NAME: ["entry-2"]}
    assert service.stale(world.store, CATALOG)


async def test_a_change_that_fails_at_one_entry_goes_back_at_both():
    world = two_entries()
    await world.publish()
    world.hosts.broken = {"linux:far"}
    with pytest.raises(service.EntryError):
        await service.run(world.ctx, "publication.access", {**PUB, "access": ["10.0.0.0/8"]})
    assert world.stored()["access"] == []
    assert world.hosts.loaded is not None and "10.0.0.0/8" not in json.dumps(world.hosts.loaded)


async def test_an_entry_that_is_switched_off_is_a_note_and_left_until_it_runs():
    world = two_entries()
    await world.publish()
    world.hosts.stopped = True
    result = await service.run(world.ctx, "publication.withdraw", dict(PUB))
    assert "You need do nothing" in str(result["note"])
    assert await service.verify(world.ctx, "publication.withdraw", PUB, result)
    assert service.lingering(world.store, CATALOG) == {NAME: ["entry", "entry-2"]}
    world.hosts.calls.clear()
    await service.retract(world.ctx)
    assert not world.hosts.did("entry-apply") and not world.hosts.did("caddy", "reload")
    world.hosts.stopped = False
    await service.retract(world.ctx)
    assert serving(world) == {EDGE: False, "linux:far": False}
    assert service.lingering(world.store, CATALOG) == {}


@pytest.mark.parametrize("answer", ["silent", "unreachable"])
async def test_an_entry_of_which_nothing_is_known_fails_the_withdrawal(answer):
    world = two_entries()
    await world.publish()
    world.hosts.stopped = answer == "unreachable"
    world.hosts.unsaid = answer == "silent"
    world.hosts.gone = answer == "unreachable"
    world.hosts.broken = {EDGE, "linux:far"}
    with pytest.raises(service.EntryError, match="may still be served by"):
        await service.run(world.ctx, "publication.withdraw", dict(PUB))
    assert world.stored()["state"] == "withdrawn"


async def test_an_entry_removed_as_an_application_lets_go_of_the_hosts_rules():
    world = World(entry(), app("media", HOME))
    await world.publish()
    doc = world.store.get("workload", "entry")
    doc["state"] = "removed"
    world.store.put("workload", "entry", doc)
    world.hosts.calls.clear()
    await service.follow(world.ctx, "entry")
    cleared = {where: HostRules.model_validate_json(data)
               for where, argv, data in world.hosts.calls if argv[-1] == "entry-apply"}  # fmt: skip
    assert cleared == {EDGE: HostRules(), HOME: HostRules()}
    assert service.serves(world.store) == {} and not service.stale(world.store, CATALOG)


async def test_a_port_still_forwarded_is_retried_although_the_entry_is_off():
    world = two_entries()
    await service.run(world.ctx, "entry.apply", {})
    table = [{"protocol": "tcp", "public_port": 2222}]
    world.store.set_meta(service.FORWARDED, json.dumps({EDGE: table}))
    world.hosts.stopped = True
    world.hosts.calls.clear()
    await service.retract(world.ctx)
    assert world.hosts.did("entry-forward-apply")


async def test_an_entry_that_stays_broken_is_tried_less_and_less(monkeypatch, caplog):
    now = [0.0]
    monkeypatch.setattr(service, "_clock", lambda: now[0])
    world = two_entries()
    await world.publish()
    world.hosts.broken = {"linux:far"}
    with pytest.raises(service.EntryError):
        await service.run(world.ctx, "publication.withdraw", dict(PUB))
    caplog.clear()

    def tries() -> int:
        return sum(
            1 for where, argv, _ in world.hosts.calls
            if where == "linux:far" and argv[:3] == ["podman", "exec", "-i"] and argv[5] == "validate"
        )  # fmt: skip

    world.hosts.calls.clear()
    while now[0] < 3600:
        await service.retract(world.ctx)
        now[0] += 5
    assert 55 <= tries() <= 65, "5, 10, 20, 40 seconds, then every minute"
    assert caplog.text.count("could not be brought up to date") == 1, "the same reason once"
    # Something changed: tried at once, and then from the short pause again.
    world.hosts.calls.clear()
    await service.retract(world.ctx, term=7)
    assert tries() == 1
    now[0] += 5
    await service.retract(world.ctx, term=7)
    assert tries() == 2


async def test_a_stricter_change_that_fails_says_that_it_does_not_apply():
    world = two_entries()
    await world.publish()
    world.hosts.broken = {"linux:far"}
    with pytest.raises(service.EntryError, match="still in force"):
        await service.run(world.ctx, "publication.access", {**PUB, "access": ["10.0.0.0/8"]})


# --- #1023: entry and an application in a Proxmox container on one server -------------------


def in_a_container(workload_id: str, host_id: str, egress: str = "none") -> dict:
    """As stored for a Proxmox container: no guest record; its forwarders follow from its
    ports and from having no internet access of its own."""
    doc = app(workload_id, host_id)
    doc["network"] = {**doc["network"], "egress": egress}
    return {**doc, "runtime": "proxmox-lxc"}


async def test_an_entry_beside_a_container_application_reaches_it_through_its_forwarder():
    port = app("media", EDGE)["services"][0]["ports"][0]["container"]
    world = World(entry(), in_a_container("media", EDGE))
    await world.publish()
    want = world.desired()
    assert want.problems == {}
    assert [r.upstream for r in want.routes["entry"]] == [f"media-in-{port}:{port}"]
    assert EDGE not in want.rules or not want.rules[EDGE].reach, "no way past the server"
    connected = [
        a[-2:] for _, a, _ in world.hosts.calls if a[:3] == ["podman", "network", "connect"]
    ]
    assert ["opstend-link-entry-media", f"media-in-{port}"] in connected
    (made,) = world.hosts.did("network", "create", "opstend-link-entry-media")
    assert "--internal" in made and "opstend.link-to=media" in made


@pytest.mark.parametrize(("label", "anew"), [("", True), ("media", False)])
async def test_a_link_network_from_before_gets_the_label_forwarders_are_made_by(label, anew):
    world = World(entry(), in_a_container("media", EDGE))
    plain, there = world.hosts.run, {"left": True}

    async def run(argv, **kw):
        if argv[:3] == ["podman", "network", "create"] and there["left"]:
            world.hosts.calls.append((world.hosts.host, list(argv), None))
            return Result(list(argv), 125, "", "Error: network already exists")
        if argv[:3] == ["podman", "network", "inspect"] and "link-to" in argv[4]:
            return Result(list(argv), 0, label + "\n", "")
        if argv[:3] == ["podman", "network", "rm"]:
            there["left"] = False
        return await plain(argv, **kw)

    world.hosts.run = run
    await world.publish()
    assert bool(world.hosts.did("network", "rm", "opstend-link-entry-media")) is anew


async def test_the_network_of_a_podman_application_from_before_is_left_alone():
    world = World(entry(), app("media", EDGE))
    plain = world.hosts.run

    async def run(argv, **kw):
        if argv[:3] == ["podman", "network", "create"]:
            world.hosts.calls.append((world.hosts.host, list(argv), None))
            return Result(list(argv), 125, "", "Error: network already exists")
        if argv[:3] == ["podman", "network", "inspect"] and "link-to" in argv[4]:
            return Result(list(argv), 0, "\n", "")
        return await plain(argv, **kw)

    world.hosts.run = run
    await world.publish()
    assert not world.hosts.did("network", "rm") and not world.hosts.did("network", "disconnect")
    (link,) = world.desired().links["entry"]
    assert "forwarder" not in link.model_dump(mode="json"), "what was stored stays the same"


def test_an_entry_is_not_offered_as_a_proxmox_container():
    from opstend.workloads.backends import proxmox_lxc
    from opstend.workloads.models import Workload

    found = Workload.model_validate(entry())
    server = {"id": EDGE, "facts": {"proxmox": {"node": "n"}}}
    assert [str(x) for x in proxmox_lxc.unavailable_reasons(found, server, Store())] == [
        "The public entry does not run as a Proxmox container yet."
    ]


def test_the_entry_looks_again_after_a_move():
    from opstend import actions

    assert {"workload.relocate", "workload.relocate_back"} <= actions.ENTRY_FOLLOWS


async def test_an_entry_that_was_moved_is_loaded_when_it_is_followed():
    world = World(entry(), app("media", HOME))
    await world.publish()
    world.hosts.loaded = None
    await service.follow(world.ctx, "entry")
    assert routes(world.hosts.loaded) == {"media.example.org": "192.168.1.21:80"}
