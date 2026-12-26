"""FreeIPA in the Directory's own VM (part 8b of docs/design-directory-vm.md).

The second step of **Run the Directory in its own VM**, after the VM joined as a node:

1. two passwords are made here, the Directory administrator's and the Directory
   Manager's, and sealed at once (`directory-admin`, `directory-manager`, owner
   `integration/directory`), so neither ever exists only in a job that failed;
2. the VM's agent runs `opstend directory-serve` (`directory_serve`), which installs the
   realm in the pinned FreeIPA container and prints its CA certificate. The passwords
   travel on stdin over the agent's channel, never in arguments;
3. that CA, which came over the node's own authenticated channel and not from a first
   contact, is pinned, and the Directory is selected for the fleet;
4. OpsTend's own account is made with the administrator password, in memory (part 2).

A person sees the administrator password with **Show the administrator password** on
System services: each time is recorded. Undoing the step selects no Directory; the
passwords go with the VM.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import ssl
from typing import TYPE_CHECKING, Any

import httpx

from opstend import directory
from opstend.adapters import freeipa
from opstend.core.jobs import Context, JobError, Step
from opstend.core.store import Store
from opstend.i18n import said, tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "directory.realm"
COMMAND = "directory-serve"
OPSTEND = "/opt/opstend/current/bin/opstend"
ADMIN_SECRET = "directory-admin"  # noqa: S105 - the id of the secret
MANAGER_SECRET = "directory-manager"  # noqa: S105 - the id of the secret
INSTALL_S = 2700.0


def step(fqdn: str) -> Step:
    return Step(action=ACTION, params={"fqdn": fqdn})


def vm(rt: Runtime) -> dict[str, Any] | None:
    from opstend import directory_vm

    return directory_vm.current(rt)


def clients(rt: Runtime, network: str) -> list[str]:
    """Who may ask the Directory: the VM's own network, the VPN with the local networks
    it reaches, and every node of the fleet."""
    out = {str(ipaddress.IPv4Interface(network).network)}
    vpn = rt.load_vpn()
    if vpn is not None:
        out.update([vpn.subnet, *vpn.networks])
    for node in rt.store.list("node"):
        host = str(node.get("address") or "").rsplit(":", 1)[0]
        try:
            ip = ipaddress.IPv4Address(host)
        except ValueError:
            continue
        if ip.is_private:
            out.add(f"{ip}/32")
    return sorted(out)


def forwarders(doc: dict[str, Any]) -> list[str]:
    """The name servers the VM was given, which the Directory asks for other names."""
    own = doc.get("address")
    return [s for s in doc.get("nameservers") or [] if s != own][:3]


def has_secret(rt: Runtime, secret_id: str) -> bool:
    return rt.store.get("secret", secret_id) is not None


async def _keep(rt: Runtime, secret_id: str, value: str, label: str) -> None:
    sealed = rt.vault.seal(secret_id, value, label=label, owner=directory.ACCOUNT_OWNER)
    await rt.write({"op": "put", "kind": "secret", "id": secret_id, "data": sealed})


async def passwords(rt: Runtime) -> tuple[str, str]:
    """The administrator's and the Directory Manager's password: the sealed ones when a
    run before this one made them (the realm may already have them), else new ones."""
    if has_secret(rt, ADMIN_SECRET) and has_secret(rt, MANAGER_SECRET):
        return rt.vault.reveal(ADMIN_SECRET), rt.vault.reveal(MANAGER_SECRET)
    admin, manager = freeipa.new_password(), freeipa.new_password()
    await _keep(rt, ADMIN_SECRET, admin, "Directory administrator (admin)")
    await _keep(rt, MANAGER_SECRET, manager, "Directory Manager")
    return admin, manager


async def forget_passwords(rt: Runtime) -> None:
    """With the VM gone, its realm's passwords open nothing."""
    for secret_id in (ADMIN_SECRET, MANAGER_SECRET):
        if has_secret(rt, secret_id):
            await rt.write({"op": "delete", "kind": "secret", "id": secret_id})


def ca_sha256(pem: str) -> str:
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.strip())).hexdigest()


async def serve(rt: Runtime, doc: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    try:
        runner = rt.runner_for(doc["node"])
    except ConnectionError as exc:
        raise JobError(
            tr("{node} cannot be reached: {reason}", node=doc["node"], reason=said(exc))
        ) from exc
    res = await runner.run(
        [OPSTEND, COMMAND],
        input_data=json.dumps(request).encode(),
        check=False,
        timeout=INSTALL_S,
    )
    if res.code != 0:
        raise JobError(
            tr(
                "FreeIPA could not be installed in the Directory's VM: {reason}",
                reason=" ".join((res.stderr or res.stdout).split())[-300:] or "–",
            )
        )
    try:
        out = json.loads(res.stdout)
    except ValueError:
        out = {}
    if not isinstance(out, dict) or "BEGIN CERTIFICATE" not in str(out.get("ca_pem") or ""):
        raise JobError(tr("The Directory's VM did not return the Directory's CA certificate."))
    return out


class Progress:
    """`directory.make_account` reports its steps; inside a job they need no task."""

    def plan(self, *titles: str) -> None:
        return None

    async def step(self, index: int, work: Any) -> None:
        await work()


class MakeRealm:
    name = ACTION
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(directory.KIND, directory.SETTINGS)]

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        fqdn = params["fqdn"]
        return tr(
            "Install FreeIPA in the VM as {name} (realm {realm}), select it as the fleet's "
            "Directory and make OpsTend's account there. OpsTend keeps the administrator "
            "password sealed; System services shows it on request.",
            name=fqdn,
            realm=fqdn.split(".", 1)[1].upper(),
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        rt = self.rt
        doc = vm(rt)
        if not doc or doc.get("fqdn") != params["fqdn"]:
            raise JobError(tr("The Directory's VM is not there yet."))
        version = rt.store.version(directory.KIND, directory.SETTINGS)
        admin, manager = await passwords(rt)
        out = await serve(rt, doc, {
            "action": "install", "fqdn": doc["fqdn"], "address": doc["address"],
            "forwarders": forwarders(doc), "clients": clients(rt, doc["network"]),
            "admin_password": admin, "manager_password": manager,
        })  # fmt: skip
        del manager
        pem = str(out["ca_pem"])
        connection = directory.ExternalConnection(
            hostname=doc["fqdn"], address=doc["address"], ca_pem=pem, ca_sha256=ca_sha256(pem)
        )
        try:
            async with asyncio.timeout(60):
                observed = await freeipa.FreeIPA(connection.config(), ca_pem=pem).observe()
        except (TimeoutError, httpx.HTTPError, OSError, ValueError, freeipa.Unavailable) as exc:
            raise JobError(
                tr("The Directory in the VM did not answer over HTTPS: {reason}", reason=said(exc))
            ) from exc
        realm = doc["fqdn"].split(".", 1)[1].upper()
        target = {"hostname": doc["fqdn"], "realm": realm, "node": doc["node"],
                  "vm": doc["vmid"]}  # fmt: skip
        await directory.connect_managed(rt, connection, target, observed["checks"], version)
        try:
            await directory.make_account(rt, "admin", admin, Progress())
        except BaseException:
            await self._disconnect(target)
            raise
        return {"hostname": doc["fqdn"], "realm": realm, "ca_sha256": connection.ca_sha256}

    async def _disconnect(self, target: dict[str, Any]) -> None:
        if directory.managed(self.rt) == target:
            await directory.select(self.rt, "disabled")

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        managed = directory.managed(self.rt) or {}
        return (
            directory.selected(self.rt) == "directory"
            and managed.get("hostname") == params["fqdn"]
            and directory.account(self.rt) is not None
        )

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        managed = directory.managed(self.rt) or {}
        if managed.get("hostname") == params["fqdn"]:
            await directory.select(self.rt, "disabled")
