"""The host side of moving the controller into its own guest: pure parts and the state files."""

import json
import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from opstend import core_move
from opstend.proxmox import core_guest as cg


def test_request_refuses_unknown_fields_and_bad_values():
    with pytest.raises(ValidationError):
        cg.Request.model_validate({"action": "probe", "surprise": 1})
    with pytest.raises(ValidationError):
        cg.Request(action="create", vmid=5)
    assert cg.Request(action="probe").name == "opstend-core"


def test_forward_rules_forward_and_masquerade_every_port():
    text = cg.forward_rules("10.0.0.5", "10.0.0.9", (("tcp", 8443, 8443), ("udp", 51820, 51820)))
    assert "ip daddr 10.0.0.5 tcp dport 8443 dnat to 10.0.0.9:8443" in text
    assert "ip daddr 10.0.0.5 udp dport 51820 dnat to 10.0.0.9:51820" in text
    assert "ip daddr 10.0.0.9 udp dport 51820 masquerade" in text
    assert text.count("hook") == 3  # prerouting, output (the host itself), postrouting


def test_the_proof_depends_on_key_and_nonce():
    assert cg.digest("ab" * 32, "n1") == cg.digest("ab" * 32, "n1")
    assert cg.digest("ab" * 32, "n1") != cg.digest("ab" * 32, "n2")
    assert cg.digest("ab" * 32, "n1") != cg.digest("cd" * 32, "n1")


def test_into_container_maps_the_controller_user_and_keeps_root():
    owner = cg.into_container(0, (110, 120), (999, 998), 100000)
    assert owner(110, 120) == (100999, 100998)
    assert owner(0, 0) == (100000, 100000)
    shifted = cg.into_container(100000, (110, 120), (999, 998), 200000)
    assert shifted(100110, 100000) == (200999, 200000)


def test_copy_owned_keeps_modes_links_and_applies_the_owner(tmp_path: Path):
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "sub" / "a.txt").write_text("a")
    (src / "sub" / "a.txt").chmod(0o640)
    os.symlink("a.txt", src / "sub" / "link")
    seen: list[tuple[int, int]] = []

    def owner(uid: int, gid: int) -> tuple[int, int]:
        seen.append((uid, gid))
        return os.getuid(), os.getgid()

    cg.copy_owned(src, tmp_path / "dst", owner)
    assert (tmp_path / "dst" / "sub" / "a.txt").read_text() == "a"
    assert (tmp_path / "dst" / "sub" / "a.txt").stat().st_mode & 0o777 == 0o640
    assert os.readlink(tmp_path / "dst" / "sub" / "link") == "a.txt"
    assert len(seen) == 4


def test_the_new_settings_use_the_guest_name_and_the_usual_ports():
    old = {
        "node": {"id": "node-a", "name": "a", "address": "10.0.0.5"},
        "listen": {"web": "0.0.0.0:28443", "cluster": "0.0.0.0:28471"},
        "data_dir": "/x",
    }
    new = yaml.safe_load(cg.new_config(old, {"name": "core", "address": "10.0.0.9"}))
    assert new["node"] == {"id": "node-a", "name": "core", "address": "10.0.0.9"}
    assert new["listen"]["web"] == "0.0.0.0:8443"
    assert new["listen"]["cluster"] == "0.0.0.0:47471"
    assert new["data_dir"] == cg.DATA_MOUNT


def test_the_host_becomes_a_managed_node_off_the_forwarded_ports():
    old = {
        "node": {"id": "node-a", "name": "a", "address": "10.0.0.5", "manage_self": True},
        "listen": {"web": "0.0.0.0:8443", "cluster": "0.0.0.0:47471"},
        "data_dir": "/var/lib/opstend",
    }
    st = {"host_node": "node-a-host", "host_name": "a"}
    cfg = yaml.safe_load(cg.managed_config(old, st, Path("/t/token")))
    assert cfg["node"]["id"] == "node-a-host"
    assert cfg["node"]["name"] == "a"
    assert cfg["node"]["manage_self"] is True
    assert cfg["listen"] == {"web": "127.0.0.1:8443", "cluster": "0.0.0.0:47472"}
    assert cfg["cluster"] == {"join_token_file": "/t/token"}


def test_the_marker_and_proof_follow_the_confirmation(tmp_path: Path):
    key = "ab" * 32
    assert core_move.proof(tmp_path, "a" * 16)["proof"] is None  # not moved at all
    (tmp_path / cg.MARKER).write_text(json.dumps({"id": "m1", "role": "guest", "key": key}))
    assert core_move.in_guest(tmp_path)
    assert core_move.proof(tmp_path, "a" * 16) == {"state": "waiting", "proof": None}
    core_move._save_state(tmp_path, {"id": "m1", "state": "confirmed"})
    answer = core_move.proof(tmp_path, "a" * 16)
    assert answer["proof"] == cg.digest(key, "a" * 16)
    assert core_move.proof(tmp_path, "!")["proof"] is None  # not a nonce
    core_move._save_state(tmp_path, {"id": "other", "state": "confirmed"})
    assert core_move.proof(tmp_path, "a" * 16)["proof"] is None


def test_a_move_that_is_not_in_a_state_to_go_back_is_refused(tmp_path: Path):
    ctx = cg.Ctx(layout=cg.Layout(root=tmp_path), state=tmp_path / "state")
    ctx.state.mkdir()
    cg.save(ctx, {"id": "a1b2c3d4e5f6", "state": "cleaned"})
    with pytest.raises(cg.Refused):
        cg.back(ctx, cg.Request(action="back", id="a1b2c3d4e5f6"))
    with pytest.raises(cg.Refused):
        cg.cleanup(ctx, cg.Request(action="cleanup", id="a1b2c3d4e5f6"))
    with pytest.raises(cg.Refused):
        cg.remove(ctx, cg.Request(action="remove", id="a1b2c3d4e5f6"))


def _ctx(tmp_path: Path, calls: list[list[str]], answer: str = "") -> cg.Ctx:
    def run(argv: list[str], **_: object) -> str:
        calls.append(argv)
        gone = any(c[:2] == ["qm", "destroy"] for c in calls)  # a destroyed VM is not listed
        return "[]" if gone and argv[:3] == ["pvesh", "get", "/cluster/resources"] else answer

    ctx = cg.Ctx(layout=cg.Layout(root=tmp_path), state=tmp_path / "state", run=run)
    ctx.state.mkdir(exist_ok=True)
    return ctx


def test_a_command_in_a_vm_goes_through_the_one_off_login_and_in_a_container_through_pct(
    tmp_path: Path,
):
    calls: list[list[str]] = []
    ctx = _ctx(tmp_path, calls)
    vm = {"id": "a1b2c3d4e5f6", "kind": "vm", "vmid": 9771, "address": "10.0.0.9"}
    cg.gexec(ctx, vm, ["tee", "/etc/a b"])
    ssh = calls[-1]
    assert ssh[0] == "ssh" and ssh[-2] == f"{cg.SETUP_USER}@10.0.0.9"
    assert ssh[-1] == "sudo -n tee '/etc/a b'"  # one quoted line: the VM's shell reads it
    assert "StrictHostKeyChecking=yes" in ssh and "BatchMode=yes" in ssh
    cg.gexec(ctx, {"id": "a1b2c3d4e5f6", "vmid": 9771}, ["true"])
    assert calls[-1] == ["pct", "exec", "9771", "--", "true"]


def test_the_vm_takes_its_data_disk_where_the_controller_keeps_its_data():
    from opstend.proxmox import guest_vm

    req = guest_vm.Request(
        action="create", name="core", bridge="vmbr0", host_key_public="", setup_key="",
        data_mount="/var/lib/opstend",
    )  # fmt: skip
    text = guest_vm.user_data(req)
    assert '"/var/lib/opstend"' in text and "/var/lib/containers" not in text
    default = guest_vm.Request(action="finish", vmid=100)
    assert default.data_mount == "/var/lib/containers"
    with pytest.raises(ValidationError):
        guest_vm.Request.model_validate({"action": "finish", "vmid": 100, "data_mount": "/etc"})


def test_taking_a_vm_away_goes_through_the_vm_command_and_forgets_its_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from opstend.proxmox import directory_vm

    monkeypatch.setattr(directory_vm, "files_storage", lambda run: ("local", tmp_path))
    calls: list[list[str]] = []
    ctx = _ctx(tmp_path, calls, answer="[]")
    for suffix in ("ssh", "known"):
        (ctx.state / f"a1b2c3d4e5f6.{suffix}").write_text("x")
    cg.destroy(ctx, {"id": "a1b2c3d4e5f6", "kind": "vm", "vmid": 9771})
    assert not list(ctx.state.glob("a1b2c3d4e5f6.*"))  # the VM was not there; the login is gone
    answer = '[{"vmid": 9771, "tags": "opstend-vm"}]'
    ctx = _ctx(tmp_path, calls := [], answer=answer)
    cg.destroy(ctx, {"id": "a1b2c3d4e5f6", "kind": "vm", "vmid": 9771})
    assert ["qm", "stop", "9771", "--skiplock", "1"] in calls
    assert not any(c[0] == "pct" for c in calls)


def test_the_request_and_the_settings_name_the_kind_of_guest():
    assert cg.Request(action="create", kind="vm").kind == "vm"
    with pytest.raises(ValidationError):
        cg.Request.model_validate({"action": "create", "kind": "docker"})
    assert core_move.Settings(kind="vm").request("create")["kind"] == "vm"
    assert core_move.Settings().request("create")["kind"] == "container"


def _templates(tmp_path: Path, calls: list[list[str]], arches: tuple[str, ...]) -> cg.Ctx:
    """A server with no Debian template yet, answering as Proxmox VE does. The table of
    `pveam available` got a third column (the architecture) in 9.3: a name is no longer the
    last word of its line."""
    offered = [f"debian-13-standard_13.6-1_{arch}.tar.zst" for arch in arches]

    def run(argv: list[str], **_: object) -> str:
        calls.append(argv)
        if argv == ["hostname"]:
            return "pve\n"
        if argv[:2] == ["pveam", "available"]:
            return "".join(f"system  {name}  {name.split('_')[-1][:5]}\n" for name in offered)
        if argv[:3] == ["pvesh", "get", "/storage"]:
            return '[{"storage": "local", "content": "vztmpl"}]'
        if argv[:3] == ["pvesh", "get", "/nodes/pve/aplinfo"]:
            return json.dumps(
                [{"template": "debian-13-turnkey-openvpn_19.1.1-1_amd64.tar.zst"}]
                + [{"template": name, "architecture": name.split("_")[-1][:5]} for name in offered]
            )
        return "[]"

    return cg.Ctx(layout=cg.Layout(root=tmp_path), state=tmp_path / "state", run=run)


@pytest.mark.parametrize("machine,arch", [("x86_64", "amd64"), ("aarch64", "arm64")])
def test_the_template_for_this_processor_is_found_whatever_columns_proxmox_prints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, machine: str, arch: str
):
    monkeypatch.setattr(cg.platform, "machine", lambda: machine)
    calls: list[list[str]] = []
    ctx = _templates(tmp_path, calls, ("amd64", "arm64"))
    name = f"debian-13-standard_13.6-1_{arch}.tar.zst"
    assert cg.template_name(ctx, "") == ("local", f"local:vztmpl/{name}")
    assert ["pveam", "download", "local", name] in calls


def _net(tmp_path: Path, dev: str, link: str) -> cg.Ctx:
    def run(argv: list[str], **_: object) -> str:
        if argv[-2:] == ["show", "default"]:
            return json.dumps([{"dev": dev, "gateway": "10.0.0.1"}])
        if "addr" in argv:
            info = {"family": "inet", "scope": "global", "local": "10.0.0.2", "prefixlen": 24}
            return json.dumps([{"addr_info": [info]}])
        return link

    return cg.Ctx(layout=cg.Layout(root=tmp_path), state=tmp_path / "state", run=run)


@pytest.mark.parametrize("kind", ["bridge", "openvswitch"])
def test_the_bridge_that_carries_the_servers_address_is_taken(tmp_path: Path, kind: str):
    link = json.dumps([{"ifname": "vmbr0", "linkinfo": {"info_kind": kind}}])
    assert cg.host_network(_net(tmp_path, "vmbr0", link), "")["bridge"] == "vmbr0"


@pytest.mark.parametrize("linkinfo", [{}, {"linkinfo": {"info_kind": "vlan"}}])
def test_an_address_that_is_not_on_a_bridge_is_said_at_once(
    tmp_path: Path, linkinfo: dict[str, object]
):
    link = json.dumps([{"ifname": "eth0", **linkinfo}])
    with pytest.raises(cg.Refused, match="eth0 holds this server's address but is not a bridge"):
        cg.host_network(_net(tmp_path, "eth0", link), "")


def test_no_loopback_resolver_is_handed_to_a_guest(monkeypatch: pytest.MonkeyPatch):
    text = "nameserver 127.0.0.53\nnameserver 127.0.0.1\nnameserver 10.0.0.1\n"
    monkeypatch.setattr(cg.Path, "read_text", lambda *_a, **_k: text)
    assert cg._resolvers() == ["10.0.0.1"]


@pytest.mark.parametrize("answers,up", [({"10.0.0.2"}, True), ({"10.0.0.1"}, True), (set(), False)])
def test_a_gateway_that_answers_no_ping_does_not_hold_up_a_container(
    tmp_path: Path, answers: set[str], up: bool
):
    def run(argv: list[str], **_: object) -> str:
        return "1 packets transmitted, 1 received" if argv[-1] in answers else "0 received"

    ctx = cg.Ctx(layout=cg.Layout(root=tmp_path), state=tmp_path / "state", run=run)
    st = {"vmid": 100, "gateway": "10.0.0.1", "host_address": "10.0.0.2"}
    assert cg._up(ctx, st) is up


def test_the_containers_own_folder_is_open_to_the_user_pct_unpacks_as(tmp_path: Path):
    from opstend.proxmox import pct

    left = tmp_path / "9771"
    before = os.umask(0o077)
    try:
        left.mkdir()
        with pct.open_to_guest(tmp_path, 9771):
            (tmp_path / "made").mkdir()
    finally:
        os.umask(before)
    assert left.stat().st_mode & 0o777 == 0o755
    assert (tmp_path / "made").stat().st_mode & 0o777 == 0o755


def _made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> list[str]:
    """`create` with everything on the server stood in for; returns what was written or run."""
    did: list[str] = []
    net = {"bridge": "vmbr0", "gateway": "10.0.0.1", "host": "10.0.0.5"}
    for name, value in (
        ("host_network", lambda ctx, bridge: net),
        ("old_facts", lambda ctx: {}),
        ("data_size_gb", lambda facts: 8),
        ("rootdir_storage", lambda *a: "local"),
        ("template_name", lambda *a: ("local", "local:vztmpl/debian.tar.zst")),
        ("pick_vmid", lambda ctx, req: 9771),
        ("free_address", lambda ctx, n: "10.0.0.9/24"),
        ("own_wheel", lambda ctx: tmp_path / "opstend.whl"),
        ("own_version", lambda ctx: "1.0.0"),
        ("installer", lambda: b""),
        ("ensure_pool", lambda ctx: None),
        ("_wait", lambda *a: None),
        ("_name_servers", lambda *a: None),
        ("push", lambda *a: None),
        ("gexec", lambda *a, **k: ""),
        ("ensure_sweeper", lambda ctx: None),
        ("_write", lambda path, *a: did.append(str(path))),
    ):
        monkeypatch.setattr(cg, name, value)
    ctx = cg.Ctx(
        layout=cg.Layout(root=tmp_path), state=tmp_path, pve=tmp_path, lxc_dir=tmp_path,
        run=lambda argv, **_: did.append(" ".join(argv)) or "",
    )  # fmt: skip
    cg.create(ctx, cg.Request(action="create", mode=mode))
    return did


def test_a_new_opstend_takes_no_address_of_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """With a forward, the server could not join: its address led back into the guest, and
    OpsTend saved nothing any more."""
    did = _made(tmp_path, monkeypatch, "new")
    assert any(d.startswith("pct create 9771") for d in did)
    assert not any("nft" in d or "forward" in d for d in did)


@pytest.mark.parametrize("mode", ["new", "move"])
def test_the_forward_is_only_applied_again_after_a_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
):
    ctx = cg.Ctx(layout=cg.Layout(root=tmp_path), state=tmp_path / "state")
    ctx.state.mkdir()
    cg.save(ctx, {"id": "a1b2c3d4e5f6", "state": "confirmed", "mode": mode})
    done: list[str] = []
    monkeypatch.setattr(cg, "apply_forward", lambda *a: done.append("apply"))
    monkeypatch.setattr(cg, "drop_forward", lambda *a: done.append("drop"))
    cg.handle(cg.Request(action="forward", id="a1b2c3d4e5f6"), ctx)
    assert done == ["drop" if mode == "new" else "apply"]


def test_a_move_forwards_the_old_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    done: list[str] = []
    monkeypatch.setattr(cg, "read_config", lambda lay: {})
    monkeypatch.setattr(cg, "old_run", lambda *a, **k: "")
    monkeypatch.setattr(cg, "_fill_container", lambda *a: None)
    monkeypatch.setattr(cg, "gexec", lambda *a, **k: "")
    monkeypatch.setattr(cg, "apply_forward", lambda *a: done.append("apply"))
    ctx = cg.Ctx(
        layout=cg.Layout(root=tmp_path), state=tmp_path, run=lambda argv, **_: "",
        command="opstend",
    )  # fmt: skip
    st = {"id": "a1b2c3d4e5f6", "address": "10.0.0.9", "host_address": "10.0.0.5", "name": "c"}
    cg._move(ctx, st)
    assert done == ["apply"]


@pytest.mark.parametrize(("mode", "proposed"), [("new", "10.0.0.9/24"), ("move", "")])
def test_the_probe_names_the_address_a_new_guest_would_get(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, proposed: str
):
    for name, value in (
        ("host_network", lambda ctx, bridge: {"bridge": "vmbr0", "gateway": "10.0.0.1"}),
        ("old_facts", lambda ctx: {}),
        ("data_size_gb", lambda facts: 8),
        ("rootdir_storage", lambda *a: "local"),
        ("node", lambda ctx: "pve"),
        ("storages", lambda ctx: []),
        ("own_version", lambda ctx: "1.0.0"),
        ("all_moves", lambda ctx: []),
        ("free_address", lambda ctx, net: "10.0.0.9/24"),
    ):
        monkeypatch.setattr(cg, name, value)
    ctx = cg.Ctx(layout=cg.Layout(root=tmp_path), state=tmp_path, pve=tmp_path)
    found = cg.probe(ctx, cg.Request(action="probe", mode=mode))
    assert found["proposed_address"] == proposed
    # an address typed in its place needs the gateway too
    assert found["proposed_gateway"] == "10.0.0.1"


@pytest.mark.parametrize("taken", ["10.0.0.1", "10.0.0.5", "10.0.0.7", "10.0.0.8"])
def test_a_typed_address_that_is_in_use_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, taken: str
):
    """The gateway, this server, a guest's own setting, and whatever answers a ping."""
    monkeypatch.setattr(cg, "guest_addresses", lambda ctx: {"10.0.0.7"})
    ctx = cg.Ctx(
        layout=cg.Layout(root=tmp_path),
        state=tmp_path,
        run=lambda argv, **_: "1 received" if argv[-1] == "10.0.0.8" else "0 received",
    )
    net = {"host": "10.0.0.5", "gateway": "10.0.0.1", "prefix": 24}
    with pytest.raises(cg.Refused, match="already in use"):
        cg.check_free(ctx, net, f"{taken}/24")
    cg.check_free(ctx, net, "10.0.0.9/24")


def _lan(tmp_path: Path, neighbours: dict[str, str], flushed: list[str]) -> Any:
    """A bridge whose machines answer ARP but no ping (a firewall), with `neighbours`."""

    def run(argv: list[str], **_: object) -> str:
        if argv[:3] == ["ip", "neigh", "flush"]:
            flushed.append(argv[4])
            return ""
        if argv[:4] == ["ip", "-j", "neigh", "show"]:
            mac = neighbours.get(argv[5])
            state = ["REACHABLE"] if mac else ["FAILED"]
            return json.dumps([{"dst": argv[5], "lladdr": mac, "state": state}])
        return "0 received"

    return cg.Ctx(layout=cg.Layout(root=tmp_path), state=tmp_path, run=run)


LAN = {"bridge": "vmbr0", "host": "10.0.0.5", "gateway": "10.0.0.1", "prefix": 24}


def test_a_machine_that_answers_no_ping_has_its_address_all_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """#1018: a firewall drops the ping, ARP is still answered."""
    monkeypatch.setattr(cg, "guest_addresses", lambda ctx: set())
    flushed: list[str] = []
    ctx = _lan(tmp_path, {"10.0.0.6": "bc:24:11:00:00:06", "10.0.0.1": "02:00:00:00:00:01"},
               flushed)  # fmt: skip
    with pytest.raises(cg.Refused, match="already in use"):
        cg.check_free(ctx, LAN, "10.0.0.6/24")
    assert cg.free_address(ctx, LAN) == "10.0.0.7/24"
    # What was remembered of a machine that is gone does not count: it is asked anew.
    assert "10.0.0.7" in flushed


def test_a_router_answering_for_others_takes_no_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(cg, "guest_addresses", lambda ctx: set())
    router = "02:00:00:00:00:01"
    ctx = _lan(tmp_path, {"10.0.0.6": router, "10.0.0.1": router}, [])
    cg.check_free(ctx, LAN, "10.0.0.6/24")


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        ("10.0.1.50/24", "gateway 10.0.0.1 is not in its network"),
        ("10.0.0.50/28", "gateway 10.0.0.1 is not in its network"),
        ("10.0.0.0/24", "not of one machine"),
        ("10.0.0.255/24", "not of one machine"),
    ],
)
def test_a_typed_address_that_cannot_work_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, typed: str, said: str
):
    """The likeliest typo is another network or prefix: minutes of waiting otherwise."""
    monkeypatch.setattr(cg, "guest_addresses", lambda ctx: set())
    ctx = cg.Ctx(layout=cg.Layout(root=tmp_path), state=tmp_path, run=lambda argv, **_: "")
    net = {"host": "10.0.0.20", "gateway": "10.0.0.1", "prefix": 24}
    with pytest.raises(cg.Refused, match=said) as refused:
        cg.check_free(ctx, net, typed)
    assert "10.0.0.20/24" in str(refused.value)  # an example that would work


@pytest.mark.parametrize(("typed", "problem"), [("10.0.1.50/24", True), ("10.0.0.50/24", False)])
def test_the_probe_judges_a_typed_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, typed: str, problem: bool
):
    net = {"bridge": "vmbr0", "gateway": "10.0.0.1", "host": "10.0.0.5", "prefix": 24}
    for name, value in (
        ("host_network", lambda ctx, bridge: net),
        ("old_facts", lambda ctx: {}),
        ("data_size_gb", lambda facts: 8),
        ("rootdir_storage", lambda *a: "local"),
        ("node", lambda ctx: "pve"),
        ("storages", lambda ctx: []),
        ("own_version", lambda ctx: "1.0.0"),
        ("all_moves", lambda ctx: []),
        ("free_address", lambda ctx, net: "10.0.0.9/24"),
        ("guest_addresses", lambda ctx: set()),
    ):
        monkeypatch.setattr(cg, name, value)
    ctx = cg.Ctx(
        layout=cg.Layout(root=tmp_path), state=tmp_path, pve=tmp_path, run=lambda argv, **_: ""
    )
    asked = cg.Request(action="probe", mode="new", address=typed, gateway="10.0.0.1")
    assert bool(cg.probe(ctx, asked)["address_problem"]) is problem
