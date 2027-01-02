"""Linux hosts of the fleet in the Directory's realm.

A host enrolled in the realm lets the Directory's people sign in with their own account
(SSSD), gets a host key for Kerberos and trusts the Directory's CA. For every Linux host
that is a node's machine and already asks the Directory for its names
(`directory_resolver`), OpsTend proposes **Enroll {host} in the Directory**: through its
own account it makes the host entry with a one-time password, the host enrolls with it
(`opstend realm-apply`, run by the agent as root) and a ticket with the new host key is
the readback; a host whose enrollment fails leaves the realm again at once. The proposal waits for a person: it
changes who can sign in on the host.

The host keeps its own name. When a host leaves OpsTend, its entry is removed from the
Directory by a system job. What was enrolled is kept in the replicated store
(`directory/hosts`).
"""

from __future__ import annotations

import json
from contextlib import suppress
from typing import TYPE_CHECKING, Any

import httpx

from opstend import directory, directory_resolver
from opstend.adapters import freeipa
from opstend.core.host_names import name_of
from opstend.core.jobs import TERMINAL, Context, Job, JobError, Step
from opstend.core.store import Store
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ENROLL = "directory.enroll"
UNENROLL = "directory.unenroll"
TARGET = "system/directory-host"
HOSTS = "hosts"  # directory/hosts: host id -> {fqdn, realm}
OPSTEND = "/opt/opstend/current/bin/opstend"
# Systems with FreeIPA's client in their own packages.
SUPPORTED = ("debian", "ubuntu", "fedora", "red hat", "rocky", "almalinux", "centos")


def enrolled(rt: Runtime) -> dict[str, dict[str, str]]:
    return dict((rt.store.get(directory.KIND, HOSTS) or {}).get("hosts") or {})


def _name(rt: Runtime, host_id: str) -> str:
    doc = rt.store.get("host", host_id) or {}
    if not doc.get("name"):
        return host_id.removeprefix("linux:")
    return name_of(rt.store, host_id)


def candidates(rt: Runtime) -> list[str]:
    """Hosts that can be enrolled now: Linux machines of nodes that resolve the zone."""
    if directory.account(rt) is None or directory.selected(rt) == "disabled":
        return []
    resolving = directory_resolver.applied(rt)
    out = []
    for node in rt.store.list("node"):
        host_id = str(node.get("host_id") or "")
        if node.get("state") == "left" or not host_id.startswith("linux:"):
            continue
        if node["id"] not in resolving:
            continue
        host = rt.store.get("host", host_id) or {}
        if any(s in str(host.get("os") or "").lower() for s in SUPPORTED):
            out.append(host_id)
    return sorted(out)


def _last(rt: Runtime, key: str) -> Job | None:
    done = [j for j in rt.engine.list(target=key) if j.state in TERMINAL]
    return max(done, key=lambda j: j.created_at, default=None)


def wanted(rt: Runtime) -> list[dict[str, Any]]:
    if rt.demo:
        return []
    have = enrolled(rt)
    out: list[dict[str, Any]] = []
    for host_id in candidates(rt):
        if host_id in have:
            continue
        key = f"{TARGET}/{host_id}"
        last = _last(rt, key)
        if last is not None and last.state == "rejected":
            continue
        out.append({
            "target": key, "key": key, "ask": True,
            "title": tr("Enroll {host} in the Directory", host=_name(rt, host_id)),
            "reason": tr(
                "People of the Directory can then sign in on it with their own account, "
                "and it gets a host key and trusts the Directory's certificates. The Directory's "
                "sudo rules apply there too: whoever manages the Directory can become root on it"
            ),
            "steps": [Step(action=ENROLL, params={"host": host_id})],
        })  # fmt: skip
    hosts = {d["id"] for d in rt.store.list("host")}
    for host_id, entry in sorted(have.items()):
        if host_id in hosts:
            continue
        key = f"{TARGET}/{host_id}"
        last = _last(rt, key)
        failed = last is not None and last.state in ("failed", "rolled_back")
        out.append({
            "target": key, "key": key, "ask": failed,
            "title": tr("Remove {host} from the Directory", host=entry["fqdn"]),
            "reason": tr("The host is no longer part of the fleet"),
            "steps": [Step(action=UNENROLL, params={"host": host_id, "fqdn": entry["fqdn"]})],
        })  # fmt: skip
    return out


async def _realm(rt: Runtime, host_id: str, request: dict[str, Any]) -> dict[str, Any]:
    runner = rt.host_runner(host_id)
    if runner is None:
        raise JobError(tr("OpsTend does not manage {host}.", host=host_id))
    res = await runner.run(
        [OPSTEND, "realm-apply"],
        input_data=json.dumps(request).encode(),
        check=False,
        timeout=1200,
    )
    if res.code != 0:
        raise JobError(
            tr(
                "{host} could not do this: {reason}",
                host=_name(rt, host_id),
                reason=" ".join((res.stderr or res.stdout).split())[:300] or "–",
            )
        )
    try:
        out = json.loads(res.stdout)
    except ValueError:
        out = {}
    return out if isinstance(out, dict) else {}


def _ipa(rt: Runtime) -> freeipa.FreeIPA:
    connection = directory._connection(rt)
    login = directory.account_login(rt)
    if connection is None or login is None:
        raise JobError(tr("OpsTend has no account in the Directory yet."))
    return freeipa.FreeIPA(connection.config(), ca_pem=connection.ca_pem, login=login)


async def _save(rt: Runtime, host_id: str, entry: dict[str, str] | None) -> None:
    hosts = enrolled(rt)
    if entry is None:
        hosts.pop(host_id, None)
    else:
        hosts[host_id] = entry
    await rt.write({"op": "put", "kind": directory.KIND, "id": HOSTS, "data": {"hosts": hosts}})


class Enroll:
    name = ENROLL
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(directory.KIND, HOSTS), store.version("host", params["host"])]

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        if params["host"] not in candidates(self.rt):
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        return tr(
            "{host} joins the Directory's realm under its own name; people of the Directory "
            "can sign in on it. The Directory's sudo rules apply there too: whoever manages the "
            "Directory can become root on it. Time keeping and the host name stay as they are.",
            host=_name(self.rt, params["host"]),
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        host_id = params["host"]
        state = await _realm(self.rt, host_id, {"action": "status"})
        fqdn = str(state.get("fqdn") or "")
        if not fqdn:
            raise JobError(
                tr(
                    "{host} has no fully qualified name (hostname -f). Give it one, then try "
                    "again.",
                    host=_name(self.rt, host_id),
                )
            )
        if not state.get("client") and not state.get("installable"):
            raise JobError(tr("The Directory's client is not available for {host}.", host=fqdn))
        connection = directory._connection(self.rt)
        if connection is None:
            raise JobError(tr("Connect a Directory first."))
        joined_before = state.get("enrolled") or None
        with directory.explained(freeipa.REQUEST_SECONDS):
            async with _ipa(self.rt).signed_in() as call:
                env = ((await call("env", ["realm", "domain"], {})) or {}).get("result") or {}
                realm, domain = str(env.get("realm") or ""), str(env.get("domain") or "")
                existed = await freeipa.host_enrolled(call, fqdn) is not None
                if joined_before and joined_before.get("realm") != realm:
                    raise JobError(
                        tr(
                            "{host} is already in another realm ({realm}). Let it leave that "
                            "realm first.",
                            host=fqdn,
                            realm=joined_before.get("realm") or "?",
                        )
                    )
                # A host that is already in this realm keeps its key: it is only checked.
                otp = "" if joined_before else await freeipa.host_password(call, fqdn)
        result: dict[str, Any] = {"fqdn": fqdn, "realm": realm, "existed": existed,
                                  "joined": False}  # fmt: skip
        try:
            out = await _realm(self.rt, host_id, {
                "action": "join", "server": connection.hostname, "domain": domain,
                "realm": realm, "ca_pem": connection.ca_pem, "otp": otp,
            })  # fmt: skip
            result["joined"] = bool(out.get("joined"))
            if not out.get("keytab"):
                if not result["joined"]:
                    raise JobError(
                        tr(
                            "{host} is in the realm, but the Directory does not accept its "
                            "host key. Let it leave the realm, then enroll it again.",
                            host=fqdn,
                        )
                    )
                raise JobError(
                    tr(
                        "{host} joined, but the Directory did not accept its host key; it "
                        "left the realm again.",
                        host=fqdn,
                    )
                )
        except JobError:
            # The engine undoes the steps before a failed one, not the failed one itself.
            await self._undo(host_id, result)
            raise
        result["keytab"] = True
        await _save(self.rt, host_id, {"fqdn": fqdn, "realm": realm})
        return result

    async def _undo(self, host_id: str, result: dict[str, Any]) -> None:
        """Put back only what this job did: a host that was in the realm before stays."""
        if result.get("joined"):
            with suppress(JobError):
                await _realm(self.rt, host_id, {"action": "leave"})
        if not result.get("existed"):
            with suppress(freeipa.Unavailable, httpx.HTTPError, TimeoutError, JobError):
                async with _ipa(self.rt).signed_in() as call:
                    await freeipa.host_remove(call, result["fqdn"])

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return bool(result.get("keytab")) and params["host"] in enrolled(self.rt)

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        if "fqdn" in result:
            await self._undo(params["host"], result)
            await _save(self.rt, params["host"], None)


class Unenroll:
    name = UNENROLL
    category = "system"
    reversible = False

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(directory.KIND, HOSTS)]

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        if enrolled(self.rt).get(params["host"], {}).get("fqdn") != params["fqdn"]:
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        return tr("Remove the host {host} and its key from the Directory.", host=params["fqdn"])

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        with directory.explained(freeipa.REQUEST_SECONDS):
            async with _ipa(self.rt).signed_in() as call:
                await freeipa.host_remove(call, params["fqdn"])
        await _save(self.rt, params["host"], None)
        return {}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        if params["host"] in enrolled(self.rt):
            return False
        with directory.explained(freeipa.REQUEST_SECONDS):
            async with _ipa(self.rt).signed_in() as call:
                return await freeipa.host_enrolled(call, params["fqdn"]) is None

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        return None
