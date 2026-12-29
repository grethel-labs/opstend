"""Tell a person's phone when OpsTend needs them.

Ways out: **ntfy** (an app for Android and iOS; the server can be your own), **e-mail**
over SMTP (STARTTLS or TLS as RFC 8314 recommends, certificates checked), a **webhook**
that receives the same message as JSON, for anything else, and **Web Push** to the
browsers of people who turned it on (see `opstend.webpush`). Webhooks follow
the Standard Webhooks specification (https://www.standardwebhooks.com): with a secret,
every message is signed with HMAC-SHA256 over its id, time and body, so that the
receiver can check where it came from and refuse old ones.

What is sent: entries under *needs you*, changes the automation prepared that wait
for an approval, and jobs that ended as failed or rolled back (#773; at once, and only to
the persons who asked for or approved them in a browser). Each is sent once; all but the
ended jobs after it has lasted a moment, so that something
that sorts itself out stays quiet. When it goes away and later comes back, it is sent
again. Messages hold names of machines and applications, never secrets or logs.
A change waiting for approval can carry a signed one-time link to approve it (see
`opstend.approval_links`), when an administrator turned that on.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import smtplib
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import Field, field_validator

from opstend import i18n
from opstend.core.models import Stored
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.selfmanage.proposal import OWN_UPDATE_KEY
from opstend.workloads import set_aside, thinning

log = logging.getLogger("opstend.notify")

CONFIG = "notifications"  # store meta
SENT = "notifications.sent"  # store meta: item id -> {"since": …, "sent": bool}
# store meta: since when ended jobs are told, so that an update does not tell old ones.
JOBS_SINCE = "notifications.jobs_since"
# store meta: how the last message over the channel went: {"ok", "at", "error", "to"}
DELIVERY = "notifications.delivery"
TOKEN_SECRET = "notifications-token"  # noqa: S105 - the id of a secret
# Short-lived states (a restart that works, a node that reboots) stay quiet.
SETTLE = timedelta(minutes=2)
# What a job says that failed before it changed anything (`core.jobs.Engine._rollback`).
UNTOUCHED = "A step failed. Nothing was changed."
# More new entries than this arrive as one message.
EACH = 3


MAIL = r"[^@\s,<>]{1,64}@[A-Za-z0-9.-]{1,253}"


class Channel(Stored):
    enabled: bool = False
    kind: str = Field(default="ntfy", pattern="^(ntfy|webhook|email)$")
    url: str = Field(default="https://ntfy.sh", max_length=500)
    topic: str = Field(default="", max_length=64, pattern="^[A-Za-z0-9_-]*$")
    language: str = Field(default="de", pattern="^[a-z]{2}$")
    # Where the message's link leads; empty sends no link.
    app_url: str = Field(default="", max_length=300)
    # E-mail: the password is the channel's token.
    smtp_host: str = Field(default="", max_length=253, pattern=r"^[A-Za-z0-9.:-]*$")
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: str = Field(default="starttls", pattern="^(starttls|tls|none)$")
    smtp_user: str = Field(default="", max_length=200)
    mail_from: str = Field(default="", max_length=254, pattern=rf"^({MAIL})?$")
    mail_to: str = Field(default="", max_length=1000, pattern=rf"^({MAIL}(\s*,\s*{MAIL})*)?$")
    # Changes waiting for approval carry a one-time link that approves as this account.
    approve_links: bool = False
    # Also tell when a reviewed update is scheduled (taken over, taken back and waiting
    # updates are always told).
    scheduled_updates: bool = False
    approve_as: str = Field(default="", max_length=64)

    @field_validator("url", "app_url")
    @classmethod
    def _address(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value:
            parts = urlsplit(value)
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
                raise ValueError("an http(s) address without a user name is expected")
        return value

    def problem(self) -> str:
        if self.kind == "email":
            if not self.smtp_host:
                return tr("Give the address of the mail server.")
            if not self.mail_from or not self.mail_to:
                return tr("Give the sender and at least one recipient.")
        elif not self.url:
            return tr("Give the address of the server.")
        if self.kind == "ntfy" and not self.topic:
            return tr("Give the topic your phone subscribes to.")
        if self.approve_links and not (self.approve_as and self.app_url):
            return tr("Choose the account that approves, and the address of this app.")
        return ""

    def recipients(self) -> list[str]:
        return [a.strip() for a in self.mail_to.split(",") if a.strip()]


@dataclass(frozen=True)
class Item:
    id: str
    title: str
    detail: str
    path: str  # in the web app
    urgent: bool
    # A change waiting for approval that may be approved through a link.
    job: str = ""
    fingerprint: str = ""
    # Told in the browser only to this person (who asked for it); empty: to everyone.
    person: str = ""
    # The same for several persons; None: no such limit, empty: nobody's browser.
    people: frozenset[str] | None = None
    # What an incident or an ended job is about: its target, and the job's id.
    target: str = ""
    about: str = ""
    # False: does not wait for `SETTLE`, it does not sort itself out.
    settle: bool = True
    # Told again at the earliest after this long, although it is now about something else
    # (`about`): a proposal that replaces the one still unanswered.
    renew: timedelta | None = None


def waiting(
    incidents: list[dict[str, Any]],
    jobs: list[Any],
    lang: str,
    linkable: Callable[[Any], bool] = lambda job: False,
) -> list[Item]:
    """Everything that waits for a person right now. `linkable` says which jobs may be
    approved through a link.
    """
    out = []
    covered = set()
    for incident in i18n.localize(incidents, lang):
        if incident["state"] == "needs_operator":
            out.append(
                Item(
                    incident["id"], incident["title"], incident["detail"], "/", urgent=True,
                    target=incident.get("target") or "", about=incident.get("job_id") or "",
                )
            )  # fmt: skip
            covered.add(incident.get("job_id"))
    for job in jobs:
        # What a person created themselves, they know about.
        if (
            job.state == "awaiting_approval"
            and job.requested_by == "system"
            and job.id not in covered
        ):
            data = i18n.localize(job.model_dump(mode="json"), lang)
            link = linkable(job) and bool(job.fingerprint)
            # OpsTend's own update is replaced as releases come: one thing to tell about.
            own = (job.idempotency_key or "").startswith(OWN_UPDATE_KEY)
            out.append(
                Item(
                    # Urgent: a security update that would not wait for the window.
                    "job:opstend-update" if own else f"job:{job.id}",
                    data["title"], data["reason"], f"/jobs/{job.id}", job.urgent,
                    job=job.id if link else "", fingerprint=job.fingerprint if link else "",
                    about=job.id if own else "", renew=timedelta(days=7) if own else None,
                )
            )  # fmt: skip
    return out


# How long an update taken over or taken back is told about.
RECENT = timedelta(days=3)


def review_items(
    reviews: list[dict[str, Any]],
    names: dict[str, str],
    lang: str,
    now: datetime,
    scheduled: bool = False,
) -> list[Item]:
    """What the reviews of autonomous updates tell (docs/design-autonomous-updates.md):
    an update that waits for a person, one taken over, one taken back, and, when asked
    for, one scheduled. A message about a version that may do more names it."""
    from opstend.workloads.reviews.model import UpdateReview

    out = []
    for doc in reviews:
        r = UpdateReview.model_validate(doc)
        name = names.get(r.workload, r.workload)
        grew = [f.text for s in r.steps for f in s.findings if f.growth]
        recent = now - datetime.fromisoformat(r.updated_at) <= RECENT
        if r.state == "waits":
            title = _in(lang, "The update of {name} to {version} waits for you", name=name,
                        version=r.to_version)  # fmt: skip
            detail = " ".join(x.text for x in r.reasons[:3])
        elif r.state == "taken_over" and recent:
            title = _in(lang, "{name} was updated to {version}", name=name, version=r.to_version)
            detail = " ".join(grew)
        elif r.state == "taken_back" and recent:
            title = _in(lang, "The update of {name} to {version} was taken back", name=name,
                        version=r.to_version)  # fmt: skip
            detail = " ".join(x.text for x in r.reasons[-1:])
        elif r.state == "passed" and scheduled and r.scheduled_for:
            title = _in(lang, "The update of {name} to {version} is scheduled for {when}",
                        name=name, version=r.to_version, when=r.scheduled_for[:16].replace("T", " "))  # fmt: skip
            detail = " ".join(grew)
        else:
            continue
        kind = "scheduled" if r.state == "passed" else r.state
        out.append(
            Item(f"review:{r.id}:{kind}", title, detail, f"/apps/{r.workload}", urgent=False)
        )
    return out


def binding_items(
    waiting: list[dict[str, Any]], releases: list[dict[str, Any]], lang: str, now: datetime
) -> list[Item]:
    """A sign-in that carries a name without owning its entries, and a name asked for
    (see person_binding): over the channel, again each day until it takes effect, and to
    the browsers of the account that has the name."""
    out = []
    asked = {r["id"] for r in releases}
    for w in waiting:
        if w["name"] in asked:
            continue
        title = _in(lang, "A sign-in called {name} does not get the entries of that name",
                    name=w["name"])  # fmt: skip
        detail = _in(lang, "They belong to another account. An administrator can hand the "
                     "name over under Settings, Accounts.")  # fmt: skip
        out.append(
            Item(f"name:{w['name']}:{w['uid']}", title, detail, "/settings?tab=users", urgent=False)
        )
    for r in releases:
        day = str(r["due_at"])[:10]
        title = _in(lang, "The entries and keys of {name} go to another sign-in on {day}",
                    name=r["id"], day=day)  # fmt: skip
        detail = _in(lang, "The account that has them now can decline: sign in with it and "
                     "open My subscriptions.")  # fmt: skip
        out.append(Item(
            f"name-release:{r['id']}:{r['asked_at']}", title, detail, "/subscriptions/mine",
            urgent=True, about=now.date().isoformat(), renew=timedelta(days=1),
        ))  # fmt: skip
        if r.get("owner"):
            out.append(Item(
                f"name-release-mine:{r['id']}:{r['asked_at']}", title, detail,
                "/subscriptions/mine", urgent=True, person=r["owner"],
            ))  # fmt: skip
    return out


# The reason a sandbox's start ends with when its draft ran out of time (selfmanage).
SANDBOX_EXPIRED = "The sandbox expired before it was approved."


def sandbox_items(jobs: list[Any], lang: str, now: datetime) -> list[Item]:
    """The starts of sandboxes that expired before anybody approved them, told once to
    the person who asked (and over the channel), for a few days."""
    out = []
    for job in jobs:
        if (job.i18n.get("message") or {}).get("t") != SANDBOX_EXPIRED:
            continue
        if now - job.updated_at > RECENT:
            continue
        what = i18n.localize(job.model_dump(mode="json"), lang)["title"]
        out.append(Item(
            f"sandbox-expired:{job.id}", _in(lang, SANDBOX_EXPIRED),
            what, f"/jobs/{job.id}", urgent=False, person=job.requested_by,
        ))  # fmt: skip
    return out


# A repository that was only busy or out of reach is told after this long.
UNCHECKED_AFTER = timedelta(days=7)
WAITS = {"unchecked": UNCHECKED_AFTER, "outdated": timedelta(days=1)}


def set_aside_items(db: Store, lang: str) -> list[Item]:
    """Damaged repositories kept aside (workloads.set_aside): told once each."""
    token = i18n.current.set(lang)
    try:
        said = set_aside.told(db)
    finally:
        i18n.current.reset(token)
    return [
        Item(f"set-aside:{s.application}:{s.node}:{s.name}", s.title, s.detail,
             f"/apps/{s.application}", urgent=False, about=s.name)
        for s in said
    ]  # fmt: skip


def thinning_items(db: Store, lang: str, now: datetime) -> list[Item]:
    """Where old backups are not cleared away (workloads.thinning): told until a check
    passes, again each week."""
    token = i18n.current.set(lang)
    try:
        said = thinning.told(db)
    finally:
        i18n.current.reset(token)
    return [
        Item(
            f"thinning:{s.location}:{s.application}:{s.kind}", s.title, s.detail,
            "/settings?tab=storage" if s.location else f"/apps/{s.application}", urgent=False,
            about=now.date().isoformat(), renew=timedelta(days=7),
        )
        for s in said
        # A lock passes, and an update of the fleet leaves a machine behind for minutes.
        if now - s.since >= WAITS.get(s.kind, timedelta())
    ]  # fmt: skip


def agreement_items(
    docs: list[dict[str, Any]], accounts: dict[str, list[str]], lang: str, now: datetime
) -> list[Item]:
    """Questions about a subscription entry (workloads.agreements): the person is told
    that somebody asks, whoever asked is told the answer."""
    out = []
    for doc in docs:
        if doc["how"] != "asked":
            continue
        # Names are what somebody typed: they are only ever filled into a sentence.
        named = {"name": doc["name"], "by": doc["by_name"], "person": doc["person"],
                 "service": doc["service_name"]}  # fmt: skip
        if doc["state"] == "asked":
            out += [
                Item(
                    f"agreement-ask:{doc['id']}:{doc['asked_at']}:{uid}",
                    _in(lang, "May {name} use your {service} entry?", **named),
                    _in(lang, "{by} asked. The application gets the values of the entry, in its "
                        "sandbox and in operation, and an administrator of its host can read "
                        "them there.", **named),
                    "/subscriptions", urgent=False, person=uid,
                )
                for uid in accounts.get(doc["person"], [])
            ]  # fmt: skip
        elif now - datetime.fromisoformat(doc["answered_at"]) <= RECENT:
            if doc["state"] == "agreed":
                title = _in(lang, "{person} agreed: {name} may use their {service} entry",
                            **named)  # fmt: skip
                detail = _in(lang, "Do the installation or the change of settings again.")
            else:
                title = _in(lang, "{person} did not agree that {name} uses their {service} entry",
                            **named)  # fmt: skip
                detail = _in(lang, "Choose another entry or type the value.")
            out.append(Item(
                f"agreement-answer:{doc['id']}:{doc['answered_at']}", title, detail,
                f"/apps/{doc['application']}" if doc["installed"] else "/apps",
                urgent=False, person=doc["by"],
            ))  # fmt: skip
    return out


# Who is no person: nothing is pushed to a browser of theirs.
NOBODY = frozenset({"", "policy", "system", "opstend"})
ENDED = "job-ended:"


def ended_items(jobs: list[Any], lang: str, since: datetime, now: datetime) -> list[Item]:
    """Jobs that ended as failed or rolled back since `since`, one sentence each."""
    out = []
    for job in jobs:
        if job.state not in ("failed", "rolled_back"):
            continue
        if job.updated_at < since or now - job.updated_at > RECENT:
            continue
        what = i18n.localize(job.model_dump(mode="json"), lang)["title"]
        said = (job.i18n.get("message") or {}).get("t")
        if job.state == "rolled_back":
            text = _in(lang, "“{job}” did not work. The previous state is back.", job=what)
        elif said == UNTOUCHED:
            text = _in(lang, "“{job}” did not work. Nothing was changed.", job=what)
        else:
            text = _in(lang, "“{job}” did not work. Please look at it.", job=what)
        out.append(Item(
            f"{ENDED}{job.id}", text, "", f"/jobs/{job.id}",
            urgent=job.urgent, target=job.target, about=job.id, settle=False,
            people=frozenset({job.approved_by or "", job.requested_by}) - NOBODY,
        ))  # fmt: skip
    return out


def finding_items(
    jobs: list[Any], names: dict[str, str], lang: str, since: datetime, now: datetime
) -> list[Item]:
    """An update that no person approved installed an image with a finding: nobody read
    the preview that said so. Once per image and finding."""
    out: dict[str, Item] = {}
    for job in jobs:
        if job.approved_by != "policy" or job.state != "succeeded":
            continue
        if job.updated_at < since or now - job.updated_at > RECENT:
            continue
        for step in job.steps:
            images: dict[tuple[str, str], list[dict[str, str]]] = {}
            for found in step.output.get("image_findings") or []:
                images.setdefault((found["service"], found["digest"]), []).append(found)
            for (service, digest), findings in images.items():
                workload = str(step.params.get("workload"))
                what = sorted(f"{f['rule']} {f['where']}" for f in findings)
                key = hashlib.sha256("\n".join(what).encode()).hexdigest()[:12]
                said = [
                    _in(
                        lang,
                        "{service}: embedded secret {title} (rule {rule}) in {where}",
                        service=service,
                        title=_in(
                            lang, "Names a service account; no private key found in this file"
                        )
                        if f.get("keyless")
                        else f["title"],
                        rule=f["rule"],
                        where=f["where"],
                    )
                    if f["kind"] == "secret"
                    else _in(
                        lang,
                        "{service}: setting {title} (rule {rule})",
                        service=service,
                        title=f["title"],
                        rule=f["rule"],
                    )
                    for f in findings
                ]
                ident = f"image-finding:{workload}:{digest}:{key}"
                title = _in(
                    lang,
                    "{name} got a new image with a finding, and nobody saw it first",
                    name=names.get(workload, workload),
                )
                out[ident] = Item(
                    ident, title, "; ".join(said), f"/jobs/{job.id}",
                    urgent=False, settle=False,
                )  # fmt: skip
    return list(out.values())


def succeeded_items(
    jobs: list[Any], notice: Callable[[Any], Any], lang: str, since: datetime, now: datetime
) -> list[Item]:
    """What jobs that worked since `since` have to tell whoever approved them. `notice`
    says it for a step; nearly every job stays silent."""
    out = []
    for job in jobs:
        if job.updated_at < since or now - job.updated_at > RECENT:
            continue
        for index, step in enumerate(job.steps):
            said = notice(step)
            if said is None:
                continue
            title, detail = i18n.localize(list(said), lang)
            out.append(Item(
                f"job-done:{job.id}:{index}", title, detail, f"/jobs/{job.id}",
                urgent=False, settle=False,
                people=frozenset({job.approved_by or ""}) - NOBODY,
            ))  # fmt: skip
    return out


def fold(
    items: list[Item], ready: list[Item], state: dict[str, Any]
) -> tuple[list[Item], dict[str, str]]:
    """Not twice: where an incident about the same failure is still to be told, its message
    names the failed job and the job's own is left out. Returns what to send, and which
    ended job each incident covers (incident id by job item id)."""
    covered: dict[str, str] = {}
    held = set()
    for job in ready:
        if not job.id.startswith(ENDED):
            continue
        mate = next(
            (
                i
                for i in items
                if ((i.target and i.target == job.target) or i.about == job.about)
                and not i.id.startswith(ENDED)
                and not state[i.id]["sent"]
            ),
            None,
        )
        if mate is None:
            continue
        held.add(job.id)
        if any(i.id == mate.id for i in ready):
            covered[job.id] = mate.id
    return [i for i in ready if i.id not in held], covered


def naming(items: list[Item], covered: dict[str, str], everything: list[Item]) -> list[Item]:
    """`items`, each incident with the sentence of the jobs it covers, taken from
    `everything` (which is in the reader's language)."""
    out = []
    for item in items:
        said = [j.title for j in everything if covered.get(j.id) == item.id]
        if said:
            item = replace(item, detail=" ".join([item.detail, *said]).strip())
        out.append(item)
    return out


def together(waiting: list[Item], reviews: list[Item]) -> list[Item]:
    """What waits and what the reviews tell, each event once: a review that needs a person
    is also an incident in Operations, and the review's own item says more (its reason, the
    instance page). What the reviews do not tell (a failed review) stays as it is."""
    from opstend.workloads.reviews.model import needs_key

    told = {needs_key(i.id.removeprefix("review:").rsplit(":", 1)[0]) for i in reviews}
    return [i for i in waiting if i.id not in told] + reviews


def due(
    items: list[Item], state: dict[str, Any], now: datetime
) -> tuple[list[Item], dict[str, Any]]:
    """The items to send now, and what to remember. What disappeared is forgotten."""
    remembered: dict[str, Any] = {}
    out = []
    for item in items:
        # A copy: marking it as sent must show as a change against what was stored.
        known = dict(state.get(item.id) or {"since": now.isoformat(), "sent": False})
        if item.renew and known["sent"] and known.get("about") != item.about:
            if now - datetime.fromisoformat(known.get("at", known["since"])) >= item.renew:
                known["sent"] = False
        lasted = not item.settle or now - datetime.fromisoformat(known["since"]) >= SETTLE
        if not known["sent"] and lasted:
            out.append(item)
            if item.renew:
                known |= {"about": item.about, "at": now.isoformat()}
        remembered[item.id] = known
    return out, remembered


def messages(
    items: list[Item],
    channel: Channel,
    approve: Callable[[Item], str] | None = None,
) -> list[dict[str, Any]]:
    """One message per item, or one for all when there are many. `approve` makes the
    path of a one-time approval page for an item that may have one.
    """

    def link(path: str) -> str:
        return f"{channel.app_url}/#{path}" if channel.app_url else ""

    if len(items) <= EACH:
        return [
            {
                "title": i.title,
                "message": i.detail or i.title,
                "urgent": i.urgent,
                "link": link(i.path),
                "approve": link(approve(i)) if approve and i.job else "",
            }
            for i in items
        ]
    title = _in(channel.language, "{count} things need you", count=len(items))
    decide = _in(channel.language, "Approve or reject")

    def line(i: Item) -> str:
        if approve and i.job:
            return f"• {i.title}\n  {decide}: {link(approve(i))}"
        return f"• {i.title}"

    return [
        {
            "title": title,
            "message": "\n".join(line(i) for i in items[:12]),
            "urgent": any(i.urgent for i in items),
            "link": link("/"),
            "approve": "",
        }
    ]


def secret_bytes(secret: str) -> bytes:
    """A Standard Webhooks secret is `whsec_` and base64; any other text counts as is."""
    if secret.startswith("whsec_"):
        try:
            return base64.b64decode(secret.removeprefix("whsec_"), validate=True)
        except ValueError:
            pass
    return secret.encode()


def sign(secret: str, content: bytes, now: float | None = None, msg_id: str = "") -> dict[str, str]:
    """The three headers of Standard Webhooks for one message."""
    msg_id = msg_id or f"msg_{secrets.token_urlsafe(18)}"
    stamp = str(int(now if now is not None else time.time()))
    signed = f"{msg_id}.{stamp}.".encode() + content
    digest = hmac.new(secret_bytes(secret), signed, hashlib.sha256).digest()
    return {
        "webhook-id": msg_id,
        "webhook-timestamp": stamp,
        "webhook-signature": "v1," + base64.b64encode(digest).decode(),
    }


async def deliver(
    channel: Channel,
    message: dict[str, Any],
    token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Send one message; raises RuntimeError with a sentence for people."""
    if channel.kind == "email":
        await mail(channel, message, token)
        return
    headers = {"content-type": "application/json"}
    if channel.kind == "ntfy" and token:
        headers["authorization"] = f"Bearer {token}"
    if channel.kind == "ntfy":
        url = channel.url
        body: dict[str, Any] = {
            "topic": channel.topic,
            "title": message["title"][:250],
            "message": message["message"][:3500],
            "priority": 4 if message["urgent"] else 3,
        }
        if message["link"]:
            body["click"] = message["link"]
        if message.get("approve"):
            label = _in(channel.language, "Approve or reject")
            body["actions"] = [{"action": "view", "label": label, "url": message["approve"]}]
    else:
        url, body = channel.url, {"type": "opstend.attention", "source": "opstend", **message}
    content = json.dumps(body, ensure_ascii=False).encode()
    if channel.kind == "webhook" and token:
        headers.update(sign(token, content))
    try:
        # No redirects: the address is the one a person entered, and the token stays there.
        async with httpx.AsyncClient(timeout=15, transport=transport) as client:
            response = await client.post(url, content=content, headers=headers)
    except httpx.HTTPError as exc:
        raise RuntimeError(
            tr("The server cannot be reached ({kind}).", kind=type(exc).__name__)
        ) from exc
    if response.status_code >= 300:
        raise RuntimeError(tr("The server answered {status}.", status=response.status_code))


def _in(lang: str, text: str, **values: Any) -> str:
    token = i18n.current.set(lang)
    try:
        return tr(text, **values)
    finally:
        i18n.current.reset(token)


def letter(channel: Channel, message: dict[str, Any]) -> EmailMessage:
    """The e-mail for one message (RFC 5322), plain text."""
    mail_ = EmailMessage()
    mail_["Subject"] = ("[OpsTend] " + message["title"])[:200]
    mail_["From"] = channel.mail_from
    mail_["To"] = ", ".join(channel.recipients())
    mail_["Date"] = formatdate(localtime=False)
    mail_["Message-ID"] = make_msgid(domain=channel.mail_from.rpartition("@")[2])
    mail_["Auto-Submitted"] = "auto-generated"  # RFC 3834: no automatic replies
    if message["urgent"]:
        mail_["Importance"] = "high"
    lines = [message["message"], ""]
    if message.get("approve"):
        lines += [
            _in(channel.language, "Approve or reject (works once, for a few hours):"),
            message["approve"],
            "",
        ]
    if message["link"]:
        lines += [_in(channel.language, "Open in OpsTend:"), message["link"], ""]
    lines += ["-- ", _in(channel.language, "Sent by OpsTend. Change this under Settings.")]
    mail_.set_content("\n".join(lines))
    return mail_


async def mail(channel: Channel, message: dict[str, Any], password: str | None) -> None:
    """Hand one message to the mail server; raises RuntimeError with a sentence."""
    import asyncio

    letter_ = letter(channel, message)

    def send() -> None:
        context = ssl.create_default_context()
        server: smtplib.SMTP
        if channel.smtp_security == "tls":
            server = smtplib.SMTP_SSL(
                channel.smtp_host, channel.smtp_port, timeout=20, context=context
            )
        else:
            server = smtplib.SMTP(channel.smtp_host, channel.smtp_port, timeout=20)
        with server:
            if channel.smtp_security == "starttls":
                server.starttls(context=context)
            if channel.smtp_user:
                server.login(channel.smtp_user, password or "")
            server.send_message(letter_)

    try:
        await asyncio.to_thread(send)
    except smtplib.SMTPAuthenticationError as exc:
        raise RuntimeError(tr("The mail server did not accept the user name or password.")) from exc
    except smtplib.SMTPNotSupportedError as exc:
        raise RuntimeError(
            tr("The mail server offers no STARTTLS; choose TLS or ask its administrator.")
        ) from exc
    except ssl.SSLError as exc:
        raise RuntimeError(
            tr(
                "The mail server's certificate is not trusted ({reason}).",
                reason=exc.reason or "TLS",
            )
        ) from exc
    except smtplib.SMTPRecipientsRefused as exc:
        raise RuntimeError(tr("The mail server refused the recipients.")) from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise RuntimeError(
            tr("The mail server cannot be reached ({kind}).", kind=type(exc).__name__)
        ) from exc


def delivery(ok: bool, channel: Channel, error: str = "") -> str:
    """The value of `DELIVERY` after sending over `channel`."""
    return json.dumps(
        {
            "ok": ok,
            "at": datetime.now(UTC).isoformat(),
            "error": error[:300],
            "to": f"{channel.kind}:{channel.url}:{channel.smtp_host}",
        }
    )


def delivered_to(stored: str | None, channel: Channel) -> dict[str, Any] | None:
    """The last delivery over this channel as it is set up now, if there was one."""
    found = json.loads(stored or "{}")
    return found if found.get("to") == f"{channel.kind}:{channel.url}:{channel.smtp_host}" else None
