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

**Bringing it back** (`directory.restore`, #1327), on a new VM after the old one is lost.
It needs no running Directory. The person names a complete copy of the whole state that a
node of the fleet holds (one from a storage location is brought back there first). Then,
instead of installing FreeIPA:

1. the VM makes its data volume empty and says which user ids the container will have;
2. the node holding the copy passes the files on to the VM, which gets no access to any
   storage location;
3. FreeIPA starts from them, with the image they were made with, and the certificate
   authority is checked to be the same;
4. the newest nightly data backup made after it is taken in with `ipa-restore --data`,
   so that people deleted or locked meanwhile do not come back.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import ssl
from datetime import datetime
from typing import TYPE_CHECKING, Any

import httpx

from opstend import directory, directory_backup
from opstend.adapters import freeipa
from opstend.core.jobs import Context, JobError, Step
from opstend.core.store import Store
from opstend.directory_serve import BACKUP_VOLUME, IMAGE_VOLUME, PINNED, VOLUME
from opstend.i18n import joined, said, tr
from opstend.workloads import backups, locations
from opstend.workloads.backups import Backup

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "directory.realm"
RESTORE = "directory.restore"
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


async def command(rt: Runtime, doc: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    """One action of `opstend directory-serve` on the Directory's VM."""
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
                reason=" ".join((res.stderr or res.stdout).split())[-600:] or "–",
            )
        )
    try:
        out = json.loads(res.stdout)
    except ValueError:
        out = {}
    return out if isinstance(out, dict) else {}


async def serve(rt: Runtime, doc: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    """An action that ends with FreeIPA running: it returns the CA certificate."""
    out = await command(rt, doc, request)
    if "BEGIN CERTIFICATE" not in str(out.get("ca_pem") or ""):
        raise JobError(tr("The Directory's VM did not return the Directory's CA certificate."))
    return out


async def select(rt: Runtime, doc: dict[str, Any], pem: str) -> dict[str, Any]:
    """Verify the Directory in the VM over HTTPS and make it the fleet's."""
    version = rt.store.version(directory.KIND, directory.SETTINGS)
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
    return target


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
        admin, manager = await passwords(rt)
        out = await serve(rt, doc, {
            "action": "install", "fqdn": doc["fqdn"], "address": doc["address"],
            "forwarders": forwarders(doc), "clients": clients(rt, doc["network"]),
            "admin_password": admin, "manager_password": manager,
        })  # fmt: skip
        del manager
        pem = str(out["ca_pem"])
        target = await select(rt, doc, pem)
        try:
            await directory.make_account(rt, "admin", admin, Progress())
        except BaseException:
            await self._disconnect(target)
            raise
        return {"hostname": doc["fqdn"], "realm": target["realm"], "ca_sha256": ca_sha256(pem)}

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


# --- bringing it back -----------------------------------------------------------------


def _record(rt: Runtime, ident: str, workload: str) -> Backup:
    doc = rt.store.get(backups.KIND, ident)
    record = Backup.model_validate(doc) if doc else None
    if record is None or record.workload_id != workload or not record.good:
        raise JobError(tr("There is no complete copy of the Directory with this name."))
    return record


def about(record: Backup) -> dict[str, Any]:
    return dict(record.workload.get("settings") or {})


def newer_data(rt: Runtime, full: Backup) -> Backup | None:
    """The newest data backup made after the whole copy `full` that a node holds."""
    made = [
        b
        for b in directory_backup.current_records(rt, directory_backup.WORKLOAD)
        if b.good and b.created_at > full.created_at and directory_backup.held_by(rt, b)
    ]
    return made[0] if made else None


def _only_outside(rt: Runtime, after: datetime) -> None:
    """Refuses while a newer data backup than `after` lies in storage locations only:
    what was deleted or locked since would be back without anybody noticing."""
    for b in directory_backup._records(rt, directory_backup.WORKLOAD):
        if not b.good or b.created_at <= after or directory_backup.held_by(rt, b):
            continue
        places = [
            locations.shown_name(rt.store, loc)
            for ident, state in (b.outside or {}).items()
            if isinstance(state, dict) and state.get("state") == "copied"
            if (loc := locations.get(rt.store, ident))
        ]
        if places:
            raise JobError(
                tr(
                    "The newest data backup, of {when:%Y-%m-%d %H:%M}, lies only in "
                    "{places}. Bring it back first (Settings, Storage, What is there), or "
                    "restore without the newer data.",
                    when=b.created_at,
                    places=", ".join(places),
                )
            )


def chosen(rt: Runtime, full_id: str, with_data: bool) -> tuple[Backup, Backup | None]:
    """The whole copy, and the data to take in after it."""
    full = _record(rt, full_id, directory_backup.FULL)
    if not directory_backup.held_by(rt, full):
        raise JobError(
            tr(
                "No node of your fleet holds this copy now. Bring back one of the "
                "Directory's whole state first (Settings, Storage, What is there)."
            )
        )
    if not about(full).get("ca_sha256"):
        raise JobError(tr("This copy does not say which certificate authority it has."))
    if not PINNED.fullmatch(str(about(full).get("image") or "")):
        raise JobError(tr("This copy does not say which version of FreeIPA made it."))
    if not about(full).get("image_id") or not any(v.name == "image" for v in full.volumes):
        raise JobError(tr("This copy does not hold its image of FreeIPA."))
    data = newer_data(rt, full) if with_data else None
    if with_data:
        _only_outside(rt, (data or full).created_at)
    if data is not None and about(data).get("image") != about(full).get("image"):
        raise JobError(
            tr(
                "The data backup of {when:%Y-%m-%d %H:%M} was made by another version of "
                "FreeIPA than the whole copy and cannot be taken into it. Bring back a newer "
                "whole copy, or restore without the newer data.",
                when=data.created_at,
            )
        )
    if data is not None and not has_secret(rt, MANAGER_SECRET):
        raise JobError(
            tr(
                "OpsTend does not have the Directory Manager's password, which taking in "
                "the newer data needs. Restore without the newer data."
            )
        )
    return full, data


async def confirm(rt: Runtime, full_id: str, with_data: bool) -> None:
    """Ask the nodes that are to pass the files on whether they still have them, before
    anything is made or emptied."""
    live = getattr(rt.backend, "backup_ops", None)
    if live is None:  # the demo
        return
    for record in chosen(rt, full_id, with_data):
        if record is None:
            continue
        name = str((rt.store.get("node", record.node_id) or {}).get("name") or record.node_id)
        try:
            found = await backups.store_call(
                rt.runner_for(record.node_id),
                "has",
                await live().key(record.workload_id),
                workload=record.workload_id,
                backup=record.id,
            )
        except (ConnectionError, RuntimeError, httpx.HTTPError) as exc:
            raise JobError(
                tr("{node} cannot be reached: {reason}", node=name, reason=said(exc))
            ) from exc
        if found.get("held") is not True:
            raise JobError(
                tr(
                    "{node} no longer has this copy of the Directory. Bring one back first "
                    "(Settings, Storage, What is there).",
                    node=name,
                )
            )


def restorable(
    rt: Runtime, full_id: str, with_data: bool, fqdn: str, address: str, server: str
) -> None:
    """Everything that would make the restore fail, asked before anything is created.
    `address`: the VM's, with its prefix. `server`: the node that gets the VM."""
    full, _ = chosen(rt, full_id, with_data)
    then = about(full)
    if fqdn != then.get("fqdn"):
        raise JobError(
            tr(
                "A copy of the Directory is only restored under its own name. Give the VM "
                "the name {name}.",
                name=str(then.get("fqdn")),
            )
        )
    if str(ipaddress.IPv4Interface(address).ip) != then.get("address"):
        raise JobError(
            tr(
                "A copy of the Directory is only restored at its old address: FreeIPA holds "
                "it in its DNS zones and OpsTend cannot change it yet. Give the VM the "
                "address {address}, and set up its network so that it can have it.",
                address=str(then.get("address")),
            )
        )
    node = rt.store.get("node", server) or {}
    now = directory_backup.processor(rt, str(node.get("host_id") or ""))
    if then.get("arch") and now and then["arch"] != now:
        raise JobError(
            tr(
                "This copy of the Directory was made on an {old} processor and the server has "
                "an {new} one. Choose an {old} server.",
                old=str(then["arch"]),
                new=now,
            )
        )


def restore_said(rt: Runtime, full_id: str, with_data: bool) -> str:
    full, data = chosen(rt, full_id, with_data)
    text = tr(
        "Restore the Directory from the copy of its whole state of {when:%Y-%m-%d %H:%M}, "
        "with the keys of its certificate authority.",
        when=full.created_at,
    )
    if data is not None:
        more = tr(
            "Then take in the data backup of {when:%Y-%m-%d %H:%M}, the newest one.",
            when=data.created_at,
        )
    elif with_data:
        more = tr("No node holds a data backup that is newer.")
    else:
        more = tr("No newer data is taken in: people deleted or locked since then are back.")
    if with_data:
        ask = tr(
            "A newer one may lie in a storage location only: bring it back first "
            "(Settings, Storage, What is there) and preview again."
        )
        return joined([text, more, ask], " ")
    return joined([text, more], " ")


def restore_step(fqdn: str, full_id: str, with_data: bool) -> Step:
    return Step(action=RESTORE, params={"fqdn": fqdn, "full": full_id, "data": with_data})


class Restore:
    name = RESTORE
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        newer = [
            d["id"]
            for d in store.list(backups.KIND)
            if d.get("workload_id") == directory_backup.WORKLOAD
        ]
        return [params, sorted(newer), store.version(directory.KIND, directory.SETTINGS)]

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        return restore_said(self.rt, params["full"], params["data"])

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        rt = self.rt
        doc = vm(rt)
        if not doc or doc.get("fqdn") != params["fqdn"]:
            raise JobError(tr("The Directory's VM is not there yet."))
        full, data = chosen(rt, params["full"], params["data"])
        await confirm(rt, params["full"], params["data"])
        then = about(full)
        request = {
            "fqdn": doc["fqdn"], "address": doc["address"],
            "forwarders": forwarders(doc),
            "clients": clients(rt, doc["network"]), "image": then["image"],
            "image_id": then["image_id"],
        }  # fmt: skip
        await command(rt, doc, {"action": "prepare-restore", **request})
        # The image of the copy first: the registry may no longer have this version.
        await self._pass_on(full, doc["node"], IMAGE_VOLUME, [], "image")
        made = await command(rt, doc, {"action": "load-image", **request})
        await self._pass_on(full, doc["node"], VOLUME, made.get("idmap") or [])
        out = await serve(rt, doc, {"action": "start-restored", **request})
        pem = str(out["ca_pem"])
        if ca_sha256(pem) != then.get("ca_sha256"):
            raise JobError(
                tr("The restored Directory has another certificate authority than the copy.")
            )
        if data is not None:
            await self._pass_on(data, doc["node"], BACKUP_VOLUME, [])
            await command(
                rt, doc,
                {"action": "restore-data",
                 "manager_password": rt.vault.reveal(MANAGER_SECRET)},
            )  # fmt: skip
        # Only now: with data that did not go in, people locked since would sign in.
        await select(rt, doc, pem)
        return {"hostname": doc["fqdn"], "full": full.id, "data": data.id if data else ""}

    async def _pass_on(
        self, record: Backup, node: str, volume: str, idmap: list[str], part: str = ""
    ) -> None:
        """The files of a backup, from the node that holds it to the VM. The VM gets no
        password and nothing of a storage location."""
        rt = self.rt
        live = getattr(rt.backend, "backup_ops", None)
        if live is None:  # the demo: nothing to pass on
            raise JobError(tr("There is no complete copy of the Directory with this name."))
        ops = live()
        key = await ops.key(record.workload_id)
        held = next((v for v in record.volumes if v.name == part), record.volumes[0])
        source = record.reference(held.volume)
        async with backups.opened(record, ops.storage(record), key):
            await rt.pull_volume(node, source, record.node_id, {"idmap": []},
                                 {"into": volume, "idmap": idmap})  # fmt: skip

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        managed = directory.managed(self.rt) or {}
        return (
            directory.selected(self.rt) == "directory" and managed.get("hostname") == params["fqdn"]
        )

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        managed = directory.managed(self.rt) or {}
        if managed.get("hostname") == params["fqdn"]:
            with contextlib.suppress(Exception):
                await directory.select(self.rt, "disabled")
