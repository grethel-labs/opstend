"""Part 8a: OpsTend makes the Directory's own VM on a Proxmox VE server and adds it as a
node that does not vote and runs no applications."""

import asyncio
import json
import subprocess
import sys
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from opstend import agent, directory, directory_backup, directory_realm, directory_vm
from opstend.adapters.runner import Result
from opstend.config import Config
from opstend.core.jobs import Job, JobError, JobState
from opstend.core.models import Host, Platform, Resources, Usage
from opstend.proxmox import directory_vm as hostside
from opstend.runtime import Runtime
from opstend.workloads.plan import candidates

HOST_PRIVATE, HOST_PUBLIC = directory_vm.keypair()
_, SETUP_PUBLIC = directory_vm.keypair()
CREATE = {
    "action": "create", "fqdn": "ipa01.ipa.home.arpa", "bridge": "vmbr0",
    "address": "10.0.0.20/24", "gateway": "10.0.0.1", "nameservers": ["10.0.0.1"],
    "host_key": HOST_PRIVATE, "host_key_public": HOST_PUBLIC, "setup_key": SETUP_PUBLIC,
}  # fmt: skip
CA_PEM = "-----BEGIN CERTIFICATE-----\nY2VydGlmaWNhdGU=\n-----END CERTIFICATE-----\n"
MEMINFO = "MemTotal: 65000000 kB\nMemAvailable: 32000000 kB\n"


class Pve:
    """`qm`, `pvesh`, `pvesm` and `curl` as a Proxmox VE server answers them."""

    def __init__(self, folder: Path, used=(100, 9300), ours=(), image=b"image") -> None:
        self.folder = folder
        self.calls: list[list[str]] = []
        self.used = list(used)
        self.ours = set(ours)
        self.image = image
        self.content = "iso,vztmpl,backup"
        self.disks = "lvmthin"  # the type of the storage the disks go to

    def __call__(self, argv: list[str]) -> str:
        self.calls.append(argv)
        if argv == ["hostname"]:
            return "pve1\n"
        if argv[:3] == ["pvesh", "get", "/nodes/pve1/storage"]:
            return json.dumps([
                {"storage": "local", "type": "dir", "active": 1, "content": self.content,
                 "avail": 100 << 30},
                {"storage": "local-lvm", "type": self.disks, "active": 1, "content": "images,rootdir",
                 "avail": 500 << 30},
            ])  # fmt: skip
        if argv[:3] == ["pvesh", "get", "/storage/local"]:
            return json.dumps({"content": self.content, "path": str(self.folder)})
        if argv[:2] == ["pvesm", "set"]:
            self.content = argv[argv.index("--content") + 1]
            return ""
        if argv[:3] == ["pvesh", "get", "/cluster/resources"]:
            return json.dumps(
                [{"vmid": v, "tags": "opstend-directory" if v in self.ours else ""}
                 for v in self.used]
            )  # fmt: skip
        if argv[0] == "curl":
            Path(argv[argv.index("-o") + 1]).write_bytes(self.image)
            return ""
        if argv[:2] == ["qm", "create"]:
            vmid = int(argv[2])
            self.used.append(vmid)
            self.ours.add(vmid)
            return ""
        if argv[:2] in (["qm", "destroy"],):
            self.used.remove(int(argv[2]))
            self.ours.discard(int(argv[2]))
            return ""
        if argv[:3] == ["pvesh", "get", "/nodes/pve1/qemu/9301/config"]:
            return json.dumps({"cicustom": "user=local:snippets/opstend-directory-9301.yaml"})
        if argv[:3] == ["pvesh", "get", "/nodes/pve1/qemu/9301/status/current"]:
            return json.dumps({"status": "running"})
        return ""


@pytest.fixture
def image(monkeypatch):
    import hashlib

    monkeypatch.setattr(hostside, "IMAGE_SHA256", hashlib.sha256(b"image").hexdigest())


def test_the_server_refuses_what_it_should_not_build():
    for bad in ({"bridge": "vmbr0; rm"}, {"address": "8.8.8.20/24"}, {"gateway": "10.9.0.1"},
                {"setup_key": "ssh-rsa AAAA"}, {"fqdn": "ipa01"}):  # fmt: skip
        with pytest.raises(ValueError):
            hostside.Request.model_validate({**CREATE, **bad}).checked()
    with pytest.raises(ValueError):
        hostside.Request(action="remove").checked()  # which VM?
    with pytest.raises(ValueError):
        hostside.Request(action="remove", vmid=100).checked()  # outside OpsTend's range


def test_cloud_init_pins_the_host_key_and_turns_itself_off():
    data = json.loads(hostside.user_data(hostside.Request.model_validate(CREATE)).split("\n", 1)[1])
    assert data["ssh_keys"]["ed25519_public"] == HOST_PUBLIC
    assert data["ssh_keys"]["ed25519_private"].startswith("-----BEGIN OPENSSH PRIVATE KEY")
    assert data["ssh_genkeytypes"] == [] and data["ssh_deletekeys"] is False
    assert data["users"][0]["name"] == hostside.SETUP_USER
    assert data["users"][0]["ssh_authorized_keys"] == [SETUP_PUBLIC]
    assert data["ssh_pwauth"] is False and data["disable_root"] is True
    assert ["touch", "/etc/cloud/cloud-init.disabled"] in data["runcmd"]
    assert data["write_files"][0]["path"] == hostside.ROLE_FILE


@pytest.mark.parametrize(("kind", "as_file"), [("dir", True), ("lvmthin", False)])
def test_its_disks_can_take_a_snapshot_where_disks_are_files(tmp_path, image, kind, as_file):
    pve = Pve(tmp_path)
    pve.disks = kind
    hostside.handle(hostside.Request.model_validate(CREATE), pve, lambda: MEMINFO)
    made = next(c for c in pve.calls if c[:2] == ["qm", "create"])
    for disk in ("--efidisk0", "--scsi0"):
        assert made[made.index(disk) + 1].endswith(",format=qcow2") is as_file, disk


def test_create_checks_the_image_and_uses_the_next_free_id(tmp_path, image):
    pve = Pve(tmp_path)
    out = hostside.handle(hostside.Request.model_validate(CREATE), pve, lambda: MEMINFO)
    assert out == {"vmid": 9301, "storage": "local-lvm", "nameservers": ["10.0.0.1"]}
    assert "import" in pve.content and "snippets" in pve.content
    assert (tmp_path / "import" / hostside.IMAGE_FILE).read_bytes() == b"image"
    created = next(c for c in pve.calls if c[:2] == ["qm", "create"])
    flat = " ".join(created)
    assert f"import-from=local:import/{hostside.IMAGE_FILE}" in flat
    assert "--cicustom user=local:snippets/opstend-directory-9301.yaml" in flat
    assert "--tags opstend-directory" in flat and "ip=10.0.0.20/24,gw=10.0.0.1" in flat
    assert HOST_PRIVATE not in flat  # the key travels in the snippet only
    snippet = tmp_path / "snippets" / "opstend-directory-9301.yaml"
    assert snippet.stat().st_mode & 0o777 == 0o600
    assert ["qm", "start", "9301"] in pve.calls
    # A second VM reuses the image without downloading it again.
    hostside.handle(hostside.Request.model_validate(CREATE), pve, lambda: MEMINFO)
    assert sum(c[0] == "curl" for c in pve.calls) == 1


def test_without_name_servers_the_vm_uses_those_of_the_server(tmp_path, image):
    pve = Pve(tmp_path)
    req = hostside.Request.model_validate({**CREATE, "nameservers": []})
    resolv = "nameserver 127.0.0.53\nnameserver 192.168.1.1\nsearch home\n"
    hostside.handle(req, pve, lambda: MEMINFO, lambda: resolv)
    created = next(c for c in pve.calls if c[:2] == ["qm", "create"])
    assert created[created.index("--nameserver") + 1] == "192.168.1.1"
    with pytest.raises(RuntimeError, match="name server"):
        hostside.handle(req, pve, lambda: MEMINFO, lambda: "nameserver 127.0.0.1\n")


def test_a_wrong_image_is_never_used(tmp_path, image):
    pve = Pve(tmp_path, image=b"tampered")
    with pytest.raises(RuntimeError, match="checksum"):
        hostside.handle(hostside.Request.model_validate(CREATE), pve, lambda: MEMINFO)
    assert not any(c[:2] == ["qm", "create"] for c in pve.calls)
    assert list((tmp_path / "import").iterdir()) == []


def test_not_enough_memory_creates_nothing(tmp_path, image):
    pve = Pve(tmp_path)
    with pytest.raises(RuntimeError, match="memory"):
        hostside.handle(hostside.Request.model_validate(CREATE), pve,
                        lambda: "MemAvailable: 4000000 kB\n")  # fmt: skip
    assert pve.calls == []


def test_a_failed_start_takes_the_vm_and_its_snippet_away(tmp_path, image):
    pve = Pve(tmp_path)

    def run(argv):
        if argv[:2] == ["qm", "start"]:
            raise RuntimeError("start failed")
        return pve(argv)

    with pytest.raises(RuntimeError):
        hostside.handle(hostside.Request.model_validate(CREATE), run, lambda: MEMINFO)
    assert 9301 not in pve.used
    assert not (tmp_path / "snippets" / "opstend-directory-9301.yaml").exists()


def test_finish_status_and_remove_touch_only_vms_made_for_the_directory(tmp_path):
    pve = Pve(tmp_path, used=(9301, 9302), ours=(9301,))
    snippet = tmp_path / "snippets" / "opstend-directory-9301.yaml"
    snippet.parent.mkdir()
    snippet.write_text("secret")
    hostside.handle(hostside.Request(action="finish", vmid=9301), pve)
    assert ["qm", "set", "9301", "--delete", "cicustom"] in pve.calls and not snippet.exists()
    assert hostside.handle(hostside.Request(action="status", vmid=9301), pve)["state"] == "running"
    assert hostside.handle(hostside.Request(action="status", vmid=9302), pve)["exists"] is False
    with pytest.raises(RuntimeError):
        hostside.handle(hostside.Request(action="finish", vmid=9302), pve)
    hostside.handle(hostside.Request(action="remove", vmid=9302), pve)
    assert 9302 in pve.used  # not OpsTend's: left alone
    hostside.handle(hostside.Request(action="remove", vmid=9301), pve)
    assert 9301 not in pve.used


def test_the_command_never_echoes_its_input(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({**CREATE, "bridge": "bad bridge"})))
    assert hostside.cli(is_pve=lambda: True) == 2
    err = capsys.readouterr().err
    assert "bridge" in err and "PRIVATE" not in err
    assert "directory-vm" in agent.OPSTEND_COMMANDS


def test_the_directory_vm_gets_no_applications():
    from opstend.workloads.catalog import load_builtin

    w = load_builtin()["whoami"].instantiate("who", "Who", {}, {})
    hosts = [
        Host(id=f"linux:{name}", name=name, platform=Platform.LINUX, address="10.0.0.9",
             capacity=Resources(cpu_cores=8, memory_mb=16384), usage=Usage(memory_mb=1000),
             tags=["arch=amd64", *tags])
        for name, tags in (("ipa01", ["role=directory"]), ("h1", []))
    ]  # fmt: skip
    ranked = {c.host_id: c for c in candidates(w, hosts, [], {})}
    assert not ranked["linux:ipa01"].fits and ranked["linux:h1"].fits


# --- the job ---------------------------------------------------------------------------

SETTINGS = {"server": "node-pve", "bridge": "vmbr0", "address": "10.0.0.20/24",
            "gateway": "10.0.0.1", "nameservers": ["10.0.0.1"]}  # fmt: skip


@pytest.fixture
async def rt(tmp_path):
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    await rt.write({"op": "put", "kind": "host", "id": "linux:pve",
                    "data": {"id": "linux:pve", "facts": {"proxmox": "9.2.2"}}})  # fmt: skip
    await rt.write({"op": "put", "kind": "node", "id": "node-pve",
                    "data": {"id": "node-pve", "name": "pve", "state": "healthy",
                             "host_id": "linux:pve"}})  # fmt: skip
    await rt.write({"op": "put", "kind": "bridge", "id": "linux:pve/vmbr0",
                    "data": {"host_id": "linux:pve", "name": "vmbr0",
                             "address": "10.0.0.5/24"}})  # fmt: skip
    yield rt
    await rt.stop()


class Server:
    def __init__(self, rt) -> None:
        self.rt = rt
        self.calls: list[dict] = []

    serve_code = 0
    alive: dict = {"exists": False, "answers": False}

    async def run(self, argv, **kw):
        assert argv in ([directory_vm.OPSTEND, "directory-vm"],
                        [directory_vm.OPSTEND, "directory-serve"])  # fmt: skip
        asked = json.loads(kw["input_data"])
        self.calls.append(asked)
        if argv[1] == "directory-serve":
            if self.serve_code:
                return Result(argv, self.serve_code, "", "the Directory did not become healthy")
            return Result(argv, 0, json.dumps({"state": "healthy", "ca_pem": CA_PEM}), "")
        out = {"vmid": 9301, "storage": "local-lvm"} if asked["action"] == "create" else {}
        if asked["action"] == "alive":
            out = self.alive
        return Result(argv, 0, json.dumps(out), "")


async def run_job(rt, settings=SETTINGS):
    job = await rt.engine.preview(directory_vm.job(rt, directory_vm.Settings(**settings), "admin"))
    await rt.engine.approve(job.id, "admin", job.fingerprint)
    await rt.dispatch()
    async with asyncio.timeout(5):
        while rt.engine.get(job.id).state not in (JobState.SUCCEEDED, JobState.FAILED,
                                                   JobState.ROLLED_BACK):  # fmt: skip
            await asyncio.sleep(0.01)
    return rt.engine.get(job.id)


def fake_vm(rt, monkeypatch, joined=True):
    server = Server(rt)
    seen: dict = {}
    monkeypatch.setattr(rt, "runner_for", lambda _node: server)

    async def first_boot(address, host_key, private):
        seen["boot"] = (address, host_key)

    async def join(self, s, address, host_public, private, ctx):
        seen["join"] = address
        if not joined:
            raise RuntimeError("the installer failed")
        await rt.write({"op": "put", "kind": "node", "id": "node-ipa01",
                        "data": {"id": "node-ipa01", "name": "ipa01", "state": "healthy",
                                 "host_id": "linux:ipa01",
                                 "labels": {"voter": "no", "role": "directory"}}})  # fmt: skip
        return {"node_id": "node-ipa01", "host_id": "linux:ipa01"}

    async def drop(address, host_key, private):
        seen["dropped"] = address

    removed: list[str] = []

    async def remove_node(node_id):
        removed.append(node_id)
        await rt.write({"op": "delete", "kind": "node", "id": node_id})
        return {}

    async def observe(self):
        return {"checks": {"user_find": 1}}

    async def make_account(rt_, admin, password, progress):
        seen["account"] = (admin, password)
        conn = directory._connection(rt_)
        await directory._keep_password(rt_, directory.ACCOUNT_SECRET, "opstend-pw")
        await directory._save_account(rt_, conn)
        return {"account": "opstend"}

    monkeypatch.setattr(directory_realm.freeipa.FreeIPA, "observe", observe)
    monkeypatch.setattr(directory_realm.directory, "make_account", make_account)
    monkeypatch.setattr(directory_vm, "_first_boot", first_boot)
    monkeypatch.setattr(directory_vm.MakeVm, "_join", join)
    monkeypatch.setattr(directory_vm, "_drop_setup_login", drop)
    monkeypatch.setattr(rt, "remove_node", remove_node)
    return server, seen, removed


async def test_the_job_makes_the_vm_and_keeps_no_key(rt, monkeypatch):
    server, seen, _ = fake_vm(rt, monkeypatch)
    assert [s["node"] for s in directory_vm.overview(rt)["servers"]] == ["node-pve"]
    done = await run_job(rt)
    assert done.state == JobState.SUCCEEDED, done.steps[0].error
    assert [c["action"] for c in server.calls] == ["create", "finish", "install"]
    create = server.calls[0]
    assert create["host_key_public"] == seen["boot"][1] and seen["join"] == "10.0.0.20"
    assert seen["dropped"] == "10.0.0.20"
    doc = directory_vm.current(rt)
    assert doc["vmid"] == 9301 and doc["node"] == "node-ipa01" and doc["address"] == "10.0.0.20"
    kept = json.dumps([rt.store.list(k) for k in ("directory", "job", "secret")])
    assert create["host_key"].strip() not in kept and "PRIVATE KEY" not in kept
    assert "Rocky Linux 9" in done.steps[0].effect


async def test_a_failed_join_takes_the_vm_away(rt, monkeypatch):
    server, _, removed = fake_vm(rt, monkeypatch, joined=False)
    done = await run_job(rt)
    assert done.state != JobState.SUCCEEDED
    assert [c["action"] for c in server.calls] == ["create", "finish", "remove"]
    assert directory_vm.current(rt) is None and removed == []


async def test_undo_removes_the_node_and_the_vm(rt, monkeypatch):
    server, _, removed = fake_vm(rt, monkeypatch)
    done = await run_job(rt)
    action = directory_vm.MakeVm(rt)
    await action.rollback(done.steps[0].params, None, done.steps[0].output)
    assert removed == ["node-ipa01"] and server.calls[-1] == {"action": "remove", "vmid": 9301}
    assert directory_vm.current(rt) is None


async def test_refused_while_another_directory_is_selected(rt, monkeypatch):
    fake_vm(rt, monkeypatch)
    await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                    "data": {"mode": "own", "connection": {"hostname": "ipa01.x.test",
                             "address": "10.96.0.10", "ca_pem": "", "ca_sha256": "0" * 64}}})  # fmt: skip
    with pytest.raises(JobError, match="Another Directory"):
        await rt.engine.preview(directory_vm.job(rt, directory_vm.Settings(**SETTINGS), "admin"))


async def test_settings_are_checked_before_a_preview(rt):
    with pytest.raises(ValueError):
        directory_vm.job(rt, directory_vm.Settings(**{**SETTINGS, "gateway": "10.9.9.1"}), "a")
    with pytest.raises(ValueError):
        directory_vm.Settings(**{**SETTINGS, "bridge": "vmbr0;x"})
    with pytest.raises(JobError, match="not a Proxmox"):
        await rt.engine.preview(
            directory_vm.job(rt, directory_vm.Settings(**{**SETTINGS, "server": "node-x"}), "a")
        )


def test_new_jobs_need_an_administrator():
    from opstend.actions import ADMIN_ONLY

    assert directory_vm.ACTION in ADMIN_ONLY


def test_job_has_no_secret_fields():
    assert not {"host_key", "setup_key"} & set(directory_vm.Settings.model_fields)
    assert Job  # imported for the runtime's job model


STUB = "nameserver 127.0.0.53\nsearch home\n"


@pytest.mark.parametrize(
    ("etc", "resolved", "servers"),
    [
        (STUB, "nameserver 192.0.2.53\n", ["192.0.2.53"]),
        (STUB, None, []),
        (STUB, "nameserver 127.0.0.1\n", []),
        ("nameserver 192.0.2.1\n", "nameserver 192.0.2.53\n", ["192.0.2.1"]),
    ],
    ids=["behind-the-stub", "no-list", "loopback-only", "resolv-conf-first"],
)
def test_behind_the_stub_of_systemd_resolved_its_own_list_counts(tmp_path, etc, resolved, servers):
    (tmp_path / "resolv.conf").write_text(etc)
    if resolved:
        (tmp_path / "resolved").write_text(resolved)
    text = hostside.resolv_conf(tmp_path, tmp_path / "resolved")
    assert hostside.host_resolvers(lambda: text) == servers


async def test_the_directory_vms_node_keeps_its_web_app_to_itself(rt, monkeypatch):
    """FreeIPA needs 8443 in that VM (#1336)."""
    asked = []

    async def run_install(request, progress):
        asked.append(request)
        return {"node_id": "node-ipa01", "host_id": "linux:ipa01"}

    monkeypatch.setattr(rt.host_changes, "run_install", run_install)
    s = directory_vm.Settings(server="node-pve", bridge="vmbr0", address="10.0.0.20/24",
                              gateway="10.0.0.1")  # fmt: skip
    ctx = SimpleNamespace(job=SimpleNamespace(id="j", title="t"))
    await directory_vm.MakeVm(rt)._join(s, "10.0.0.20", "ssh-ed25519 x", "key", ctx)
    assert asked[0].web == directory_vm.NODE_WEB


async def test_the_directory_vm_is_never_made_a_controller(rt):
    """Its web app answers only on itself (FreeIPA holds 8443), so it cannot decide."""
    await rt.write({"op": "put", "kind": "node", "id": "node-pve",
                    "data": {"id": "node-pve", "name": "pve", "state": "healthy",
                             "address": "10.0.0.5", "host_id": "linux:pve"}})  # fmt: skip
    await rt.write(
        {"op": "put", "kind": "node", "id": "node-ipa01",
         "data": {"id": "node-ipa01", "name": "ipa01", "state": "healthy", "site": "default",
                  "address": "10.0.0.48", "host_id": "linux:ipa01",
                  "labels": {"voter": "no", "role": "directory"}}}
    )  # fmt: skip
    assert "Directory" in rt.controller_choice("node-ipa01", True)[0]
    with pytest.raises(RuntimeError, match="Directory"):
        await rt.set_controller("node-ipa01", True)
    assert rt.store.get("node", "node-ipa01")["labels"]["voter"] == "no"
    await rt.edit_node("node-ipa01", "directory", None)  # a new name is fine
    assert "10.0.0.48" in rt.local_addresses()
    assert "10.0.0.48" not in rt.web_addresses()
    assert set(rt.web_addresses()) == set(rt.local_addresses()) - {"10.0.0.48"}


def test_the_directory_vm_does_not_put_its_own_name_on_the_loopback_address():
    """ipa-server-install refuses a host name that resolves to 127.0.0.1 or ::1."""
    req = hostside.Request.model_validate(CREATE)
    data = json.loads(hostside.user_data(req).split("\n", 1)[1])
    assert data["manage_etc_hosts"] is False


async def test_after_the_vm_was_lost_and_removed_a_new_one_can_be_made(rt, monkeypatch):
    """#1327: after a total loss the restored state still names the old VM and selects its
    Directory; the form was gone and the job refused, so no copy could ever be put back."""
    fake_vm(rt, monkeypatch)
    assert (await run_job(rt)).state == JobState.SUCCEEDED
    assert directory.selected(rt) == "directory"
    # Listed still: it is not known to be lost.
    with pytest.raises(JobError, match="already runs"):
        await rt.engine.preview(directory_vm.job(rt, directory_vm.Settings(**SETTINGS), "admin"))
    await rt.write({"op": "delete", "kind": "node", "id": "node-ipa01"})
    assert directory_vm.overview(rt)["vm"] is None
    assert directory_backup.vm(rt) is None
    await rt.engine.preview(directory_vm.job(rt, directory_vm.Settings(**SETTINGS), "admin"))


async def test_a_machine_still_listed_under_the_vms_name_is_named_before_anything(rt, monkeypatch):
    fake_vm(rt, monkeypatch)
    await rt.write({"op": "put", "kind": "node", "id": "node-ipa01",
                    "data": {"id": "node-ipa01", "name": "ipa01", "state": "healthy",
                             "address": "10.0.0.9", "host_id": "linux:ipa01"}})  # fmt: skip
    with pytest.raises(JobError, match=r"ipa01.*still listed"):
        await rt.engine.preview(directory_vm.job(rt, directory_vm.Settings(**SETTINGS), "admin"))


@pytest.mark.parametrize(
    ("alive", "says"),
    [
        ({"exists": True, "answers": True}, "still runs"),
        ({"exists": False, "answers": True}, "still runs"),  # on a server nobody asked
        ({"exists": True, "answers": False}, r"9301.*still exists"),  # it could be started
    ],
)
async def test_a_removed_node_is_not_yet_a_lost_vm(rt, monkeypatch, alive, says):
    """A node can be removed while its VM runs: a second Directory of the same name and
    address would follow, and both would take writes."""
    server, _, _ = fake_vm(rt, monkeypatch)
    assert (await run_job(rt)).state == JobState.SUCCEEDED
    await rt.write({"op": "delete", "kind": "node", "id": "node-ipa01"})
    server.alive = alive
    server.calls.clear()
    with pytest.raises(JobError, match=says):
        await rt.engine.preview(directory_vm.job(rt, directory_vm.Settings(**SETTINGS), "admin"))
    assert server.calls == [{"action": "alive", "vmid": 9301, "address": "10.0.0.20/24"}]


async def test_the_job_asks_again_before_anything_is_created(rt, monkeypatch):
    server, _, _ = fake_vm(rt, monkeypatch)
    assert (await run_job(rt)).state == JobState.SUCCEEDED
    await rt.write({"op": "delete", "kind": "node", "id": "node-ipa01"})
    action = directory_vm.MakeVm(rt)
    job = directory_vm.job(rt, directory_vm.Settings(**SETTINGS), "admin")
    preview = await action.preview(job.steps[0].params, None)
    assert "Replaces the lost Directory VM 9301" in preview
    server.alive = {"exists": True, "answers": True}  # started again since the preview
    server.calls.clear()
    with pytest.raises(JobError, match="still runs"):
        await action.run(job.steps[0].params, None)
    assert [c["action"] for c in server.calls] == ["alive"]


@pytest.mark.parametrize(
    ("neighbour", "port", "answers"),
    [
        ("10.0.0.20 dev vmbr0 lladdr bc:24:11:00:00:01 REACHABLE\n", False, True),
        ("10.0.0.20 dev vmbr0 FAILED\n", False, False),
        ("", True, True),  # behind a router: only its ports say so
        ("", False, False),
    ],
)
def test_the_server_sees_whether_the_old_address_answers(tmp_path, neighbour, port, answers):
    pve = Pve(tmp_path, used=(9301,), ours=(9301,))

    def run(argv):
        if argv[:3] == ["ip", "neigh", "show"]:
            return neighbour
        if argv[0] == "ping":
            raise subprocess.CalledProcessError(1, argv)  # no reply is not an error here
        return pve(argv)

    asked: list[tuple[str, int]] = []

    def connect(address, number):
        asked.append((address, number))
        return port

    req = hostside.Request(action="alive", vmid=9301, address="10.0.0.20/24")
    out = hostside.handle(req, run, connect=connect)
    assert out == {"vmid": 9301, "exists": True, "answers": answers}
    # What the kernel still remembered of the VM is forgotten before it is asked.
    assert ["ip", "neigh", "flush", "to", "10.0.0.20"] in pve.calls
    if not port and not answers:
        assert asked == [("10.0.0.20", 443), ("10.0.0.20", 636)]
