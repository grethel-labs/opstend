"""The host agent's command for containers of applications on Proxmox VE (`opstend lxc-guest`):
requests, refusals, what it writes, with a stand-in for `pct`, `pvesh` and `skopeo`."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import io
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from opstend import agent
from opstend.adapters.runner import ALLOWED
from opstend.proxmox import lxc_console
from opstend.proxmox import lxc_guest as g

INDEX_DIGEST = ""
PLATFORM_DIGEST = "sha256:" + "ab" * 32
CONFIG_DIGEST = "sha256:" + "cd" * 32


def _index_json() -> str:
    global INDEX_DIGEST
    text = json.dumps(
        {
            "schemaVersion": 2,
            "manifests": [
                {
                    "digest": "sha256:" + "11" * 32,
                    "platform": {"os": "linux", "architecture": "arm64"},
                },
                {"digest": PLATFORM_DIGEST, "platform": {"os": "linux", "architecture": "amd64"}},
            ],
        }
    )
    INDEX_DIGEST = "sha256:" + hashlib.sha256(text.encode()).hexdigest()
    return text


DOCKER_MANIFEST = json.dumps(
    {
        "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
        "layers": [{"size": 5 << 30}],
    }
)
DOCKER_PLATFORM = "sha256:" + hashlib.sha256(DOCKER_MANIFEST.encode()).hexdigest()


def _docker_index() -> str:
    return json.dumps(
        {
            "mediaType": "application/vnd.docker.distribution.manifest.list.v2+json",
            "manifests": [
                {
                    "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
                    "digest": DOCKER_PLATFORM,
                    "platform": {"os": "linux", "architecture": "amd64"},
                }
            ],
        }
    )


DOCKER_PIN = "sha256:" + hashlib.sha256(_docker_index().encode()).hexdigest()


def _layer(entries: list[tuple[str, str]], mode: str) -> bytes:
    """A layer: (name, what) with what "dir", "file" or "-> target" for a link."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=mode) as tar:  # type: ignore[call-overload]
        for name, what in entries:
            info = tarfile.TarInfo(name)
            if what.startswith("-> "):
                info.type, info.linkname = tarfile.SYMTYPE, what[3:]
            elif what == "dir":
                info.type = tarfile.DIRTYPE
            tar.addfile(info)
    return out.getvalue()


def _archive(
    path: Path, manifest: str = PLATFORM_DIGEST, layers: list[bytes] | None = None
) -> None:
    def blob(digest: str) -> str:
        return "blobs/sha256/" + digest.split(":")[1]

    config = {"config": {"Entrypoint": ["advisories"], "Cmd": ["serve"], "User": "10001"}}
    files = {
        "index.json": json.dumps({"manifests": [{"digest": manifest}]}),
        blob(manifest): json.dumps({"config": {"digest": CONFIG_DIGEST}}),
        blob(CONFIG_DIGEST): json.dumps(config),
    }
    entries: dict[str, bytes] = {name: text.encode() for name, text in files.items()}
    if layers is not None:
        digests = ["sha256:" + hashlib.sha256(x).hexdigest() for x in layers]
        listed = {"config": {"digest": CONFIG_DIGEST}, "layers": [{"digest": d} for d in digests]}
        entries[blob(manifest)] = json.dumps(listed).encode()
        entries.update({blob(d): x for d, x in zip(digests, layers, strict=True)})
    with tarfile.open(path, "w") as tar:
        for name, raw in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))


class Host:
    """A Proxmox VE server as far as the command sees it."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.calls: list[list[str]] = []
        self.members: set[int] = set()
        self.vms: set[int] = set()
        self.running: set[int] = set()
        self.attach: list[list[str]] = []
        self.pool = False
        self.archive_manifest = PLATFORM_DIGEST
        self.layers: list[bytes] | None = None
        self.firewall_enable = 0
        # A registry that serves Docker's format, and what a conversion of it gives.
        self.docker = False
        self.registry_down = False
        self.image_size = 1000
        for sub in ("pve/lxc", "pve/firewall", "pve/qemu-server", "vz/template/cache"):
            (tmp / sub).mkdir(parents=True)
        self.ctx = g.Ctx(
            run=self.run,
            pve=tmp / "pve",
            state=tmp / "state",
            core_state=tmp / "core",
            settings_file=tmp / "lxc-guests.json",
            audit=tmp / "audit.log",
            now=lambda: 1_800_000_000.0,
            sleep=lambda _s: None,
            connect=lambda *_: True,
            http=lambda *_: (200, "ok"),
            node="pve1",
            arch="amd64",
            etc=tmp / "etc",
            lxc_dir=tmp / "lxc",
            log_dir=tmp / "log",
            has=lambda _program: True,
            starter_dir=tmp / "starter",
        )
        # A command that is run for an application goes the same way as every other one here.
        self.ctx.command = lambda argv, stdin, timeout, mark: self.run(argv, check=False)
        (tmp / "starter").mkdir()
        (tmp / "starter" / "envfile.c").write_text("int main(void) { return 0; }\n")
        (tmp / "etc").mkdir()
        self.ctx.settings_file.write_text(
            g.Settings(
                net=g.Net(
                    bridge="vmbr0",
                    prefix=24,
                    gateway="192.0.2.1",
                    first="192.0.2.10",
                    last="192.0.2.20",
                    nameservers=["192.0.2.1"],
                ),
                vmid_first=9700,
                vmid_last=9719,
                host_address="192.0.2.2",
            ).model_dump_json()
        )

    def conf(self, vmid: int) -> str:
        return (self.tmp / "pve" / "lxc" / f"{vmid}.conf").read_text()

    def run(
        self, argv: list[str], *, stdin: bytes | None = None, check: bool = True, timeout: float = 0
    ) -> g.Out:
        self.calls.append(argv)
        prog, rest = argv[0], argv[1:]
        out = g.Out(0)
        if prog == "pvesh":
            out = self._pvesh(rest)
        elif prog == "skopeo":
            out = self._skopeo(rest)
        elif prog == "pct":
            out = self._pct(rest)
        elif prog == "ping":
            out = g.Out(1)
        elif prog == "gcc":
            Path(argv[argv.index("-o") + 1]).write_bytes(b"starter")
        elif prog == "lxc-attach":
            self.attach.append(argv)
            out = g.Out(0, "result", "")
        elif prog == "ip" and "addr" in argv:
            out = g.Out(0, json.dumps([
                {"ifname": "lo", "addr_info": [{"local": "127.0.0.1"}]},
                {"ifname": "vmbr0", "addr_info": [{"local": "192.0.2.2"}, {"local": "fe80::1"}]},
                {"ifname": "veth1", "addr_info": [{"local": "fe80::2"}]},
            ]))  # fmt: skip
        elif prog == "ip":
            out = g.Out(0, '[{"gateway": "192.0.2.1", "dev": "vmbr0"}]')
        if check and out.code != 0:
            raise g.Failed(out.err)
        return out

    def _pvesh(self, a: list[str]) -> g.Out:
        path = a[1]
        if path == f"/pools/{g.POOL}":
            if not self.pool:
                return g.Out(1, "", "no such pool")
            members = [{"vmid": v, "type": "lxc"} for v in sorted(self.members)]
            return g.Out(0, json.dumps({"members": members}))
        if path == "/pools" and a[0] == "get":
            return g.Out(0, json.dumps([{"poolid": g.POOL}] if self.pool else []))
        if path == "/pools":
            self.pool = True
            return g.Out(0)
        if path == "/cluster/resources":
            return g.Out(0, json.dumps([{"vmid": v} for v in sorted(self.vms)]))
        if path == "/cluster/firewall/options":
            return g.Out(0, json.dumps({"enable": self.firewall_enable}))
        if path.startswith("/storage/"):
            return g.Out(0, json.dumps({"content": "vztmpl,iso", "path": str(self.tmp / "vz")}))
        if path.endswith("/storage"):
            stor = [
                {"storage": "local", "content": "vztmpl,iso", "active": 1, "avail": 50 << 30},
                {
                    "storage": "local-lvm",
                    "content": "rootdir,images",
                    "active": 1,
                    "avail": 50 << 30,
                },
            ]
            return g.Out(0, json.dumps(stor))
        return g.Out(1, "", f"unexpected pvesh {a}")

    def _skopeo(self, a: list[str]) -> g.Out:
        source, dest = a[-2], a[-1]
        if self.registry_down and dest.startswith("docker://"):
            return g.Out(1, "", "dial tcp: connection refused")
        if self.registry_down and source.startswith("docker://"):
            return g.Out(1, "", "dial tcp: connection refused")
        if a[0] == "inspect":
            if dest.endswith("@" + (DOCKER_PLATFORM if self.docker else PLATFORM_DIGEST)):
                sized = {"layers": [{"size": self.image_size}]}
                return g.Out(0, DOCKER_MANIFEST if self.docker else json.dumps(sized))
            if not self.docker:
                return g.Out(0, _index_json())
            index = _docker_index()
            digest = dest.partition("@")[2]
            if digest and digest != "sha256:" + hashlib.sha256(index.encode()).hexdigest():
                return g.Out(1, "", "reading manifest: manifest unknown")
            return g.Out(0, index)
        if dest.startswith("dir:"):
            layout = Path(dest.removeprefix("dir:"))
            layout.mkdir(parents=True)
            (layout / "manifest.json").write_text(DOCKER_MANIFEST)
            return g.Out(0)
        _archive(
            Path(dest.removeprefix("oci-archive:").rsplit(":", 1)[0]),
            self.archive_manifest,
            self.layers,
        )
        return g.Out(0)

    def _pct(self, a: list[str]) -> g.Out:
        verb = a[0]
        if verb == "create":
            vmid = int(a[1])
            options = dict(zip((x.removeprefix("--") for x in a[3::2]), a[4::2], strict=False))
            lines = [f"{k}: {v}" for k, v in options.items() if k not in ("pool", "ostype")]
            lines += [
                "lxc.init.uid: 10001",
                "lxc.init.gid: 10001",
                "lxc.environment.runtime: PATH=/bin",
            ]
            lines += [f"rootfs: local-lvm:vm-{vmid}-disk-0,size=1G", "ostype: unmanaged"]
            (self.tmp / "pve" / "lxc" / f"{vmid}.conf").write_text("\n".join(lines) + "\n")
            self.members.add(vmid)
            self.vms.add(vmid)
            (self.ctx.lxc_dir / str(vmid) / "rootfs" / "etc").mkdir(parents=True, exist_ok=True)
            return g.Out(0)
        if verb == "status":
            return g.Out(0, "status: running" if int(a[1]) in self.running else "status: stopped")
        if verb == "start":
            self.running.add(int(a[1]))
        elif verb == "shutdown":
            # Seen live: with 0 it waits for the container for as long as that takes.
            assert a[a.index("--timeout") + 1] != "0", "use pct stop"
            self.running.discard(int(a[1]))
        elif verb == "stop":
            self.running.discard(int(a[1]))
        elif verb == "destroy":
            vmid = int(a[1])
            self.members.discard(vmid)
            self.vms.discard(vmid)
            (self.tmp / "pve" / "lxc" / f"{vmid}.conf").unlink()
        elif verb == "restore":
            vmid = int(a[1])
            source = self.conf(9700).replace("9700", str(vmid))
            (self.tmp / "pve" / "lxc" / f"{vmid}.conf").write_text(source)
            self.members.add(vmid)
            self.vms.add(vmid)
            (self.ctx.lxc_dir / str(vmid) / "rootfs" / "data").mkdir(parents=True)
        elif verb == "move-volume":
            src, key, dst = int(a[1]), a[2], int(a[a.index("--target-vmid") + 1])
            target = a[a.index("--target-volume") + 1]
            conf = self.tmp / "pve" / "lxc" / f"{src}.conf"
            lines = conf.read_text().splitlines()
            moved = [x for x in lines if x.startswith(f"{key}:")]
            conf.write_text("\n".join(x for x in lines if x not in moved) + "\n")
            other = self.tmp / "pve" / "lxc" / f"{dst}.conf"
            other.write_text(other.read_text() + f"{target}:{moved[0].split(':', 1)[1]}\n")
        elif verb == "set":
            conf = self.tmp / "pve" / "lxc" / f"{a[1]}.conf"
            conf.write_text(conf.read_text() + f"set {' '.join(a[2:])}\n")
        return g.Out(0)


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


def unit(**kw: Any) -> g.Unit:
    base: dict[str, Any] = {
        "name": "app-server",
        "service": "server",
        "image": "ghcr.io/grethel-labs/advisories:1.1.0",
        "user": "10001",
        "secret_env": {"ADVISORIES_INITIAL_KEY": "s3cret-value-of-the-key"},
        "env": {"ADVISORIES_PORT": "8444"},
        "volumes": [{"name": "data", "path": "/data", "backup": False}],
        "ports": [{"port": 8444, "open": True}],
        "allowed": ["advisories"],
        "check": ["advisories", "status"],
    }
    return g.Unit.model_validate({**base, **kw})


def deploy(host: Host, *units: g.Unit, start: bool = True) -> dict[str, Any]:
    req = g.Request(action="deploy", workload="app", units=list(units), start=start)
    return g.handle(req, host.ctx)


# --- the request ----------------------------------------------------------------------------


def test_a_unit_name_starts_with_its_application():
    with pytest.raises(ValueError, match="starts with"):
        g.Request(action="deploy", workload="app", units=[unit(name="other-server")]).checked()


def test_an_application_has_one_outbound_proxy():
    proxies = [
        unit(name="app-egress", service="egress", role="egress", secret_env={}, volumes=[]),
        unit(name="app-egress2", service="egress2", role="egress", secret_env={}, volumes=[]),
    ]
    with pytest.raises(ValueError, match="one outbound proxy"):
        g.Request(action="deploy", workload="app", units=proxies).checked()


@pytest.mark.parametrize(
    "bad",
    [
        {"image": "no-slash:1"},
        {"image": "ghcr.io/x/y:1; rm -rf /"},
        {"digest": "md5:abc"},
        {"env": {"A B": "1"}},
        {"env": {"A": "nul\x00byte"}},
        {"devices": ["/etc/passwd"]},
        {"devices": ["/dev/../etc/passwd"]},
        {"capabilities": ["sys_admin"]},
        {"user": "root"},
        {"files": [{"path": "/proc/self/x", "content": "x"}]},
        {"files": [{"path": "/etc/../x", "content": "x"}]},
        {"volumes": [{"name": "Data", "path": "/data"}]},
    ],
)
def test_a_unit_that_asks_for_too_much_is_refused(bad: dict[str, Any]):
    with pytest.raises(ValidationError):
        unit(**bad)


@pytest.mark.parametrize(
    "program",
    ["sh", "bash", "/bin/sh", "/usr/bin/env", "env", "busybox", "su", "nsenter", "chroot",
     "python3", "python3.13", "perl", "ruby", "node", "php", "awk", "sed", "xargs", "nc", "ssh"],
)  # fmt: skip
def test_no_shell_or_interpreter_is_a_program(program: str):
    with pytest.raises(ValueError, match="may not be run"):
        g.program_ok(program)
    with pytest.raises(ValidationError):
        unit(allowed=[program])


@pytest.mark.parametrize(
    "program", ["advisories", "/usr/local/bin/etcdctl", "pg_isready", "pg_dump"]
)
def test_the_programs_of_adapters_are_allowed(program: str):
    assert g.program_ok(program) == program


def test_relative_paths_and_climbing_are_not_programs():
    for bad in ("./run", "bin/run", "/usr/../bin/sh", ""):
        with pytest.raises(ValueError):
            g.program_ok(bad)


def test_the_errors_of_the_command_name_fields_never_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    body = json.dumps(
        {"action": "deploy", "workload": "app", "units": [
            {"name": "app-x", "service": "x", "image": "bad", "secret_env": {"K": "TOPSECRET"}}]}
    )  # fmt: skip
    monkeypatch.setattr("sys.stdin", io.StringIO(body))
    assert g.cli(is_pve=lambda: True) == 2
    shown = capsys.readouterr().err
    assert "TOPSECRET" not in shown and "units.0.image" in shown


# --- what is written -------------------------------------------------------------------------------


def test_deploy_makes_an_unprivileged_guest_in_the_pool(host: Host):
    out = deploy(host, unit())
    vmid = out["units"]["app-server"]["vmid"]
    assert vmid == 9700 and out["units"]["app-server"]["address"] == "192.0.2.10"
    create = next(c for c in host.calls if c[:2] == ["pct", "create"])
    assert create[create.index("--unprivileged") + 1] == "1"
    assert create[create.index("--pool") + 1] == g.POOL
    assert create[create.index("--ostype") + 1] == "unmanaged"
    assert "firewall=1" in create[create.index("--net0") + 1]
    assert create[create.index("--mp0") + 1].endswith("mp=/data,backup=0")
    assert 9700 in host.running


def test_proxmox_can_read_the_image_although_the_agent_keeps_files_to_itself(host: Host):
    """Proxmox VE reads an image archive without root rights when it makes an unprivileged
    container; the agent runs with umask 0077."""
    seen: list[tuple[int, int]] = []
    run = host.run

    def watching(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "create"]:
            archive = host.tmp / "vz" / "template" / "cache" / argv[3].split("/")[-1]
            seen.append((archive.stat().st_mode & 0o777, archive.parent.stat().st_mode & 0o777))
        return run(argv, **kw)

    host.ctx.run = watching
    shutil.rmtree(host.tmp / "vz", ignore_errors=True)
    before = os.umask(0o077)
    try:
        deploy(host, unit())
    finally:
        os.umask(before)
    assert seen == [(0o644, 0o755)]
    assert not list((host.tmp / "vz" / "template" / "cache").glob("*.tar"))


def test_pct_runs_with_a_folder_its_unpacking_user_can_enter(host: Host, tmp_path: Path):
    """pct makes the container's folder with the caller's umask; a folder an earlier try
    left closed is opened again."""
    seen: list[tuple[str, int]] = []
    closed: list[int] = []
    run = host.run

    def watching(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] in (["pct", "create"], ["pct", "restore"]):
            now = os.umask(0o077)
            os.umask(now)
            seen.append((argv[1], now))
            left = host.ctx.lxc_dir / argv[2]
            if left.exists():
                closed.append(left.stat().st_mode & 0o777)
                left.rmdir()
        return run(argv, **kw)

    host.ctx.run = watching
    stale = host.ctx.lxc_dir / "9700"
    before = os.umask(0o077)
    try:
        stale.mkdir(parents=True)
        deploy(host, unit())
        archive = tmp_path / "vzdump-lxc-9700-x.tar.zst"
        archive.write_bytes(b"x")
        host.ctx.chown = lambda path, uid, gid: None
        g.handle(g.Request(action="restore", names=["app-server"], destination=str(archive),
                           new_name="app-restored"), host.ctx)  # fmt: skip
        after = os.umask(0o077)
    finally:
        os.umask(before)
    assert seen == [("create", 0o022), ("restore", 0o022)]
    assert closed == [0o755] and after == 0o077


def test_what_the_guest_reaches_is_open_to_it_although_the_agent_keeps_files_to_itself(
    host: Host,
):
    """The guest's users are ordinary users to the server: every folder on the way to what
    is mounted into it, and the names it looks up, must be open to them (agent: umask 0077)."""
    left = host.ctx.state / "hooks"
    before = os.umask(0o077)
    try:
        left.mkdir(parents=True)
        deploy(host, unit(files=[g.File(path="/etc/app.conf", content="a=1")]))
    finally:
        os.umask(before)
    rootfs = host.ctx.lxc_dir / "9700" / "rootfs"
    trees = [rootfs, host.ctx.state / "bin", left, host.ctx.secrets_dir]
    shut = [
        str(d.relative_to(host.tmp))
        for top in trees
        for d in [top, *(x for x in top.rglob("*") if x.is_dir())]
        if not d.stat().st_mode & 0o001
    ]
    assert shut == []
    # An earlier run left the folder of the starter closed; the program is there already.
    (host.ctx.state / "bin").chmod(0o700)
    deploy(host, unit())
    assert (host.ctx.state / "bin").stat().st_mode & 0o001
    assert (rootfs / "etc" / "hosts").stat().st_mode & 0o004
    assert (rootfs / "etc" / "resolv.conf").stat().st_mode & 0o004


def test_a_container_that_does_not_start_says_why(host: Host):
    run = host.run
    log = (
        "lxc_mkdir_p: 240 Permission denied - noise\n"
        "ERROR    utils - ../src/lxc/utils.c:lxc_mkdir_p:240 - Permission denied - Failed to"
        ' create directory "/usr/lib/lxc/rootfs/.opstend/env"\n'
        "ERROR    conf - ../src/lxc/conf.c:lxc_setup:3820 - Failed to setup mount entries\n"
        "ERROR    sync - ../src/lxc/sync.c:sync_wait:34 - An error occurred in another process\n"
        "startup for container '9700' failed\n"
    )

    def failing(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "start"]:
            assert "--debug" in argv and kw.get("check") is False
            return g.Out(1, "", log)
        return run(argv, **kw)

    host.ctx.run = failing
    with pytest.raises(g.Failed) as why:
        deploy(host, unit())
    said = str(why.value)[-300:]
    assert "pct start 9700" in said and "Failed to create directory" in said
    assert "Failed to setup mount entries" in said and "../src/" not in said


def test_a_new_volume_is_empty_as_the_software_expects_it(host: Host):
    """A new ext4 volume carries `lost+found`; databases refuse such a folder."""
    run = host.run

    def mounting(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "mount"]:
            data = host.ctx.lxc_dir / argv[2] / "rootfs" / "data"
            (data / "lost+found").mkdir(parents=True)
        return run(argv, **kw)

    host.ctx.run = mounting
    deploy(host, unit())
    assert not (host.ctx.lxc_dir / "9700" / "rootfs" / "data" / "lost+found").exists()


def test_a_program_that_ends_at_once_is_quoted_without_the_passwords(host: Host):
    run = host.run

    def ending(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "start"]:
            log = host.ctx.log(int(argv[2]))
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text("find: /data: Permission denied for s3cret-value-of-the-key\n")
            return g.Out(255, "", "DEBUG    terminal - x.c:f:1 - noise\nlxc-info: 9700: gone\n")
        return run(argv, **kw)

    host.ctx.run = ending
    with pytest.raises(g.Failed) as why:
        deploy(host, unit())
    assert "find: /data: Permission denied for ***" in str(why.value)
    assert "s3cret" not in str(why.value)


def test_nothing_that_holds_a_password_is_open_to_others(host: Host):
    before = os.umask(0o022)
    try:
        deploy(host, unit(files=[g.File(path="/etc/key.conf", content="k3y-in-a-file",
                                        secret=True)]))  # fmt: skip
    finally:
        os.umask(before)
    held = ("s3cret-value-of-the-key", "k3y-in-a-file")
    open_to_others = [
        str(f.relative_to(host.tmp))
        for f in host.tmp.rglob("*")
        if f.is_file()
        and f.stat().st_mode & 0o004
        and any(v.encode() in f.read_bytes() for v in held)
    ]
    assert open_to_others == []
    assert [f.stat().st_mode & 0o777 for f in (host.tmp / "state" / "meta").glob("*.json")] == [
        0o600
    ]


def test_a_backup_can_be_made_and_only_root_reaches_the_archive(host: Host, tmp_path: Path):
    """vzdump's program runs as the container's root, an ordinary user to the server: it
    reads the configuration vzdump lays in the working folder. The archive holds the data."""
    deploy(host, unit())
    seen: dict[str, Any] = {}
    run = host.run
    out = tmp_path / "out"

    def vzdump(argv: list[str], **kw: Any) -> g.Out:
        if argv[0] != "vzdump":
            return run(argv, **kw)
        now = os.umask(0o077)
        os.umask(now)
        work = Path(argv[argv.index("--tmpdir") + 1])
        seen.update(umask=now, work=work.stat().st_mode & 0o777, out=out.stat().st_mode & 0o777)
        (out / "vzdump-lxc-9700-x.tar.zst").write_bytes(b"data")
        (out / "vzdump-lxc-9700-x.log").write_text("log")
        return g.Out(0)

    host.ctx.run = vzdump
    before = os.umask(0o077)
    try:
        made = g.handle(
            g.Request(action="backup", names=["app-server"], destination=str(out)), host.ctx
        )
    finally:
        os.umask(before)
    assert seen == {"umask": 0o022, "work": 0o711, "out": 0o700}
    assert made["file"] == "vzdump-lxc-9700-x.tar.zst"
    assert [f.stat().st_mode & 0o777 for f in sorted(out.iterdir())] == [0o600, 0o600]


def test_the_debug_log_is_passed_on_without_the_passwords(host: Host):
    run = host.run

    def ending(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "start"]:
            return g.Out(255, "", "DEBUG env TOKEN=s3cret-value-of-the-key\n")
        return run(argv, **kw)

    host.ctx.run = ending
    with pytest.raises(g.Failed) as why:
        deploy(host, unit())
    assert "TOKEN=***" in str(why.value) and "s3cret" not in str(why.value)


def test_a_restored_guest_has_empty_new_volumes_and_its_own_log(host: Host, tmp_path: Path):
    """pct restore makes the volumes anew, with `lost+found`, and copies the log's path."""
    deploy(host, unit())
    host.ctx.conf(9700).write_text(
        host.conf(9700) + "mp0: local-lvm:vm-9700-disk-1,mp=/data,backup=1,size=2G\n"
    )
    original = host.conf(9700)
    archive = tmp_path / "vzdump-lxc-9700-x.tar.zst"
    archive.write_bytes(b"x")
    host.ctx.chown = lambda path, uid, gid: None
    run = host.run

    def restoring(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "restore"]:
            vmid = int(argv[2])
            host.ctx.conf(vmid).write_text(original)
            host.members.add(vmid)
            return g.Out(0)
        if argv[:2] == ["pct", "mount"]:
            data = host.ctx.lxc_dir / argv[2] / "rootfs" / "data"
            (data / "lost+found").mkdir(parents=True)
        return run(argv, **kw)

    host.ctx.run = restoring
    out = g.handle(g.Request(action="restore", names=["app-server"], destination=str(archive),
                             new_name="app-restored"), host.ctx)  # fmt: skip
    vmid = out["vmid"]
    assert not (host.ctx.lxc_dir / str(vmid) / "rootfs" / "data" / "lost+found").exists()
    assert f"lxc.console.logfile: {host.ctx.log(vmid)}\n" in host.conf(vmid)


def test_an_image_left_behind_by_a_stopped_run_is_cleared_away(host: Host):
    cache = host.tmp / "vz" / "template" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    left = cache / "opstend-0123456789abcdef.tar"
    other = cache / "debian-13-standard_13.6-1_amd64.tar.zst"
    left.write_bytes(b"x")
    other.write_bytes(b"x")
    deploy(host, unit())
    assert not left.exists() and other.exists()


def test_a_download_that_breaks_off_leaves_no_archive(host: Host):
    run = host.run

    def breaking(argv: list[str], **kw: Any) -> g.Out:
        out = run(argv, **kw)
        if argv[:2] == ["skopeo", "copy"]:
            raise g.Failed("the connection was lost")
        return out

    host.ctx.run = breaking
    with pytest.raises(g.Failed):
        deploy(host, unit())
    assert not list((host.tmp / "vz" / "template" / "cache").glob("*.tar"))


def test_the_guest_gets_its_own_id_range_and_only_the_adapters_capabilities(host: Host):
    deploy(host, unit(capabilities=["net_bind_service"]))
    conf = host.conf(9700)
    base = g.id_base(9700)
    assert f"lxc.idmap: u 0 {base} 65536" in conf and f"lxc.idmap: g 0 {base} 65536" in conf
    assert "lxc.cap.keep: chown dac_override fowner setuid setgid kill net_bind_service" in conf
    assert "rootfs: local-lvm:vm-9700-disk-0,size=1G,ro=1" in conf
    assert f"root:{base}:65536" in (host.tmp / "etc" / "subuid").read_text()
    assert f"root:{base}:65536" in (host.tmp / "etc" / "subgid").read_text()
    assert "lxc.hook.mount: " in conf and "lxc.console.logfile: " in conf
    assert "tmpfs tmp tmpfs" in conf  # the scratch place of a read-only root


def test_two_guests_never_share_an_id_range(host: Host):
    out = deploy(host, unit(), unit(name="app-db", service="db", secret_env={}, volumes=[]))
    first, second = out["units"]["app-server"]["vmid"], out["units"]["app-db"]["vmid"]
    assert g.id_base(first) != g.id_base(second)
    assert abs(g.id_base(first) - g.id_base(second)) >= g.ID_RANGE


def test_a_secret_is_never_in_the_settings_of_the_guest(host: Host):
    deploy(host, unit())
    conf = host.conf(9700)
    assert "s3cret-value-of-the-key" not in conf
    assert "ADVISORIES_INITIAL_KEY" not in conf.replace(g.ENV_TARGET, "")
    assert "ADVISORIES_PORT=8444" in conf  # a plain setting is an environment variable
    assert "entrypoint: /.opstend/starter /.opstend/env -- advisories serve" in conf
    secret = (
        host.tmp / "state" / "secrets" / "app" / "app-server" / "env" / "ADVISORIES_INITIAL_KEY"
    )
    assert secret.read_text() == "s3cret-value-of-the-key"
    assert oct(secret.stat().st_mode & 0o777) == "0o400"
    assert not any("s3cret-value-of-the-key" in " ".join(c) for c in host.calls)


def test_the_secret_folder_can_be_walked_but_not_listed(host: Host):
    deploy(host, unit())
    for folder in (host.ctx.state, host.ctx.secrets_dir, host.ctx.secrets_dir / "app"):
        assert oct(folder.stat().st_mode & 0o777) == "0o711"


def test_the_firewall_of_a_guest_drops_by_default(host: Host):
    deploy(host, unit(through_proxy=True), unit(name="app-egress", service="egress", role="egress",
                                               internet=True, secret_env={}, volumes=[], ports=[]))  # fmt: skip
    egress = next(m for m in g.all_meta(host.ctx) if m["role"] == "egress")
    server = next(m for m in g.all_meta(host.ctx) if m["role"] == "service")
    text = (host.tmp / "pve" / "firewall" / f"{server['vmid']}.fw").read_text()
    assert "policy_in: DROP" in text and "policy_out: DROP" in text
    assert "OUT" not in text  # nothing out until OpsTend has made its rules
    assert "IN ACCEPT -source 192.0.2.2" in text  # this server's checks
    facts = server["firewall"]  # what the rules are made from
    assert facts["proxy"] == egress["address"] and facts["proxy_port"] == 3128
    assert facts["ports"] == [{"port": 8444, "protocol": "tcp"}]
    open_text = (host.tmp / "pve" / "firewall" / f"{egress['vmid']}.fw").read_text()
    assert "policy_out: ACCEPT" in open_text


def test_a_container_made_before_is_told_about_the_server_and_the_network(host: Host):
    deploy(host, unit(internet=True))
    host.ctx.core_state.mkdir()
    (host.ctx.core_state / "1.json").write_text('{"address": "192.0.2.9"}')
    req = g.Request(action="network", workload="app", lan=False, ways=[("192.0.2.50", 636)])
    (found,) = g.handle(req, host.ctx)["units"].values()
    facts = found["firewall"]
    # OpsTend's own guest with them, not the loopback.
    assert facts["server_addresses"] == ["192.0.2.2", "192.0.2.9", "fe80::1"]
    assert facts["direct"] == [["192.0.2.50", 636]] and facts["lan"] is False
    assert [r["action"] for r in g.way_out_rules(facts)][-3:] == ["DROP", "DROP", "DROP"]


def test_the_outbound_proxy_starts_first_and_is_waited_for(host: Host):
    deploy(host, unit(), unit(name="app-egress", service="egress", role="egress", internet=True,
                             secret_env={}, volumes=[], ports=[]))  # fmt: skip
    starts = [int(c[2]) for c in host.calls if c[:2] == ["pct", "start"]]
    names = {m["vmid"]: m["role"] for m in g.all_meta(host.ctx)}
    assert names[starts[0]] == "egress"


def test_the_outbound_proxy_is_not_waited_for_when_it_stops(host: Host):
    """The first process of its image is a script that does not pass the signal on: every
    second it is given is spent. The application keeps its time."""
    deploy(host, unit(), unit(name="app-egress", service="egress", role="egress", internet=True,
                             secret_env={}, volumes=[], ports=[]))  # fmt: skip
    given = {}
    for verb in ("restart", "stop"):
        host.calls.clear()
        req = g.Request(action="power", verb=verb, names=["app-server", "app-egress"], grace=30)
        g.handle(req, host.ctx)
        given[verb] = [
            c[1:2] + c[3:5] for c in host.calls if c[:2] in (["pct", "shutdown"], ["pct", "stop"])
        ]
    both = [["shutdown", "--timeout", "30"], ["stop"]]
    assert given == {"stop": both, "restart": both}


def test_peers_are_written_to_the_hosts_file_outside_the_block_of_proxmox(host: Host):
    deploy(host, unit(), unit(name="app-db", service="db", secret_env={}, volumes=[], ports=[]))
    hosts = (host.tmp / "lxc" / "9700" / "rootfs" / "etc" / "hosts").read_text()
    assert "192.0.2.11 db # opstend" in hosts
    assert "PVE" not in hosts


def test_a_container_finds_its_own_name_without_a_name_server(host: Host):
    """squid looks its own name up hundreds of times before it listens: asked outside, the
    application behind it waited more than a minute for its start."""
    deploy(host, unit(), unit(name="app-db", service="db", secret_env={}, volumes=[], ports=[]))
    for vmid, address, name in ((9700, "192.0.2.10", "app-server"), (9701, "192.0.2.11", "app-db")):
        hosts = (host.tmp / "lxc" / str(vmid) / "rootfs" / "etc" / "hosts").read_text()
        assert hosts.startswith("127.0.0.1 localhost\n")
        assert f"{address} {name} # opstend\n" in hosts


@pytest.mark.parametrize(
    "image, first",
    [("", "127.0.0.1 localhost"), ("# localhost\n", "127.0.0.1 localhost"),
     ("::1 localhost\n", "::1 localhost"), ("127.0.0.1\tlocalhost\n", "127.0.0.1\tlocalhost")],
)  # fmt: skip
def test_the_hosts_file_of_an_image_is_kept_and_names_localhost(tmp_path: Path, image, first):
    path = tmp_path / "hosts"
    path.write_text(image + "192.0.2.99 db # opstend\n")
    for _ in range(2):  # the same again
        g.write_hosts(path, "app-server", "192.0.2.10", {"db": "192.0.2.11"})
        lines = path.read_text().splitlines()
        assert lines[0] == first
        assert lines[-2:] == ["192.0.2.10 app-server # opstend", "192.0.2.11 db # opstend"]
        assert not any("192.0.2.99" in x for x in lines)


def test_a_pinned_image_is_checked_against_its_digest(host: Host):
    index = _index_json()
    host.archive_manifest = "sha256:" + "ee" * 32  # not the build the pin names
    with pytest.raises(g.Failed, match="not the pinned one"):
        deploy(host, unit(digest=INDEX_DIGEST))
    assert not list((host.tmp / "vz" / "template" / "cache").glob("*.tar"))
    assert not host.members and index


def test_a_registry_answer_that_is_not_the_pin_is_refused(host: Host):
    with pytest.raises(g.Failed, match="does not match the pinned digest"):
        deploy(host, unit(digest="sha256:" + "ff" * 32))


def test_a_pinned_image_that_matches_is_taken(host: Host):
    _index_json()
    out = deploy(host, unit(digest=INDEX_DIGEST))
    assert out["units"]["app-server"]["pin"] == INDEX_DIGEST
    assert g.read_meta(host.ctx, 9700)["manifest"] == PLATFORM_DIGEST  # type: ignore[index]
    assert not list((host.tmp / "vz" / "template" / "cache").glob("*.tar"))


def test_a_failed_start_takes_the_new_guests_away_again(
    host: Host, monkeypatch: pytest.MonkeyPatch
):
    real = host.run

    def failing(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "start"]:
            host.calls.append(argv)
            raise g.Failed("startup failed")
        return real(argv, **kw)

    host.ctx.run = failing
    with pytest.raises(g.Failed):
        deploy(host, unit())
    assert not host.members and not g.all_meta(host.ctx)


def test_deploying_again_replaces_the_guest_and_hands_its_volume_over(host: Host):
    deploy(host, unit())
    old = g.read_meta(host.ctx, 9700)
    assert old is not None
    host.ctx.conf(9700).write_text(
        host.conf(9700) + "mp0: local-lvm:vm-9700-disk-1,mp=/data,size=2G\n"
    )
    meta = g.read_meta(host.ctx, 9700) or {}
    meta["volumes"] = [{"key": "mp0", "name": "data"}]
    g._write(g.meta_path(host.ctx, 9700), json.dumps(meta))
    deploy(host, unit())
    moves = [c for c in host.calls if c[:2] == ["pct", "move-volume"]]
    assert moves and moves[0][2:4] == ["9700", "mp0"] and "--target-vmid" in moves[0]
    new = [m for m in g.all_meta(host.ctx) if not m.get("replaced")]
    assert len(new) == 1 and new[0]["vmid"] != 9700
    assert new[0]["address"] == old["address"] and new[0]["base"] == old["base"]
    assert [v["name"] for v in new[0]["volumes"]] == ["data"]
    assert 9700 not in host.members  # the replaced guest is gone


def kept_with_data(host: Host) -> None:
    """An application was removed and its data kept."""
    deploy(host, unit())
    conf = host.ctx.conf(9700)  # the data volume as Proxmox names it
    conf.write_text(conf.read_text().replace("local-lvm:2,", "local-lvm:vm-9700-disk-1,"))
    assert "vm-9700-disk-1" in conf.read_text()
    g.handle(g.Request(action="destroy", workload="app"), host.ctx)


def disks(host: Host) -> list[int]:
    return [v for v in host.members if "vm-9700-disk-1" in host.conf(v)]


def failing_at(host: Host, *verbs: tuple[str, int]) -> None:
    """`(verb, n)`: the n-th and later `pct verb` fail."""
    real, seen = host.run, dict.fromkeys(verb for verb, _ in verbs)

    def run(argv: list[str], **kw: Any) -> g.Out:
        for verb, n in verbs:
            if argv[:2] == ["pct", verb]:
                seen[verb] = (seen[verb] or 0) + 1
                if seen[verb] >= n:
                    host.calls.append(argv)
                    raise g.Failed(f"{verb} failed")
        return real(argv, **kw)

    host.ctx.run = run


@pytest.mark.parametrize(
    "broken",
    [
        [("start", 1)],
        [("start", 1), ("move-volume", 2)],  # and the data cannot go back either
    ],
)
def test_installing_again_over_kept_data_never_loses_it(host: Host, broken):
    kept_with_data(host)
    real = host.ctx.run
    failing_at(host, *broken)
    with pytest.raises(g.Failed, match="start failed"):
        deploy(host, unit())
    [holds] = disks(host)
    found = g.holder(host.ctx, "app-server")
    assert found and int(found["vmid"]) == holds
    assert [v["name"] for v in found["volumes"]] == ["data"]
    host.ctx.run = real
    deploy(host, unit())  # once what was wrong is mended, the data is there again
    [now] = disks(host)
    assert not (g.read_meta(host.ctx, now) or {}).get("replaced")


def test_the_folder_of_a_handed_over_volume_is_there_before_the_guest_starts(host: Host):
    """The volume arrives after the guest is set up, so `pct create` makes no folder for
    it; in a read-only root the start cannot make one either."""
    kept_with_data(host)
    conf = host.ctx.conf(9700)
    conf.write_text(conf.read_text().replace("mp=/data", "mp=/var/log/app"))
    real, seen = host.run, []

    def run(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "start"]:
            seen.append((host.ctx.lxc_dir / argv[2] / "rootfs" / "var/log/app").is_dir())
        return real(argv, **kw)

    host.ctx.run = run
    deploy(host, unit())
    assert seen == [True]


def test_a_handed_over_volume_behind_a_link_does_not_stop_the_setup(host: Host):
    kept_with_data(host)
    conf = host.ctx.conf(9700)
    conf.write_text(conf.read_text().replace("mp=/data", "mp=/var/run/app"))
    image_with(host, {"var/run": "../run"}, ("run",))
    deploy(host, unit())
    [now] = disks(host)
    assert (host.ctx.lxc_dir / str(now) / "rootfs" / "run" / "app").is_dir()


@pytest.mark.parametrize("ran", [True, False])
def test_a_failed_replacement_starts_only_what_ran_before(host: Host, ran: bool):
    """A copy that a move left stopped must not come up beside the application."""
    deploy(host, unit(), start=ran)
    assert (9700 in host.running) is ran
    real, failed = host.run, []

    def run(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "start"] and argv[2] != "9700":
            failed.append(argv)
            raise g.Failed("startup failed")
        return real(argv, **kw)

    host.ctx.run = run
    with pytest.raises(g.Failed, match="startup failed"):
        deploy(host, unit())
    assert failed and host.running == ({9700} if ran else set())


def test_a_read_only_guest_can_write_where_one_of_podman_can(host: Host):
    """Podman gives `--read-only` containers /run, /tmp and /var/tmp, with the folders the
    image has there; PostgreSQL keeps its socket in one of them."""
    real = host.run

    def run(argv: list[str], **kw: Any) -> g.Out:
        out = real(argv, **kw)
        if argv[:2] == ["pct", "create"]:
            folder = host.ctx.lxc_dir / argv[2] / "rootfs" / "run" / "postgresql"
            folder.mkdir(parents=True)
            folder.chmod(0o3775)
        return out

    host.ctx.run = run
    deploy(host, unit(read_only=True))
    mounts = [x.split()[2:] for x in host.conf(9700).splitlines() if " tmpfs " in f"{x} "]
    where = {m[0]: m for m in mounts if m}
    assert {"tmp", "run", "var/tmp", "run/postgresql"} <= set(where), host.conf(9700)
    assert all("nosuid,nodev" in " ".join(m) and "size=" in " ".join(m) for m in where.values())
    assert "mode=3775" in " ".join(where["run/postgresql"])
    order = list(where)
    assert order.index("run") < order.index("run/postgresql")


def test_a_volume_under_run_is_not_covered(host: Host):
    deploy(host, unit(read_only=True, volumes=[g.Volume(name="data", path="/run/app")]))
    assert "tmpfs run " not in host.conf(9700) and "tmpfs var/tmp " in host.conf(9700)


def image_with(host: Host, links: dict[str, str], folders: tuple[str, ...] = ()) -> None:
    real = host.run

    def run(argv: list[str], **kw: Any) -> g.Out:
        out = real(argv, **kw)
        if argv[:2] == ["pct", "create"]:
            rootfs = host.ctx.lxc_dir / argv[2] / "rootfs"
            for folder in folders:
                (rootfs / folder).mkdir(parents=True, exist_ok=True)
            for link, to in links.items():
                (rootfs / link).parent.mkdir(parents=True, exist_ok=True)
                (rootfs / link).symlink_to(to)
        return out

    host.ctx.run = run


@pytest.mark.parametrize(
    "links,path,covered",
    [
        ({"var/run": "/run"}, "/var/run/app", "run"),
        ({"var/run": "../run"}, "/var/run/app", "run"),
        ({"run/shared": "/var/tmp"}, "/run/shared/app", "var/tmp"),
        ({"data": "/var/run", "var/run": "../run"}, "/data", "run"),
    ],
)
def test_a_volume_reached_through_a_link_is_not_covered(
    host: Host, links: dict[str, str], path: str, covered: str
):
    """In most images /var/run is a link to /run: memory there would hide the data."""
    image_with(host, links, ("run",))
    deploy(host, unit(read_only=True, volumes=[g.Volume(name="data", path=path)]))
    assert f"tmpfs {covered} " not in host.conf(9700), host.conf(9700)


def test_an_image_whose_var_tmp_is_a_link_still_starts(host: Host):
    image_with(host, {"var/tmp": "/tmp"})
    deploy(host, unit(read_only=True))
    assert "tmpfs var/tmp " not in host.conf(9700) and "tmpfs run " in host.conf(9700)


def test_folders_of_run_beyond_the_limit_are_said(host: Host, caplog: pytest.LogCaptureFixture):
    image_with(host, {}, tuple(f"run/f{n:02}" for n in range(g.SCRATCH_FOLDERS + 2)))
    deploy(host, unit(read_only=True))
    assert host.conf(9700).count("tmpfs run/f") == g.SCRATCH_FOLDERS
    assert "/run/f17" in caplog.text


def test_destroy_keeps_the_data_unless_purged(host: Host):
    deploy(host, unit())
    g.handle(g.Request(action="destroy", workload="app"), host.ctx)
    assert 9700 in host.members and "kept" in host.conf(9700)
    assert (g.read_meta(host.ctx, 9700) or {})["kept"] is True
    assert not any(c[:2] == ["pct", "destroy"] for c in host.calls)
    g.handle(g.Request(action="destroy", workload="app", purge=True), host.ctx)
    assert 9700 not in host.members and not g.all_meta(host.ctx)
    assert not (host.ctx.secrets_dir / "app").exists()
    assert str(g.id_base(9700)) not in (host.tmp / "etc" / "subuid").read_text()


def test_guest_numbers_and_addresses_come_from_the_range_and_run_out(host: Host):
    host.vms = set(range(9700, 9720))
    with pytest.raises(g.Refused, match="no free guest number"):
        deploy(host, unit())
    host.vms = set()
    (host.tmp / "pve" / "lxc" / "9999.conf").write_text(
        "net0: name=eth0,ip=192.0.2.10/24,gw=192.0.2.1\n"
    )
    assert deploy(host, unit())["units"]["app-server"]["address"] == "192.0.2.11"


def test_a_server_that_is_not_set_up_refuses(host: Host):
    host.ctx.settings_file.unlink()
    with pytest.raises(g.Refused, match="not set up for containers"):
        deploy(host, unit())


def test_configure_checks_the_storages_and_makes_the_pool(host: Host):
    settings = g.Settings.model_validate_json(host.ctx.settings_file.read_text())
    assert g.handle(g.Request(action="configure", settings=settings), host.ctx) == {
        "configured": True
    }
    assert host.pool
    bad = settings.model_copy(update={"storage": "local"})
    with pytest.raises(g.Refused, match="cannot hold container disks"):
        g.handle(g.Request(action="configure", settings=bad), host.ctx)


def test_the_settings_must_name_a_range_inside_the_network():
    with pytest.raises(ValueError, match="not inside"):
        g.Net(bridge="vmbr0", prefix=24, gateway="192.0.2.1", first="198.51.100.5",
              last="198.51.100.9").checked()  # fmt: skip


def test_probe_says_whether_the_firewall_would_enforce(host: Host):
    assert g.handle(g.Request(action="probe"), host.ctx)["firewall"] == {"datacenter": False}
    host.firewall_enable = 1
    found = g.handle(g.Request(action="probe"), host.ctx)
    assert found["firewall"] == {"datacenter": True} and found["settings"] is not None


# --- commands inside a guest -----------------------------------------------------------------------------


def run_exec(
    host: Host, argv: list[str], mode: str = "oneoff", name: str = "app-server"
) -> dict[str, Any]:
    req = g.Request(action="exec", names=[name], argv=argv, mode=mode)  # type: ignore[arg-type]
    return g.handle(req, host.ctx)


def lines(host: Host) -> list[dict[str, Any]]:
    return [json.loads(x) for x in host.ctx.audit.read_text().splitlines()]


def test_a_one_off_command_runs_as_the_user_of_the_image_without_an_environment(host: Host):
    deploy(host, unit())
    assert run_exec(host, ["advisories", "status"])["code"] == 0
    argv = host.attach[0]
    assert argv[:9] == [
        "lxc-attach",
        "-n",
        "9700",
        "-u",
        "10001",
        "-g",
        "10001",
        "--clear-env",
        "-v",
    ]
    assert argv[-3:] == ["--", "advisories", "status"] or argv[-4:] == [
        "--",
        "advisories",
        "status",
    ]
    assert not any("s3cret" in x for x in argv)
    assert lines(host)[-1]["event"] == "exec" and lines(host)[-1]["program"] == "advisories"


@pytest.mark.parametrize("argv", [["sh", "-c", "id"], ["/bin/sh"], ["env"], ["python3", "-c", "1"],
                                  ["busybox", "ls"], ["su", "-"], ["nsenter", "-t", "1"],
                                  ["chroot", "/"]])  # fmt: skip
def test_no_shell_runs_in_a_guest(host: Host, argv: list[str]):
    deploy(host, unit(allowed=["advisories"]))
    with pytest.raises((ValueError, g.Refused)):
        run_exec(host, argv)
    assert not host.attach


def test_only_programs_of_the_adapter_run(host: Host):
    deploy(host, unit())
    with pytest.raises(g.Refused, match="not a program of the adapter"):
        run_exec(host, ["id"])
    assert not host.attach
    assert lines(host)[-1]["event"] == "exec refused"


def test_a_guest_outside_the_pool_is_refused(host: Host):
    deploy(host, unit())
    host.members.discard(9700)
    with pytest.raises(g.Refused, match="not in the pool"):
        run_exec(host, ["advisories", "status"])
    assert not host.attach


def test_a_guest_of_somebody_else_is_unknown(host: Host):
    with pytest.raises(g.Refused, match="no container of OpsTend"):
        run_exec(host, ["advisories", "status"], name="app-nothing")


def test_a_stopped_guest_runs_nothing(host: Host):
    deploy(host, unit(), start=False)
    with pytest.raises(g.Refused, match="not running"):
        run_exec(host, ["advisories", "status"])


def test_a_check_is_the_check_of_the_adapter_and_its_result_is_kept(host: Host):
    deploy(host, unit())
    assert run_exec(host, [], mode="check")["code"] == 0
    assert host.attach[-1][-2:] == ["advisories", "status"]
    assert g.read_meta(host.ctx, 9700)["last_check"]["code"] == 0  # type: ignore[index]
    with pytest.raises(g.Refused, match="only the check"):
        run_exec(host, ["advisories", "refresh"], mode="check")


def test_exec_needs_one_name_and_a_command():
    for body in ({"action": "exec", "names": ["a-b"]}, {"action": "exec", "argv": ["x"]}):
        with pytest.raises(ValueError):
            g.Request.model_validate(body).checked()


def test_checks_of_ports_name_the_guest_and_a_port(host: Host):
    deploy(host, unit())
    assert g.handle(g.Request(action="probe_tcp", names=["app-server"], port=8444), host.ctx) == {
        "open": True
    }
    found = g.handle(g.Request(action="probe_http", names=["app-server"], port=8444), host.ctx)
    assert found["status"] == 200


def test_the_log_is_the_end_of_the_console_log(host: Host):
    deploy(host, unit())
    host.ctx.log(9700).parent.mkdir(parents=True, exist_ok=True)
    host.ctx.log(9700).write_text("\n".join(f"line {n}" for n in range(100)))
    out = g.handle(g.Request(action="logs", names=["app-server"], lines=3), host.ctx)
    assert out["text"] == "line 97\nline 98\nline 99"


# --- the raw configuration ----------------------------------------------------------------------------------


def test_raw_options_are_replaced_and_stay_before_the_sections():
    text = "arch: amd64\nlxc.cap.keep: all\nlxc.init.cwd: /\n\n[snap]\nlxc.cap.keep: old\n"
    out = g.set_raw(text, {"lxc.cap.keep": ["chown"], "lxc.idmap": ["u 0 1 2", "g 0 1 2"]})
    head = out.split("[snap]")[0]
    assert head.count("lxc.cap.keep") == 1 and "lxc.cap.keep: chown" in head
    assert "lxc.init.cwd: /" in head and "lxc.idmap: g 0 1 2" in head
    assert out.split("[snap]")[1].count("old") == 1  # a snapshot's own options stay


def test_the_id_ranges_never_overlap_for_any_guest_number():
    bases = [g.id_base(v) for v in range(100, 1000)]
    assert all(b + g.ID_RANGE <= n for b, n in itertools.pairwise(bases))
    assert bases[0] >= 200000 and bases[-1] + g.ID_RANGE < 2**31


def test_a_guest_starts_with_a_closed_firewall():
    text = g.firewall_text(address="192.0.2.30", host_addresses=["192.0.2.2"], internet=False)
    assert "IN ACCEPT -source 192.0.2.2" in text and "OUT" not in text
    assert re.search(r"(?m)^policy_in: DROP$", text) and re.search(r"(?m)^policy_out: DROP$", text)
    assert "ipfilter-net0" in text
    open_text = g.firewall_text(address="192.0.2.30", host_addresses=[], internet=True)
    assert re.search(r"(?m)^policy_out: ACCEPT$", open_text)


def test_the_deploy_says_what_each_guest_may_reach(host: Host):
    out = deploy(host, unit(direct=[("192.0.2.9", 636)]))
    facts = out["units"]["app-server"]["firewall"]
    assert facts["direct"] == [["192.0.2.9", 636]] and facts["ports"] == [
        {"port": 8444, "protocol": "tcp"}
    ]
    assert facts["host_addresses"] == [] or isinstance(facts["host_addresses"], list)
    assert out["node"] == "pve1"


# --- the host agent ----------------------------------------------------------------------------------------


def test_the_agent_knows_the_command_and_still_refuses_pct():
    assert "lxc-guest" in agent.OPSTEND_COMMANDS
    agent.check([agent.agent_rules.OWN_COMMAND, "lxc-guest"])
    for argv in (["pct", "exec", "9700", "--", "id"], ["lxc-attach", "-n", "9700"],
                 [agent.agent_rules.OWN_COMMAND, "lxc-guest", "--x"]):  # fmt: skip
        with pytest.raises(PermissionError):
            agent.check(argv)
    assert "lxc-attach" not in ALLOWED


def test_a_restored_guest_gets_its_own_address_and_volume_owner(host: Host, tmp_path: Path):
    deploy(host, unit())
    host.ctx.conf(9700).write_text(
        host.conf(9700) + "mp0: local-lvm:vm-9700-disk-1,mp=/data,backup=1,size=2G\n"
    )
    archive = tmp_path / "vzdump-lxc-9700-x.tar.zst"
    archive.write_bytes(b"x")
    owned: list[tuple[str, int, int]] = []
    host.ctx.chown = lambda path, uid, gid: owned.append((path, uid, gid))
    req = g.Request(action="restore", names=["app-server"], destination=str(archive),
                    new_name="app-restored")  # fmt: skip
    out = g.handle(req, host.ctx)
    meta = g.read_meta(host.ctx, out["vmid"]) or {}
    old = g.read_meta(host.ctx, 9700) or {}
    assert out["vmid"] != 9700 and meta["unit"] == "app-restored"
    assert meta["address"] == out["address"] != old["address"]
    base = int(old["base"])
    assert any(p.endswith("/data") and u == base + 10001 for p, u, _ in owned)


def ship_starter(host: Host, content: bytes = b"shipped", listed: bytes | None = None) -> Path:
    folder = host.tmp / "starter" / "bin"
    folder.mkdir(parents=True, exist_ok=True)
    binary = folder / "opstend-envfile-amd64"
    binary.write_bytes(content)
    sha = hashlib.sha256(content if listed is None else listed).hexdigest()
    (folder / "SHA256SUMS").write_text(f"{sha}  {binary.name}\n")
    return binary


def test_the_shipped_starter_is_used_without_a_compiler(host: Host):
    ship_starter(host)
    host.ctx.has = lambda program: program != "gcc"
    deploy(host, unit())
    assert not any(c[0] == "gcc" for c in host.calls)
    assert (host.tmp / "state" / "bin" / "opstend-envfile").read_bytes() == b"shipped"
    assert g.probe(host.ctx)["starter"] is True


def test_a_shipped_starter_with_another_checksum_is_not_trusted(host: Host):
    ship_starter(host, listed=b"something else")
    deploy(host, unit())
    assert any(c[0] == "gcc" for c in host.calls)  # compiled here instead
    assert (host.tmp / "state" / "bin" / "opstend-envfile").read_bytes() == b"starter"


def test_a_changed_copy_of_the_starter_is_made_again(host: Host):
    ship_starter(host)
    deploy(host, unit())
    copy = host.tmp / "state" / "bin" / "opstend-envfile"
    copy.write_bytes(b"changed")
    g.ensure_starter(host.ctx)
    assert copy.read_bytes() == b"shipped"


def test_no_shipped_starter_and_no_compiler_is_refused_in_words(host: Host):
    host.ctx.has = lambda program: program != "gcc"
    assert g.probe(host.ctx)["starter"] is False


def volumes_seen(host: Host, **kw: Any) -> list[str]:
    units = g.handle(g.Request(action="state", workload="app", **kw), host.ctx)["units"]
    return [v for u in units for v in u["volumes"]]


def test_a_guest_taken_away_without_its_data_still_holds_it(host: Host):
    """To set an application up again its containers are taken away and the data stays in
    the stopped guest. Asked for the data, the guest still counts, until it is deleted."""
    deploy(host, unit())
    g.handle(g.Request(action="destroy", names=["app-server"]), host.ctx)

    assert volumes_seen(host) == []  # it is not one of the application's containers
    assert volumes_seen(host, kept=True) == ["data"]

    g.handle(g.Request(action="destroy", names=["app-server"], purge=True), host.ctx)
    assert volumes_seen(host, kept=True) == []


def test_data_of_a_kept_guest_is_not_there_without_its_disk(host: Host):
    deploy(host, unit())
    g.handle(g.Request(action="destroy", names=["app-server"]), host.ctx)
    conf = host.ctx.conf(9700)
    conf.write_text("\n".join(x for x in conf.read_text().splitlines() if "mp0" not in x) + "\n")

    assert volumes_seen(host, kept=True) == []


def test_the_new_guest_takes_the_data_of_the_one_that_holds_it(host: Host):
    """An earlier guest that stays for a volume nobody uses any more is not the one."""
    deploy(host, unit())
    meta = json.loads((host.ctx.meta_dir / "9700.json").read_text())
    left = {**meta, "vmid": 9799, "replaced": True, "kept": True, "volumes": []}
    (host.ctx.meta_dir / "9799.json").write_text(json.dumps(left))

    assert g.holder(host.ctx, "app-server")["vmid"] == 9700


def test_an_empty_image_gets_the_folders_the_start_mounts_onto(host: Host):
    """`pct start` cannot make them in a read-only root (#1021)."""
    owners: dict[str, tuple[int, int]] = {}
    host.ctx.chown = lambda path, uid, gid: owners.__setitem__(path, (uid, gid))
    made = deploy(host, unit(read_only=True))
    vmid = made["units"]["app-server"]["vmid"]
    rootfs = host.ctx.lxc_dir / str(vmid) / "rootfs"
    base = g.id_base(vmid)
    for name in ("dev", "proc", "sys"):
        assert (rootfs / name).is_dir() and owners[str(rootfs / name)] == (base, base)


@pytest.mark.parametrize("name", ["dev", "proc", "sys"])
@pytest.mark.parametrize("kind", ["link", "file"])
def test_a_link_or_file_in_their_place_is_refused(host: Host, name: str, kind: str):
    """Nothing is made or followed outside the image's own root."""
    outside = host.tmp / "outside"
    run = host.run

    def mounting(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "mount"]:
            place = host.ctx.lxc_dir / argv[2] / "rootfs" / name
            if kind == "link":
                place.symlink_to(outside)
            else:
                place.write_text("")
        return run(argv, **kw)

    host.ctx.run = mounting
    with pytest.raises(g.Failed, match=f"/{name} in the image is a {kind}"):
        deploy(host, unit())
    assert not outside.exists() and not host.members  # the guest is taken away again


# --- the lines of a container's configuration ----------------------------------------------

SEPARATORS = ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]


@pytest.mark.parametrize("mark", ["\n", "\r", "\x00", "\x1b", *SEPARATORS])
def test_a_line_takes_only_what_fits_on_it(mark: str) -> None:
    value = f"one{mark}two"
    for make in (
        lambda: g.conf_line("hostname", value),
        lambda: g._with_entrypoint("arch: amd64\n", ["app", value]),
        lambda: g.set_raw("arch: amd64\n", {"lxc.environment.runtime": [f"NAME={value}"]}),
    ):
        with pytest.raises(g.Refused) as said:
            make()
        assert "one" not in str(said.value) and "two" not in str(said.value)
    with pytest.raises(g.Refused, match="the setting NAME"):
        g.set_raw("", {"lxc.environment.runtime": [f"NAME={value}"]})
    with pytest.raises(g.Refused, match="part 2 of the command"):
        g._with_entrypoint("", ["app", value])


@pytest.mark.parametrize(
    "value", ["", "  a", "a\tb", 'a"b', "a\\b", "\u00e9 \u2713 \u6f22", "a=b: c"]
)
def test_ordinary_values_stand_on_their_line(value: str) -> None:
    text = g.set_raw("arch: amd64\n", {"lxc.environment.runtime": [f"NAME={value}"]})
    assert text == f"arch: amd64\nlxc.environment.runtime: NAME={value}\n"
    unit(command=["app", value])


def test_a_setting_that_does_not_fit_on_a_line_arrives_as_a_file(host: Host) -> None:
    value = "one\x0btwo\u2028three\x1b"
    deploy(host, unit(env={"ODD": value}))
    assert "ODD" not in host.conf(9700)
    (held,) = host.ctx.secrets_dir.rglob("env/ODD")
    assert held.read_bytes().decode() == value + "\n"  # the starter takes the newline off


ODD_WORDS = ['it\'s "so"', "it's", "one\ntwo", "one\x0btwo", "one\u2028two", "a" * 5000]


def words_of(host: Host) -> list[str]:
    (held,) = host.ctx.secrets_dir.rglob("env/.args")
    assert oct(held.stat().st_mode & 0o777) == "0o400"
    return held.read_bytes().decode().split("\0")[:-1]


@pytest.mark.parametrize("word", ODD_WORDS)
@pytest.mark.parametrize("secret_env", [{}, {"KEY": "value"}])
def test_a_command_that_does_not_fit_on_a_line_goes_in_as_a_file(
    host: Host, word: str, secret_env: dict[str, str]
) -> None:
    deploy(host, unit(command=["app", word, ""], secret_env=secret_env))
    conf = host.conf(9700)
    assert "entrypoint: /.opstend/starter /.opstend/env --args\n" in conf
    assert " .opstend/env none bind,ro" in conf and " .opstend/starter none bind,ro" in conf
    assert word not in conf
    assert words_of(host)[-3:] == ["app", word, ""]


@pytest.mark.parametrize("word", ODD_WORDS)
@pytest.mark.parametrize("where", ["entrypoint", "cmd"])
def test_what_an_image_says_to_run_goes_the_same_way(
    host: Host, monkeypatch: pytest.MonkeyPatch, where: str, word: str
) -> None:
    said = {"entrypoint": ["app"], "cmd": ["serve"]} | {where: [word]}
    monkeypatch.setattr(g, "archive_config", lambda _archive: said)
    deploy(host, unit(secret_env={}))
    assert words_of(host) == [*said["entrypoint"], *said["cmd"]]


def test_a_command_with_a_zero_byte_is_refused(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(g.Refused, match="a zero byte"):
        deploy(host, unit(command=["app", "one\0two"]))
    monkeypatch.setattr(
        g, "archive_config", lambda _archive: {"entrypoint": ["one\0two"], "cmd": []}
    )
    with pytest.raises(g.Refused, match="a zero byte"):
        deploy(host, unit())
    assert not host.members  # the guest is taken away again


@pytest.mark.parametrize("size, count", [(g.FILED_MAX + 1, 1), (g.FILED_MAX, 17)])
def test_a_command_that_is_too_long_is_refused_and_not_cut(
    host: Host, monkeypatch: pytest.MonkeyPatch, size: int, count: int
) -> None:
    said = {"entrypoint": ["app"], "cmd": ["a" * size] * count}
    monkeypatch.setattr(g, "archive_config", lambda _archive: said)
    with pytest.raises(g.Refused, match="the command is too long"):
        deploy(host, unit())
    with pytest.raises(g.Refused, match="the command is too long"):
        deploy(host, unit(command=["app", *said["cmd"]]))
    assert not host.members


def test_an_ordinary_command_stays_on_its_line(host: Host) -> None:
    deploy(host, unit(command=["app", "", "  a b", 'say "so"', "a\tb"], secret_env={}))
    assert "/.opstend" not in host.conf(9700)
    assert not list(host.ctx.secrets_dir.rglob(".args"))


def test_a_lost_command_is_written_again_with_the_secrets(host: Host) -> None:
    asked = unit(command=["app", "it's"])
    deploy(host, asked)
    before = words_of(host)
    shutil.rmtree(host.ctx.secrets_dir / "app")
    req = g.Request(action="secrets", workload="app", units=[asked])
    assert g.handle(req, host.ctx) == {"written": ["app-server"]}
    assert words_of(host) == before


def test_the_lines_of_others_stay_as_they_are(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "9700.conf"
    before = (
        "arch: amd64\r\n#a note\x0bwith more\u2028in it\nhostname: old\nrootfs: local:1,size=1G\n"
        "\n[snap]\nhostname: ol\x85d\n"
    ).encode() + b"#\xff\xfe\n"
    path.write_bytes(before)
    g.write_conf(path, g.read_conf(path))
    assert path.read_bytes() == before
    text = g._with_rootfs_ro(g.set_raw(g.read_conf(path), {"lxc.cap.keep": ["kill"]}), True)
    g.write_conf(path, text)
    assert path.read_bytes() == before.replace(b"size=1G\n", b"size=1G,ro=1\n").replace(
        b"\n[snap]", b"lxc.cap.keep: kill\n[snap]"
    ).replace(b"ro=1\nlxc", b"ro=1\n\nlxc")
    assert "stays as it is" in caplog.text and "with more" not in caplog.text


def test_nothing_new_that_does_not_fit_is_written(tmp_path: Path) -> None:
    path = tmp_path / "9700.conf"
    path.write_text("arch: amd64\n")
    with pytest.raises(g.Refused, match="hostname") as said:
        g.write_conf(path, "arch: amd64\nhostname: on\x0be\n")
    assert "on" not in str(said.value).partition(":")[2].split()
    assert path.read_text() == "arch: amd64\n"


def test_only_one_place_writes_a_configuration() -> None:
    source = Path(g.__file__).read_text()
    assert not re.findall(r"(?:conf|conf_path|ctx\.conf\(.*\))\.(?:write|read)_text", source)
    assert len(re.findall(r"write_bytes\(text\.encode", source)) == 1


@pytest.mark.parametrize("name", ["hosts", "resolv.conf"])
def test_the_names_of_a_guest_are_files_of_its_own(host: Host, name: str) -> None:
    """A link the image has in their place is not followed."""
    outside = host.tmp / "outside"
    outside.write_text("as before")
    at_mount(host, lambda root: (root / "etc" / name).symlink_to(outside))
    deploy(host, unit())
    place = host.ctx.lxc_dir / "9700" / "rootfs" / "etc" / name
    assert outside.read_text() == "as before"
    assert place.is_file() and not place.is_symlink()


@pytest.mark.parametrize("name", ["hosts", "resolv.conf"])
def test_a_folder_in_the_place_of_such_a_file_is_refused(host: Host, name: str) -> None:
    def folder(root: Path) -> None:
        (root / "etc" / name).unlink(missing_ok=True)
        (root / "etc" / name).mkdir()

    at_mount(host, folder)
    with pytest.raises(g.Failed, match=f"/etc/{name} in the image is a folder"):
        deploy(host, unit())
    assert not host.members


def test_an_etc_that_is_a_link_is_refused(host: Host) -> None:
    outside = host.tmp / "outside"
    outside.mkdir()
    at_mount(host, lambda root: ((root / "etc").rmdir(), (root / "etc").symlink_to(outside)))
    with pytest.raises(g.Failed, match="/etc in the image is a link"):
        deploy(host, unit())
    assert not list(outside.iterdir()) and not host.members


def at_mount(host: Host, change: Callable[[Path], Any]) -> None:
    """`change` is made to the image's root when it is mounted."""
    run = host.run

    def mounting(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "mount"]:
            change(host.ctx.lxc_dir / argv[2] / "rootfs")
        return run(argv, **kw)

    host.ctx.run = mounting


# --- the ID range of a guest stays as long as somebody needs it ---------------------------


def ranges(host: Host) -> list[str]:
    return (host.ctx.etc / "subuid").read_text().split()


def allowed(host: Host, vmid: int) -> bool:
    base = (g.read_meta(host.ctx, vmid) or {})["base"]
    return all(
        f"root:{base}:{g.ID_RANGE}" in (host.ctx.etc / name).read_text().split()
        for name in ("subuid", "subgid")
    )


def test_a_failed_update_leaves_the_old_guest_its_range_and_secrets(host: Host):
    deploy(host, unit())
    real = host.run

    def run(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "start"] and argv[2] != "9700":
            raise g.Failed("startup failed")
        return real(argv, **kw)

    host.ctx.run = run
    with pytest.raises(g.Failed, match="startup failed"):
        deploy(host, unit())
    assert allowed(host, 9700)
    assert any(g.secret_dir(host.ctx, "app", "app-server").iterdir())


def other(**kw: Any) -> g.Unit:
    return unit(name="app-other", service="other", **kw)


def test_a_new_guest_never_gets_the_range_of_another(host: Host):
    """The number of a replaced guest is free again; its range went to the new one."""
    deploy(host, unit())
    deploy(host, unit())  # 9701 with the range that came with number 9700
    deploy(host, other())  # gets number 9700
    [first] = [m for m in g.all_meta(host.ctx) if m["unit"] == "app-server"]
    [second] = [m for m in g.all_meta(host.ctx) if m["unit"] == "app-other"]
    assert second["vmid"] == 9700 and second["base"] != first["base"]


def test_removing_one_of_two_that_share_a_range_leaves_the_other_its_range(host: Host):
    deploy(host, unit())
    deploy(host, other())
    [a, b] = sorted(g.all_meta(host.ctx), key=lambda m: m["vmid"])
    b = {**b, "base": a["base"]}  # as an earlier version left them
    g.meta_path(host.ctx, b["vmid"]).write_text(json.dumps(b))
    g.destroy_guest(host.ctx, a["vmid"], purge=True)
    assert allowed(host, b["vmid"])
    g.destroy_guest(host.ctx, b["vmid"], purge=True)
    assert not [x for x in ranges(host) if x == f"root:{a['base']}:{g.ID_RANGE}"]


def test_a_missing_range_is_given_back_to_every_guest_also_a_kept_one(host: Host):
    deploy(host, unit())
    deploy(host, other())
    g.destroy_guest(host.ctx, 9701, purge=False)
    for name in ("subuid", "subgid"):
        (host.ctx.etc / name).write_text("root:100000:65536\n")
    assert g.restore_ranges(host.ctx) == sorted(m["base"] for m in g.all_meta(host.ctx))
    assert allowed(host, 9700) and allowed(host, 9701)
    assert "root:100000:65536" in ranges(host)
    assert g.restore_ranges(host.ctx) == []


def secret_files(host: Host) -> dict[str, str]:
    root = g.secret_dir(host.ctx, "app", "app-server")
    return {str(p.relative_to(root)): p.read_text() for p in root.rglob("*") if p.is_file()}


def test_secret_files_that_are_gone_are_said_and_written_again(host: Host):
    deploy(host, unit())
    before = secret_files(host)
    shutil.rmtree(g.secret_dir(host.ctx, "app", "app-server"))
    [said] = g.handle(g.Request(action="state", workload="app"), host.ctx)["units"]
    assert said["secrets_missing"] is True
    asked = g.Request(action="secrets", workload="app", units=[unit()])
    assert g.handle(asked, host.ctx) == {"written": ["app-server"]}
    assert secret_files(host) == before and before
    [said] = g.handle(g.Request(action="state", workload="app"), host.ctx)["units"]
    assert said["secrets_missing"] is False
    assert g.handle(asked, host.ctx) == {"written": []}


def test_a_new_range_stays_clear_of_what_others_hold(host: Host):
    first = g.id_base(9700)
    (host.ctx.etc / "subuid").write_text(f"containers:{first}:1000\n")
    (host.ctx.conf(500)).write_text(f"lxc.idmap: u 0 {first + g.ID_RANGE} 65536\n")
    deploy(host, unit())
    assert (g.read_meta(host.ctx, 9700) or {})["base"] == first + 2 * g.ID_RANGE


def test_shared_ranges_of_an_earlier_version_are_told(host: Host):
    deploy(host, unit())
    deploy(host, other())
    assert g.probe(host.ctx)["shared_ranges"] == []
    [a, b] = g.all_meta(host.ctx)
    g.meta_path(host.ctx, b["vmid"]).write_text(json.dumps({**b, "base": a["base"]}))
    assert g.probe(host.ctx)["shared_ranges"] == [["app-other", "app-server"]]


def test_no_range_is_given_past_the_last_id(host: Host):
    (host.ctx.etc / "subuid").write_text(f"containers:{g.ID_BASE}:{2**32 - g.ID_BASE}\n")
    with pytest.raises(g.Refused, match="no free ID range"):
        deploy(host, unit())


# --- volumes behind a link of the image (#1054) ------------------------------------------


def archive_of(tmp_path: Path, *layers: list[tuple[str, str]], mode: str = "w:gz") -> Path:
    path = tmp_path / "image.tar"
    _archive(path, layers=[_layer(x, mode) for x in layers])
    return path


@pytest.mark.parametrize("mode", ["w", "w:gz"])
def test_the_links_of_an_image_are_read_layer_over_layer(tmp_path: Path, mode: str):
    archive = archive_of(
        tmp_path,
        [("var/run", "-> ../run"), ("a", "-> /b"), ("c/d", "-> e"), ("f/g", "-> h"),
         ("gone", "-> x"), ("i/j", "-> k")],
        [("./var/lock", "-> /run/lock"), ("a", "dir"), ("c/.wh.d", "file"),
         ("f/.wh..wh..opq", "file"), ("f/new", "-> n"), (".wh.gone", "file"), ("i", "file")],
        mode=mode,
    )  # fmt: skip
    assert g.image_links(archive) == {"var/run": "../run", "var/lock": "/run/lock", "f/new": "n"}


def test_an_image_that_is_too_big_to_look_through_is_not_judged(tmp_path: Path, monkeypatch):
    archive = archive_of(tmp_path, [(f"l{i}", "-> x") for i in range(5)])
    monkeypatch.setattr(g, "IMAGE_LINKS", 4)
    assert g.image_links(archive) is None
    monkeypatch.setattr(g, "IMAGE_LINKS", 100)
    monkeypatch.setattr(g, "IMAGE_ENTRIES", 4)
    assert g.image_links(archive) is None
    monkeypatch.setattr(g, "IMAGE_ENTRIES", 100)
    monkeypatch.setattr(g, "IMAGE_SECONDS", -1)
    assert g.image_links(archive) is None
    (tmp_path / "broken").write_bytes(b"not an archive")
    assert g.image_links(tmp_path / "broken") is None


@pytest.mark.parametrize(
    ("path", "leads"),
    [("/var/run/app", "run/app"), ("/out/app", "etc/app"), ("/loop/x", None), ("/data", "data")],
)
def test_a_path_of_an_image_never_leads_out_of_it(path: str, leads: str | None):
    links = {"var/run": "../run", "out": "../../../etc", "loop": "loop"}
    found = g.follow(path, links.get)
    assert found == leads if leads else found.startswith("loop")


def created(host: Host) -> list[str]:
    return next(c for c in host.calls if c[:2] == ["pct", "create"])


def linked_image(host: Host, links: dict[str, str], folders: tuple[str, ...]) -> None:
    host.layers = [_layer([(name, f"-> {to}") for name, to in links.items()], "w:gz")]
    image_with(host, links, folders)


def test_a_volume_behind_a_link_is_made_where_the_link_leads(host: Host):
    linked_image(host, {"var/run": "../run"}, ("run",))
    deploy(host, unit(volumes=[{"name": "data", "path": "/var/run/app", "backup": False}]))
    argv = created(host)
    assert argv[argv.index("--mp0") + 1].split(",")[1] == "mp=/run/app"


@pytest.mark.parametrize("other", ["/run/app", "/run/app/sub", "/run"])
def test_two_volumes_one_link_leads_together_are_refused(host: Host, other: str):
    linked_image(host, {"var/run": "../run"}, ("run",))
    volumes = [{"name": "a", "path": "/var/run/app"}, {"name": "b", "path": other}]
    with pytest.raises(g.Refused, match="cover"):
        deploy(host, unit(volumes=volumes))
    assert not any(c[:2] == ["pct", "create"] for c in host.calls)


def test_volumes_declared_inside_each_other_stay_as_they_are(host: Host):
    linked_image(host, {"var/run": "../run"}, ("run",))
    volumes = [{"name": "a", "path": "/data"}, {"name": "b", "path": "/data/sub"}]
    deploy(host, unit(volumes=volumes))
    assert "mp=/data/sub" in " ".join(created(host))


def test_a_volume_that_a_link_leads_to_the_root_is_refused(host: Host):
    linked_image(host, {"all": "/"}, ())
    with pytest.raises(g.Refused, match="root"):
        deploy(host, unit(volumes=[{"name": "a", "path": "/all"}]))


def test_a_volume_taken_over_is_not_covered_by_a_new_one(host: Host):
    kept_with_data(host)
    conf = host.ctx.conf(9700)
    conf.write_text(conf.read_text().replace("mp=/data", "mp=/run/app"))
    linked_image(host, {"var/run": "../run"}, ("run",))
    volumes = [{"name": "data", "path": "/var/run/app"}, {"name": "b", "path": "/run"}]
    with pytest.raises(g.Refused, match="cover"):
        deploy(host, unit(volumes=volumes))


def test_an_image_whose_links_cannot_be_read_is_used_as_before(host: Host):
    real = host.run

    def run(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "create"]:
            host.calls.append(argv)
            raise g.Failed("IO error: Permission denied")
        return real(argv, **kw)

    host.ctx.run = run
    with pytest.raises(g.Failed, match=r"Permission denied.*links.*/var/run/app"):
        deploy(host, unit(volumes=[{"name": "data", "path": "/var/run/app"}]))
    assert "mp=/var/run/app" in " ".join(created(host))


@pytest.mark.parametrize(
    "target",
    ["../run,mountoptions=noatime,x=y", "../run\nlxc.apparmor.profile: unconfined", "../r un",
     "/" + "a" * 300, "/proc/1", "/.opstend"],
)  # fmt: skip
def test_what_a_link_says_never_adds_to_the_settings_of_the_guest(host: Host, target: str):
    linked_image(host, {}, ())
    host.layers = [_layer([("var/run", f"-> {target}")], "w:gz")]
    with pytest.raises(g.Refused, match="cannot be used"):
        deploy(host, unit(volumes=[{"name": "data", "path": "/var/run/app"}]))
    assert not any(c[:2] == ["pct", "create"] for c in host.calls)


def one_big_file(tmp_path: Path) -> Path:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        info = tarfile.TarInfo("big")
        info.size = 8 << 20
        tar.addfile(info, io.BytesIO(bytes(info.size)))
    path = tmp_path / "big.tar"
    _archive(path, layers=[out.getvalue()])
    return path


def test_one_huge_packed_entry_does_not_get_past_the_limits(tmp_path: Path, monkeypatch):
    archive = one_big_file(tmp_path)
    assert g.image_links(archive) == {}
    monkeypatch.setattr(g, "IMAGE_BYTES", 1 << 20)
    assert g.image_links(archive) is None
    monkeypatch.setattr(g, "IMAGE_BYTES", 1 << 30)
    ticks = iter(range(10_000))
    monkeypatch.setattr(g.time, "monotonic", lambda: next(ticks))  # a second each look
    monkeypatch.setattr(g, "IMAGE_SECONDS", 20)
    assert g.image_links(archive) is None


def test_a_header_that_would_fill_the_memory_is_not_read(tmp_path: Path):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
        info = tarfile.TarInfo("x")
        info.pax_headers = {"comment": "a" * (2 << 20)}
        tar.addfile(info)
    path = tmp_path / "pax.tar"
    _archive(path, layers=[out.getvalue()])
    assert g.image_links(path) is None


@pytest.mark.skipif(sys.version_info < (3, 14), reason="zstd comes with Python 3.14")
def test_a_layer_packed_with_zstd_is_read(tmp_path: Path):
    assert g.image_links(archive_of(tmp_path, [("a", "-> b")], mode="w:zst")) == {"a": "b"}


def test_the_console_of_an_application_opens_in_its_container(host: Host):
    deploy(host, unit())
    shell = lxc_console.argv("app-server", None, host.ctx)
    assert shell is not None and shell[:2] == ["lxc-attach", "-n"]
    assert shell[-3:-1] == ["/bin/sh", "-c"] and "exec bash -l" in shell[-1]
    assert "TERM=xterm-256color" in shell
    one = lxc_console.argv("app-server", "id", host.ctx)
    assert one is not None and one[-3:] == ["/bin/sh", "-c", "id"]
    assert [x["event"] for x in lines(host)][-2:] == ["console", "command"]
    assert lxc_console.argv("somebody-else", None, host.ctx) is None, "that one is Podman's"


def test_no_console_in_a_container_that_does_not_run(host: Host):
    deploy(host, unit(), start=False)
    with pytest.raises(g.Refused, match="not running"):
        lxc_console.argv("app-server", None, host.ctx)


def test_an_image_without_a_shell_is_said_in_a_sentence(host: Host):
    deploy(host, unit())
    original = host.ctx.run

    def run(argv, **kw):
        if argv[0] == "lxc-attach" and argv[-1] == ":":
            return g.Out(127, "", 'Failed to exec "/bin/sh"')
        return original(argv, **kw)

    host.ctx.run = run
    found = lxc_console.argv("app-server", None, host.ctx)
    assert found is not None and found[0] == "/bin/sh" and "lxc-attach" not in found
    assert found[-2:] == [lxc_console.NO_SHELL_TEXT, str(lxc_console.NO_SHELL)]
    out = subprocess.run(found, capture_output=True, text=True, check=False)
    assert out.returncode == 113 and "has no shell" in out.stderr


# --- images in Docker's format, and containers that cannot be made anew (#1076) --------------------


def _meta(host: Host, vmid: int) -> dict[str, Any]:
    return dict(json.loads(g.meta_path(host.ctx, vmid).read_text()))


def test_an_image_in_dockers_format_is_remembered_as_the_registry_knows_it(host: Host):
    host.docker = True
    out = deploy(host, unit())
    assert out["units"]["app-server"]["pin"] == DOCKER_PIN != host.archive_manifest
    # Converted here, from what was checked against the registry's digest.
    copies = [c for c in host.calls if c[:2] == ["skopeo", "copy"]]
    assert copies[0][-1].startswith("dir:") and copies[0][-2].endswith("@" + DOCKER_PLATFORM)
    assert copies[1][-2].startswith("dir:") and copies[1][-1].startswith("oci-archive:")
    again = deploy(host, unit(digest=DOCKER_PIN))
    assert again["units"]["app-server"]["pin"] == DOCKER_PIN


def _as_an_earlier_version_left_it(host: Host, vmid: int) -> str:
    converted = host.archive_manifest
    meta = {**_meta(host, vmid), "pin": converted, "manifest": converted}
    g.meta_path(host.ctx, vmid).write_text(json.dumps(meta))
    return converted


def test_a_converted_digest_is_taken_only_where_the_image_is_proven(host: Host):
    host.docker = True
    deploy(host, unit())
    converted = _as_an_earlier_version_left_it(host, 9700)
    out = deploy(host, unit(digest=converted))
    assert out["units"]["app-server"]["pin"] == DOCKER_PIN
    # Another image under the name now: said, and what runs stays.
    host.archive_manifest = "sha256:" + "ef" * 32
    before = set(host.members)
    with pytest.raises(g.Failed, match="cannot find the image"):
        deploy(host, unit(digest=converted))
    assert host.members == before


def test_remembered_digests_are_corrected_without_making_anything(host: Host):
    host.docker = True
    deploy(host, unit())
    converted = _as_an_earlier_version_left_it(host, 9700)
    out = g.handle(g.Request(action="heal", workload="app"), host.ctx)
    found = {"server": {"old": converted, "new": DOCKER_PIN}}
    assert out == {"pins": found, "lost": [], "later": []}
    assert _meta(host, 9700)["pin"] == DOCKER_PIN
    # Said again: where the answer could not be kept, it is not lost.
    assert g.handle(g.Request(action="heal", workload="app"), host.ctx) == out
    meta = {**_meta(host, 9700), "pin": converted, "manifest": converted, "pin_checked": False}
    del meta["converted"]
    g.meta_path(host.ctx, 9700).write_text(json.dumps(meta))
    host.archive_manifest = "sha256:" + "ef" * 32
    out = g.handle(g.Request(action="heal", workload="app"), host.ctx)
    assert out == {"pins": {}, "lost": ["server"], "later": []}
    assert _meta(host, 9700)["pin"] == converted


def _taken_away(host: Host, made: g.Unit) -> None:
    g.handle(g.Request(action="remember", workload="app", units=[made]), host.ctx)
    g.handle(g.Request(action="destroy", workload="app"), host.ctx)


def test_the_container_before_is_taken_into_use_where_none_can_be_made(host: Host):
    deploy(host, unit())
    _taken_away(host, unit())
    assert 9700 not in host.running
    host.registry_down = True
    # Something else than before is not what was there: it fails.
    with pytest.raises(g.Failed):
        deploy(host, unit(memory_mb=1024))
    assert 9700 not in host.running
    out = deploy(host, unit())
    assert out["units"]["app-server"]["vmid"] == 9700
    assert 9700 in host.running and host.members == {9700}
    assert not _meta(host, 9700).get("replaced")


def test_images_fetched_ahead_need_no_registry_when_the_container_is_made(host: Host):
    out = deploy(host, unit())
    pin = out["units"]["app-server"]["pin"]
    fetched = g.handle(
        g.Request(action="fetch", workload="app", units=[unit(digest=pin)]), host.ctx
    )
    assert fetched == {"fetched": ["app-server"]}
    host.registry_down = True
    again = deploy(host, unit(digest=pin))
    assert again["units"]["app-server"]["pin"] == pin
    assert not list((host.tmp / "vz" / "template" / "cache").iterdir())


def test_a_first_installation_fetches_nothing_ahead(host: Host):
    out = g.handle(g.Request(action="fetch", workload="app", units=[unit()]), host.ctx)
    assert out == {"fetched": []} and not any(c[0] == "skopeo" for c in host.calls)


def test_a_registry_that_is_away_is_said_in_one_sentence(host: Host):
    err = (
        'time="2026-01-01T00:00:00Z" level=fatal msg="Error parsing image name '
        '\\"docker://x\\": pinging container registry r.example: Get \\"https://r.example/v2/\\": '
        'dial tcp 192.0.2.1:443: connect: connection refused"'
    )
    host.ctx.run = lambda *_a, **_k: g.Out(1, "", err)
    with pytest.raises(g.Failed) as said:
        g.registry_image(host.ctx, "docker://docker.io/traefik/whoami:v1")
    text = str(said.value)
    assert text.startswith("the image docker.io/traefik/whoami:v1 could not be loaded")
    assert text.endswith("connection refused") and "level=" not in text and len(text) < 300


def _lock_is_free(host: Host) -> bool:
    path = host.ctx.lock_file or (host.ctx.state / "lock")
    with path.open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        fcntl.flock(f, fcntl.LOCK_UN)
    return True


def test_nothing_waits_while_a_digest_is_looked_up(host: Host, monkeypatch: pytest.MonkeyPatch):
    host.docker = True
    monkeypatch.setattr(g, "_free", lambda _folder: 1 << 50)
    deploy(host, unit())
    converted = _as_an_earlier_version_left_it(host, 9700)
    free: list[bool] = []
    run = host.run

    def during(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["skopeo", "copy"]:
            free.append(_lock_is_free(host))
            # The entry changes while the image is downloaded: it is left as it is then.
            if len(free) == 2:
                meta = {**_meta(host, 9700), "last_check": "now"}
                g.meta_path(host.ctx, 9700).write_text(json.dumps(meta))
        return run(argv, **kw)

    host.ctx.run = during
    out = g.handle(g.Request(action="heal", workload="app"), host.ctx)
    assert free == [True, True]
    assert out == {"pins": {}, "lost": [], "later": ["server"]}
    assert _meta(host, 9700)["pin"] == converted and _meta(host, 9700)["last_check"] == "now"


def test_an_image_that_does_not_fit_is_not_downloaded(host: Host, monkeypatch: pytest.MonkeyPatch):
    host.docker = True
    # Room for the image once; Docker's format is kept twice on the way.
    monkeypatch.setattr(g, "_free", lambda _folder: 8 << 30)
    with pytest.raises(g.Failed, match="not enough room"):
        deploy(host, unit())
    assert not any(c[:2] == ["skopeo", "copy"] for c in host.calls)
    monkeypatch.setattr(g, "_free", lambda _folder: 1 << 50)
    deploy(host, unit())
    converted = _as_an_earlier_version_left_it(host, 9700)
    monkeypatch.setattr(g, "_free", lambda _folder: 8 << 30)
    out = g.handle(g.Request(action="heal", workload="app"), host.ctx)
    assert out == {"pins": {}, "lost": [], "later": ["server"]}
    assert _meta(host, 9700)["pin"] == converted and not _meta(host, 9700).get("pin_checked")


def test_working_folders_left_behind_go_and_one_in_use_stays(host: Host):
    cache = host.tmp / "vz" / "template" / "cache"
    old = [cache / "opstend-dir-a", cache / "opstend-heal-b"]
    for folder in old:
        folder.mkdir()
        (folder / "blob").write_text("x")
    with g._scratch(cache, "opstend-heal-") as running:
        for folder in (*old, running):
            os.utime(folder, (0, 0))
        g._clear_scratch(cache)
        assert running.exists() and not any(f.exists() for f in old)


def _asked_proxmox(host: Host) -> bool:
    return any(c[:2] == ["pvesh", "get"] for c in host.calls)


def _listed(host: Host, line: str) -> set[int]:
    (host.tmp / "pve" / "user.cfg").write_text(f"user:root@pam:1:0::::::\n{line}\n")
    host.calls.clear()
    return g.pool_members(host.ctx)


def test_the_pool_is_read_from_its_file_where_that_names_every_guest(host: Host):
    deploy(host, unit())
    assert _listed(host, "pool:opstend:Guests made by OpsTend:9700:::") == {9700}
    assert not _asked_proxmox(host)


@pytest.mark.parametrize(
    "line",
    [
        "pool:opstend:Guests made by OpsTend::::",  # the guest is not named: not believed
        "pool:opstend:Guests made by OpsTend:9700,x:::",
        "pool:opstend:a:comment:9700:::",
        "pool:opstend:two:9700::\npool:opstend:of them:9700::",
        "pool:other:Guests:9700::",
        "",
    ],
)
def test_that_a_guest_is_not_in_the_pool_is_only_believed_from_proxmox(host: Host, line: str):
    deploy(host, unit())
    assert _listed(host, line) == {9700}
    assert _asked_proxmox(host)


@pytest.mark.parametrize(
    ("said", "conf", "status", "asked"),
    [
        (g.Out(0, "RUNNING\n"), True, "running", False),
        (g.Out(0, "STOPPED\n"), True, "stopped", False),
        (g.Out(0, "STOPPED\n"), False, "unknown", True),  # no container of this server
        (g.Out(0, "FROZEN\n"), True, "running", True),
        (g.Out(1, "9700 doesn't exist\n"), True, "running", True),
        (g.Out(0, ""), True, "running", True),
    ],
)
def test_a_guest_counts_as_stopped_only_on_a_clear_answer(
    host: Host, said: g.Out, conf: bool, status: str, asked: bool
):
    if conf:
        (host.tmp / "pve" / "lxc" / "9700.conf").write_text("arch: amd64\n")
    calls: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> g.Out:
        calls.append(argv)
        if argv[0] == "lxc-info":
            return said
        return g.Out(0, "status: running\n") if conf else g.Out(2, "")

    host.ctx.run = run
    assert g.status_of(host.ctx, 9700) == status
    assert any(c[0] == "pct" for c in calls) is asked


def test_stopping_says_which_guests_are_off(host: Host):
    deploy(host, unit())
    done = g.handle(g.Request(action="power", verb="stop", names=["app-server"]), host.ctx)
    assert done["down"] == ["app-server"] and not host.running
    started = g.handle(g.Request(action="power", verb="start", names=["app-server"]), host.ctx)
    assert "down" not in started


# --- panels ----------------------------------------------------------------------------------------------


def panel_request(**kw: Any) -> g.Request:
    base: dict[str, Any] = {
        "action": "exec", "mode": "panel", "names": ["app-server"],
        "argv": ["advisories", "status"], "timeout": 60,
    }  # fmt: skip
    return g.Request.model_validate({**base, **kw})


def test_a_panel_command_gets_its_values_on_standard_input_only(host: Host):
    deploy(host, unit())
    asked: list[tuple] = []

    def panel(argv: list[str], stdin: bytes | None, timeout: float, mark: str) -> g.Out:
        asked.append((argv, stdin, timeout, mark))
        return g.Out(0, "{}", "")

    host.ctx.panel = panel
    typed = base64.b64encode(b'{"password": "typed-by-a-person"}').decode()
    req = panel_request(stdin=typed, env={"OPSTEND_PREVIEW": "1"})
    assert g.handle(req, host.ctx) == {"code": 0, "stdout": "{}", "stderr": ""}
    [(argv, stdin, timeout, mark)] = asked
    assert stdin == b'{"password": "typed-by-a-person"}' and timeout == 60
    assert argv[:2] == ["lxc-attach", "-n"] and "--clear-env" in argv
    assert argv[-3:] == ["--", "advisories", "status"]
    assert "OPSTEND_PREVIEW=1" in argv and mark in argv and mark.startswith("OPSTEND_PANEL=")
    assert not any("typed-by-a-person" in x for x in argv)
    assert "typed-by-a-person" not in host.ctx.audit.read_text()


def test_a_panel_command_is_one_of_the_adapter(host: Host):
    deploy(host, unit(allowed=["advisories"]))
    with pytest.raises(g.Refused, match="not a program of the adapter"):
        g.handle(panel_request(argv=["other-tool"]), host.ctx)


def test_a_panel_command_takes_no_variable_but_the_preview(host: Host):
    with pytest.raises(ValueError, match="OPSTEND_PREVIEW"):
        panel_request(env={"PASSWORD": "x"})


def test_a_panel_command_that_takes_too_long_is_said_so(host: Host):
    deploy(host, unit())
    host.ctx.panel = lambda *_: g.Out(-9, "", "", timed_out=True)
    assert g.handle(panel_request(), host.ctx)["timed_out"] is True


def test_the_host_says_that_it_runs_panels(host: Host):
    assert "panel" in g.handle(g.Request(action="probe"), host.ctx)["features"]


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


# The command and a child of its own that has left its process group, as a daemon would.
SPAWNS = (
    "import subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
    " start_new_session=True)\n"
    "print(child.pid, flush=True)\n"
    "time.sleep(60)\n"
)


def test_a_panel_command_is_ended_with_its_children():
    mark = f"OPSTEND_PANEL={uuid.uuid4().hex}"
    argv = ["env", mark, sys.executable, "-c", SPAWNS]
    started = time.monotonic()
    out = g._run_panel(argv, None, 2, mark)
    assert out.timed_out and time.monotonic() - started < 20
    child = int(out.out.split()[0])
    for _ in range(100):
        if not alive(child):
            break
        time.sleep(0.05)
    assert not alive(child)


def test_a_panel_command_is_heard_only_up_to_the_limit():
    argv = [sys.executable, "-c", "import sys\nwhile True: sys.stdout.write('x' * 65536)"]
    out = g._run_panel(argv, None, 30, "OPSTEND_PANEL=none")
    assert len(out.out) == g.PANEL_MAX_OUTPUT and not out.timed_out


def test_a_panel_command_reads_its_input():
    argv = [sys.executable, "-c", "import sys; print(sys.stdin.read()); sys.exit(3)"]
    out = g._run_panel(argv, b"given", 30, "OPSTEND_PANEL=none")
    assert (out.code, out.out, out.timed_out) == (3, "given\n", False)


@pytest.mark.parametrize("mode", ["oneoff", "dump", "check"])
def test_a_command_that_takes_too_long_is_ended_in_its_container(host: Host, mode: str):
    deploy(host, unit(check=["advisories", "status"]))
    children: list[int] = []

    def command(argv: list[str], stdin: bytes | None, timeout: float, mark: str) -> g.Out:
        assert argv[:2] == ["lxc-attach", "-n"] and mark in argv
        out = g._run_command(["env", mark, sys.executable, "-c", SPAWNS], None, 2, mark)
        children.append(int(out.out.split()[0]))
        return out

    host.ctx.command = command
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        g.handle(panel_request(mode=mode, argv=["advisories", "status"]), host.ctx)
    assert "OPSTEND_COMMAND" not in str(raised.value)
    [child] = children
    for _ in range(100):
        if not alive(child):
            break
        time.sleep(0.05)
    assert not alive(child)


def test_a_command_that_prints_much_is_not_ended_for_it():
    most = 4 * g.EXEC_MAX_OUTPUT
    code = f"import sys\nsys.stdout.write('x' * {most + 100_000})\nsys.exit(3)"
    out = g._run_command([sys.executable, "-c", code], None, 60, "OPSTEND_COMMAND=none")
    assert (out.code, len(out.out), out.timed_out) == (3, most, False)


def test_a_container_that_ends_right_after_its_start_says_what_it_wrote_last(host: Host):
    run = host.run
    log = (
        "ERROR    lxccontainer - ../src/lxc/lxccontainer.c:wait_on_daemonized_start:870 - "
        "lxc-info: 9700: Failed to receive response\n"
    )

    def failing(argv: list[str], **kw: Any) -> g.Out:
        if argv[:2] == ["pct", "start"]:
            host.ctx.log(9700).parent.mkdir(parents=True, exist_ok=True)
            host.ctx.log(9700).write_text("loading\nFATAL: config file is missing\n")
            return g.Out(1, "", log)
        return run(argv, **kw)

    host.ctx.run = failing
    with pytest.raises(g.Failed) as why:
        deploy(host, unit())
    said = str(why.value)[-300:]
    assert "ended right after its start" in said and "config file is missing" in said
    from opstend.workloads.backends import proxmox_lxc

    text = proxmox_lxc.readable(said)
    assert text.startswith("The application ended right after its start.")
    assert "config file is missing" in text and "Failed to receive response" in text
    assert proxmox_lxc.readable("pct start 9700: no such thing") == "pct start 9700: no such thing"


def test_the_id_ranges_of_others_stay_as_they_are(host: Host) -> None:
    before = "# a\x0bnote\u2028here\r\nnobody:1:2\n".encode() + b"#\xff\nlast:3:4"
    entry = f"root:{g.id_base(9700)}:65536"
    for name in ("subuid", "subgid"):
        (host.ctx.etc / name).write_bytes(before)
    g.add_subid(host.ctx, g.id_base(9700))
    g.add_subid(host.ctx, g.id_base(9700))
    assert (host.ctx.etc / "subuid").read_bytes() == before + f"\n{entry}\n".encode()
    g.drop_subid(host.ctx, g.id_base(9700))
    assert (host.ctx.etc / "subgid").read_bytes() == before + b"\n"


def test_a_range_counts_only_as_a_line_of_its_own(host: Host) -> None:
    deploy(host, unit())
    entry = f"root:{g.id_base(9700)}:65536"
    (host.ctx.etc / "subuid").write_text(f"# not\x0b{entry}\x0bhere\n")
    assert g.restore_ranges(host.ctx) == [g.id_base(9700)]
    assert (host.ctx.etc / "subuid").read_text().split("\n")[-2] == entry


@pytest.mark.parametrize(
    "ended, killed, said",
    [
        ("1000.9", "1000.1", True),
        ("1000.9", "", False),
        ("1000.9", "800.0", False),  # in a run before
        ("1000.9", "1500.0", False),  # another guest with this number
        ("800.0", "", None),  # the end of the run before
        ("", "1000.1", None),  # the journal does not reach so far
    ],
)
def test_a_guest_that_ran_out_of_memory_says_so(
    host: Host, ended: str, killed: str, said: bool | None
) -> None:
    deploy(host, unit())
    asked = _journal(host, "900.0", ended, killed)
    assert _memory(host) is None  # it runs
    assert not asked
    host.running.clear()
    assert _memory(host) is said


def _journal(host: Host, started: str, ended: str, killed: str) -> list[list[str]]:
    """A journal that says this of guest 9700, which began its last run at 900; the
    questions it got."""
    run = host.run
    asked: list[list[str]] = []
    _starts(host, 899)

    def journal(argv: list[str], **kw: Any) -> g.Out:
        if argv[0] != "journalctl":
            return run(argv, **kw)
        asked.append(argv)
        if "UNIT=pve-container@9700.service" in argv:
            assert "UNIT=pve-container-debug@9700.service" in argv
            found = started if "Started" in argv[-1] else ended
        else:
            assert "/lxc/9700[,/]" in argv[-1]
            since, till = (
                next(float(a.split("@")[1]) for a in argv if a.startswith(f"--{word}=@"))
                for word in ("since", "until")
            )
            found = killed if killed and since <= float(killed) <= till else ""
        return g.Out(0, f"{found} host kernel: x\n") if found else g.Out(1)

    host.ctx.run = journal
    return asked


def _starts(host: Host, at: float) -> None:
    """Proxmox writes the guest's LXC configuration when it starts it."""
    config = host.ctx.lxc_dir / "9700" / "config"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("")
    os.utime(config, (at, at))


def _memory(host: Host) -> Any:
    request = g.Request(action="state", names=["app-server"])
    return g.handle(request, host.ctx)["units"][0]["out_of_memory"]


@pytest.mark.parametrize("killed, said", [("1000.1", True), ("", False)])
def test_the_journal_is_asked_once_for_each_run_of_a_guest(
    host: Host, killed: str, said: bool
) -> None:
    deploy(host, unit())
    asked = _journal(host, "900.0", "1000.9", killed)
    host.running.clear()
    assert [_memory(host) for _ in range(3)] == [said] * 3
    assert len(asked) == 3
    # It ran again: another run, another answer.
    asked = _journal(host, "2000.0", "2100.0", "")
    _starts(host, 1999)
    assert [_memory(host), _memory(host)] == [False, False]
    assert len(asked) == 3


def test_an_end_the_journal_says_a_moment_later_is_known_then(host: Host) -> None:
    deploy(host, unit())
    host.running.clear()
    _journal(host, "900.0", "800.0", "")  # stopped just now: no end of this run yet
    assert _memory(host) is None
    _journal(host, "900.0", "1000.9", "1000.1")
    assert _memory(host) is True


def test_a_run_whose_end_the_journal_never_says_is_seldom_asked_for(host: Host) -> None:
    deploy(host, unit())
    host.running.clear()
    clock = [host.ctx.now()]
    host.ctx.now = lambda: clock[0]
    asked = _journal(host, "900.0", "", "")  # the server went down with it
    for passed in (0, 1, g.JOURNAL_SOON, 1, 1):
        clock[0] += passed
        assert _memory(host) is None
    assert len(asked) == 3 * 2  # what began it, and what ended it
    clock[0] += g.JOURNAL_AGAIN
    assert _memory(host) is None and len(asked) == 4 * 2


def test_an_answer_about_the_run_before_is_not_kept_while_a_guest_starts(host: Host) -> None:
    deploy(host, unit())
    host.running.clear()
    asked = _journal(host, "900.0", "1000.9", "1000.1")
    _starts(host, host.ctx.now() - 1)
    assert [_memory(host), _memory(host)] == [True, True]
    assert len(asked) == 6
    assert not g.ended_path(host.ctx, 9700).exists()


def test_a_slow_journal_does_not_hold_up_the_state(host: Host) -> None:
    deploy(host, unit(), unit(name="app-db", service="db"))
    host.running.clear()
    for vmid in ("9700", "9701"):
        (host.ctx.lxc_dir / vmid).mkdir(parents=True, exist_ok=True)
        (host.ctx.lxc_dir / vmid / "config").write_text("")
        os.utime(host.ctx.lxc_dir / vmid / "config", (899, 899))
    run, clock, waits = host.run, [host.ctx.now()], []

    def slow(argv: list[str], **kw: Any) -> g.Out:
        if argv[0] != "journalctl":
            return run(argv, **kw)
        waits.append(kw["timeout"])
        clock[0] += kw["timeout"]
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    host.ctx.run, host.ctx.now = slow, lambda: clock[0]
    request = g.Request(action="state")

    def units() -> list[tuple[str, Any]]:
        return [(u["status"], u["out_of_memory"]) for u in g.handle(request, host.ctx)["units"]]

    not_known = [("stopped", None)] * 2
    assert units() == not_known
    assert waits == [g.JOURNAL_WAIT]  # for all guests together
    assert units() == not_known
    assert len(waits) == 2  # the other one had its turn
    assert units() == not_known
    assert len(waits) == 2  # and neither is asked again for a while


def test_the_note_of_how_a_guest_ended_goes_with_it(host: Host) -> None:
    deploy(host, unit())
    _journal(host, "900.0", "1000.9", "1000.1")
    host.running.clear()
    assert _memory(host) is True
    assert g.ended_path(host.ctx, 9700).stat().st_mode & 0o777 == 0o600
    g.destroy_guest(host.ctx, 9700, purge=True)
    assert not g.ended_path(host.ctx, 9700).exists()
