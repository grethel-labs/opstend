"""At boot, before Podman starts its containers: the firewall rules are loaded (#946) and
what the fleet's leader says now runs elsewhere is not started (#979). Anything else, and
the distribution's own command runs unchanged."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from opstend.cluster.enrollment import key_pem, make_csr, new_key
from opstend.cluster.node import Identity
from opstend.workloads import bootgate, fence, isolation

UBUNTU = (
    "{ path=/usr/bin/podman ; argv[]=/usr/bin/podman $LOGGING start --all --filter "
    "restart-policy=always ; ignore_errors=no ; start_time=[n/a] ; status=0/0 }"
)
NEWER = UBUNTU.replace(
    "restart-policy=always ;",
    "restart-policy=always --filter=restart-policy=unless-stopped ;",
)


def test_the_distributions_own_filters_are_taken_over():
    assert bootgate.distro_filters(UBUNTU) == ["--filter", "restart-policy=always"]
    assert bootgate.distro_filters(NEWER) == [
        "--filter",
        "restart-policy=always",
        "--filter",
        "restart-policy=unless-stopped",
    ]


@pytest.mark.parametrize(
    "shown",
    ["", "{ argv[]=/usr/local/bin/mine --all ; }", UBUNTU + " " + UBUNTU,
     UBUNTU.replace("--filter restart-policy=always", ""),
     UBUNTU.replace("start --all", "start --all --attach")],
    ids=["nothing", "somebody's own command", "two commands", "no filter", "more than we know"],
)  # fmt: skip
def test_a_command_that_is_not_recognised_is_left_to_itself(shown):
    assert bootgate.distro_filters(shown) is None


def podman(*, containers, fail=()):
    """`containers`: id -> application ("" for a container of somebody else)."""
    ran = []

    def run(argv):
        ran.append(argv)
        if argv[:2] == ["podman", "ps"]:
            labels = [a.split("=", 2)[2] for a in argv if a.startswith("label=")]
            found = [i for i, app in containers.items() if not labels or app in labels]
            return 0, "\n".join(found)
        return (1 if argv[-1] in fail else 0), ""

    return run, ran


def started(ran):
    return [argv[-1] for argv in ran if argv[:2] == ["podman", "start"]]


def test_everything_but_what_moved_away_is_to_be_started():
    run, ran = podman(containers={"a1": "mail", "f1": "", "w1": "web"})
    assert bootgate.to_start(run, ["--filter", "restart-policy=always"], ["mail"]) == ["f1", "w1"]
    assert ran[0][-2:] == ["--filter", "restart-policy=always"]
    assert started(ran) == []


@pytest.mark.parametrize("withheld", [[], ["not-here"]], ids=["nothing", "no containers of it"])
def test_with_nothing_to_withhold_the_distribution_starts_all(withheld):
    run, _ran = podman(containers={"w1": "web"})
    assert bootgate.to_start(run, ["--filter", "restart-policy=always"], withheld) is None


def test_a_listing_that_fails_leaves_everything_to_the_distribution():
    def run(argv):
        return 125, ""

    assert bootgate.to_start(run, ["--filter", "restart-policy=always"], ["mail"]) is None


def test_our_unit_starts_them_one_by_one_and_never_fails(tmp_path, monkeypatch):
    """A failed oneshot unit would take the containers it did start down with it."""
    run, ran = podman(containers={}, fail={"f1"})
    listed = tmp_path / "start.json"
    listed.write_text('["f1", "w1"]')
    monkeypatch.setattr(bootgate, "TO_START", listed)
    monkeypatch.setattr(bootgate, "_run", run)
    assert bootgate.boot_containers() == 0
    assert started(ran) == ["f1", "w1"]
    listed.unlink()
    assert bootgate.boot_containers() == 0


def store(*docs, nodes=(), marks=()):
    found = {"workload": list(docs), "node": list(nodes), "comeback": list(marks)}
    return SimpleNamespace(
        list=lambda k: found.get(k, []),
        get=lambda k, i: next((d for d in found.get(k, []) if d["id"] == i), None),
    )


def test_the_leader_names_only_what_left_the_asking_computer():
    fleet = store(
        {"id": "mail", "host_id": "linux:b", "abandoned_on": ["linux:a"]},
        {"id": "back", "host_id": "linux:a", "abandoned_on": ["linux:a"]},
        {"id": "other", "host_id": "linux:b", "abandoned_on": ["linux:c"]},
        {"id": "web", "host_id": "linux:a"},
        nodes=[{"id": "node-a", "host_id": "linux:a"}],
    )
    assert bootgate.moved_from(fleet, "node-a") == ["mail"]
    assert bootgate.moved_from(fleet, "node-x") == []


@pytest.mark.parametrize(
    ("mark", "lives_on", "named"),
    [
        ({}, "linux:b", True),  # open: cut off before the target had proven itself
        ({"cleanup": True}, "linux:b", True),  # taken into operation on the source again
        ({"phase": "started"}, "linux:b", False),  # proven there: it belongs on the target
        ({}, "linux:a", False),  # the move is stored
        ({"other": "linux:c"}, "linux:b", False),  # about another computer
    ],
    ids=["open", "copy to remove", "proven", "finished", "elsewhere"],
)
def test_the_copy_an_unfinished_move_left_is_not_started(mark, lives_on, named):
    fleet = store(
        {"id": "mail", "host_id": lives_on},
        nodes=[{"id": "node-a", "host_id": "linux:a"}],
        marks=[{"id": "mail", "host_id": "linux:b", "other": "linux:a", "phase": "down", **mark}],
    )
    assert bootgate.moved_from(fleet, "node-a") == (["mail"] if named else [])


async def test_only_an_answer_of_the_leader_counts():
    async def post(url):
        return {"a": {"leader": False, "apps": ["web"]}, "b": {"leader": True, "apps": ["mail"]}}[
            url
        ]

    assert await bootgate.ask(post, ["a", "b"], deadline=1) == ["mail"]


async def test_after_a_power_cut_nobody_leads_and_the_wait_ends():
    asked = []

    async def post(url):
        asked.append(url)
        if url == "a":
            raise OSError("still booting")
        return {"leader": False}

    assert await bootgate.ask(post, ["a", "b"], deadline=0.3, pause=0.05) is None
    assert len(asked) > 2  # a leader that appears within the time is still heard


async def test_a_computer_that_never_answers_does_not_hold_the_boot():
    async def post(url):
        await asyncio.sleep(60)

    before = asyncio.get_running_loop().time()
    assert await bootgate.ask(post, ["a"], deadline=0.2) is None
    assert asyncio.get_running_loop().time() - before < 2


def test_a_single_computer_asks_nobody():
    nodes = [{"id": "node-a", "voter": True}]
    assert bootgate.others(store(nodes=nodes), {"node-a": "https://x"}, "node-a") == {}


def test_only_the_other_voters_are_asked():
    nodes = [
        {"id": "node-a", "voter": True},
        {"id": "node-b", "voter": True},
        {"id": "node-vm", "voter": False},
    ]
    peers = {"node-a": "https://a", "node-b": "https://b", "node-vm": "https://vm"}
    assert bootgate.others(store(nodes=nodes), peers, "node-a") == {"https://b": "node-b"}


def held(tmp_path, monkeypatch, *applications):
    path = tmp_path / "withheld.json"
    path.write_text(json.dumps(list(applications)), encoding="utf-8")
    monkeypatch.setattr(bootgate, "WITHHELD", path)


def machine():
    ran = []

    async def run(argv, **_):
        ran.append(argv)
        return SimpleNamespace(code=0, stdout="", stderr="")

    return SimpleNamespace(run=run), ran


def says(apps):
    async def moved():
        return apps

    return moved


def here(**changes):
    doc = {"id": "mail", "name": "mail", "host_id": "linux:a", "state": "running", **changes}
    doc.setdefault("services", [{"name": "app", "image": "docker.io/library/nginx:1"}])
    return store(doc)


@pytest.mark.parametrize(
    ("doc", "answer", "starts"),
    [
        ({}, [], True),
        ({}, ["mail"], False),  # the leader still says it lives elsewhere
        ({}, None, False),  # nobody to believe
        ({"host_id": "linux:b"}, [], False),
        ({"state": "stopped"}, [], False),
        ({"runtime": "podman"}, [], True),
        # Nothing of these is held back; "later" is one this version does not know.
        ({"runtime": "proxmox-lxc"}, [], False),
        ({"runtime": "proxmox-vm"}, [], False),
        ({"runtime": "libvirt-vm"}, [], False),
        ({"runtime": "later"}, [], False),
    ],
    ids=[
        "belongs here",
        "moved away",
        "no answer",
        "runs elsewhere",
        "stopped",
        "podman",
        "proxmox-lxc",
        "proxmox-vm",
        "libvirt-vm",
        "later",
    ],
)
async def test_what_was_held_back_starts_once_it_belongs_here_after_all(
    tmp_path, monkeypatch, doc, answer, starts
):
    held(tmp_path, monkeypatch, "mail")
    monkeypatch.setattr(fence, "_released", set())
    runner, ran = machine()
    await fence.release(here(**doc), "linux:a", runner, says(answer))
    assert bool([a for a in ran if a[:2] == ["podman", "start"]]) is starts
    await fence.release(here(**doc), "linux:a", runner, says(answer))
    assert len([a for a in ran if a[:2] == ["podman", "start"]]) == int(starts)  # once


async def test_an_answer_counts_only_from_the_node_that_was_asked(tmp_path):
    """Every node's certificate is signed by the cluster's authority: that alone would let
    a node that took a controller's address speak for it."""
    identity = Identity(tmp_path, False)
    ca = identity.bootstrap("home", "node-a", ["127.0.0.1"])

    async def serve(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        body = b'{"leader": true, "apps": []}'
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n")
        writer.write(b"connection: close\r\ncontent-length: %d\r\n\r\n" % len(body) + body)
        await writer.drain()
        writer.close()

    key = new_key()
    other = tmp_path / "other"
    other.mkdir()
    (other / "node.key").write_bytes(key_pem(key))
    (other / "node.crt").write_bytes(ca.sign(make_csr(key, "node-x", ["127.0.0.1"])))
    servers = []
    for folder in (identity.dir, other):
        context = identity.server_context()
        context.load_cert_chain(folder / "node.crt", folder / "node.key")
        servers.append(await asyncio.start_server(serve, "127.0.0.1", 0, ssl=context))
    urls = [f"https://127.0.0.1:{s.sockets[0].getsockname()[1]}" for s in servers]
    async with httpx.AsyncClient(verify=identity.client_context("node-a"), timeout=3) as client:
        assert await bootgate.question(client, urls[0], "node-a") == {"leader": True, "apps": []}
        with pytest.raises(httpx.ConnectError, match="not node-a"):
            await bootgate.question(client, urls[1], "node-a")
    for server in servers:
        server.close()


@pytest.mark.parametrize("queued", [0, 1], ids=["our unit starts them", "it cannot"])
def test_the_distribution_is_skipped_only_when_our_unit_was_asked_to_start_the_rest(
    tmp_path, monkeypatch, queued
):
    run, _ran = podman(containers={"a1": "mail", "w1": "web"})
    asked = []

    def both(argv):
        if argv[0] != "systemctl":
            return run(argv)
        if argv[1] == "show":
            return 0, UBUNTU
        asked.append(argv[1:])
        return queued, ""

    async def moved(config):
        return ["mail"]

    monkeypatch.setattr(bootgate.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation, "apply", lambda **kw: "")
    monkeypatch.setattr(bootgate, "_run", both)
    monkeypatch.setattr(bootgate, "moved", moved)
    monkeypatch.setattr(bootgate, "WITHHELD", tmp_path / "withheld.json")
    monkeypatch.setattr(bootgate, "TO_START", tmp_path / "start.json")
    assert bootgate.boot_start("unused") == (bootgate.SKIP if queued == 0 else 0)
    assert asked == [["start", "--no-block", "opstend-boot-containers.service"]]
    assert json.loads(bootgate.TO_START.read_text()) == ["w1"]


@pytest.mark.parametrize("something", [True, False], ids=["rules to load", "nothing to protect"])
def test_rules_that_fail_are_remembered_only_where_ports_are_unprotected(
    tmp_path, monkeypatch, something
):
    def fails(**kw):
        assert kw == {"install": False}  # no package is installed while booting
        raise RuntimeError("nft")

    monkeypatch.setattr(bootgate.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation, "apply", fails)
    monkeypatch.setattr(isolation, "unprotected", lambda: something)
    monkeypatch.setattr(bootgate, "_run", lambda argv: (1, ""))
    monkeypatch.setattr(bootgate, "RULES_FAILED", tmp_path / "rules-failed")
    assert bootgate.boot_start("unused") == 0
    assert bootgate.RULES_FAILED.exists() is something


def test_without_nft_a_boot_installs_nothing(monkeypatch):
    monkeypatch.setattr(isolation.shutil, "which", {"podman": "/usr/bin/podman"}.get)
    monkeypatch.setattr(isolation, "current_networks", lambda: [object()])
    nothing = SimpleNamespace(reach=[], guards=[], watch=[])
    monkeypatch.setattr(isolation.hostside, "stored", lambda: nothing)
    monkeypatch.setattr(isolation.hostside, "stored_uses", lambda: nothing)
    monkeypatch.setattr(
        isolation.hostprep, "ensure_tools", lambda: pytest.fail("installed a package")
    )
    with pytest.raises(RuntimeError):
        isolation.apply_locked(install=False)


@pytest.mark.parametrize(
    "guards", [[{"address": "10.0.0.1", "port": 443}], []], ids=["entry rules", "nothing"]
)
def test_rules_of_an_entry_alone_are_restored_before_the_containers_too(monkeypatch, guards):
    """The unit that does so (`opstend-vpn`, also with OpenRC) is enabled for them."""
    from opstend.vpn import system

    enabled = []
    monkeypatch.setattr(isolation.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(isolation, "current_networks", lambda: [])
    monkeypatch.setattr(
        isolation.hostside, "stored", lambda: isolation.hostside.HostRules(guards=guards)
    )
    monkeypatch.setattr(isolation.hostside, "stored_uses", isolation.hostside.HostRules)
    monkeypatch.setattr(isolation, "rules", lambda networks, entry: "")
    monkeypatch.setattr(isolation.subprocess, "run", lambda *a, **kw: None)
    monkeypatch.setattr(isolation.app_rules, "sync", lambda: None)
    monkeypatch.setattr(system, "_service", enabled.append)
    isolation.apply_locked()
    assert enabled == [True] * len(guards)
