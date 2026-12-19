"""Take a Proxmox guest OpsTend did not make into the fleet (issue #306, phase P5).

An existing VM or container is offered as a managed node: OpsTend's agent goes into it, it
joins without a vote and with the trust level "managed", which carries out and never decides.
After that updates, findings and backups apply to it like to any node.

The way in is the one the "Add host" flow already has (SSH with a login the person gives).
For a VM whose guest agent answers there is a second way that needs no login: the guest
agent puts a one-off setup login into the VM, the same one a guest made by OpsTend has, and
it is removed again after the join. Commands run only inside the guest.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from opstend.core.models import GuestKind, GuestState, Trust, trust_of
from opstend.i18n import tr
from opstend.onboarding import linux
from opstend.onboarding.tasks import Progress

SETUP_USER = "opstend-setup"
LABELS = ("voter=no", "trust=managed", "role=adopted-guest")
# What OpsTend made itself carries this tag or lives in this pool; those are not offered.
OWN_TAGS = ("opstend", "opstend-vm", "opstend-lxc")
OWN_POOL = "opstend"
LOGIN = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
ED25519_PUBLIC = re.compile(r"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA[A-Za-z0-9+/]{44}")


class Refused(RuntimeError):
    """The guest cannot be taken in; the words say why and what to do."""


def address_of(guest: dict[str, Any]) -> str:
    """The first private IPv4 address the guest's cards report ("" when none)."""
    for nic in guest.get("nics") or []:
        for ip in nic.get("ips") or []:
            try:
                found = ipaddress.ip_interface(str(ip)).ip
            except ValueError:
                continue
            if found.version == 4 and not found.is_loopback and not found.is_link_local:
                return str(found)
    return ""


def made_by_opstend(guest: dict[str, Any]) -> bool:
    return bool(set(guest.get("tags") or []) & set(OWN_TAGS)) or guest.get("pool") == OWN_POOL


def in_fleet(
    guest: dict[str, Any], nodes: list[dict[str, Any]], hosts: list[dict[str, Any]]
) -> bool:
    """Whether a node of the fleet already is this guest (same address)."""
    address = address_of(guest)
    if not address:
        return False
    return any(
        address in (str(h.get("address") or ""), str(h.get("name") or "")) for h in hosts
    ) or any(address == str(n.get("address") or "").split(":")[0] for n in nodes)


def ways(guest: dict[str, Any]) -> list[str]:
    """How OpsTend can get in: "login" (a login the person gives, over SSH) and for a VM
    whose guest agent answered (it reported an address), "guest-agent"."""
    out = ["login"]
    if guest.get("kind") == GuestKind.VM and address_of(guest):
        out.append("guest-agent")
    return out


def candidates(
    guests: list[dict[str, Any]], nodes: list[dict[str, Any]], hosts: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Guests that can be offered, each with why it cannot yet when it cannot."""
    out = []
    for g in guests:
        if g.get("template") or g.get("kind") not in (GuestKind.VM, GuestKind.LXC):
            continue
        if made_by_opstend(g) or in_fleet(g, nodes, hosts):
            continue
        reason = ""
        if g.get("state") != GuestState.RUNNING:
            reason = str(tr("The guest is not running."))
        elif not address_of(g):
            reason = str(tr("The guest reports no address."))
        out.append(
            {
                "guest": g["id"],
                "name": g.get("name", ""),
                "kind": str(g.get("kind")),
                "address": address_of(g),
                "ways": ways(g),
                "reason": reason,
                "fits": not reason,
            }
        )
    return sorted(out, key=lambda x: (not x["fits"], x["name"]))


# --- the way in without a login: the guest agent --------------------------------------

SETUP_SCRIPT = (
    "set -e; u={user}; "
    "id -u $u >/dev/null 2>&1 || useradd -m -s /bin/sh $u; "
    "usermod -U -e '' $u >/dev/null 2>&1 || true; "
    "install -d -m 700 -o $u /home/$u/.ssh; "
    "printf '%s\\n' \"$KEY\" > /home/$u/.ssh/authorized_keys; "
    "chown $u /home/$u/.ssh/authorized_keys; chmod 600 /home/$u/.ssh/authorized_keys; "
    "install -d -m 750 /etc/sudoers.d; "
    "printf '%s ALL=(ALL) NOPASSWD:ALL\\n' $u > /etc/sudoers.d/90-opstend-setup; "
    "chmod 440 /etc/sudoers.d/90-opstend-setup; "
    "(systemctl enable --now ssh || systemctl enable --now sshd) >/dev/null 2>&1 || true"
)


class Agent(Protocol):
    async def run(self, argv: list[str], *, input_data: str = "", timeout: float = 60) -> int:
        """One command inside the guest through its guest agent; its exit code."""
        ...


def setup_command(user: str, public_key: str) -> list[str]:
    """The argv that puts the one-off login into the guest. The key travels as an
    environment assignment of the shell, not inside the script text."""
    if not LOGIN.fullmatch(user) or not ED25519_PUBLIC.fullmatch(public_key.strip()):
        raise ValueError("not a login or a key")
    return ["/bin/sh", "-c", f"KEY='{public_key}'; " + SETUP_SCRIPT.format(user=user)]


@dataclass(frozen=True)
class Adoption:
    """What the person approved."""

    guest: dict[str, Any]
    way: str  # "login" | "guest-agent"
    host_key: str
    user: str = "root"
    password: str | None = None
    private_key: str | None = None
    port: int = 22
    name: str = ""


class Fleet(Protocol):
    """What adoption needs from the running OpsTend node."""

    async def join(self, request: linux.LinuxRequest, progress: Progress) -> dict[str, Any]: ...

    def node(self, node_id: str) -> dict[str, Any] | None: ...

    async def remove_node(self, node_id: str) -> None: ...

    async def drop_setup_login(self, address: str, host_key: str, private: str) -> None: ...


def checked_node(node: dict[str, Any] | None) -> None:
    """The joined node must be a non-voter with the trust level "managed"; anything else is
    a defect and the adoption is undone."""
    if node is None:
        raise Refused(tr("The guest joined, but OpsTend cannot find its node."))
    labels = node.get("labels") or {}
    if node.get("voter") or labels.get("voter") != "no" or trust_of(labels) != Trust.MANAGED:
        raise Refused(tr("The new node would have a vote or more trust than allowed."))


async def adopt(
    request: Adoption,
    fleet: Fleet,
    progress: Progress,
    *,
    agent: Agent | None = None,
    keypair: Callable[[], tuple[str, str]] | None = None,
    first_login: Callable[[str, str, str], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """Take the guest in. Returns the node it became. A failure leaves the fleet as it was."""
    guest = request.guest
    address = address_of(guest)
    if not address:
        raise Refused(tr("The guest reports no address."))
    user, password, private = request.user, request.password, request.private_key
    setup_private = ""
    if request.way == "guest-agent":
        if agent is None or keypair is None or guest.get("kind") != GuestKind.VM:
            raise Refused(tr("The guest agent is not available for this guest."))
        setup_private, setup_public = keypair()
        code = await agent.run(setup_command(SETUP_USER, setup_public), timeout=120)
        if code != 0:
            raise Refused(tr("The guest agent could not prepare the setup login."))
        user, password, private = SETUP_USER, None, setup_private
        if first_login is not None:
            await first_login(address, request.host_key, setup_private)
    elif not password and not private:
        raise Refused(tr("Enter a password or a private key."))
    joined = linux.LinuxRequest(
        address=address, host_key=request.host_key, user=user, password=password,
        private_key=private, port=request.port, name=request.name or str(guest.get("name", "")),
        trust="managed", labels=LABELS,
    )  # fmt: skip
    result: dict[str, Any] = {}
    try:
        result = await fleet.join(joined, progress)
        checked_node(fleet.node(str(result.get("node_id"))))
    except BaseException:
        if result.get("node_id"):
            await fleet.remove_node(str(result["node_id"]))
        raise
    finally:
        if setup_private:  # the one-off login goes whether it worked or not
            try:
                await fleet.drop_setup_login(address, request.host_key, setup_private)
            except Exception as exc:
                raise Refused(
                    tr("The setup login could not be removed: {reason}", reason=str(exc)[:200])
                ) from exc
    return result


class QemuAgent:
    """Commands inside a VM through its guest agent (the Proxmox API), nothing on the
    hypervisor: the agent runs one program and reports how it ended."""

    def __init__(self, api: Any, pve_node: str, vmid: int, sleep: Any = None) -> None:
        import asyncio

        self.api, self.pve_node, self.vmid = api, pve_node, vmid
        self._sleep = sleep or asyncio.sleep

    async def run(self, argv: list[str], *, input_data: str = "", timeout: float = 60) -> int:
        base = f"/nodes/{self.pve_node}/qemu/{self.vmid}/agent"
        started = await self.api.post(f"{base}/exec", command=argv)
        pid = int((started or {}).get("pid", 0))
        waited = 0.0
        while waited <= timeout:
            status = await self.api.get(f"{base}/exec-status", pid=pid) or {}
            if status.get("exited"):
                return int(status.get("exitcode", 1))
            await self._sleep(1)
            waited += 1
        raise Refused(tr("The guest agent did not answer in time."))


async def drop_setup_login(address: str, host_key: str, private: str) -> None:
    """Take away exactly what `setup_command` put in, and nothing else: the key, the
    sudo rule of the setup login, and the login itself (locked). A guest that was not made by
    OpsTend keeps every other login and rule it has."""
    from opstend.onboarding.ssh import Session

    session = await Session.connect(address, host_key, SETUP_USER, private_key=private)
    try:
        user = SETUP_USER
        await session.run(
            f"rm -f /home/{user}/.ssh/authorized_keys /etc/sudoers.d/90-opstend-setup"
            f" && usermod -L -e 1 {user}",
            root=True,
            timeout=60,
        )
    finally:
        await session.close()


class RuntimeFleet:
    """`Fleet` on the running OpsTend node."""

    def __init__(self, rt: Any) -> None:
        self.rt = rt

    async def join(self, request: linux.LinuxRequest, progress: Progress) -> dict[str, Any]:
        return dict(await self.rt.host_changes.run_install(request, progress))

    def node(self, node_id: str) -> dict[str, Any] | None:
        found = self.rt.store.get("node", node_id)
        return dict(found) if found else None

    async def remove_node(self, node_id: str) -> None:
        await self.rt.remove_node(node_id)

    async def drop_setup_login(self, address: str, host_key: str, private: str) -> None:
        await drop_setup_login(address, host_key, private)


async def wait_for_login(address: str, host_key: str, private: str) -> None:
    """Until the guest takes the one-off login with the pinned host key."""
    import asyncio

    from opstend.onboarding.ssh import Session, SSHError

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 120
    last = ""
    while loop.time() < deadline:
        try:
            session = await Session.connect(address, host_key, SETUP_USER, private_key=private)
        except SSHError as exc:
            last = str(exc)
            await asyncio.sleep(3)
            continue
        await session.close()
        return
    raise Refused(tr("The guest did not take the setup login: {reason}", reason=last or "–"))


async def adopt_on(rt: Any, request: Adoption, progress: Progress) -> dict[str, Any]:
    """`adopt` with what the running node has: its fleet and, for the guest-agent way, the
    Proxmox connection of the guest."""
    from opstend import directory_vm

    agent: QemuAgent | None = None
    if request.way == "guest-agent":
        guest = request.guest
        prefix, _, pve_node = str(guest["host_id"]).rpartition(":node:")
        api = rt.integrations.compute.get(f"{prefix}:")
        if api is None or not pve_node:
            raise Refused(tr("OpsTend has no access to the Proxmox VE API of this server yet."))
        agent = QemuAgent(api, pve_node, int(guest["native_id"]))
    return await adopt(
        request,
        RuntimeFleet(rt),
        progress,
        agent=agent,
        keypair=directory_vm.keypair,
        first_login=wait_for_login,
    )
