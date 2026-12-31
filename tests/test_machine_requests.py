"""What is asked of a server when a virtual machine is made, looked for, started, stopped or
taken away: every request with its fields, in order, for each runtime.

The answers are kept in `data/machine_requests.json`, written from the code before the
backends were asked instead of the names of runtimes. `python tests/test_machine_requests.py`
writes them anew; a difference is a change of behaviour and has to be meant.
"""

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from opstend import directory_vm
from opstend.adapters.runner import Result
from opstend.cluster.enrollment import TOKEN_PREFIX
from opstend.core import inflight
from opstend.core.store import Store
from opstend.onboarding import linux
from opstend.workloads import declined, guest_door, guests, kept, lost, removal
from opstend.workloads.models import Workload

KEPT = Path(__file__).parent / "data" / "machine_requests.json"
MAC = "52:54:00:aa:bb:cc"
TOKEN = ".".join((TOKEN_PREFIX, "0" * 32, "c2VjcmV0"))  # made up
RUNTIMES = ("proxmox-vm", "libvirt-vm")


class Server:
    """One server with a machine on it; whatever is asked of it is written down."""

    def __init__(self, patch: Callable[[Any, str, Any], None], breaks: str = "") -> None:
        self.asked: list[Any] = []
        self.breaks = breaks
        self.on, self.there = "running", True
        self.store = Store(":memory:")
        for node, host in (("n-a", "linux:a"), ("n-vm", "linux:vm")):
            self.store.put("node", node, {"id": node, "name": node, "host_id": host,
                                          "features": [kept.FEATURE]})  # fmt: skip
            self.store.put("host", host, {"id": host, "name": host[6:], "address": "10.0.0.5"})
        self.store.put("bridge", "b", {"id": "b", "host_id": "linux:a", "name": "vmbr0",
                                       "address": "10.0.0.5/24"})  # fmt: skip
        self.rt = SimpleNamespace(
            store=self.store, write=self.write, machines={"linux:vm": object()},
            proxmox_adapter_for=self.adapter_for, runner_for=self.runner_for,
            host_runner=lambda host: None, remove_node=self.remove_node,
            removal_plan=self.removal_plan, node_by_name=lambda name: None,
            join_token=self.join_token, raft=SimpleNamespace(leader_id="n-a"),
            host_changes=SimpleNamespace(run_install=self.install),
            audit=SimpleNamespace(record=lambda *a, **kw: self.note("audit", a, kw)),
            engine=SimpleNamespace(list=lambda **kw: []),
        )  # fmt: skip
        patch(directory_vm, "on_server", self.on_server)
        patch(directory_vm, "first_boot", self.first_boot)
        patch(directory_vm, "drop_setup_login", self.drop_login)
        patch(directory_vm, "keypair", lambda: ("private", "public"))
        patch(guest_door, "can", lambda store, server: True)
        patch(guest_door, "open_new", self.open_new)
        patch(linux, "_wait_for_record", self.joined)
        patch(linux, "_wait_for_node", self.joined)
        patch(lost, "fleet_id", lambda rt: "AB:CD")
        patch(inflight, "job_id", lambda: "job-1")

    def note(self, what: str, *said: Any) -> None:
        self.asked.append(json.loads(json.dumps([what, *said], default=str)))
        if what == self.breaks:
            self.breaks = ""
            raise RuntimeError(f"broke at {what}")

    async def write(self, op: dict[str, Any]) -> None:
        self.note("write", op["op"], op["kind"], op["id"])

    async def on_server(
        self, rt: Any, server: str, request: dict[str, Any], timeout: float, command: str
    ) -> dict[str, Any]:
        self.note(f"{command} {request['action']}", server, request, timeout)
        mine = {"name": "vm-notes", "mac": MAC}
        match request["action"]:
            case "create" if command == "guest-vm":
                return {"vmid": 9700, "mac": MAC, "storage": "local-lvm"}
            case "create":
                return {**mine, "domain": "opstend-vm-notes"}
            case "address":
                return {"address": "10.0.0.50"}
            case "check_address":
                return {"gateway": "10.0.0.1"}
            case "look":
                more = {"app": "notes", "fleet": "AB:CD", "job": "job-1", "unfinished": True}
                return {"exists": True, "ours": True, **mine, **more} if self.there else {}
        return {}

    def adapter_for(self, host: str) -> Any:
        self.note("api of", host)

        async def get(path: str, **kw: Any) -> Any:
            self.note("api get", path, kw)
            if path.endswith("/config"):
                return {"cicustom": "user=x", "description": "made\nJob: job-1",
                        "net0": f"virtio={MAC},bridge=vmbr0"}  # fmt: skip
            if path.startswith("/cluster/resources"):
                machine = {"vmid": 9700, "name": "vm-notes", "node": "a", "status": "stopped",
                           "tags": "opstend-vm"}  # fmt: skip
                return [machine] if self.there else []
            if path.endswith("network-get-interfaces"):
                address = {"ip-address-type": "ipv4", "ip-address": "10.0.0.50", "prefix": 24}
                return {"result": [{"hardware-address": MAC, "ip-addresses": [address]}]}
            return {"status": self.on}

        async def put(path: str, **kw: Any) -> None:
            self.note("api put", path, kw)

        async def post(path: str, **kw: Any) -> str:
            self.note("api post", path, kw)
            self.on = "running" if path.endswith("/start") else "stopped"
            return "upid"

        async def wait_task(node: str, upid: str) -> None:
            self.note("api wait", node)

        return SimpleNamespace(get=get, put=put, post=post, wait_task=wait_task)

    def runner_for(self, node: str) -> Any:
        async def run(argv: list[str], **kw: Any) -> Result:
            self.note("run", node, argv)
            if argv[:2] == ["virsh", "start"]:
                self.on = "running"
            if argv[:2] == ["virsh", "shutdown"]:
                self.on = "shut off"
            return Result(argv, 0, self.on if argv[1:2] == ["domstate"] else "", "")

        return SimpleNamespace(run=run)

    async def remove_node(self, node: str, **kw: Any) -> None:
        self.note("remove node", node, kw)

    def removal_plan(self, node: str, **kw: Any) -> dict[str, Any]:
        self.note("may the node go", node, kw)
        return {"blockers": []}

    async def join_token(self, **kw: Any) -> str:
        self.note("join token", kw)
        return TOKEN

    async def first_boot(self, *a: Any) -> None:
        self.note("first boot", *a)

    async def drop_login(self, *a: Any) -> None:
        self.note("drop login", *a)

    async def install(self, request: Any, progress: Any) -> dict[str, Any]:
        self.note("join", request.address, request.name, request.labels, request.job)
        return {"node_id": "n-vm", "host_id": "linux:vm"}

    async def open_new(self, rt: Any, *a: Any) -> None:
        self.note("open its cluster port", *a)

    async def joined(self, rt: Any, name: str) -> dict[str, Any]:
        self.note("joined", name)
        return {"id": "n-vm", "host_id": "linux:vm"}


def guest(kind: str, runtime: str) -> dict[str, Any]:
    """A machine as it is recorded: by its number on Proxmox VE, by its name on libvirt."""
    own = (
        {"domain": "opstend-vm-notes"}
        if (kind or runtime) == "libvirt-vm"
        else {"vmid": 9700, "pve_node": "a", "storage": "local-lvm"}
    )
    return {
        "kind": kind, "server": "n-a", "node": "n-vm", "host": "linux:vm", "name": "vm-notes",
        "mac": MAC, "address": "10.0.0.50", **own,
    }  # fmt: skip


def app(runtime: str, **more: Any) -> Workload:
    service = {"name": "web", "image": "docker.io/library/nginx:1"}
    return Workload.model_validate(
        {"id": "notes", "name": "Notes", "runtime": runtime, "services": [service],
         "host_id": "linux:a", "created_at": "2026-01-01T00:00:00Z", **more}
    )  # fmt: skip


Do = Callable[[Server], Awaitable[Any]]


def cases() -> dict[str, tuple[str, Do]]:
    """Name -> where it breaks ("" nowhere), what is done."""
    out: dict[str, tuple[str, Do]] = {}

    def case(name: str, do: Do, breaks: str = "") -> None:
        assert name not in out
        out[name] = (breaks, do)

    def act(op: str, w: Workload, **params: Any) -> Do:
        async def do(s: Server) -> Any:
            s.store.put("workload", w.id, w)
            return await guests.action(s.rt, op, {"workload": w.id, **params})  # type: ignore[arg-type]

        return do

    for runtime in RUNTIMES:
        fixed = {"address": "10.0.0.20/24", "gateway": "10.0.0.1"}
        numbered = runtime == "proxmox-vm"
        new, moved = app(runtime, **fixed), app(runtime, address="10.0.0.20/24")
        case(f"{runtime}: make for an installation", act("make", new, host="linux:a", static=True))
        case(f"{runtime}: make for a move", act("make", moved, host="linux:a"))
        case(f"{runtime}: make in place of an unfinished one",
             act("make", app(runtime), host="linux:a", static=True, replaces=105))  # fmt: skip
        first, join = (
            ("first boot", "join") if numbered else ("libvirt-vm first-boot", "libvirt-vm install")
        )
        for name, at in (("first start", first), ("joining", join)):
            case(f"{runtime}: make, the {name} fails",
                 act("make", app(runtime), host="linux:a"), breaks=at)  # fmt: skip
        case(f"{runtime}: which one a job began",
             act("begun", app(runtime), host="linux:a", job="job-1"))  # fmt: skip
        case(f"{runtime}: which one another job began",
             act("begun", app(runtime), host="linux:a", job="job-2"))  # fmt: skip
        draft = app(runtime, state="draft")
        case(f"{runtime}: discard an unfinished one",
             act("discard_machine", draft, vmid=9700 if numbered else MAC))  # fmt: skip

        async def ask(s: Server, runtime: str = runtime) -> Any:
            return await lost.asker(s.rt, runtime)("n-a", {"action": "look", "name": "vm-notes"})

        case(f"{runtime}: look for a lost one", ask)

        async def unfinished(s: Server, draft: Workload = draft) -> Any:
            doc = draft.model_dump(mode="json")
            return [
                await declined.unfinished_machine(s.rt, doc, "linux:a"),  # type: ignore[arg-type]
                await declined.machine_gone(s.rt, doc),  # type: ignore[arg-type]
            ]

        case(f"{runtime}: is there an unfinished one", unfinished)

        for state in ("draft", "failed", "running"):
            for tried in (True, False):

                async def again(
                    s: Server, runtime: str = runtime, state: str = state, tried: bool = tried
                ) -> Any:
                    s.store.delete("node", "n-vm")
                    w = app(runtime, state=state, never_held_data=tried)
                    return declined.failed_machine(s.rt, w.model_dump(mode="json"))  # type: ignore[arg-type]

                case(f"{runtime}: may a {state} one be installed over, tried: {tried}", again)

    # What is recorded of the machine and of the application need not say the same: a move
    # changes one before the other.
    for runtime in ("", "podman", "proxmox-lxc", *RUNTIMES):
        for kind in ("", *RUNTIMES):
            if not kind and runtime not in RUNTIMES:
                continue
            w = app(runtime, guest=guest(kind, runtime), host_id="linux:vm")
            both = f"application {runtime or 'default'}, machine {kind or 'not said'}"
            for purge in (True, False):
                for leaving in (True, False):

                    async def unmake(
                        s: Server, w: Workload = w, purge: bool = purge, leaving: bool = leaving
                    ) -> Any:
                        on: list[str] = []
                        others = await guests.unmake(
                            s.rt, w, w.guest or {}, purge=purge, leaving=leaving, still_starts=on  # type: ignore[arg-type]
                        )  # fmt: skip
                        return [others, on]

                    case(f"{both}: take away, data {purge}, leaving {leaving}", unmake)

            async def may_go(s: Server, w: Workload = w) -> Any:
                return await removal._machine(s.rt, w, w.guest or {})

            case(f"{both}: may it go", may_go)
            if runtime in RUNTIMES:

                async def boot(s: Server, w: Workload = w) -> Any:
                    s.on = "stopped"
                    s.store.put("workload", w.id, w)
                    return await guests.action(s.rt, "boot", {"workload": w.id})  # type: ignore[arg-type]

                case(f"{both}: start", boot)
    return out


async def told(name: str, patch: Callable[[Any, str, Any], None]) -> dict[str, Any]:
    breaks, do = cases()[name]
    server = Server(patch, breaks)
    try:
        out = json.loads(json.dumps(await do(server), default=str))
    except Exception as exc:
        out = f"{type(exc).__name__}: {exc}"
        if getattr(exc, "left_behind", False):
            out += " (left behind)"
    return {"asked": server.asked, "out": out}


@pytest.mark.parametrize("name", cases())
async def test_the_server_is_asked_the_same(name: str, monkeypatch: pytest.MonkeyPatch):
    kept = json.loads(KEPT.read_text())
    assert await told(name, monkeypatch.setattr) == kept[name]


def test_no_case_is_kept_that_is_not_asked():
    assert json.loads(KEPT.read_text()).keys() == cases().keys()


async def _all() -> dict[str, Any]:
    out = {}
    for name in cases():
        with pytest.MonkeyPatch.context() as patch:
            out[name] = await told(name, patch.setattr)
    return out


if __name__ == "__main__":
    with suppress(FileNotFoundError):
        KEPT.unlink()
    KEPT.write_text(json.dumps(asyncio.run(_all()), indent=1, ensure_ascii=False) + "\n")
    sys.exit(0)
