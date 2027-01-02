"""FreeIPA in the Directory's own VM (run as root there: `opstend directory-serve`).

Part 8b of docs/design-directory-vm.md. Input is JSON on stdin, `action` one of:

- `install`: prepare Podman, run the Directory project's pinned FreeIPA image as the
  systemd container `directory-ipa` in the VM's own network (the VM serves nothing
  else), install the realm on its first start, then switch to the steady unit and drop
  the install options. Prints the CA certificate. Run again, it only checks and starts
  what is there: an installed realm is never installed again.
- `status`: whether the container runs and is healthy, and the CA certificate.
- `backup`: `ipa-backup --data --online` in the running container (no outage), moved
  into the volume `opstend-directory-realm-backup`, which OpsTend then copies like an
  application's volume into its backups (part 8c). The volume holds the newest backup
  only, always as `ipa-data/`, so that each copy adds only what changed.

The administrator and Directory Manager passwords arrive on stdin and go into a Podman
secret mounted where the image's installer reads its options; that secret is removed
once the realm is installed. Neither password is written anywhere else, nor printed:
text this command returns is scrubbed of both.

Only the Directory's ports are open, and only to the networks given (`clients`); a
container in a user namespace needs `ip_unprivileged_port_start` at 53 to bind them in
the VM's network.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

# FreeIPA's own multi-architecture image (almalinux-9-4.13.4), from the Directory project's
# unchanged copy: quay.io removes a digest once its tag is rebuilt.
IMAGE = (
    "ghcr.io/grethel-labs/directory-freeipa"
    "@sha256:236fb7ba40302fd6f4a530f14c97e83e898eb301b7cf72d76fa0cad51e51e4e9"
)
NAME = "directory-ipa"
UNIT = f"{NAME}.service"
VOLUME = f"{NAME}-data"
SECRET = f"{NAME}-bootstrap"
QUADLET = Path(f"/etc/containers/systemd/{NAME}.container")
FIREWALL = Path(f"/etc/opstend/{NAME}.nft")
SYSCTL = Path("/etc/sysctl.d/90-opstend-directory.conf")
INSTALLED = Path(f"/etc/opstend/{NAME}.installed")
# The backups' volume: OpsTend keeps them as those of the application `directory-realm`.
BACKUP_VOLUME = "opstend-directory-realm-backup"
# The running image, saved for the copy of the whole state: a registry removes old ones.
IMAGE_VOLUME = "opstend-directory-image"
LOADED = "localhost/opstend-directory:restored"  # keeps a loaded image from being pruned
IMAGE_ID = re.compile(r"^[0-9a-f]{64}$")
# A transient timer of systemd that starts the Directory again, should nobody else do it
# after `stop`: it outlives the agent and the controller.
WAKE = "opstend-directory-wake"
WAKE_AFTER = "30min"
BACKUP_NAME = re.compile(r"^ipa-data-\d{4}(?:-\d{2}){5}$")
BACKED_UP = re.compile(r"Backed up to /var/lib/ipa/backup/(\S+)")
TCP = "53, 80, 88, 389, 443, 464, 636"
UDP = "53, 88, 464"
HEALTHY_WITHIN_S = 1800
# What FreeIPA listens on in the VM, its certificate authority (8005-8443) included. The
# container has the host network, so nothing else there may hold one of them.
FREEIPA_PORTS = frozenset({53, 80, 88, 389, 443, 464, 636, 749, 8005, 8009, 8080, 8443})
INSTALL_LOG = "var/log/ipaserver-install.log"
HOSTS = Path("/etc/hosts")
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
# A restore runs the image its copy was made with, and only a pinned one of FreeIPA's:
# from the Directory project's copy, or from quay.io, where earlier copies got it.
PINNED = re.compile(
    r"^(?:quay\.io/freeipa/freeipa-server|ghcr\.io/grethel-labs/directory-freeipa)"
    r"(?::[\w.-]+)?@sha256:[0-9a-f]{64}$"
)
FQDN = re.compile(rf"^{LABEL}(?:\.{LABEL})+$")
PASSWORD = re.compile(r"^[a-zA-Z0-9_+-]{24,128}$")

Run = Callable[..., subprocess.CompletedProcess[str]]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "install", "status", "backup", "ids", "stop", "resume",
        "save-image", "prepare-restore", "load-image", "start-restored", "restore-data",
    ]  # fmt: skip
    image: str = ""
    image_id: str = ""
    fqdn: str = Field(default="", max_length=253)
    address: str = ""
    forwarders: list[str] = Field(default_factory=list, max_length=3)
    clients: list[str] = Field(default_factory=list, max_length=64)
    admin_password: SecretStr = SecretStr("")
    manager_password: SecretStr = SecretStr("")

    @field_validator("fqdn")
    @classmethod
    def _fqdn(cls, v: str) -> str:
        v = v.lower().rstrip(".")
        if v and (not FQDN.fullmatch(v) or v.count(".") < 2):
            raise ValueError("not a host name inside a domain")
        return v

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        if v and not ipaddress.IPv4Address(v).is_private:
            raise ValueError("not a private address")
        return str(ipaddress.IPv4Address(v)) if v else v

    @field_validator("forwarders")
    @classmethod
    def _forwarders(cls, v: list[str]) -> list[str]:
        return [str(ipaddress.IPv4Address(s)) for s in v]

    @field_validator("clients")
    @classmethod
    def _clients(cls, v: list[str]) -> list[str]:
        out = []
        for s in v:
            net = ipaddress.IPv4Network(s, strict=False)
            if not net.is_private or net.prefixlen < 8:
                raise ValueError("clients are private networks")
            out.append(str(net))
        return sorted(set(out))

    def checked(self) -> Request:
        if self.action in ("load-image", "start-restored") and not IMAGE_ID.fullmatch(
            self.image_id
        ):
            raise ValueError("a restore needs the id of the image its copy holds")
        if self.action in ("prepare-restore", "load-image", "start-restored"):
            if not (self.fqdn and self.address and self.forwarders and self.clients):
                raise ValueError("a restore needs fqdn, address, forwarders and clients")
            if not PINNED.fullmatch(self.image):
                raise ValueError("the image is not a pinned one of FreeIPA")
        if self.action == "restore-data" and not PASSWORD.fullmatch(
            self.manager_password.get_secret_value()
        ):
            raise ValueError("restoring the data needs the Directory Manager's password")
        if self.action == "install":
            if not (self.fqdn and self.address and self.forwarders and self.clients):
                raise ValueError("install needs fqdn, address, forwarders and clients")
            admin = self.admin_password.get_secret_value()
            manager = self.manager_password.get_secret_value()
            if INSTALLED.exists() and not (admin or manager):
                return self  # an installed realm needs no passwords
            if admin == manager or not (PASSWORD.fullmatch(admin) and PASSWORD.fullmatch(manager)):
                raise ValueError("two different passwords of 24-128 letters, digits, _+-")
        return self

    @property
    def domain(self) -> str:
        return self.fqdn.split(".", 1)[1]

    @property
    def realm(self) -> str:
        return self.domain.upper()

    def scrub(self, text: str) -> str:
        for secret in (self.admin_password, self.manager_password):
            if value := secret.get_secret_value():
                text = text.replace(value, "***")
        return text


def reverse_zone(address: str) -> str:
    """The /24 around the address, as FreeIPA names it."""
    octets = address.split(".")[:3]
    return ".".join(reversed(octets)) + ".in-addr.arpa."


def install_options(req: Request) -> str:
    """What the image's installer reads from /data/ipa-server-install-options, one per line
    (the Directory project's options)."""
    options = [
        "--unattended",
        "--no-ntp",
        "--setup-dns",
        f"--realm={req.realm}",
        f"--domain={req.domain}",
        f"--ip-address={req.address}",
        f"--reverse-zone={reverse_zone(req.address)}",
        "--forward-policy=only",
        *[f"--forwarder={ip}" for ip in req.forwarders],
        f"--admin-password={req.admin_password.get_secret_value()}",
        f"--ds-password={req.manager_password.get_secret_value()}",
    ]
    return "\n".join(options) + "\n"


def quadlet(req: Request, bootstrap: bool, image: str = IMAGE, own_hosts: bool = True) -> str:
    lines = [
        "[Unit]",
        "Description=The Directory (FreeIPA), run by OpsTend",
        "Wants=network-online.target",
        "After=network-online.target",
        "",
        "[Container]",
        f"Image={image}",
        f"ContainerName={NAME}",
        f"HostName={req.fqdn}",
        "Network=host",
        # The name must resolve to this address only: by itself it would also resolve to
        # the link-local IPv6 address, which ipa-server-install refuses.
        f"AddHost={req.fqdn}:{req.address}",
        "ReadOnly=true",
        f"Volume={VOLUME}:/data:Z",
        "Environment=IPA_SERVER_IP=no-update",
        # Not the VM's hosts file: its own lines for this name would come along.
        "PodmanArgs=--systemd=always --userns=auto:size=65536 --pids-limit=2048"
        + (" --hosts-file=none" if own_hosts else ""),
        "HealthCmd=ipactl status",
        "HealthInterval=30s",
        "HealthTimeout=15s",
        "HealthStartPeriod=10m",
    ]
    if bootstrap:
        lines.append(f"Secret={SECRET},target=/data/ipa-server-install-options,mode=0400")
    pre = [f"ExecStartPre=/usr/sbin/nft -f {FIREWALL}"]
    if not bootstrap:
        pre.append(f"ExecStartPre=/usr/bin/podman volume exists {VOLUME}")
    lines += [
        "",
        "[Service]",
        *pre,
        "TimeoutStartSec=1800",
        f"Restart={'no' if bootstrap else 'on-failure'}",
        "RestartSec=10",
        "",
        "[Install]",
        "WantedBy=multi-user.target",
    ]
    return "\n".join(lines) + "\n"


def firewall(req: Request) -> str:
    """Only the Directory's ports, and only from the fleet's networks."""
    clients = ", ".join(req.clients)
    return f"""destroy table inet opstend_directory

table inet opstend_directory {{
  chain input {{
    type filter hook input priority -10; policy accept;
    ip saddr {{ {clients} }} tcp dport {{ {TCP} }} accept
    ip saddr {{ {clients} }} udp dport {{ {UDP} }} accept
    iifname "lo" accept
    tcp dport {{ {TCP} }} drop
    udp dport {{ {UDP} }} drop
  }}
}}
"""


def _run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=kw.pop("timeout", 600), **kw
    )


def _write(path: Path, text: str) -> bool:
    """Write when it differs; True when it changed."""
    if path.is_file() and path.read_text() == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.part")
    part.write_text(text)
    part.chmod(0o600)  # only root reads them: systemd, sysctl, nft
    part.replace(path)
    return True


def healthy(run: Run) -> bool:
    return run(["podman", "healthcheck", "run", NAME]).returncode == 0


def _state(run: Run) -> str:
    return run(["systemctl", "is-active", UNIT]).stdout.strip()


def wait_healthy(
    run: Run, sleep: Callable[[float], None], within: float, req: Request | None = None
) -> None:
    """With `req`, a failure names what FreeIPA's installer said, not what the journal
    ends with (mostly Podman clearing up)."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if healthy(run):
            return
        if _state(run) in ("failed", "inactive"):
            break
        sleep(15)
    if req is not None and (said := installer_said(req, run)):
        raise RuntimeError(f"the Directory did not become healthy: {said}")
    tail = run(["journalctl", "-u", UNIT, "-n", "8", "--no-pager", "-o", "cat"]).stdout
    raise RuntimeError(f"the Directory did not become healthy: {' '.join(tail.split())[-400:]}")


def ca_pem(run: Run) -> str:
    out = run(["podman", "exec", NAME, "cat", "/etc/ipa/ca.crt"])
    if out.returncode != 0 or "BEGIN CERTIFICATE" not in out.stdout:
        raise RuntimeError("the Directory's CA certificate could not be read")
    return out.stdout


def check_ports(req: Request, run: Run) -> None:
    """Say which of FreeIPA's ports is taken, and by what, before anything is installed:
    the installer only gives up minutes later, and the VM is removed with its log."""
    for line in run(["ss", "-Hltnp"], check=True).stdout.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        address, _, port = fields[3].rpartition(":")
        if not port.isdigit() or int(port) not in FREEIPA_PORTS:
            continue
        # A resolver of the VM on an address of its own (127.0.0.53) leaves FreeIPA's DNS room.
        host = address.strip("[]").partition("%")[0]
        if port == "53" and host not in ("*", req.address):
            if not ipaddress.ip_address(host).is_unspecified:
                continue
        found = re.search(r'\(\("([^"]+)",pid=(\d+)', line)
        holder = f"{found[1]} (process {found[2]})" if found else "another program"
        raise RuntimeError(f"port {port} is taken by {holder}; FreeIPA needs it")


def installer_said(req: Request, run: Run) -> str:
    """The telling messages of FreeIPA's installer, whole and without passwords: they are
    gone with the VM. Empty when there is no log."""
    try:
        data = _mountpoint(run, VOLUME)
        log = data / INSTALL_LOG
        if log.is_symlink() or not log.resolve().is_relative_to(data.resolve()):
            return ""
        with log.open("rb") as handle:
            handle.seek(max(0, log.stat().st_size - 200_000))
            text = handle.read().decode(errors="replace")
    except (OSError, RuntimeError, subprocess.CalledProcessError):
        return ""
    found: list[str] = []
    for message in re.split(r"(?m)^(?=\d{4}-\d\d-\d\dT[\d:]+Z )", text):
        if not re.search(r" (ERROR|CRITICAL) |failed|ScriptError", message, re.IGNORECASE):
            continue
        if "See /var/log" in message or message.count("\n  File ") > 0:
            continue
        said = _masked(req, re.sub(r"^\S+Z (DEBUG|INFO|WARNING|ERROR|CRITICAL) ", "", message))
        if said and said not in found:
            found.append(said[:300])
    # Some refusals carry no message at all: why is only printed, and so in the journal.
    if not found or found[-1].endswith("ScriptError:"):
        found += _printed(req, run)
    return " | ".join(found[-4:])[-600:]


def _masked(req: Request, text: str) -> str:
    """One line without passwords: also one cut short or quoted, and anything as long as
    a password of OpsTend's."""
    for secret in (req.admin_password, req.manager_password):
        if start := secret.get_secret_value()[:6]:
            text = re.sub(re.escape(start) + r"[A-Za-z0-9_+-]*", "…", text)
    text = re.sub(r"[A-Za-z0-9_+-]{24,}", "…", text)
    text = re.sub(r"(?i)(--[a-z-]*password=)\S+", r"\1…", text)
    return " ".join(text.split())


def _printed(req: Request, run: Run) -> list[str]:
    """What the installer printed before it gave up."""
    lines = run(["journalctl", "-u", UNIT, "-n", "60", "--no-pager", "-o", "cat"]).stdout
    said = lines.splitlines()
    ends = [i for i, line in enumerate(said) if "command failed" in line]
    said = said[max(0, ends[0] - 8) : ends[0]] if ends else []
    text = _masked(req, " ".join(said))
    return [text[-400:]] if text else []


def check_name(req: Request) -> None:
    """ipa-server-install refuses a host name that is also on the loopback address, and
    says so only to its output."""
    for line in HOSTS.read_text().splitlines():
        address, *names = line.split("#", 1)[0].split() or [""]
        if (address.startswith("127.") or address == "::1") and req.fqdn.lower() in [
            n.lower() for n in names
        ]:
            raise RuntimeError(
                f"{req.fqdn} points to {address} in /etc/hosts of this machine; remove it "
                "from that line: FreeIPA needs its name to mean its own address only"
            )


def _prepare(req: Request, run: Run) -> None:
    from opstend.workloads import hostprep

    hostprep.patiently(hostprep.prepare)
    if _write(SYSCTL, "net.ipv4.ip_unprivileged_port_start=53\n"):
        run(["sysctl", "-q", "-p", str(SYSCTL)], check=True)
    _write(FIREWALL, firewall(req))
    run(["nft", "-c", "-f", str(FIREWALL)], check=True)


def installed_image() -> str:
    """The image the installed Directory runs, from its unit. A newer pinned one is for
    new Directories: FreeIPA upgrades its data on the first start and cannot go back."""
    if QUADLET.is_file():
        for line in QUADLET.read_text().splitlines():
            if line.startswith("Image="):
                return line.removeprefix("Image=")
    return IMAGE


def install(req: Request, run: Run, sleep: Callable[[float], None]) -> dict[str, Any]:
    _prepare(req, run)
    if INSTALLED.exists():
        # An installed realm keeps its unit's hosts file: no restart for an argument that
        # only an installation needs.
        kept = QUADLET.is_file() and "--hosts-file=none" not in QUADLET.read_text()
        unit = quadlet(req, bootstrap=False, image=installed_image(), own_hosts=not kept)
        if _write(QUADLET, unit):
            run(["systemctl", "daemon-reload"], check=True)
            run(["systemctl", "restart", UNIT], check=True)
        elif _state(run) != "active":
            run(["systemctl", "start", UNIT], check=True)
        wait_healthy(run, sleep, HEALTHY_WITHIN_S)
        return {"state": "healthy", "installed": False, "ca_pem": ca_pem(run)}
    if run(["podman", "volume", "exists", VOLUME]).returncode == 0:
        # A half-finished first start: begin again from an empty volume.
        run(["systemctl", "stop", UNIT])
        run(["podman", "rm", "-f", NAME])
        run(["podman", "volume", "rm", VOLUME], check=True)
    check_name(req)
    check_ports(req, run)
    run(["podman", "secret", "rm", SECRET])
    run(["podman", "secret", "create", SECRET, "-"], input=install_options(req), check=True)
    try:
        _write(QUADLET, quadlet(req, bootstrap=True))
        run(["systemctl", "daemon-reload"], check=True)
        run(["systemctl", "reset-failed", UNIT])
        run(["systemctl", "start", "--no-block", UNIT], check=True)
        wait_healthy(run, sleep, HEALTHY_WITHIN_S, req)
        INSTALLED.write_text(json.dumps({"fqdn": req.fqdn, "at": time.time()}) + "\n")
        # From now on: the realm in the volume, no install options anywhere.
        _write(QUADLET, quadlet(req, bootstrap=False))
        run(["systemctl", "daemon-reload"], check=True)
        run(["systemctl", "restart", UNIT], check=True)
    finally:
        run(["podman", "secret", "rm", SECRET])
    wait_healthy(run, sleep, HEALTHY_WITHIN_S)
    return {"state": "healthy", "installed": True, "ca_pem": ca_pem(run)}


def status(run: Run) -> dict[str, Any]:
    out: dict[str, Any] = {"state": _state(run), "installed": INSTALLED.exists()}
    if out["state"] == "active":
        out["healthy"] = healthy(run)
        if out["healthy"]:
            out["ca_pem"] = ca_pem(run)
    return out


def _mountpoint(run: Run, volume: str) -> Path:
    out = run(["podman", "volume", "inspect", volume, "--format", "{{.Mountpoint}}"])
    if out.returncode != 0 or not out.stdout.strip().startswith("/"):
        raise RuntimeError(f"the volume {volume} cannot be found")
    return Path(out.stdout.strip())


def _empty(folder: Path) -> None:
    for entry in folder.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()


def backup(run: Run) -> dict[str, Any]:
    if not INSTALLED.exists() or not healthy(run):
        raise RuntimeError("the Directory is not installed and healthy here")
    made = run(["podman", "exec", NAME, "ipa-backup", "--data", "--online"], timeout=1800)
    found = BACKED_UP.search(made.stdout + made.stderr)
    if made.returncode != 0 or not found or not BACKUP_NAME.fullmatch(found.group(1)):
        tail = " ".join((made.stderr or made.stdout).split())[-300:]
        raise RuntimeError(f"ipa-backup failed: {tail or made.returncode}")
    name = found.group(1)
    try:
        # Which version its data belongs to: a restore takes it only into the same one.
        image = run(["podman", "inspect", "--format", "{{.ImageName}}", NAME]).stdout.strip()
        about = {"image": _registry_name(image)} if image else {}
        data = _mountpoint(run, VOLUME)
        source = data / "var/lib/ipa/backup" / name
        if source.is_symlink() or not source.resolve().is_relative_to(data.resolve()):
            raise RuntimeError("the backup is not where ipa-backup said")
        # Not `volume create --ignore`: Podman 4.3 (Debian 12) does not know it.
        made_volume = run(["podman", "volume", "create", BACKUP_VOLUME])
        if made_volume.returncode != 0 and "already exists" not in made_volume.stderr:
            raise RuntimeError(f"the volume {BACKUP_VOLUME}: {made_volume.stderr.strip()[-300:]}")
        target = _mountpoint(run, BACKUP_VOLUME)
        _empty(target)
        into = target / "ipa-data"
        into.mkdir(mode=0o700)
        size = 0
        for item in sorted(source.iterdir()):
            if not item.is_file() or item.is_symlink():
                continue
            shutil.copyfile(item, into / item.name)
            (into / item.name).chmod(0o600)
            size += item.stat().st_size
        note = target / "backup.json"
        note.write_text(json.dumps({"name": name, "at": time.time()}) + "\n")
        note.chmod(0o600)
    finally:
        # The data volume keeps no copy: it would grow every night.
        run(["podman", "exec", NAME, "rm", "-rf", f"/var/lib/ipa/backup/{name}"])
    return {"backup": name, "bytes": size, "volume": BACKUP_VOLUME, **about}


def ids(run: Run) -> dict[str, Any]:
    """The container's user ids and the image it runs. Asked while it runs: a stopped
    container is removed."""
    if not INSTALLED.exists() or not healthy(run):
        raise RuntimeError("the Directory is not installed and healthy here")
    inspect = ["podman", "inspect", "--format"]
    mappings = run([*inspect, "{{json .HostConfig.IDMappings}}", NAME], check=True)
    image = run([*inspect, "{{.ImageName}}", NAME], check=True).stdout.strip()
    image = _registry_name(image)
    idmap = [str(x) for x in (json.loads(mappings.stdout or "null") or {}).get("UidMap") or []]
    return {"idmap": idmap, "image": image}


def _registry_name(running: str) -> str:
    """The pinned name of the image that runs. One loaded from a copy has none of its
    own: what it was is noted beside the realm."""
    if PINNED.fullmatch(running) or not INSTALLED.is_file():
        return running
    return str(json.loads(INSTALLED.read_text() or "{}").get("image") or running)


def save_image(run: Run) -> dict[str, Any]:
    """The image the Directory runs, as files in a volume of its own: without it a copy
    of the data cannot be started once the registry no longer has this version."""
    if not INSTALLED.exists() or not healthy(run):
        raise RuntimeError("the Directory is not installed and healthy here")
    found = run(["podman", "inspect", "--format", "{{.Image}}", NAME], check=True)
    image = found.stdout.strip().removeprefix("sha256:")
    size = run(["podman", "image", "inspect", "--format", "{{.Size}}", image], check=True)
    run(["podman", "volume", "rm", IMAGE_VOLUME])
    run(["podman", "volume", "create", IMAGE_VOLUME], check=True)
    folder = _mountpoint(run, IMAGE_VOLUME)
    if shutil.disk_usage(folder).free < int(size.stdout.strip()):
        raise RuntimeError("there is no room to save the Directory's image")
    run(
        ["podman", "save", "--format", "oci-dir", "-o", str(folder / "image"), image],
        check=True, timeout=1200,
    )  # fmt: skip
    return {"volume": IMAGE_VOLUME, "image_id": image}


def stop(run: Run) -> dict[str, Any]:
    """Stop the Directory, so that its data volume can be copied whole."""
    found = ids(run)
    run(["systemctl", "stop", f"{WAKE}.timer"])  # one left by an earlier run
    run(["systemctl", "reset-failed", f"{WAKE}.service", f"{WAKE}.timer"])
    armed = run(
        ["systemd-run", f"--unit={WAKE}", f"--on-active={WAKE_AFTER}",
         "/usr/bin/systemctl", "start", UNIT]
    )  # fmt: skip
    if armed.returncode != 0:
        raise RuntimeError("the Directory was not stopped: its wake timer could not be set")
    run(["systemctl", "stop", UNIT], check=True)
    if (state := _state(run)) != "inactive":
        # "failed": it was killed, and what its volume holds then is not a clean state.
        raise RuntimeError(f"the Directory did not stop cleanly ({state})")
    return found


def resume(run: Run, sleep: Callable[[float], None]) -> dict[str, Any]:
    """Start it again. `held`: it stood still until now. False when the timer or a
    restart of the VM had started it, or it was killed: then what was copied is not one
    state."""
    armed = run(["systemctl", "is-active", f"{WAKE}.timer"]).stdout.strip() == "active"
    held = armed and _state(run) == "inactive"
    started = run(["systemctl", "start", UNIT])
    if started.returncode != 0:
        raise RuntimeError("the Directory did not start; it is tried again by itself")
    run(["systemctl", "stop", f"{WAKE}.timer"])
    wait_healthy(run, sleep, HEALTHY_WITHIN_S)
    return {"held": held}


def prepare_restore(req: Request, run: Run) -> dict[str, Any]:
    """Empty volumes for what the copy holds: the image first, then the data."""
    if INSTALLED.exists():
        raise RuntimeError("a Directory is installed here already")
    _prepare(req, run)
    run(["systemctl", "stop", UNIT])
    run(["podman", "rm", "-f", NAME])
    run(["podman", "volume", "rm", VOLUME])
    run(["podman", "volume", "create", VOLUME], check=True)
    run(["podman", "volume", "rm", BACKUP_VOLUME])
    run(["podman", "volume", "create", BACKUP_VOLUME], check=True)  # for the newer data
    run(["podman", "volume", "rm", IMAGE_VOLUME])
    run(["podman", "volume", "create", IMAGE_VOLUME], check=True)
    return {"volume": IMAGE_VOLUME}


def load_image(req: Request, run: Run) -> dict[str, Any]:
    """Load the image out of the copy and say which user ids the container will have, so
    that the data is written with them. A container that is made and removed again asks
    Podman what it would give."""
    if INSTALLED.exists():
        raise RuntimeError("a Directory is installed here already")
    source = _mountpoint(run, IMAGE_VOLUME) / "image"
    run(["podman", "load", "-q", "-i", str(source)], check=True, timeout=1200)
    found = run(["podman", "image", "inspect", "--format", "{{.Id}}", req.image_id])
    if found.returncode != 0 or found.stdout.strip().removeprefix("sha256:") != req.image_id:
        raise RuntimeError("the image in the copy is not the one it was made with")
    run(["podman", "tag", req.image_id, LOADED], check=True)
    run(
        ["podman", "create", "--name", NAME, "--userns=auto:size=65536",
         "--volume", f"{VOLUME}:/data:Z", req.image_id],
        check=True, timeout=1200,
    )  # fmt: skip
    try:
        found = run(
            ["podman", "inspect", "--format", "{{json .HostConfig.IDMappings}}", NAME], check=True
        )
    finally:
        run(["podman", "rm", "-f", NAME])
    idmap = [str(x) for x in (json.loads(found.stdout or "null") or {}).get("UidMap") or []]
    return {"volume": VOLUME, "idmap": idmap}


def start_restored(req: Request, run: Run, sleep: Callable[[float], None]) -> dict[str, Any]:
    _prepare(req, run)
    if not any(_mountpoint(run, VOLUME).iterdir()):
        raise RuntimeError("the data volume is empty: nothing is started from it")
    run(["systemctl", "stop", UNIT])  # an earlier try must not count as holding the ports
    check_name(req)
    check_ports(req, run)
    # From here the realm is the one in the volume, as after an installation.
    INSTALLED.parent.mkdir(parents=True, exist_ok=True)
    INSTALLED.write_text(
        json.dumps({"fqdn": req.fqdn, "at": time.time(), "image": req.image}) + "\n"
    )
    _write(QUADLET, quadlet(req, bootstrap=False, image=req.image_id))
    run(["systemctl", "daemon-reload"], check=True)
    run(["systemctl", "reset-failed", UNIT])
    run(["systemctl", "start", "--no-block", UNIT], check=True)
    # Without `req`: the installer's log in this volume is the original installation's.
    wait_healthy(run, sleep, HEALTHY_WITHIN_S)
    return {"state": "healthy", "ca_pem": ca_pem(run)}


def restore_data(req: Request, run: Run) -> dict[str, Any]:
    """`ipa-restore --data` of the data-only backup that lies in the backups' volume."""
    if not INSTALLED.exists() or not healthy(run):
        raise RuntimeError("the Directory is not installed and healthy here")
    source = _mountpoint(run, BACKUP_VOLUME)
    name = str(json.loads((source / "backup.json").read_text()).get("name"))
    if not BACKUP_NAME.fullmatch(name):
        raise RuntimeError("this is not a backup of the Directory")
    ipa = _mountpoint(run, VOLUME) / "var/lib/ipa"
    folder = ipa / "backup" / name
    owner = ipa.stat()
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        for item in (source / "ipa-data").iterdir():
            if item.is_file() and not item.is_symlink():
                shutil.copyfile(item, folder / item.name)
        for path in (folder, *folder.iterdir()):
            os.chown(path, owner.st_uid, owner.st_gid)
        # With --unattended it wants the password as an argument, which others could read.
        done = run(
            ["podman", "exec", "-i", NAME, "ipa-restore", "--data", "--online",
             f"/var/lib/ipa/backup/{name}"],
            input=f"{req.manager_password.get_secret_value()}\nyes\n", timeout=1800,
        )  # fmt: skip
        if done.returncode != 0:
            tail = " ".join((done.stderr or done.stdout).split())[-300:]
            raise RuntimeError(f"ipa-restore failed: {tail or done.returncode}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return {"backup": name}


def handle(
    req: Request, run: Run = _run, sleep: Callable[[float], None] = time.sleep
) -> dict[str, Any]:
    req = req.checked()
    if req.action == "install":
        return install(req, run, sleep)
    if req.action == "prepare-restore":
        return prepare_restore(req, run)
    if req.action == "start-restored":
        return start_restored(req, run, sleep)
    if req.action == "restore-data":
        return restore_data(req, run)
    if req.action == "ids":
        return ids(run)
    if req.action == "save-image":
        return save_image(run)
    if req.action == "load-image":
        return load_image(req, run)
    if req.action == "stop":
        return stop(run)
    if req.action == "resume":
        return resume(run, sleep)
    return backup(run) if req.action == "backup" else status(run)


def cli() -> int:
    try:
        req = Request.model_validate_json(sys.stdin.read())
    except ValidationError as exc:
        fields = sorted({".".join(map(str, e["loc"])) for e in exc.errors()})
        print("invalid request: " + ", ".join(fields), file=sys.stderr)
        return 2
    try:
        out = handle(req)
    except subprocess.CalledProcessError as exc:
        print(req.scrub(str(exc.stderr or exc)).strip()[-400:], file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError) as exc:
        print(req.scrub(str(exc)).strip()[-600:], file=sys.stderr)
        return 1
    print(req.scrub(json.dumps(out)))
    return 0
