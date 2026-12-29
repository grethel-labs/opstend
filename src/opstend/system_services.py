"""System services and the slots they fill.

Everything the system itself needs is a **slot** with a replaceable provider: built
into OpsTend, run by OpsTend as an application, or somebody else's. An application is
a *system service* when its adapter says which slot it provides; every other
application is *independent*. The web app and the network map colour the two
differently (see docs/target-architecture.md).

The overview says what fills each slot today, read from the same settings the slot's
own page uses: where the secrets of applications really are, which provider people
sign in with, where backups are copied to, which model Zorec asks. Each slot lists the
applications that offer it, and whether OpsTend uses each one now. A slot OpsTend
cannot fill yet says so.

Several slots also have a built-in provider today; docs/target-architecture.md says
which of them are decided to go (one provider per slot, run as a container) and what
stays built in as core. The overview reports the code as it is.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from opstend.core.host_names import node_names
from opstend.i18n import tr
from opstend.workloads.models import Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.runtime import Runtime
    from opstend.zorec.providers import ProviderConfig


class Slot(StrEnum):
    REMOTE_ACCESS = "remote-access"
    SECRETS = "secrets"
    IDENTITY = "identity"
    CERTIFICATES = "certificates"
    DIRECTORY = "directory"
    TIME = "time"
    NOTIFICATIONS = "notifications"
    AI_MODEL = "ai-model"
    CREDENTIAL_BROKER = "credential-broker"
    BACKUPS = "backups"
    VULNERABILITY_DATA = "vulnerability-data"
    STORAGE = "storage"
    PUBLIC_ENTRY = "public-entry"
    AI_ENGINE = "ai-engine"
    PEOPLE_VAULT = "password-manager"  # where people keep their passwords


class Provider(StrEnum):
    BUILTIN = "builtin"  # part of OpsTend
    MANAGED = "managed"  # an application OpsTend runs
    EXTERNAL = "external"  # somebody else's
    NONE = "none"  # not set up
    PLANNED = "planned"  # OpsTend cannot fill this slot yet


# An application in one of these states does not serve its slot now.
DOWN = {WorkloadState.STOPPED, WorkloadState.FAILED, WorkloadState.EXPIRED}
DEFAULT_PORTS = {"https": 443, "http": 80, "smtp": 25}


def titles() -> dict[Slot, str]:
    return {
        Slot.REMOTE_ACCESS: tr("Remote access (VPN)"),
        Slot.SECRETS: tr("Secrets"),
        Slot.IDENTITY: tr("Users and sign-in"),
        Slot.CERTIFICATES: tr("Certificates and DNS"),
        Slot.DIRECTORY: tr("Linux directory, DNS and certificates"),
        Slot.TIME: tr("Time"),
        Slot.NOTIFICATIONS: tr("Notifications"),
        Slot.AI_MODEL: tr("AI model"),
        Slot.CREDENTIAL_BROKER: tr("Credentials for AI"),
        Slot.BACKUPS: tr("Backups"),
        Slot.VULNERABILITY_DATA: tr("Vulnerability data"),
        Slot.STORAGE: tr("Shared storage"),
        Slot.PUBLIC_ENTRY: tr("Public access"),
        Slot.AI_ENGINE: tr("AI engine"),
        Slot.PEOPLE_VAULT: tr("Password manager"),
    }


def provides(adapters: dict[str, Any], workload: Workload) -> list[str]:
    """The slots an application offers: by its adapter, or, when that adapter is no
    longer known, by the adapter it was installed from.
    """
    adapter = adapters.get(workload.adapter or "")
    if adapter is not None:
        return [str(s) for s in adapter.provides]
    return [str(s) for s in (workload.definition or {}).get("provides") or []]


def role_of(adapters: dict[str, Any], workload: Workload) -> str:
    """`system` when the application fills a slot, else `app`."""
    return "system" if provides(adapters, workload) else "app"


@dataclass
class Filled:
    """What fills one slot now. `using`: the applications OpsTend runs that serve it."""

    provider: Provider
    sentences: list[str]
    link: str = ""
    using: list[Workload] = field(default_factory=list)
    # Nothing but "not set up": an application that offers the slot says more.
    idle: bool = False

    @property
    def detail(self) -> str:
        return " ".join(self.sentences)


class _Fleet:
    """What the slots are read from, read once per overview."""

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.adapters = dict(rt.adapters())
        self.workloads = [
            Workload.model_validate(d)
            for d in rt.store.list("workload")
            if d.get("state") != WorkloadState.REMOVED
            and d.get("environment", "production") == "production"
        ]
        self.hosts = {d["id"]: d for d in rt.store.list("host")}
        # As people know them (`core.host_names`); the hosts themselves keep their own.
        self.names = {d["id"]: d.get("name") for d in rt.store.list("host")}
        self.names.update(node_names(rt.store.list("node")))
        self.nodes = [n for n in rt.store.list("node") if n.get("state") != "left"]
        from opstend.entry import service as entry

        self.published = {
            p.hostname.lower(): p.workload_id
            for p in entry.publications(rt.store)
            if p.state == "live" and p.workload_id
        }

    def host_name(self, w: Workload) -> str:
        return str(self.names.get(w.host_id or "") or w.host_id or "")

    def workload(self, workload_id: str) -> Workload | None:
        return next((w for w in self.workloads if w.id == workload_id), None)

    def offering(self, slot: Slot) -> list[Workload]:
        return [w for w in self.workloads if str(slot) in provides(self.adapters, w)]

    def serving(self, url: str) -> list[Workload]:
        """The applications OpsTend runs that answer at this address: by a name the
        public entry serves for them, or by their host's address (or name) and a port
        they publish.
        """
        parts = urlsplit(url)
        try:
            port = parts.port or DEFAULT_PORTS.get(parts.scheme)
        except ValueError:
            return []
        return self.serving_at(parts.hostname or "", port)

    def serving_at(self, where: str, port: int | None) -> list[Workload]:
        where = where.strip("[]").lower()
        if not where:
            return []
        if (wid := self.published.get(where)) and (found := self.workload(wid)):
            return [found]
        from opstend.workloads.plan import published

        out = []
        for w in self.workloads:
            # Its own host, and the server that passes its ports on where that is another.
            hosts = [self.hosts.get(x or "", {}) for x in (w.host_id, w.reached_on())]
            names = {str(w.address or "").split("/")[0]}
            names |= {str(h.get(key) or "") for h in hosts for key in ("address", "name")}
            if where not in {str(n).lower() for n in names if n}:
                continue
            if port is None or (port, "tcp") in published(w):
                out.append(w)
        return out

    def down(self, using: list[Workload]) -> list[str]:
        return [
            tr("{name} is not running now.", name=w.name)
            for w in using
            if WorkloadState(w.state) in DOWN
        ]


def _server(url: str) -> str:
    return urlsplit(url).hostname or url


# -- each slot -------------------------------------------------------------------------


def _remote_access(f: _Fleet) -> Filled:
    vpn = f.rt.load_vpn()
    elsewhere = [n for n in f.nodes if (n.get("labels") or {}).get("external") == "yes"]
    peers = vpn.peers if vpn is not None else []
    through_ours = {p.node_id for p in peers if p.node_id} | {p.address for p in peers}
    ours = [n for n in elsewhere if n["id"] in through_ours or n.get("address") in through_ours]
    own = len(elsewhere) - len(ours)
    if vpn is not None:
        hub = next((n for n in f.nodes if n["id"] == vpn.hub_node), {})
        sentences = [
            tr("OpsTend's WireGuard on {node}.", node=hub.get("name", vpn.hub_node)),
            tr("Hosts connected through it: {n}.", n=len(ours)),
        ]
        if own:
            sentences.append(tr("Hosts elsewhere through a VPN of your own: {n}.", n=own))
        return Filled(Provider.BUILTIN, sentences, "/cluster")
    if own:
        return Filled(
            Provider.EXTERNAL,
            [
                tr("A VPN you run yourself connects the other sites."),
                tr("Hosts connected through it: {n}.", n=own),
            ],
            "/cluster",
        )
    return Filled(
        Provider.NONE, [tr("Set up when you add a host elsewhere.")], "/infra/add", idle=True
    )


def _secrets(f: _Fleet) -> Filled:
    from opstend import secretstore
    from opstend.secrets import HELD_OUTSIDE

    kind, description, link = secretstore.slot_state(f.rt)
    provider = Provider(kind)
    settings = secretstore.load(f.rt)
    runs = f.workload(settings.workload) if provider == Provider.MANAGED else None
    using = [runs] if runs is not None else []
    sentences = [description]
    if provider in (Provider.MANAGED, Provider.EXTERNAL):
        if provider == Provider.EXTERNAL and settings.address:
            sentences[0] = tr(
                "Your own OpenBao or Vault at {server} holds the secrets of applications and "
                "services.",
                server=_server(settings.address),
            )
        sentences.append(
            tr(
                "OpsTend's own access to it stays in the built-in store, so restoring it "
                "never depends on it."
            )
        )
    docs = secretstore.movable(f.rt)
    left = sum(1 for d in docs if d.get("held") != HELD_OUTSIDE)
    if left:
        sentences.append(
            tr("Still in the built-in store: {n} of {total}.", n=left, total=len(docs))
        )
    return Filled(provider, sentences + f.down(using), link, using)


def _identity(f: _Fleet) -> Filled:
    from opstend.identity import oidc

    accounts = len(f.rt.store.list("user")) or int(f.rt.demo)  # the demo account is not stored
    link = "/settings?tab=users"
    settings = oidc.load(f.rt.store)
    if not (settings.enabled and settings.issuer):
        return Filled(Provider.BUILTIN, [tr("OpsTend's own accounts: {n}", n=accounts)], link)
    server = _server(settings.issuer)
    using = f.serving(settings.issuer)
    sentences = [
        tr("Sign-in through {name} at {server}.", name=settings.label, server=server)
        if settings.label and settings.label != server
        else tr("Sign-in through {server}.", server=server),
        tr(
            "OpsTend's own accounts stay as the way in when the provider cannot be reached: {n}.",
            n=accounts,
        ),
        *f.down(using),
    ]
    return Filled(Provider.MANAGED if using else Provider.EXTERNAL, sentences, link, using)


def _ai_engine(f: _Fleet) -> Filled:
    engines = f.offering(Slot.AI_ENGINE)
    if not engines:
        return Filled(Provider.NONE, [tr("The AI model service runs its engine itself.")], "/apps")
    return Filled(
        Provider.MANAGED,
        [tr("Run by OpsTend: {names}", names=", ".join(w.name for w in engines)), *f.down(engines)],
        "/apps",
        engines,
    )


def _password_manager(f: _Fleet) -> Filled:
    from opstend.subscriptions.vault import setup

    offered = f.offering(Slot.PEOPLE_VAULT)
    if setup.connection(f.rt) is None or not offered:
        said = tr(
            "OpsTend reads no password manager: credentials of subscriptions are entered in OpsTend."
        )
        return Filled(Provider.NONE, [said], "/apps", idle=bool(offered))
    names = ", ".join(w.name for w in offered)
    said = tr(
        "OpsTend reads the subscription credentials shared with it from {names}.", names=names
    )
    return Filled(Provider.MANAGED, [said, *f.down(offered)], "/apps", offered)


def _backups(f: _Fleet) -> Filled:
    from opstend.workloads import locations

    linux = {
        n.get("host_id")
        for n in f.nodes
        if f.hosts.get(n.get("host_id") or "", {}).get("platform") == "linux"
    }
    sentences = [
        tr("Every night, or as set for each application, to another host of the fleet.")
        if len(linux) > 1
        else tr(
            "Every night, or as set for each application, on the same host: there is no "
            "second host to copy to."
        )
    ]
    found = locations.targets(f.rt.store)
    for place, _keep in found:
        sentences.append(
            tr(
                "A copy goes outside the fleet, encrypted, to {name} ({kind}).",
                name=place.name,
                kind=place.kind,
            )
        )
    if not found:
        sentences.append(tr("No copy outside the fleet yet."))
    return Filled(Provider.BUILTIN, sentences, "/settings?tab=storage")


def _vulnerability_data(f: _Fleet) -> Filled:
    from opstend import vulndata

    kind, description = vulndata.describe(f.rt)
    provider = Provider(kind)
    settings = vulndata.load(f.rt)
    runs = f.workload(settings.workload) if provider == Provider.MANAGED else None
    using = [runs] if runs is not None else []
    sentences = [
        tr(
            "The service OpsTend runs on {host}, at {address}.",
            host=f.host_name(runs),
            address=settings.address,
        )
        if runs is not None
        else description
    ]
    if provider != Provider.NONE and (gap := vulndata.gap_sentence(f.rt)):
        sentences.append(gap)
    return Filled(provider, sentences + f.down(using), "/security", using)


def _notifications(f: _Fleet) -> Filled:
    from opstend import webpush

    channel = f.rt.notification_channel
    link = "/settings?tab=notifications"
    kind: Provider | None = None
    sentences: list[str] = []
    using: list[Workload] = []
    if channel.enabled and (problem := channel.problem()):
        sentences.append(tr("Nothing is sent: {problem}", problem=problem))
    elif channel.enabled:
        if channel.kind == "email":
            using = f.serving_at(channel.smtp_host, channel.smtp_port)
            sentences.append(
                tr("E-mail through the mail server {server}.", server=channel.smtp_host)
            )
        elif channel.kind == "ntfy":
            using = f.serving(channel.url)
            sentences.append(
                tr("Push messages through ntfy at {server}.", server=_server(channel.url))
            )
        else:
            using = f.serving(channel.url)
            sentences.append(tr("A webhook to {server}.", server=_server(channel.url)))
        kind = Provider.MANAGED if using else Provider.EXTERNAL
        sentences += f.down(using)
    browsers = len(f.rt.store.list(webpush.KIND))
    if browsers:
        sentences.append(tr("Browsers that receive notifications: {n}.", n=browsers))
        kind = kind or Provider.BUILTIN
    if kind is None:
        if sentences:
            return Filled(Provider.NONE, sentences, link)
        return Filled(Provider.NONE, [tr("Your phone hears nothing yet.")], link, idle=True)
    return Filled(kind, sentences, link, using)


def _ai_model(f: _Fleet) -> Filled:
    from opstend import model_service

    ai = f.rt.ai
    runs = model_service.load(f.rt)
    link = "/settings?tab=ai"

    def source(cfg: ProviderConfig) -> list[Workload]:
        if runs is not None and runs.provider == cfg.id and (w := f.workload(runs.workload)):
            return [w]
        return f.serving(cfg.url or "")

    active = ai.usable(ai.active)
    if active is None:
        return Filled(Provider.NONE, [tr("Zorec works without a model.")], link, idle=True)
    model = active.model or active.label
    using = source(active)
    if using:
        first = tr(
            "Zorec uses {model} through {name}, which OpsTend runs on {host}.",
            model=model,
            name=using[0].name,
            host=f.host_name(using[0]),
        )
    elif active.url:
        first = tr("Zorec uses {model} at {server}.", model=model, server=_server(active.url))
    else:
        first = tr("Zorec uses {name}.", name=model)
    sentences = [first]
    fallback = ai.usable(ai.fallback) if ai.fallback != ai.active else None
    spare: list[Workload] = []
    if fallback is not None:
        spare = source(fallback)
        sentences.append(
            tr(
                "If it does not answer, Zorec turns to {model}.",
                model=fallback.model or fallback.label,
            )
        )
    sentences += f.down(using)
    kind = Provider.MANAGED if using else Provider.EXTERNAL
    shown = {w.id for w in using}
    return Filled(kind, sentences, link, using + [w for w in spare if w.id not in shown])


def _public_entry(f: _Fleet) -> Filled:
    from opstend.entry import service as entry

    kind, detail, link = entry.slot_state(f.rt.store, f.adapters)
    using = entry.entries(f.rt.store, f.adapters)
    return Filled(Provider(kind), [detail], link, using)


def overview(rt: Runtime) -> list[dict[str, Any]]:
    """What fills each slot today, and the applications that offer it."""
    from opstend import directory, i18n
    from opstend.workloads import panel_run

    f = _Fleet(rt)
    provider, description = directory.describe(rt)
    found: dict[Slot, Filled] = {
        Slot.REMOTE_ACCESS: _remote_access(f),
        Slot.SECRETS: _secrets(f),
        Slot.IDENTITY: _identity(f),
        Slot.DIRECTORY: Filled(Provider(provider), [description]),
        Slot.CERTIFICATES: Filled(
            Provider.BUILTIN,
            [tr("OpsTend's own authority, for its nodes only. No DNS.")],
            "/cluster",
        ),
        Slot.TIME: Filled(Provider.BUILTIN, [tr("Each host's own time service.")]),
        Slot.NOTIFICATIONS: _notifications(f),
        Slot.AI_MODEL: _ai_model(f),
        Slot.AI_ENGINE: _ai_engine(f),
        Slot.PEOPLE_VAULT: _password_manager(f),
        Slot.BACKUPS: _backups(f),
        Slot.VULNERABILITY_DATA: _vulnerability_data(f),
        Slot.PUBLIC_ENTRY: _public_entry(f),
    }
    for slot in (Slot.CREDENTIAL_BROKER, Slot.STORAGE):
        found[slot] = Filled(Provider.PLANNED, [tr("OpsTend cannot provide this yet.")], idle=True)

    names_of_slots = titles()
    out = []
    for slot in Slot:
        filled = found[slot]
        used = {w.id for w in filled.using}
        # What offers the slot, and what serves it without saying so (an identity
        # provider OpsTend runs from an adapter of your own, say).
        offering = f.offering(slot)
        known = {w.id for w in offering}
        listed = offering + [w for w in filled.using if w.id not in known]
        apps = [
            {
                "id": w.id,
                "name": w.name,
                "host_name": f.host_name(w) or None,
                "state": w.state,
                "in_use": w.id in used,
                # The pages it brings into the web app (panel), listed under its slot.
                "pages": panel_run.pages_of(rt, w.id, i18n.current.get()),
            }
            for w in listed
        ]
        kind, detail = filled.provider, filled.detail
        # An application that fills a slot counts, even if nothing is pointed at it yet.
        if (
            apps
            and kind in (Provider.NONE, Provider.PLANNED)
            and slot not in (Slot.SECRETS, Slot.VULNERABILITY_DATA, Slot.DIRECTORY)
        ):
            kind = Provider.MANAGED
            detail = i18n.joined(
                [tr("Installed; nothing uses it yet."), *([] if filled.idle else filled.sentences)],
                " ",
            )
        out.append(
            {
                "slot": slot,
                "title": names_of_slots[slot],
                "provider": kind,
                "detail": detail,
                "link": filled.link,
                "applications": apps,
            }
        )
    return out
