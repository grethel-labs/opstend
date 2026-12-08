"""System services and the slots they fill.

Everything the system itself needs is a **slot** with a replaceable provider: built
into OpsTend, run by OpsTend as an application, or somebody else's. An application is
a *system service* when its adapter says which slot it provides; every other
application is *independent*. The web app and the network map colour the two
differently (see docs/target-architecture.md).

The overview says what fills each slot today. A slot OpsTend cannot fill yet says so.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from opstend.i18n import tr
from opstend.workloads.models import Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class Slot(StrEnum):
    REMOTE_ACCESS = "remote-access"
    SECRETS = "secrets"
    IDENTITY = "identity"
    CERTIFICATES = "certificates"
    TIME = "time"
    NOTIFICATIONS = "notifications"
    AI_MODEL = "ai-model"
    CREDENTIAL_BROKER = "credential-broker"
    BACKUPS = "backups"
    VULNERABILITY_DATA = "vulnerability-data"
    STORAGE = "storage"
    PUBLIC_ENTRY = "public-entry"
    AI_ENGINE = "ai-engine"


class Provider(StrEnum):
    BUILTIN = "builtin"  # part of OpsTend
    MANAGED = "managed"  # an application OpsTend runs
    EXTERNAL = "external"  # somebody else's
    NONE = "none"  # not set up
    PLANNED = "planned"  # OpsTend cannot fill this slot yet


def titles() -> dict[Slot, str]:
    return {
        Slot.REMOTE_ACCESS: tr("Remote access (VPN)"),
        Slot.SECRETS: tr("Secrets"),
        Slot.IDENTITY: tr("Users and sign-in"),
        Slot.CERTIFICATES: tr("Certificates and DNS"),
        Slot.TIME: tr("Time"),
        Slot.NOTIFICATIONS: tr("Notifications"),
        Slot.AI_MODEL: tr("AI model"),
        Slot.CREDENTIAL_BROKER: tr("Credentials for AI"),
        Slot.BACKUPS: tr("Backups"),
        Slot.VULNERABILITY_DATA: tr("Vulnerability data"),
        Slot.STORAGE: tr("Shared storage"),
        Slot.PUBLIC_ENTRY: tr("Public access"),
        Slot.AI_ENGINE: tr("AI engine"),
    }


def role_of(adapters: dict[str, Any], workload: Workload) -> str:
    """`system` when the application fills a slot, else `app`."""
    adapter = adapters.get(workload.adapter or "")
    return "system" if adapter is not None and adapter.provides else "app"


def _running(rt: Runtime) -> list[Workload]:
    return [
        Workload.model_validate(d)
        for d in rt.store.list("workload")
        if d.get("state") != WorkloadState.REMOVED and d.get("environment") == "production"
    ]


def _provided_by(rt: Runtime, workloads: list[Workload]) -> dict[str, list[Workload]]:
    adapters = rt.adapters()
    out: dict[str, list[Workload]] = {}
    for w in workloads:
        adapter = adapters.get(w.adapter or "")
        for slot in adapter.provides if adapter else []:
            out.setdefault(slot, []).append(w)
    return out


def _served_by(rt: Runtime, url: str, candidates: list[Workload]) -> bool:
    """Whether `url` points at one of these applications (its address or its host's)."""
    where = urlsplit(url).hostname
    if not where:
        return False
    hosts = {d["id"]: d.get("address") for d in rt.store.list("host")}
    return any(
        where in {str(w.address or "").split("/")[0], hosts.get(w.host_id or "")}
        for w in candidates
    )


def overview(rt: Runtime) -> list[dict[str, Any]]:
    """What fills each slot today."""
    workloads = _running(rt)
    provided = _provided_by(rt, workloads)
    found: dict[Slot, tuple[Provider, str, str]] = {}

    vpn = rt.load_vpn()
    if vpn is not None:
        node = rt.store.get("node", vpn.hub_node) or {}
        found[Slot.REMOTE_ACCESS] = (
            Provider.BUILTIN,
            tr("OpsTend's WireGuard on {node}", node=node.get("name", vpn.hub_node)),
            "/cluster",
        )
    elif any(n.get("labels", {}).get("external") == "yes" for n in rt.store.list("node")):
        found[Slot.REMOTE_ACCESS] = (
            Provider.EXTERNAL,
            tr("A VPN you run yourself connects the other sites."),
            "/cluster",
        )
    else:
        found[Slot.REMOTE_ACCESS] = (
            Provider.NONE,
            tr("Set up when you add a host elsewhere."),
            "/infra/add",
        )

    found[Slot.SECRETS] = (Provider.BUILTIN, tr("Stored encrypted in the cluster."), "")
    accounts = len(rt.store.list("user")) or int(rt.demo)  # the demo account is not stored
    found[Slot.IDENTITY] = (
        Provider.BUILTIN,
        tr("OpsTend's own accounts: {n}", n=accounts),
        "/settings?tab=users",
    )
    found[Slot.CERTIFICATES] = (
        Provider.BUILTIN,
        tr("OpsTend's own authority, for its nodes only. No DNS."),
        "/cluster",
    )
    found[Slot.TIME] = (Provider.BUILTIN, tr("Each host's own time service."), "")
    found[Slot.BACKUPS] = (
        Provider.BUILTIN,
        tr("Every night to another host of the fleet."),
        "/apps",
    )
    from opstend import vulndata

    kind, sentence = vulndata.describe(rt)
    found[Slot.VULNERABILITY_DATA] = (Provider(kind), sentence, "/security")

    engines = provided.get(Slot.AI_ENGINE, [])
    found[Slot.AI_ENGINE] = (
        (Provider.MANAGED, tr("Run by OpsTend: {names}", names=", ".join(w.name for w in engines)),
         "/apps")
        if engines
        else (Provider.NONE, tr("The AI model service runs its engine itself."), "/apps")
    )  # fmt: skip

    channel = rt.notification_channel
    if channel.enabled:
        managed = _served_by(rt, channel.url, provided.get(Slot.NOTIFICATIONS, []))
        server = urlsplit(channel.url).hostname or ""
        found[Slot.NOTIFICATIONS] = (
            Provider.MANAGED if managed else Provider.EXTERNAL,
            tr("{kind} at {server}", kind=channel.kind, server=server),
            "/settings?tab=notifications",
        )
    else:
        found[Slot.NOTIFICATIONS] = (
            Provider.NONE,
            tr("Your phone hears nothing yet."),
            "/settings?tab=notifications",
        )

    active = rt.ai.usable(rt.ai.active)
    if active is not None:
        from opstend import model_service

        runs = model_service.load(rt)
        managed = (runs is not None and runs.provider == active.id) or _served_by(
            rt, active.url or "", provided.get(Slot.AI_MODEL, [])
        )
        found[Slot.AI_MODEL] = (
            Provider.MANAGED if managed else Provider.EXTERNAL,
            tr("Zorec uses {name}.", name=active.model or active.label),
            "/settings?tab=ai",
        )
    else:
        found[Slot.AI_MODEL] = (
            Provider.NONE,
            tr("Zorec works without a model."),
            "/settings?tab=ai",
        )

    for slot in (Slot.CREDENTIAL_BROKER, Slot.STORAGE):
        found[slot] = (Provider.PLANNED, tr("OpsTend cannot provide this yet."), "")

    from opstend.entry import service as entry

    found[Slot.PUBLIC_ENTRY] = entry.slot_state(rt.store, dict(rt.adapters()))

    names = {d["id"]: d.get("name", d["id"]) for d in rt.store.list("host")}
    names_of_slots = titles()
    out = []
    for slot in Slot:
        kind, detail, link = found[slot]
        apps = [
            {"id": w.id, "name": w.name, "host_name": names.get(w.host_id or ""), "state": w.state}
            for w in provided.get(slot, [])
        ]
        # An application that fills a slot counts, even if nothing is pointed at it yet.
        if apps and kind in (Provider.NONE, Provider.PLANNED):
            kind, detail = Provider.MANAGED, tr("Installed; nothing uses it yet.")
        out.append(
            {
                "slot": slot,
                "title": names_of_slots[slot],
                "provider": kind,
                "detail": detail,
                "link": link,
                "applications": apps,
            }
        )
    return out
