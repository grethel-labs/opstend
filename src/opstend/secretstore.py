"""The secrets slot: OpenBao holds the secrets of applications and services.

- **managed** (what a new OpsTend does by itself): OpenBao, run by OpsTend as a system
  service on a suitable host, sealed and backed up like any application; recovered on
  another host from its backup when its host is gone.
- **external**: your own OpenBao or HashiCorp Vault. Nothing is installed.

OpsTend keeps only its own access data built in (`opstend.secrets.ACCESS_DATA`): what it
needs to sign people in, reach and change hosts, notify, restore backups, and open or restore OpenBao -
the way into OpenBao (its address, the certificate to trust, OpsTend's AppRole), the
unseal key shares in automatic mode, the secrets of the application that runs OpenBao,
and the credentials of the storage outside the fleet. So repairing or restoring OpenBao
never needs OpenBao.

A fleet updated from a version that kept the secrets of applications in the built-in
store (`provider == "builtin"`, the state before the move) keeps working as before until
the job that moves them into OpenBao runs; OpsTend offers that job by itself (`ensure`),
with a preview, a check and a way back.

**Unsealing** after a restart of OpenBao: automatically by OpsTend (convenient; whoever
takes over a controller can open OpenBao too), or by a person (the shares are shown
once when OpenBao is set up; afterwards OpsTend only passes on what a person types and
keeps nothing). While OpenBao is sealed or down, running applications keep running;
what would start or move one that needs a secret waits and says why.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import time
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from opstend import carrier, i18n, openbao, webtls
from opstend.core.host_names import name_of
from opstend.core.jobs import Job, JobState, StepState
from opstend.i18n import said, tr, trn
from opstend.secrets import HELD_OUTSIDE, NotReady, access_purpose, outside_path
from opstend.selfmanage import attempts
from opstend.workloads.models import Workload

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.secrets")

CONFIG = "secrets.provider"  # store meta
CREDENTIALS = "openbao-approle"
SHARES = "openbao-unseal"
SHOW_ONCE = "openbao-unseal-once"
TLS_SETTING = "tls_key"


ADAPTER = "openbao"
TARGET = "secrets/openbao"
OFFERED = "secrets.offered"  # store meta: the move of an updated fleet was offered
# From this version on, a node reads every secret of applications and services from
# OpenBao. The previous release did so only for applications, once the slot was active.
FEATURE = "openbao-only"


class Settings(BaseModel):
    # builtin: an updated fleet before its secrets moved into OpenBao (no meta stored).
    # managed with no address: OpsTend is setting OpenBao up. external with no address:
    # a person chose their own and has not entered it yet.
    provider: Literal["builtin", "managed", "external"] = "builtin"
    address: str = Field(default="", max_length=300)
    ca_pem: str = Field(default="", max_length=20000)
    workload: str = ""  # managed: the application that runs it
    unseal: Literal["auto", "manual", "external"] = "auto"
    shares: int = Field(default=1, ge=1, le=10)
    threshold: int = Field(default=1, ge=1, le=10)
    # Application secrets go to OpenBao (after it was set up and the move was done).
    active: bool = False
    # The first account, which chose on the setup screen that OpsTend runs OpenBao: that
    # choice approves the setup, also when the policy lets a person decide on deployments.
    chosen_by: str = ""


# What the demo shows: OpenBao run by OpsTend (its secrets stay in the store, `router`).
DEMO = Settings(provider="managed", address="https://10.20.10.13:8200", workload="openbao",
                active=True)  # fmt: skip


def load(rt: Runtime) -> Settings:
    raw = rt.store.meta(CONFIG)
    if raw:
        return Settings.model_validate_json(raw)
    return DEMO.model_copy() if rt.demo else Settings()


async def save(rt: Runtime, settings: Settings) -> None:
    await rt.write({"op": "meta", "key": CONFIG, "value": settings.model_dump_json()})


def _credentials(rt: Runtime) -> dict[str, str]:
    try:
        return dict(json.loads(rt.vault.reveal(CREDENTIALS)))
    except KeyError:
        return {}


_clients: dict[str, openbao.Client] = {}


def client(rt: Runtime, settings: Settings | None = None) -> openbao.Client | None:
    """OpenBao, signed in as OpsTend, or None while the slot is built in (and in the demo)."""
    settings = settings or load(rt)
    if rt.demo or settings.provider == "builtin" or not settings.address:
        return None  # the demo only shows OpenBao; it reaches no network
    creds = _credentials(rt)
    key = f"{settings.address}|{creds.get('role_id')}|{len(settings.ca_pem)}"
    found = _clients.get(key)
    if found is None:
        found = openbao.Client(
            settings.address,
            settings.ca_pem,
            role_id=creds.get("role_id", ""),
            secret_id=creds.get("secret_id", ""),
            pinned=settings.provider == "managed",
        )
        _clients.clear()
        _clients[key] = found
    found.guard = partial(_not_while_restored, rt)
    return found


def _not_while_restored(rt: Runtime) -> None:
    """Refuses to store in OpenBao while it is restored (`secrets_carry`)."""
    from opstend import secrets_carry

    if secrets_carry.pending(rt.store):
        raise openbao.Unavailable(secrets_carry.being_restored())


def providers(rt: Runtime) -> set[str]:
    """Applications that fill the secrets slot: their own secrets are OpsTend's access
    data, so OpenBao can always be started again.
    """
    adapters = rt.adapters()
    out = set()
    for doc in rt.store.list("workload"):
        adapter = adapters.get(doc.get("adapter") or "")
        if adapter is not None and "secrets" in adapter.provides:
            out.add(f"workload/{doc['id']}")
    return out


def belongs_in_openbao(owner: str, keep: set[str]) -> bool:
    """Whether a secret of this owner lives in OpenBao (`keep`: `providers`)."""
    return bool(owner) and access_purpose(owner) is None and owner not in keep


def left_over(host: str, volume: str) -> str:
    """The OpenBao of an earlier installation is in the way: what a person can do. OpsTend
    removes nothing: somebody may still need the secrets in that volume."""
    return tr(
        "OpenBao on {host} already holds the data of an earlier installation, in the Podman "
        "volume {volume}. OpsTend has no access to it and deletes nothing. If you no longer "
        "need that data, run these as root on {host}. To keep a copy first: {keep} . To remove "
        "it, together with the container that uses it: {remove} . Then set OpenBao up again. If "
        "you still need it, use your own OpenBao or Vault instead (Settings, Secrets; decline "
        "a job that waits to set OpenBao up first).",
        host=host,
        volume=volume,
        keep=f"podman volume export {volume} --output {volume}.tar",
        remove=f"podman volume rm --force {volume}",
    )


def _left_over_here(rt: Runtime, settings: Settings) -> str:
    """`left_over` with the host and volume of the OpenBao OpsTend is setting up."""
    doc = rt.store.get("workload", settings.workload) or {}
    volume = next(v["name"] for s in doc["services"] for v in s["volumes"])
    return left_over(
        name_of(rt.store, str(doc.get("host_id") or "")) or "?",
        f"opstend-{settings.workload}-{volume}",
    )


def not_ready(rt: Runtime, settings: Settings | None = None, *, full: bool = False) -> str:
    """Why a secret cannot be stored in OpenBao yet, in words; "" once it can. `full`: for
    Settings, Secrets, the one place that says all of it; elsewhere a leftover volume is
    only pointed to."""
    settings = settings or load(rt)
    if settings.active or settings.provider == "builtin":
        return ""
    if settings.provider == "external" and not settings.address:
        return tr(
            "Secrets are kept in your own OpenBao or Vault, and it is not entered yet. "
            "Enter it under Settings, Secrets."
        )
    problem = setup_problem(rt)
    same = getattr(left_over("", ""), "template", "")
    if not full and getattr(problem, "template", None) == same:
        return tr(
            "OpenBao, which keeps the secrets, is not set up: an earlier installation left "
            "its data behind. Settings, Secrets says what to do."
        )
    if problem:
        return tr(
            "OpenBao, which keeps the secrets, could not be set up yet: {problem}",
            problem=problem,
        )
    return tr("OpenBao, which keeps the secrets, is being set up. Try again in a few minutes.")


def router(rt: Runtime) -> Any:
    """For `Vault.outside`: OpenBao's client for every secret that is not OpsTend's own
    access data; None for that access data, and for an updated fleet before its move.
    """

    def outside(owner: str, reading: bool = False) -> openbao.Client | None:
        if rt.demo or not belongs_in_openbao(owner, providers(rt)):
            return None  # the demo has no OpenBao: it keeps its few secrets here
        settings = load(rt)
        if settings.active or (reading and settings.address):
            return client(rt, settings)
        if settings.provider == "builtin":
            return None  # an updated fleet works as before until its move
        raise NotReady(not_ready(rt, settings))

    return outside


# -- what the page shows ---------------------------------------------------------------


def movable(rt: Runtime) -> list[dict[str, Any]]:
    """The stored secrets that live in OpenBao, or are to move there."""
    keep = providers(rt)
    return [d for d in rt.store.list("secret") if belongs_in_openbao(str(d.get("owner", "")), keep)]


def access_data(rt: Runtime) -> list[dict[str, Any]]:
    """OpsTend's own access data: how many secrets, for which purpose (never a value)."""
    keep = providers(rt)
    counts: dict[str, int] = {}
    for doc in rt.store.list("secret"):
        owner = str(doc.get("owner", ""))
        purpose = "open OpenBao" if owner in keep else access_purpose(owner)
        if purpose is not None:
            counts[purpose] = counts.get(purpose, 0) + 1
    words = {
        "sign in": tr("Sign people in"),
        "reach hosts": tr("Reach and change hosts"),
        "notify": tr("Notify"),
        "restore backups": tr("Restore backups"),
        "open OpenBao": tr("Open OpenBao"),
        "restore OpenBao": tr("Restore OpenBao"),
    }
    return [{"purpose": k, "title": words[k], "count": counts[k]} for k in words if k in counts]


def overview(rt: Runtime) -> dict[str, Any]:
    settings = load(rt)
    docs = movable(rt)
    # The demo shows OpenBao as it would be; its secrets stay here (`router`).
    held = (
        len(docs)
        if rt.demo and settings.active
        else sum(1 for d in docs if d.get("held") == HELD_OUTSIDE)
    )
    host = ""
    if settings.provider == "managed" and settings.workload:
        doc = rt.store.get("workload", settings.workload) or {}
        host = name_of(rt.store, str(doc.get("host_id") or ""))
    state: dict[str, Any] = {
        **settings.model_dump(exclude={"ca_pem"}),
        "host": host,
        "has_credentials": bool(_credentials(rt)),
        "secrets": {"total": len(docs), "in_openbao": held, "built_in": len(docs) - held},
        "access_data": access_data(rt),
        "shares_to_show": rt.store.get("secret", SHOW_ONCE) is not None,
        "status": None,
        "problem": "",
        "not_ready": not_ready(rt, settings, full=True),
        "setting_up": setting_up(rt) is not None,
        "waiting": waiting(rt) if held else [],
    }
    if rt.demo and settings.active:
        state["status"] = openbao.Status(True, False, version="2.7.2").__dict__
        return state
    if not settings.active and held < len(docs):
        state["problem"] = behind(rt)  # the move waits for every node to be updated
    bao = client(rt, settings)
    if bao is not None:
        try:
            status = bao.status()
            state["status"] = status.__dict__
        except openbao.Unavailable as exc:
            state["problem"] = said(exc)
    return state


def waiting(rt: Runtime) -> list[str]:
    """Names of the applications whose secrets are in OpenBao."""
    owners = {
        str(d["owner"]).removeprefix("workload/")
        for d in rt.store.list("secret")
        if d.get("held") == HELD_OUTSIDE
    }
    names = {d["id"]: d.get("name", d["id"]) for d in rt.store.list("workload")}
    return sorted(names.get(o, o) for o in owners)


# -- setting up ------------------------------------------------------------------------


def server_certificate(address: str) -> tuple[str, str]:
    """A certificate of its own for OpenBao, and its key. OpsTend trusts exactly this
    certificate; it is not from the cluster's authority, so the container that holds
    the key can never pass for a node.
    """
    cert, key = webtls.make([address])
    return cert.decode(), key.decode()


PORT = 8200
SETUP_PROBLEM = "secrets.setup_problem"  # store meta: why no setup job could be made
SETUP_WORKLOAD = "secrets.setup_workload"  # store meta: the application `setup` made


def setting_up(rt: Runtime) -> Job | None:
    """The job that sets OpenBao up or moves secrets into it, while it is open."""
    return next(
        (j for j in rt.engine.list(open_only=True) if j.target == TARGET),
        None,
    )


def last_setup(rt: Runtime) -> Job | None:
    """The newest job of the secrets slot, open or not."""
    jobs = [j for j in rt.engine.list() if j.target == TARGET]
    return max(jobs, key=lambda j: j.created_at) if jobs else None


def setup_attempts(rt: Runtime) -> attempts.Attempts:
    """The current run of failed setup jobs (see selfmanage.attempts)."""
    jobs = [j for j in rt.engine.list() if j.target == TARGET and j.steps
            and j.steps[0].action == "workload.deploy"]  # fmt: skip
    retry = attempts.offered(rt.store.meta(attempts.RETRIES), TARGET)
    return attempts.series(jobs, retried={retry} if retry else set(),
                           since=attempts.fixed_at(rt.engine.list()))  # fmt: skip


def attempts_incident(rt: Runtime) -> Any:
    """Once OpsTend stopped trying by itself: one incident with the step that failed, its
    last error and the job that tries again when a person approves it. None otherwise."""
    from opstend.core.models import Severity
    from opstend.selfmanage.reconciler import Incident

    job = setting_up(rt)
    retry = attempts.offered(rt.store.meta(attempts.RETRIES), TARGET)
    if job is None or job.id != retry or job.state != JobState.AWAITING_APPROVAL:
        return None
    tries = setup_attempts(rt)
    return Incident(
        f"setup:{TARGET}",
        TARGET,
        tr("OpenBao could not be set up"),
        tr(
            "{summary}. OpsTend stopped trying by itself. Look at the job, fix the cause if "
            "you can, then approve it to try again.",
            summary=attempts.summary("OpenBao", tries),
        ),
        Severity.HIGH,
        "waiting",
        job_id=job.id,
    )


def carrier_moved(rt: Runtime) -> Any:
    """OpsTend's guest runs on another server now, and OpenBao is still on the old one:
    said once, as it is. None otherwise."""
    from opstend.core.models import Severity
    from opstend.selfmanage.reconciler import Incident

    w = next((w for w in rt.store.list("workload") if w.get("adapter") == "openbao"), None)
    if w is None or not carrier.recorded(rt.store):
        return None
    fleet = rt.fleet()
    guests = fleet.guests()
    hosts = {h.id: h.name for h in fleet.hosts()}
    for node in fleet.nodes():
        if node.host_id != w.get("host_id"):
            continue
        if not carrier.is_carrier(rt.store, node, rt.seen_from.get(node.id)):
            continue
        new = carrier.moved_to(rt.store, node, guests)
        if new is None:
            continue
        return Incident(
            "carrier:moved",
            TARGET,
            tr("OpsTend's own container runs on another server now"),
            tr(
                "{new} runs it now. OpenBao stays on {old}: it keeps running and can be "
                "managed as before. Nothing new of OpsTend's own services is placed there.",
                new=hosts.get(new, new),
                old=name_of(rt.store, str(node.host_id)),
            ),
            Severity.LOW,
            "needs_operator",
        )
    return None


def setup_problem(rt: Runtime) -> str:
    """Why OpenBao is not set up, in words: no host could take it, or what the last job
    that set it up said when it failed. "" while nothing went wrong.
    """
    settings = load(rt)
    if settings.active:
        return ""
    stored = rt.store.meta(SETUP_PROBLEM) or ""
    if stored:
        # Kept with its template, so each reader sees it in their language.
        return str(i18n.localize(json.loads(stored)).get("text", ""))
    job = last_setup(rt)
    if job is None or job.state not in (JobState.FAILED, JobState.ROLLED_BACK):
        return ""
    from opstend.workloads.prep_diagnostics import job_problem

    error = job_problem(job) or next(
        (i18n.stored(s.error, s.i18n.get("error")) for s in job.steps if s.error), None
    )
    return error or job.message or tr("The job failed.")


def choose_host(rt: Runtime, w: Workload, found: Any) -> tuple[str | None, str]:
    """The host OpenBao runs on, picked like any system service: one with room for it,
    whose node is healthy and a full member (or the server that carries OpsTend's own
    guest, see `opstend.carrier`), at home before elsewhere, a controller's machine
    before others. Returns the host, or None and why there is none.
    """
    from opstend.core.models import NodeState, Trust, trust_of
    from opstend.workloads.plan import candidates, reservations

    fleet = rt.fleet()
    others = [Workload.model_validate(d) for d in rt.store.list("workload") if d["id"] != w.id]
    ranked = candidates(w, fleet.hosts(), [], reservations(others), found.architectures, others)
    nodes: dict[str, list[Any]] = {}
    for n in fleet.nodes():
        if n.host_id:
            nodes.setdefault(n.host_id, []).append(n)
    voters = set(rt.raft.voters)
    guests = fleet.guests()

    def usable_carrier(n: Any) -> bool:
        return (carrier.is_carrier(rt.store, n, rt.seen_from.get(n.id))
                and carrier.moved_to(rt.store, n, guests) is None)  # fmt: skip

    def fit(host_id: str) -> tuple[bool, bool, bool]:
        here = nodes.get(host_id, [])
        return (
            not any(n.state == NodeState.HEALTHY and (trust_of(n.labels) == Trust.MEMBER
                    or usable_carrier(n)) for n in here),
            any(n.labels.get("external") == "yes" for n in here),
            not any(n.id in voters for n in here),
        )  # fmt: skip

    usable = sorted((c for c in ranked if c.fits and not fit(c.host_id)[0]),
                    key=lambda c: fit(c.host_id))  # fmt: skip
    if usable:
        return usable[0].host_id, ""
    if not ranked:
        return None, tr("No host of the fleet can run containers yet.")
    reasons = i18n.joined(
        (tr("{step}: {reason}", step=c.name,
            reason=i18n.joined(c.reasons) or tr("its node is not healthy")) for c in ranked[:4]),
        "; ",
    )  # fmt: skip
    return None, tr("No host can run OpenBao now ({reasons}).", reasons=reasons)


def rendered(w: Workload, adapter: Any) -> None:
    """Fill the workload's settings into the environment its services start with again."""
    from opstend.workloads.catalog import SettingType

    ids = {item.name: w.secrets[item.env] for item in adapter.settings
           if item.type == SettingType.SECRET and item.env in w.secrets}  # fmt: skip
    fresh = {svc.name: svc for svc in adapter.instantiate(w.id, w.name, w.settings, ids).services}
    for svc in w.services:
        if svc.name in fresh:
            svc.env = fresh[svc.name].env


async def setup(
    rt: Runtime,
    user: str,
    *,
    host: str | None = None,
    unseal: Literal["auto", "manual"] = "auto",
    shares: int = 1,
    threshold: int = 1,
    auto: bool = False,
    note: str = "",
) -> Job:
    """One job that runs OpenBao as a system service, sets it up and moves every secret
    that belongs there into it. `auto`: approved by the first account's choice on the setup
    screen (a new OpsTend); otherwise it waits for a person (an updated fleet, or a person
    who asked). Raises RuntimeError with
    the reason when no host can take it.
    """
    from opstend.core.jobs import Step
    from opstend.workloads import manager
    from opstend.workloads.models import Environment, RecoveryPolicy, WorkloadState

    found = rt.adapters().get(ADAPTER)
    if found is None:
        raise RuntimeError(tr("Adapter not found"))
    before = load(rt)
    if before.provider == "builtin" and (old := behind(rt)):
        raise RuntimeError(old)  # an updated fleet: its secrets would move
    earlier = before.workload or rt.store.meta(SETUP_WORKLOAD) or ""
    existing = rt.store.get("workload", earlier) if earlier else None
    if existing is not None and existing.get("state") == WorkloadState.REMOVED:
        existing = None
    if existing is not None:
        # An earlier try that did not finish: the same application, set up again.
        w = Workload.model_validate(existing)
        if not _credentials(rt):
            # OpsTend never set this OpenBao up, so no volume of it holds data of this
            # installation. A person may have removed an earlier one's (see left_over):
            # its absence must not stop the new start.
            w.has_data = False
        if host:
            w.host_id = host
    else:
        taken = {d["id"] for d in rt.store.list("workload")}
        wid = next(i for i in (ADAPTER, *(f"{ADAPTER}-{n}" for n in range(1, 100)))
                   if i not in taken)  # fmt: skip
        secret_ids = {"tls_key": manager.new_secret_id(wid, "tls_key")}
        req = manager.InstallRequest(adapter=ADAPTER, id=wid, name="OpenBao", host=host,
                                     environment=Environment.PRODUCTION,
                                     settings={"tls_cert": "pending"})  # fmt: skip
        w = manager.build(req, found, secret_ids)
        w.host_id = host
    if not w.host_id:
        chosen, why = choose_host(rt, w, found)
        if chosen is None:
            stored = json.dumps(i18n.with_text({}, "text", why))
            await rt.write({"op": "meta", "key": SETUP_PROBLEM, "value": stored})
            raise RuntimeError(why)
        w.host_id = chosen
    host_doc = rt.store.get("host", w.reached_on() or w.host_id) or {}
    address = str(host_doc.get("address") or "")
    if not address:
        raise RuntimeError(tr("Host not found"))
    if existing is None:
        cert, key = server_certificate(address)
        w.settings["tls_cert"] = cert
        secret_id = next(iter(w.secrets.values()))
        # OpenBao's own key is OpsTend's access data: OpenBao must start without OpenBao.
        doc = rt.vault.inside(secret_id, key, label="OpenBao: tls_key", owner=f"workload/{w.id}")
        await rt.write({"op": "put", "kind": "secret", "id": secret_id, "data": doc})
    else:
        cert = str(w.settings.get("tls_cert") or before.ca_pem)
    w.settings["tls_cert"] = cert
    # The certificate exists only now that the host is known: the services start with it.
    rendered(w, found)
    # When its host is gone, OpsTend starts it elsewhere from its backup by itself.
    w.recovery = RecoveryPolicy.AUTOMATIC
    w.created_by = w.created_by or user
    # Keep the workload ID before making it visible, so a new leader reuses it.
    await rt.write({"op": "meta", "key": SETUP_WORKLOAD, "value": w.id})
    await rt.write({"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")})
    await rt.write({"op": "meta", "key": SETUP_PROBLEM, "value": ""})
    planned = Settings(
        provider="managed",
        address=f"https://{address}:{PORT}",
        ca_pem=cert,
        workload=w.id,
        unseal=unseal,
        shares=shares if unseal == "manual" else 1,
        threshold=threshold if unseal == "manual" else 1,
        chosen_by=before.chosen_by,
    )
    if before.provider != "builtin":
        # From now on new secrets wait for this OpenBao instead of going elsewhere.
        await save(rt, planned.model_copy(update={"address": "", "active": False}))
    moving = len([d for d in movable(rt) if d.get("held") != HELD_OUTSIDE])
    steps = [
        Step(action="workload.deploy", params={"workload": w.id, "host": w.host_id}),
        Step(action="secrets.initialize", params={
            "shares": planned.shares, "threshold": planned.threshold,
            "settings": planned.model_dump(mode="json"),
        }),
        Step(action="secrets.move", params={"to": "openbao"}),
    ]  # fmt: skip
    reason = (
        trn(
            "OpsTend runs OpenBao for the secrets of applications and services, sealed and "
            "backed up like any application. {n} secret moves into it; it is read back "
            "before it leaves the built-in store, and the way back restores it.",
            "OpsTend runs OpenBao for the secrets of applications and services, sealed and "
            "backed up like any application. {n} secrets move into it; each is read back "
            "before it leaves the built-in store, and the way back restores them.",
            by="n",
            n=moving,
        )
        if moving
        else tr(
            "OpsTend runs OpenBao for the secrets of applications and services, sealed and "
            "backed up like any application."
        )
    )
    if note:
        reason = tr("{what}. {then}", what=note, then=reason)
    job = Job(
        title=tr("Set up OpenBao for the secrets"),
        category="deploy",
        target=TARGET,
        steps=steps,
        requested_by=user,
        reason=reason,
    )
    # No idempotency key: those mark the reconciler's own offers, which it withdraws.
    created = await rt.engine.preview(job)
    if auto and before.chosen_by:
        created = await rt.engine.approve(created.id, before.chosen_by, created.fingerprint)
    return created


async def offer_move(rt: Runtime) -> Job:
    """A job, for a person to approve, that moves into OpenBao what is still built in."""
    from opstend.core.jobs import Step

    job = Job(title=tr("Move the remaining secrets into OpenBao"), category="deploy",
              target=TARGET, steps=[Step(action="secrets.move", params={"to": "openbao"})],
              requested_by="opstend")  # fmt: skip
    created = await rt.engine.preview(job)
    return created


async def ensure(rt: Runtime) -> None:
    """On the leader: what the secrets slot needs next, without a person where possible.

    - A new OpsTend (managed, not set up): the job that sets OpenBao up, approved by the
      first account's choice. After a failure it is tried again by itself, at most
      `attempts.LIMIT` times in all and waiting longer each time; then one job waits for
      a person, and `attempts_incident` says why (see selfmanage.attempts).
    - An updated fleet (builtin): the job that moves its secrets into OpenBao, offered
      once for a person to approve (Settings, Secrets offers it again).
    - Secrets left in the built-in store although OpenBao is used: their move, offered.
    """
    if rt.demo or not rt.store.list("user") or setting_up(rt) is not None:
        return  # wait for first setup or for the existing fleet's state
    settings = load(rt)
    if settings.provider == "managed" and not settings.active:
        retry = attempts.offered(rt.store.meta(attempts.RETRIES), TARGET)
        last = last_setup(rt)
        if last is not None and last.id == retry and last.state == JobState.REJECTED:
            return  # a person declined the retry; Settings, Secrets offers it again
        tries = setup_attempts(rt)
        if tries.wait(datetime.now(UTC)) > 0:
            return
        unseal: Literal["auto", "manual"] = (
            settings.unseal if settings.unseal != "external" else "auto"
        )
        try:
            if tries.exhausted:
                job = await setup(rt, "opstend", unseal=unseal,
                                  note=attempts.summary("OpenBao", tries))  # fmt: skip
                value = attempts.offer(rt.store.meta(attempts.RETRIES), TARGET, job.id)
                await rt.write({"op": "meta", "key": attempts.RETRIES, "value": value})
            else:
                await setup(rt, "opstend", unseal=unseal, auto=True)
        except RuntimeError as exc:
            log.info("OpenBao cannot be set up yet: %s", exc)
        return
    if settings.provider == "builtin":
        if rt.store.meta(OFFERED):
            return
        try:
            await setup(rt, "opstend")
        except RuntimeError as exc:
            log.info("the move into OpenBao cannot be offered yet: %s", exc)
            return
        await rt.write({"op": "meta", "key": OFFERED, "value": "setup"})
        return
    if settings.active and where(rt) in ("mixed", "builtin"):
        if rt.store.meta(OFFERED) == "move" or behind(rt):
            return
        await offer_move(rt)
        await rt.write({"op": "meta", "key": OFFERED, "value": "move"})


def follow(rt: Runtime, workload_id: str) -> dict[str, Any] | None:
    """After the application that runs OpenBao was moved, recovered or restored: the
    address it answers at now. Returns the settings to save, or None when nothing changed.
    OpsTend trusts OpenBao's own certificate, not a name in it, so the address may change.
    """
    settings = load(rt)
    if settings.provider != "managed" or settings.workload != workload_id:
        return None
    doc = rt.store.get("workload", workload_id) or {}
    host = rt.store.get("host", str(doc.get("host_id") or "")) or {}
    if not host.get("address") or not settings.address:
        return None
    address = f"https://{host['address']}:{PORT}"
    if address == settings.address:
        return None
    return settings.model_copy(update={"address": address}).model_dump(mode="json")


def trouble(rt: Runtime) -> tuple[str, Literal["opstend", "stopped", "yours"]] | None:
    """When OpenBao is in use but cannot serve: what is wrong, and who acts: `opstend`
    repairs the OpenBao it runs, `stopped` when a person stopped that one in OpsTend (it
    stays stopped until a person starts it), `yours` for your own OpenBao or Vault. None
    while it works, and while it is sealed waiting for a person (`waits_for_a_person`).
    """
    settings = load(rt)
    bao = client(rt, settings)
    if rt.demo or bao is None or not settings.active:
        return None
    try:
        status = bao.status()
    except openbao.Unavailable as exc:
        # The message itself, not str(exc): it keeps its template, so the incident is
        # read in each person's language.
        reason = exc.args[0] if exc.args and isinstance(exc.args[0], str) else said(exc)
        if settings.provider != "managed":
            return reason, "yours"
        doc = rt.store.get("workload", settings.workload) or {}
        return reason, "stopped" if doc.get("keep_stopped") else "opstend"
    if status.sealed and settings.unseal == "auto":
        return tr("OpenBao is sealed"), "opstend"
    return None


def slot_state(rt: Runtime) -> tuple[str, str, str]:
    """For the system services page: (provider, sentence, link)."""
    settings = load(rt)
    link = "/settings?tab=secrets"
    if settings.provider == "builtin":
        return ("builtin", tr("Stored encrypted in the cluster until they move into OpenBao."),
                link)  # fmt: skip
    if not settings.active:
        why = not_ready(rt, settings)
        return ("none", why, link)
    if settings.provider == "managed":
        doc = rt.store.get("workload", settings.workload) or {}
        host = name_of(rt.store, str(doc.get("host_id") or ""))
        return ("managed", tr("OpenBao, run by OpsTend on {host}, holds the secrets of "
                              "applications and services.", host=host or "?"), link)  # fmt: skip
    return ("external", tr("Your own OpenBao or Vault holds the secrets of applications and "
                           "services."), link)  # fmt: skip


async def initialize(rt: Runtime, settings: Settings) -> dict[str, Any]:
    """A new OpenBao: shares, OpsTend's AppRole, the KV store; then the root token is
    given up. In automatic mode the shares are kept; in manual mode they wait to be
    shown once to a person.
    """
    before = load(rt).model_dump(mode="json")
    bao = openbao.Client(settings.address, settings.ca_pem, pinned=settings.provider == "managed")
    status = await answering(bao)
    if status.initialized:
        if not _credentials(rt) or settings.workload != rt.store.meta(SETUP_WORKLOAD):
            raise RuntimeError(_left_over_here(rt, settings))
        # OpsTend set it up in an earlier try that did not finish: use it.
        if status.sealed:
            await asyncio.to_thread(watch_sync_with, rt, bao)
        await save(rt, settings)
        return {"shares": settings.shares, "threshold": settings.threshold, "before": before}
    shares, root = await asyncio.to_thread(bao.initialize, settings.shares, settings.threshold)
    # Kept before anything else can go wrong: without them this OpenBao is lost.
    await _put_inside(rt, SHOW_ONCE, json.dumps(shares), "OpenBao: unseal key shares")
    for share in shares[: settings.threshold]:
        await asyncio.to_thread(bao.unseal, share)
    # Unsealed is not yet ready: its storage elects itself leader first.
    until = time.monotonic() + 90
    while not await asyncio.to_thread(bao.active):
        if time.monotonic() > until:
            raise openbao.Unavailable("OpenBao did not become ready after unsealing")
        await asyncio.sleep(2)
    bao.token = root
    try:
        role_id, secret_id = await asyncio.to_thread(bao.set_up)
        await asyncio.to_thread(bao.revoke_self)
    except openbao.Unavailable:
        # Without OpsTend's AppRole this OpenBao is of no use; its keys neither.
        await rt.write({"op": "delete", "kind": "secret", "id": SHOW_ONCE})
        raise
    creds = json.dumps({"role_id": role_id, "secret_id": secret_id})
    await _put_inside(rt, CREDENTIALS, creds, "OpenBao: OpsTend's AppRole")
    if settings.unseal == "auto":
        await _put_inside(rt, SHARES, json.dumps(shares), "OpenBao: unseal key shares")
        await rt.write({"op": "delete", "kind": "secret", "id": SHOW_ONCE})
    # Only now does OpenBao fill the slot: a set-up that failed leaves it as it was.
    await save(rt, settings)
    return {"shares": settings.shares, "threshold": settings.threshold, "before": before}


async def undo_initialize(rt: Runtime, result: dict[str, Any]) -> None:
    """The way back of setting OpenBao up: the slot as it was before. OpenBao stays set up
    and OpsTend keeps its way in, so the next try uses it.
    """
    if "before" in result:
        await save(rt, Settings.model_validate(result["before"]))


async def answering(bao: openbao.Client, wait: float = 120.0) -> openbao.Status:
    """OpenBao's status, once it answers: a port can be open before the server is."""
    until = time.monotonic() + wait
    while True:
        try:
            return await asyncio.to_thread(bao.status)
        except openbao.Unavailable:
            if time.monotonic() > until:
                raise
            await asyncio.sleep(3)


async def _put_inside(rt: Runtime, secret_id: str, value: str, label: str) -> None:
    doc = rt.vault.inside(secret_id, value, label=label, owner="secrets")
    await rt.write({"op": "put", "kind": "secret", "id": secret_id, "data": doc})


async def show_once(rt: Runtime) -> list[str]:
    """The shares of manual mode, once; afterwards OpsTend has no copy."""
    try:
        shares = list(json.loads(rt.vault.reveal(SHOW_ONCE)))
    except KeyError as exc:
        raise LookupError(tr("The unseal keys were shown already.")) from exc
    await rt.write({"op": "delete", "kind": "secret", "id": SHOW_ONCE})
    return shares


# -- unsealing -------------------------------------------------------------------------


def watch_sync(rt: Runtime) -> None:
    """On the leader: unseal by itself in automatic mode; otherwise tell people."""
    settings = load(rt)
    bao = client(rt, settings)
    if bao is None or settings.unseal != "auto":
        return
    watch_sync_with(rt, bao)


def watch_sync_with(rt: Runtime, bao: openbao.Client) -> None:
    """Unseal this OpenBao with the shares OpsTend keeps, if it is sealed."""
    try:
        status = bao.status()
    except openbao.Unavailable as exc:
        log.warning("OpenBao: %s", exc)
        return
    if not status.initialized or not status.sealed:
        return
    try:
        shares = list(json.loads(rt.vault.reveal(SHARES)))
    except KeyError:
        return
    for share in shares:
        status = bao.unseal(share)
        if not status.sealed:
            log.info("OpenBao unsealed by OpsTend")
            return


def waits_for_a_person(rt: Runtime) -> list[str] | None:
    """The applications waiting while OpenBao is sealed and only a person can open it;
    None when nothing waits.
    """
    settings = load(rt)
    if settings.unseal == "auto" or not settings.active:
        return None
    bao = client(rt, settings)
    if bao is None:
        return None
    try:
        status = bao.status()
    except openbao.Unavailable:
        return None
    return waiting(rt) if status.sealed else None


# -- moving the secrets ----------------------------------------------------------------


def behind(rt: Runtime) -> str:
    """Why the secrets cannot move into OpenBao yet: a node that keeps the cluster's data
    still runs a release that would not read them there. "" when nothing stands in the way.
    Until then every secret stays where those nodes read it, and the fleet keeps working.
    """
    from opstend.cluster.datakey import keeps_keys

    if rt.demo:
        return ""
    voters = list(rt.raft.voters)
    old = [
        n.name for n in rt.fleet().nodes() if keeps_keys(n, voters) and FEATURE not in n.features
    ]
    if not old:
        return ""
    return tr(
        "Update OpsTend on these nodes first: {names}. Until then the secrets stay in the "
        "built-in store, where they read them, and everything keeps working.",
        names=", ".join(sorted(old)),
    )


async def move(rt: Runtime, to: str) -> dict[str, Any]:
    """Move every secret that is not OpsTend's own access data into OpenBao
    (`to="openbao"`), all or nothing: every value is written and read back first, and
    only then do the documents here switch over; a failure on the way deletes what was
    written and leaves the store as it was. `to="builtin"` is only the way back of that
    job for an updated fleet: what it moved is sealed here again as before.
    """
    if to == "openbao" and (old := behind(rt)):
        raise RuntimeError(old)
    settings = load(rt)
    bao = client(rt, settings)
    if bao is None:
        raise RuntimeError(tr("OpenBao is not set up."))
    docs = movable(rt)
    moved: list[str] = []
    if to == "openbao":
        todo = [d for d in docs if d.get("held") != HELD_OUTSIDE]
        written: list[str] = []
        try:
            for doc in todo:
                value = rt.vault.open(doc["id"], doc["sealed"])
                path = outside_path(doc["id"], str(doc.get("owner", "")))
                await asyncio.to_thread(bao.write, path, value)
                written.append(path)
                if await asyncio.to_thread(bao.read, path) != value:
                    raise RuntimeError(tr("OpenBao gave back another value than was written."))
        except Exception:
            for path in written:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(bao.delete, path)
            raise
        switched: list[dict[str, Any]] = []
        try:
            for doc in todo:
                new = {k: v for k, v in doc.items() if k != "sealed"} | {
                    "held": HELD_OUTSIDE,
                    "path": outside_path(doc["id"], str(doc.get("owner", ""))),
                }
                await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": new})
                switched.append(doc)
        except Exception:
            for doc in switched:
                await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
            raise
        moved = [d["id"] for d in todo]
        await save(rt, settings.model_copy(update={"active": True}))
        return {"moved": moved, "to": to}
    for doc in docs:
        if doc.get("held") != HELD_OUTSIDE:
            continue
        value = await asyncio.to_thread(bao.read, doc["path"])
        new = rt.vault.inside(doc["id"], value, label=doc["label"], owner=str(doc["owner"]))
        await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": new})
        moved.append(doc["id"])
    await save(rt, settings.model_copy(update={"active": False}))
    for doc_id in moved:
        doc = rt.store.get("secret", doc_id) or {}
        with contextlib.suppress(Exception):
            await asyncio.to_thread(bao.delete, outside_path(doc_id, str(doc.get("owner", ""))))
    return {"moved": moved, "to": to}


def where(rt: Runtime) -> str:
    """Where the secrets that belong in OpenBao are now."""
    docs = movable(rt)
    if not docs:
        return "none"
    if all(d.get("held") == HELD_OUTSIDE for d in docs):
        return "openbao"
    if any(d.get("held") == HELD_OUTSIDE for d in docs):
        return "mixed"
    return "builtin"


# -- access per node -------------------------------------------------------------------

GRANT = "secret_grant"  # store: what a person allowed a node beyond its applications
NODES = "secrets.nodes"  # store meta: {"ready": bool, "problem": str, "at": …}
AREA = r"[a-z0-9][a-z0-9_.-]{0,40}(/[a-z0-9][a-z0-9_.-]{0,40}){0,4}/?"
# Areas no node is ever given, whatever a grant says: subscription credentials and all
# secrets of services (among them OpsTend's own sign-in to Vaultwarden), which only OpsTend
# reads (docs/design-subscriptions.md). Grants of these are refused and an older one is
# left out of the node's policy; the policy also denies them inside a wider area.
CLOSED_AREAS = ("subscriptions/", "services/")


def closed_why() -> str:
    """Why a grant of such an area is refused."""
    return tr(
        "only OpsTend reads this area (subscription credentials, the secrets of services such "
        "as its own sign-in to Vaultwarden); no node is given it. Give the node an area of your "
        "own under opstend/ instead, or let the application that needs it run on that node."
    )


def closed(area: str) -> bool:
    """Whether no node may be given `area`. The one place that decides: the area is read
    the way OpenBao reads a path - case, repeated and leading slashes and `.` steps do not
    make another area - and a wildcard stands for the area it ends."""
    steps = [
        p for p in str(area).strip().lower().replace("\\", "/").split("/") if p not in ("", ".")
    ]
    while steps and steps[-1] in ("*", "+"):
        steps.pop()
    return "/".join([*steps, ""]).startswith(CLOSED_AREAS)


# Steps that start an application's containers on the host in their `host` parameter,
# which need not be its host yet: the target of a move, of a recovery, a deployment.
STARTS_ON_HOST = frozenset(
    {
        "workload.deploy",
        "workload.move",
        "workload.recover",
        "workload.relocate",
        "workload.relocate_back",
    }
)
# Where a change of runtime starts the application, which its parameters cannot name: a
# virtual machine is only made while the job runs. One record per application, counted
# only while the job that wrote it runs its step.
MAKES_READY = "secret_new_place"
_RELOCATES = frozenset({"workload.relocate", "workload.relocate_back"})


async def makes_ready(rt: Runtime, job_id: str, workload_id: str, host_id: str) -> None:
    """A running change of runtime starts the application on `host_id` next: that host's
    node may read its secrets from now on."""
    data = {"id": workload_id, "host": host_id, "job": job_id}
    await rt.write({"op": "put", "kind": MAKES_READY, "id": workload_id, "data": data})
    await keep_nodes(rt)


def starting(rt: Runtime) -> set[tuple[str, str]]:
    """(host, application) for every host that starts an application's containers right
    now without being its host (yet): a step of a running job that names the host, or a
    sandbox recorded before it runs. Both are in the replicated state and end with the
    job, also when it fails or a new leader takes over.
    """
    from opstend.workloads.backups import KIND, SANDBOX

    out: set[tuple[str, str]] = set()
    for job in rt.store.list("job"):
        if job.get("state") not in (JobState.RUNNING, JobState.VERIFYING):
            continue
        for step in job.get("steps") or []:
            params = step.get("params") or {}
            if step.get("state") == StepState.RUNNING and step.get("action") in STARTS_ON_HOST:
                if params.get("host") and params.get("workload"):
                    out.add((str(params["host"]), str(params["workload"])))
            if step.get("state") == StepState.RUNNING and step.get("action") in _RELOCATES:
                new = rt.store.get(MAKES_READY, str(params.get("workload") or "")) or {}
                if new.get("job") == job.get("id") and new.get("host"):
                    out.add((str(new["host"]), str(new["id"])))
    for doc in rt.store.list(SANDBOX):
        host = (doc.get("sandbox") or {}).get("host_id")
        if host and doc.get("workload"):
            out.add((str(host), str(doc["workload"])))
    for doc in rt.store.list(KIND):
        host = (doc.get("sandbox") or {}).get("host_id")
        if host and doc.get("workload_id"):
            out.add((str(host), str(doc["workload_id"])))
    return out


def automatic(rt: Runtime, node_id: str, started: set[tuple[str, str]] | None = None) -> list[str]:
    """What a node may read by itself: the secrets of the applications on its machine,
    and of those its machine starts right now (`starting`: a move or a recovery to it, a
    sandbox) - before they live there, and no longer once the job is over unless they
    stayed. A sandbox of an application reads that application's secrets.
    """
    node = rt.store.get("node", node_id) or {}
    host = node.get("host_id")
    if not host:
        return []
    started = starting(rt) if started is None else started
    live = {d["id"]: d for d in rt.store.list("workload") if d.get("state") != "removed"}
    here = {i for i, d in live.items() if d.get("host_id") == host}
    here |= {i for h, i in started if h == host and i in live}
    here |= {str(live[i]["sandbox_of"]) for i in here if live[i].get("sandbox_of") in live}
    return sorted(f"apps/{i}/" for i in here)


def grants(rt: Runtime, node_id: str | None = None) -> list[dict[str, Any]]:
    found = rt.store.list(GRANT)
    return sorted(
        (g for g in found if node_id is None or g["node"] == node_id),
        key=lambda g: (g["node"], g["area"]),
    )


def access(rt: Runtime) -> list[dict[str, Any]]:
    """Every node: what it may read by itself, what was granted, and why."""
    names = {d["id"]: d.get("name", d["id"]) for d in rt.store.list("workload")}
    started = starting(rt)
    out = []
    for node in sorted(rt.store.list("node"), key=lambda n: n.get("name", n["id"])):
        own = automatic(rt, node["id"], started)
        out.append(
            {
                "node": node["id"],
                "name": node.get("name", node["id"]),
                "external": (node.get("labels") or {}).get("external") == "yes",
                "applications": [names.get(p.split("/")[1], p) for p in own],
                "grants": [{**g, "closed": closed(g["area"])} for g in grants(rt, node["id"])],
            }
        )
    return out


def node_policy(rt: Runtime, node_id: str, started: set[tuple[str, str]] | None = None) -> str:
    given = [g for g in grants(rt, node_id) if not closed(g["area"])]
    read = automatic(rt, node_id, started) + [g["area"] for g in given if g["access"] == "read"]
    write = [g["area"] for g in given if g["access"] == "write"]
    return openbao.node_rules(read, write, deny=list(CLOSED_AREAS))


def cluster_ca(rt: Runtime) -> str:
    if rt.identity is None:
        return ""
    path = rt.identity.path("ca.crt")
    return path.read_text() if path.exists() else ""


RESYNC_S = 3600
# On the leader: node id -> (when, digest of what was written to OpenBao for it).
_synced: dict[str, tuple[float, str]] = {}


def sync_nodes(rt: Runtime) -> str:
    """On the leader: every node's role and policy in OpenBao as they should be now.
    Returns a problem in words, or "".
    """
    settings = load(rt)
    bao = client(rt, settings)
    ca = cluster_ca(rt)
    if bao is None or not settings.active or not ca:
        return ""
    try:
        wanted = {n["id"] for n in rt.store.list("node")}
        present = set(bao.nodes())
        now = time.monotonic()
        started = starting(rt)
        for node_id in sorted(wanted):
            rules = node_policy(rt, node_id, started)
            digest = hashlib.sha256(f"{settings.address}\0{ca}\0{rules}".encode()).hexdigest()
            done = _synced.get(node_id)
            # Every write is stored and audited by OpenBao: only what changed, what is
            # missing there, and once an hour everything, so a change made there by hand
            # does not stay.
            if node_id in present and done and done[1] == digest and now - done[0] < RESYNC_S:
                continue
            bao.set_node(node_id, ca, rules)
            _synced[node_id] = (now, digest)
        for gone in present - wanted:
            bao.forget_node(gone)
            _synced.pop(gone, None)
    except openbao.Unavailable as exc:
        _synced.clear()
        return str(exc)
    return ""


def read_as_node(rt: Runtime, path: str) -> str:
    """On a node: read one secret from OpenBao with this node's own certificate."""
    settings = load(rt)
    if rt.identity is None or settings.provider == "builtin":
        # The leader asks only once OpenBao knows the nodes: an older leader did not say
        # where it is.
        raise openbao.Unavailable(
            tr("This node was not told where OpenBao is. Update OpsTend on the leading node.")
        )
    me = rt.config.node.id
    bao = openbao.as_node(
        settings.address,
        settings.ca_pem,
        me,
        str(rt.identity.path("node.crt")),
        str(rt.identity.path("node.key")),
        pinned=settings.provider == "managed",
    )
    return bao.read(path)


def nodes_ready(rt: Runtime) -> bool:
    """Whether OpenBao knows every node, so nodes can read their secrets themselves."""
    return bool(json.loads(rt.store.meta(NODES) or "{}").get("ready"))


# On the leader: the jobs whose step starts an application on a host right now.
_starting_jobs: set[str] = set()


async def follow_job(rt: Runtime, job: Job) -> None:
    """On the leader, whenever a job is saved: when a step that starts an application on
    a host (`STARTS_ON_HOST`) begins, that host's node may read the application's secrets
    at once; when it ends - done, failed, rolled back - the access goes again at once,
    unless the application now lives there.
    """
    under_way = job.state in (JobState.RUNNING, JobState.VERIFYING) and any(
        s.state == StepState.RUNNING and s.action in STARTS_ON_HOST for s in job.steps
    )
    if under_way == (job.id in _starting_jobs):
        return
    if under_way:
        _starting_jobs.add(job.id)
    else:
        _starting_jobs.discard(job.id)
    await keep_nodes(rt)


async def keep_nodes(rt: Runtime) -> None:
    """On the leader: sync the access of nodes and remember whether that works."""
    if rt.demo:
        return
    for stale in rt.store.list(GRANT):
        # A grant made for one fetch of a source that a crash left behind.
        if stale.get("temporary") and time.time() - float(stale.get("at") or 0) > 3600:
            await rt.write({"op": "delete", "kind": GRANT, "id": stale["id"]})
    settings = load(rt)
    if not settings.active:
        state = {"ready": False, "problem": ""}
    else:
        problem = await asyncio.to_thread(sync_nodes, rt)
        state = {"ready": not problem, "problem": problem}
    before = json.loads(rt.store.meta(NODES) or "{}")
    if {k: before.get(k) for k in state} != state:
        await rt.write({"op": "meta", "key": NODES, "value": json.dumps(state)})
