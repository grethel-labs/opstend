"""What the backends say they can do is what the code finds out by a runtime's name today.

Every line of tests/architecture/runtime-names.txt that waits for stage 1 is here with the
question it will ask instead. The comparison is read from the code at that place and worked
out for each runtime, so an answer that differs from today's shows before anything asks
for it. A place that asks its backend goes from both lists.
"""

import ast
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from opstend import actions, i18n
from opstend.adapters.runner import Result
from opstend.api import containers_api
from opstend.api import workloads as workloads_api
from opstend.cluster import follow, guest_probe, moved
from opstend.core.jobs import Untouched
from opstend.core.models import Host, Platform
from opstend.core.store import Store
from opstend.deploy.spec import Exposure, PortSpec
from opstend.entry import seen_from, service
from opstend.selfmanage import backups as schedule
from opstend.selfmanage import workloads as app_health
from opstend.workloads import (
    backends,
    backups,
    clone_address,
    comeback,
    gone_data,
    guest_door,
    guest_reach,
    host_ufw,
    manager,
    plan,
    relocate,
    relocate_job,
    removal,
    update_ops,
)
from opstend.workloads.backends import Can, Traits, proxmox_lxc
from opstend.workloads.backup_ops import BackupOps
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import Egress, Workload

ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests/runtime_contract")]
from test_runtime_contract import GAPS  # noqa: E402

import architecture  # noqa: E402
from test_entry_service import CATALOG, World, entry  # noqa: E402

SRC = ROOT / "src/opstend"
RUNTIMES = frozenset(backends.RUNTIMES)

FIREWALL = "own_firewall"


def only(runtime: str) -> str:
    """The matter of one backend: a method of it, not a question, will be there."""
    return f"only {runtime}"


LXC, PVE = only("proxmox-lxc"), only("proxmox-vm")
PODMAN = only("podman")  # also what an empty name stands for

# file, function -> the question of each comparison there, in the order of the code.
ASKED: dict[tuple[str, str], list[str]] = {
    ("runtime.py", "Runtime._fit_guest_networks"): [FIREWALL],
    ("runtime.py", "Runtime._fit_guest_ports"): [FIREWALL],
    ("runtime.py", "Runtime._heal_guest_images"): [LXC],
    ("runtime.py", "Runtime._watch_workloads"): [LXC],
    ("workloads/entry_ports.py", "apply"): [FIREWALL],
    ("workloads/entry_ports.py", "refusal"): [FIREWALL],
    ("workloads/guest_images.py", "heal"): [LXC],
    ("workloads/guest_network.py", "apply"): [FIREWALL],
    ("workloads/guests.py", "action"): [PVE],
    ("workloads/guests.py", "backend_of"): [PVE],
    ("workloads/guests.py", "make"): [PVE],
    ("workloads/guests.py", "unmake"): [PVE, PVE],
    ("workloads/silent_machine.py", "_move"): [PVE],
}


def answer(question: str) -> frozenset[str]:
    """The runtimes that answer yes."""
    if question.startswith("only "):
        return frozenset({question.removeprefix("only ")})
    if question in set(Can):
        return frozenset(r for r in RUNTIMES if not backends.load(r).why_not(Can(question), "x"))
    return frozenset(r for r in RUNTIMES if getattr(backends.traits_of(r), question))


def named(node: ast.expr) -> tuple[str, ...]:
    """The runtimes the right side of a comparison names; "" is the default one."""
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        inner = (e.value if isinstance(e, ast.Starred) else e for e in node.elts)
        return tuple(name for e in inner for name in named(e))
    if isinstance(node, ast.Constant):
        return (node.value or backends.DEFAULT_RUNTIME,) if isinstance(node.value, str) else ()
    word = ast.unparse(node).rpartition(".")[2]
    return {
        "VM_RUNTIMES": backends.VM_RUNTIMES,
        "DEFAULT_RUNTIME": (backends.DEFAULT_RUNTIME,),
    }.get(word, ())


def compared(file: str, function: str) -> list[tuple[str, frozenset[str]]]:
    """The comparisons with a runtime's name in this function, and for which it is true."""
    found: list[tuple[str, frozenset[str]]] = []

    def look(node: ast.AST, where: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            where = f"{where}.{node.name}".strip(".")
        elif isinstance(node, ast.Compare) and where == function:
            names = frozenset(named(node.comparators[0]))
            if names and names <= RUNTIMES:
                no = isinstance(node.ops[0], (ast.NotEq, ast.NotIn))
                found.append((ast.unparse(node), RUNTIMES - names if no else names))
        for child in ast.iter_child_nodes(node):
            look(child, where)

    look(ast.parse((SRC / file).read_text()), "")
    return found


def test_every_place_that_waits_for_stage_1_is_here():
    waiting = {
        place
        for place, _, why in map(
            architecture.place_of, architecture.entries("runtime-names.txt", architecture.LISTS)
        )
        if why.startswith("stage 1")
    }
    assert ASKED.keys() == waiting


@pytest.mark.parametrize("place", ASKED, ids=" ".join)
def test_the_answer_is_what_the_name_says_today(place: tuple[str, str]):
    found = compared(*place)
    assert len(found) == len(ASKED[place]), found
    for (code, true_for), question in zip(found, ASKED[place], strict=True):
        yes = answer(question)
        # Asked either way round ("has none" or "has one"): the same runtimes on each side.
        assert true_for in (yes, RUNTIMES - yes), f"{code}: {sorted(true_for)}, {sorted(yes)}"


def test_nothing_is_known_of_a_runtime_of_a_later_version():
    """A newer node may have stored one while the fleet updates."""
    assert backends.traits_of("later") == Traits()
    assert backends.traits_of("") == backends.load(backends.DEFAULT_RUNTIME).traits


def test_the_installation_is_told_where_a_gateway_is_taken():
    """The web app asks for an address and a gateway exactly where they are not refused."""
    taken = [
        runtime
        for runtime in backends.RUNTIMES
        if not manager.address_refusal(
            Workload(id="a", name="A", runtime=runtime, address="10.0.0.9/24", gateway="10.0.0.1")
        )
    ]
    assert containers_api.own_gateway() == taken == ["proxmox-vm"]


@pytest.mark.parametrize("runtime", [*backends.RUNTIMES, "", "later"])
def test_only_a_machine_behind_its_server_is_reached_through_it(runtime: str):
    """By the runtime of the application or, for a node, by the kind noted with its machine."""
    store = Store(":memory:")
    for node in ("server", "inside"):
        store.put("node", node, {"id": node, "host_id": f"linux:{node}"})
    guest = {"kind": runtime, "server": "server", "node": "inside", "address": "10.0.0.7",
             "mac": "52:54:00:00:00:01"}  # fmt: skip
    w = later(runtime=runtime, guest=guest)
    store.put("workload", w.id, w)
    here = SimpleNamespace(store=store, config=SimpleNamespace(node=SimpleNamespace(id="server")))

    behind = runtime == "libvirt-vm"
    assert guest_reach.through_host(w) is behind
    assert w.in_own_machine("10.0.0.7") is behind and not w.in_own_machine("10.0.0.8")
    assert bool(follow._machines(here)) is behind
    assert bool(guest_probe._machine(here, "inside")) is behind
    assert moved._machine(here, "inside") is behind
    assert bool(guest_door.guests_behind_nat(store)) is behind
    # An entry on the server comes to it directly: a machine beside it in the network.
    assert seen_from.server_of(store, w) == ("linux:server" if runtime == "proxmox-vm" else "")


@pytest.mark.parametrize("runtime", [*backends.RUNTIMES, "", "later"])
async def test_who_has_the_ports_of_an_application(runtime: str, monkeypatch):
    """Only Podman opens them on the host itself; for a machine behind its server the server
    does, and for another machine where that was set up."""
    on_host, behind = runtime in ("", "podman"), runtime == "libvirt-vm"
    app = load_builtin()["gitea"].instantiate("notes", "Notes", {}, {})
    guest = {"kind": runtime, "server": "server", "address": "10.0.0.7"}
    w = app.model_copy(update={"runtime": runtime, "guest": guest, "host_id": "linux:a"})
    store = Store(":memory:")
    host, server = (
        Host(id=f"linux:{n}", name=n, platform=Platform.LINUX, address=a)
        for n, a in (("a", "10.0.0.7"), ("server", "10.0.0.1"))
    )
    for h in (host, server):
        store.put("host", h.id, h)
    store.put("node", "server", {"id": "server", "host_id": server.id})
    store.put("workload", w.id, w)

    # What it tells people as its address, without one a person chose.
    assert (clone_address.told(w, "10.0.0.9") is not None) is on_host
    # Port 22 is the host's own SSH; elsewhere the application may have it.
    ssh = PortSpec(container=22, exposure=Exposure.LAN)
    one = w.model_copy(update={"services": [w.services[0].model_copy(update={"ports": [ssh]})]})
    assert bool(plan.host_ports_on(one.model_copy(update={"guest": None}), host, [])) is on_host

    async def ask(side: object, **request: object) -> dict:
        return {"firewall": "ufw"}

    monkeypatch.setattr(host_ufw.guest_reach, "side_of", lambda rt, h: (None, None))
    monkeypatch.setattr(host_ufw.guest_reach, "ask", ask)
    assert (await host_ufw._look(SimpleNamespace(), w, "linux:a") is not None) is on_host

    live = actions.LiveBackend(store, {}, {}, {h.id: SimpleNamespace(runner=h.id) for h in (host, server)})  # fmt: skip
    counts, _runner = live._ports_taken_on(w, host, "linux:a")
    assert counts.id == (server.id if behind else host.id)

    for set_up in (False, True):
        asked: list[str] = []

        async def guests(action: str, p: dict, asked: list[str] = asked) -> dict:
            asked.append(action)
            return {"guest": guest}

        here = w.model_copy(update={"guest": {**guest, "forwarded": {"way": "host"}}}) if set_up else w  # fmt: skip
        await BackupOps._pass_on(SimpleNamespace(guests=guests), here)
        assert bool(asked) is (behind or set_up)
        asked.clear()
        await BackupOps._pass_on(SimpleNamespace(guests=guests), here.model_copy(update={"guest": None}))  # fmt: skip
        assert not asked

    monkeypatch.setattr(relocate_job, "_port_in_use", lambda w, store: True)
    monkeypatch.setattr(relocate_job, "_published", lambda w, store: True)
    if runtime in backends.VM_RUNTIMES:  # asked of these only
        web = w.model_copy(update={"network": w.network.model_copy(update={"egress": "none"})})
        assert relocate_job._port_would_stop(web, runtime, store) is behind


@pytest.mark.parametrize("runtime", [*backends.RUNTIMES, "", "later"])
def test_whose_data_is_read_while_it_runs_and_whose_copy_has_a_way_out(runtime: str):
    """Only a Proxmox container stands while it is copied and is tried without the internet."""
    container, known = runtime == "proxmox-lxc", runtime != "later"
    app = load_builtin()["gitea"].instantiate("notes", "Notes", {}, {})
    w = app.model_copy(update={"runtime": runtime, "host_id": "linux:a"})
    store = Store(":memory:")
    store.put("workload", w.id, w)
    p = {"workload": w.id}

    # What is said before a backup and about a change.
    assert ("stands still" in actions._pause(store, p, "Back up Notes")) is container
    said = actions.descriptions(store)["workload.backup"][1](p)
    assert ("stands still" in said) is container
    assert ("it stops for a moment" in said) is not container
    in_guest = container or runtime in backends.VM_RUNTIMES
    assert bool(actions.brief(store, "workload.update", p)) is in_guest

    # A trial on a copy.
    assert bool(backups.no_sandbox(w)) is not known
    assert backups.sealed_copy(w) is container
    assert bool(backups.yes_needed(w)) is container

    # The first backup, by day; hourly ones do not wait for the night otherwise.
    noon = datetime(2026, 11, 30, 12, tzinfo=UTC)
    hourly = w.model_copy(update={"backup": w.backup.model_copy(update={"every_hours": 1})})
    due = schedule._due(hourly, [], noon, "UTC", lambda _: "Notes")
    assert bool(due) is not container

    # A restore test runs where the backup was made, not where the application is now.
    online = w.model_copy(
        update={"runtime": "", "network": w.network.model_copy(update={"egress": Egress.INTERNET})}
    )
    made = backups.Backup(
        workload_id=w.id, name="Notes", state="complete", host_id="linux:a", stored_on="linux:a",
        node_id="a", workload=w.model_dump(mode="json"), created_at=noon,
    )  # fmt: skip
    assert bool(schedule._tests(online, [made], noon, lambda _: "Notes")) is not container

    if known:
        backend = backends.backend_for(w)
        assert plan.read_only_stopped(backend) is container
        volume = f"opstend-{w.id}-data"
        ref = plan.volume_ref(backend, w, volume, "notes-app")
        assert ref == ("lxc:notes-app/data" if container else volume)


@pytest.mark.parametrize("runtime", backends.RUNTIMES)
async def test_a_move_says_whether_the_application_stands_while_it_is_copied(
    runtime: str, monkeypatch
):
    async def kept(rt: object, w: Workload) -> None:
        return None

    monkeypatch.setattr(relocate_job, "refusal", lambda *a: "")
    monkeypatch.setattr(relocate_job, "ports_can_be_kept", kept)
    monkeypatch.setattr(relocate_job.Relocate, "_offered", lambda self, w: {})
    app = load_builtin()["gitea"].instantiate("notes", "Notes", {}, {})
    store = Store(":memory:")
    store.put(
        "workload", "notes", app.model_copy(update={"runtime": runtime, "host_id": "linux:a"})
    )
    move = relocate_job.Relocate(SimpleNamespace(store=store))
    said = await move.preview({"workload": "notes", "runtime": "podman"}, None)  # type: ignore[arg-type]
    assert ("cannot be read while it runs" in said) is (runtime == "proxmox-lxc")
    assert ("Its data is copied while it runs" in said) is (runtime != "proxmox-lxc")


@pytest.mark.parametrize("runtime", [*backends.RUNTIMES, "", "later"])
async def test_only_what_podman_keeps_on_the_server_is_looked_at_there(runtime: str, monkeypatch):
    """Whether its volumes are there, whose they are, and making a container anew beside them."""
    on_host, known = runtime in ("", "podman"), runtime != "later"
    app = load_builtin()["gitea"].instantiate("notes", "Notes", {}, {})
    w = app.model_copy(
        update={"runtime": runtime, "host_id": "linux:a", "has_data": True, "state": "running"}
    )
    store = Store(":memory:")
    store.put("workload", w.id, w)
    looked: list[str] = []

    async def look(*a: object) -> None:
        looked.append("volumes")
        raise RuntimeError("enough")

    monkeypatch.setattr(gone_data, "look", look)
    await gone_data.survey(store, None, lambda host: SimpleNamespace(), set(), {})  # type: ignore[arg-type]
    assert bool(looked) is on_host

    async def run(argv: list[str], **kw: object) -> Result:
        looked.append("owner")
        return Result(argv, 1, "", "")

    looked.clear()
    assert await app_health.lost_data(w, SimpleNamespace(run=run)) == {}  # type: ignore[arg-type]
    assert bool(looked) is on_host

    if not known:
        return  # what follows runs its backend, and there is none
    looked.clear()

    async def nothing(*a: object, **kw: object) -> None:
        return None

    async def writable(*a: object) -> None:
        looked.append("writable")

    async def observed(*a: object, **kw: object) -> SimpleNamespace:
        return SimpleNamespace(ok=True)

    async def prepared(*a: object, **kw: object) -> tuple:
        side = SimpleNamespace(runner=None)
        return SimpleNamespace(remove=nothing, execute=nothing), [], side

    monkeypatch.setattr(update_ops.trials, "observe", observed)
    monkeypatch.setattr(update_ops.apply_settings, "apply_all", nothing)
    monkeypatch.setattr(update_ops.manager, "verify_ingress", nothing)
    monkeypatch.setattr(update_ops.manager, "data_writable", writable)
    host = SimpleNamespace(address="10.0.0.7")
    ops = SimpleNamespace(_prepared=prepared, side=lambda h: (None, host), _hidden=nothing,
                          _pass_on=nothing, vault=None)  # fmt: skip
    await update_ops.UpdateOps._switch(ops, w, w, back=True)  # type: ignore[arg-type]
    assert bool(looked) is on_host

    looked.clear()

    async def refused(*a: object) -> int:
        return 1

    async def made_again(*a: object) -> None:
        looked.append("made again")

    backend = backends.backend_for(w)
    monkeypatch.setattr(backend, "set_restart_policy", refused, raising=False)
    monkeypatch.setattr(relocate, "_made_again", made_again)
    try:
        await relocate._set_policies(backend, None, w, ["notes-app"], "no")  # type: ignore[arg-type]
    except RuntimeError as exc:
        assert "starts with the machine" in str(exc)
    assert bool(looked) is on_host


def test_what_a_new_application_runs_as_when_nobody_chose():
    """Proxmox containers where they are offered, never a machine of its own; before a
    server is chosen only Podman is offered."""
    every = dict.fromkeys(backends.RUNTIMES, "")
    chosen = containers_api.chosen_runtime
    assert chosen(None, every) == "proxmox-lxc"
    assert chosen(None, {**every, "proxmox-lxc": "The firewall is off."}) == ""
    assert chosen(None, {}) == ""
    assert chosen("podman", every) == ""  # how the default one is stored
    assert chosen("libvirt-vm", every) == "libvirt-vm"
    early = containers_api.runtimes_for(SimpleNamespace(), later(), None)  # type: ignore[arg-type]
    assert [name for name, why in early.items() if not why] == ["podman"]


@pytest.mark.parametrize("runtime", [*backends.RUNTIMES, "", "later"])
def test_an_entry_that_serves_nothing_is_marked(runtime: str):
    doc = entry() | {"runtime": runtime}
    world = World(doc)
    [shown] = service.overview(world.store, CATALOG)["entries"]
    assert shown["never_loads"] is (runtime == "proxmox-lxc")


ADDRESSES = ["", "10.0.0.20/24", "10.0.0.5/24", "10.9.0.20/24"]
GATEWAYS = ["", "10.0.0.1", "10.0.0.20", "10.9.0.1"]


@pytest.mark.parametrize("runtime", [*backends.RUNTIMES, "", "later"])
def test_an_address_and_a_gateway_are_taken_or_refused(runtime: str):
    """Every pair of them. The server is 10.0.0.5; what the numbers show is looked at only
    for a machine on Proxmox, which alone has a gateway."""
    for address in ADDRESSES:
        for gateway in GATEWAYS:
            w = later(runtime=runtime, address=address or None, gateway=gateway)
            said = manager.address_refusal(w, ["10.0.0.5"])
            if runtime in ("libvirt-vm", "proxmox-lxc") and address:
                expected = "A fixed address is not possible"
            elif gateway and (runtime != "proxmox-vm" or not address):
                expected = "A gateway is only used with"
            elif runtime != "proxmox-vm" or not address:
                expected = ""
            elif gateway and address[:5] != gateway[:5]:
                expected = f"The gateway {gateway} is not in the network"
            elif address == "10.0.0.5/24" or address == f"{gateway}/24":
                expected = "is already in use"
            elif not gateway and address.startswith("10.9."):
                expected = "is not in the network of this server"
            else:
                expected = ""
            assert expected in said if expected else said == "", (address, gateway, said)


@pytest.mark.parametrize("runtime", [*backends.RUNTIMES, "", "later"])
def test_what_an_installation_makes_is_said(runtime: str):
    said = " ".join(workloads_api.made_on(later(runtime=runtime), "alpha"))
    machine, container = "A virtual machine of its own", "a system container of its own"
    assert (machine in said) is (runtime == "proxmox-vm")
    assert (container in said) is (runtime == "proxmox-lxc")
    assert bool(said) is (runtime in ("proxmox-vm", "proxmox-lxc"))
    there = later(runtime=runtime, guest={"kind": runtime, "address": "10.0.0.7"})
    assert workloads_api.made_on(there, "alpha") == []


@pytest.mark.parametrize("runtime", [*backends.RUNTIMES, "later"])
@pytest.mark.parametrize("days", [0, 7])
async def test_a_move_says_when_the_address_comes_by_dhcp(runtime: str, days: int, monkeypatch):
    async def nothing(*a: object) -> list[str]:
        return []

    monkeypatch.setattr(relocate_job, "refusal", lambda *a: "")
    monkeypatch.setattr(relocate_job, "ports_can_be_kept", nothing)
    monkeypatch.setattr(relocate_job.guest_reach, "notes", nothing)
    monkeypatch.setattr(relocate_job.Relocate, "_offered", lambda self, w: {})
    monkeypatch.setattr(relocate_job.Relocate, "_days", lambda self, p: days)
    store = Store(":memory:")
    app = load_builtin()["gitea"].instantiate("notes", "Notes", {}, {})
    store.put("workload", "notes", app.model_copy(update={"host_id": "linux:a"}))
    move = relocate_job.Relocate(SimpleNamespace(store=store))
    for used in (True, False):
        monkeypatch.setattr(relocate_job, "_port_in_use", lambda w, store, used=used: used)
        said = await move.preview({"workload": "notes", "runtime": runtime}, None)  # type: ignore[arg-type]
        assert ("by DHCP" in said) is (runtime == "proxmox-vm" and used)


@pytest.mark.parametrize("closing", [False, True])
@pytest.mark.parametrize("runtime", [*backends.RUNTIMES, "", "later"])
async def test_images_are_loaded_before_a_change_in_every_runtime(
    runtime: str, closing: bool, monkeypatch
):
    """One that cannot be had changes nothing. Closing off waits for no registry, and of a
    runtime this version does not know nothing is asked."""
    asked: list[str] = []

    async def call(self: object, runner: object, request: dict, **kw: object) -> dict:
        asked.append(request["action"])
        raise proxmox_lxc.LxcError("no route to the registry")

    class Began(Exception):
        """The change itself: the old setup would go now."""

    async def begins(*a: object) -> None:
        raise Began

    monkeypatch.setattr(proxmox_lxc.ProxmoxLxcBackend, "call", call)
    monkeypatch.setattr(comeback, "keep_left", begins)
    app = load_builtin()["gitea"].instantiate("notes", "Notes", {}, {})
    old = app.model_copy(update={"runtime": runtime, "host_id": "linux:a", "state": "running"})
    doc = old.model_dump(mode="json")
    store = Store(":memory:")
    store.put("workload", "notes", doc)
    before = store.get("workload", "notes")
    runner = Quiet() if closing or runtime == "later" else NoRegistry()
    live = actions.LiveBackend(store, {}, {}, {"linux:a": SimpleNamespace(runner=runner)})  # type: ignore[dict-item]
    new = {**doc, "name": "Papers"}
    first = runtime != "later" and not closing
    with pytest.raises(Untouched if first else Began) as told:
        await live._reshape(doc, new, new if closing else doc, "linux:a", {})
    assert asked == (["fetch"] if first and runtime == "proxmox-lxc" else [])
    assert ("no route to the registry" in str(told.value)) is first
    assert store.get("workload", "notes") == before


class Quiet:
    """A host on which nothing may be run."""

    async def run(self, argv: list[str], **kw: object) -> None:
        raise AssertionError(f"ran {argv}")


class NoRegistry:
    """A host that has no image and reaches no registry; nothing else may be run."""

    async def run(self, argv: list[str], **kw: object) -> Result:
        assert argv[1] in ("image", "pull"), f"ran {argv}"
        return Result(argv, 1, "", "Error: no route to the registry")


def later(**kw: object) -> Workload:
    return Workload.model_validate(
        {"id": "notes", "name": "Notes", "runtime": "later", "host_id": "linux:a", **kw}
    )


@pytest.mark.parametrize("params", [{"action": "deploy"}, {"action": "deploy", "fresh": True},
                                    {"action": "remove"}, {"action": "remove", "purge": True}])  # fmt: skip
async def test_a_runtime_of_a_later_version_is_neither_started_nor_deleted(params: dict):
    store = Store(":memory:")
    host = Host(id="linux:a", name="a", platform=Platform.LINUX, address="10.0.0.1")
    store.put("host", host.id, host)
    store.put("workload", "notes", later())
    asked: list[str] = []

    async def machines(action: str, p: dict) -> dict:
        asked.append(action)
        return {}

    async def write(op: dict) -> None:
        store.put(op["kind"], op["id"], op["data"])

    live = actions.LiveBackend(store, {}, {}, {"linux:a": SimpleNamespace(runner=Quiet())})
    live.guests, live.write = machines, write
    params = dict(params)
    with pytest.raises(ValueError, match="unknown runtime 'later'"):
        await live._workload(f"workload.{params.pop('action')}", {"workload": "notes", **params})
    assert not asked and store.get("workload", "notes")["runtime"] == "later"


async def test_an_old_copy_of_a_runtime_of_a_later_version_is_kept(monkeypatch):
    store = Store(":memory:")
    store.put("host", "linux:a", {"id": "linux:a", "name": "a"})
    now = later(runtime="", host_id="linux:b")
    held = relocate.Relocation(
        workload="notes", from_runtime="later", to_runtime="podman", from_host="linux:a",
        to_host="linux:b", state=relocate.State.HELD, before=later().model_dump(mode="json"),
    )  # fmt: skip
    store.put(relocate.KIND, "notes", held)
    monkeypatch.setattr(
        removal.guest_reach, "side_of", lambda rt, h: (SimpleNamespace(runner=Quiet()), None)
    )
    with pytest.raises(ValueError, match="unknown runtime 'later'"):
        await removal.drop_old(SimpleNamespace(store=store), now)
    assert store.get(relocate.KIND, "notes")


@pytest.mark.parametrize("runtime", backends.RUNTIMES)
def test_a_backend_agrees_with_itself(runtime: str):
    backend = backends.load(runtime)
    assert isinstance(backend.traits, Traits)
    assert backend.traits.own_machine == (backend.kind == backends.Kind.VM)
    assert backend.traits.own_machine or not backend.traits.behind_server


def test_who_starts_a_crashed_application_again():
    """Podman and its agent do, in a virtual machine too; Proxmox does not for its
    containers. (What the health checks do about it is something else.)"""
    again = {r for r in backends.RUNTIMES if backends.traits_of(r).restarts_crashed}
    assert again == RUNTIMES - {"proxmox-lxc"}


@pytest.mark.parametrize(
    "what, case",
    [
        (Can.RUN_BESIDE, "test_a_command_beside_the_service_sees_its_data"),
        (Can.CONSOLE, "test_a_console_can_be_opened"),
    ],
)
def test_the_contract_tests_know_the_same_gaps(what: Can, case: str):
    """There the backend is tried out, on stand-ins and on real machines."""
    assert {r for r, c in GAPS if c == case} == RUNTIMES - answer(what)


@pytest.mark.parametrize("lang", ["en", "de", "es", "fr", "it"])
@pytest.mark.parametrize("runtime", backends.RUNTIMES)
def test_what_it_cannot_do_is_said_in_every_language_with_what_to_do(runtime: str, lang: str):
    backend = backends.load(runtime)
    for what in Can:
        if not (english := backend.why_not(what, "Notes")):
            continue
        assert isinstance(english, i18n.I18nStr)
        said = i18n.render(english.meta(), lang)
        assert "{" not in said and len(said.rstrip(".").split(". ")) > 1, said
        assert lang == "en" or said != english
