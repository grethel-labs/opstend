"""Every setting of OpsTend, described once (docs/design-element-system.md, section 9).

The pages draw their forms from this list, Zorec finds and changes settings through it,
and the earlier `PUT`s of the API turn what they are given into the settings it names.

Settings that are stored together are a `Group`. It reads them as one plain document
without secrets, checks a changed document and saves it; the job that does so is in
`opstend.settings_change`. A setting says where in that document its value is (`at`), so
no value is kept here and nothing is described twice.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar, cast

from opstend import approval_links, first_steps, notify
from opstend.api.auth import RANK, Role
from opstend.builder import published
from opstend.core.host_names import name_of
from opstend.core.models import utcnow
from opstend.core.policy import Autonomy, Category, Policy
from opstend.core.windows import DAYS
from opstend.disaster import audit_archive
from opstend.entry import service as entry
from opstend.i18n import languages, tr
from opstend.network import modules as network_modules
from opstend.network.router import SOURCE
from opstend.updates import host_mode
from opstend.workloads import agreements, locations, relocate, relocate_job
from opstend.workloads.models import (
    BackupPolicy,
    RecoveryPolicy,
    UpdateOptions,
    UpdatePolicy,
    Workload,
)
from opstend.workloads.reviews import again, rules
from opstend.workloads.reviews import settings as update_settings
from opstend.zorec import settings as zorec

if TYPE_CHECKING:
    from opstend.runtime import Runtime
    from opstend.settings_change import Change

Doc = dict[str, Any]
# Kept by its own job (`settings.change_app`): an operator may approve it, as an operator
# could change these rules before they were a job.
CHANGE, CHANGE_APP = "settings.change", "settings.change_app"


class Kind(StrEnum):
    TEXT = "text"
    NUMBER = "number"
    YES_NO = "yes-no"
    CHOICE = "choice"
    LIST = "list"
    SECRET = "secret"  # noqa: S105 - a kind of setting


class Refused(ValueError):
    """What was asked for cannot be; `status` is the answer of the API."""

    def __init__(self, reason: str, status: int = 422) -> None:
        super().__init__(reason)
        self.status = status


@dataclass(frozen=True)
class Setting:
    id: str
    name: str
    kind: Kind
    at: tuple[str, ...] = ()  # where in the group's document; a secret has no place there
    help: str = ""
    limits: Doc = field(default_factory=dict)
    # Values that hold at once when a person sets them on a page, without a job.
    at_once: tuple[Any, ...] = ()
    # Everybody signed in reads the jobs, but this value only an administrator: a topic or
    # an address of a webhook lets whoever knows it in. A job shows its beginning. Of a
    # list of objects, `masks` names the fields this is about.
    private: bool = False
    masks: tuple[str, ...] = ()
    # What a preview says instead of a value too long to read, whoever reads it.
    shows: Callable[[Any], str] | None = None

    def of(self, doc: Doc) -> Any:
        found: Any = doc
        for key in self.at:
            found = found.get(key) if isinstance(found, dict) else None
        return found

    def put(self, doc: Doc, value: Any) -> None:
        for key in self.at[:-1]:
            doc = doc.setdefault(key, {})
        doc[self.at[-1]] = value


@dataclass
class Saving:
    """How a change came about, for what follows from saving it."""

    by: str
    secrets: dict[str, str] = field(default_factory=dict)  # setting -> value; "" removes
    in_person: bool = False  # asked for by a person signed in to the web app
    reviewed: tuple[str, ...] = ()  # parts of the first steps this settles


def _options(*pairs: tuple[Any, str]) -> Doc:
    return {"options": [{"value": v, "label": label} for v, label in pairs]}


def _in(group: str, name: str) -> str:
    return tr("{group}: {name}", group=group, name=name)


class Group:
    """Settings stored together. `subject` is the machine or application they belong to,
    "" for the fleet's own."""

    key: ClassVar[str]
    page: ClassVar[str]
    gate: ClassVar[str] = "admin"  # who may change it, see `settings_index_api.routes`
    reads: ClassVar[Role] = Role.ADMIN  # who sees the values
    action: ClassVar[str] = CHANGE

    @property
    def role(self) -> Role:
        return Role.OPERATOR if self.gate == "operator" else Role.ADMIN

    def subjects(self, rt: Runtime) -> Iterator[str]:
        """What there are settings for, without the applications (`places`)."""
        yield ""

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        raise NotImplementedError

    def read(self, rt: Runtime, subject: str) -> Doc:
        raise NotImplementedError

    def default(self, rt: Runtime, subject: str) -> Doc:
        return {}

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        """The document as it would be stored. Raises `ValueError` with the reason."""
        return doc

    def permit(self, rt: Runtime, s: Any, old: Doc, new: Doc, *, in_person: bool) -> bool:
        """Refuse what this person may not choose; whether a person has to approve it."""
        return False

    def asks(self, rt: Runtime, c: Change) -> str:
        """The proof only a person can give for this change: "password", "fingerprint",
        "key" or none. It is given with the approval (`api.proof`), unless who prepared the
        change gave it in that same request."""
        return ""

    def shown(self, rt: Runtime, c: Change) -> str:
        """What the approver compares their proof with."""
        return ""

    def fits(self, rt: Runtime, c: Change) -> None:
        """Refuse a change whose values and secrets do not go together. Asks nobody else."""

    async def ready(self, rt: Runtime, new: Doc, secrets: dict[str, str]) -> Doc:
        """Try what is to be used, before a job is made of it: what it answered. Raises
        `Refused` when it does not work."""
        return {}

    def remarks(self, rt: Runtime, c: Change) -> list[str]:
        """What a person should know before approving, behind the values."""
        return []

    def held(self, rt: Runtime, setting: str) -> bool:
        """Whether a secret is stored for this setting."""
        return False

    def seal_ready(self, rt: Runtime, setting: str) -> None:
        """Raise why a secret of this setting could not be stored now."""

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        raise NotImplementedError

    def target(self, subject: str) -> str:
        return f"settings/{self.key}"


# -- automation -------------------------------------------------------------------------


def _areas() -> list[tuple[str, str, str]]:
    return [
        ("restart", tr("Restart services"), ""),
        ("reschedule", tr("Move roles and workloads"), ""),
        (
            "address",
            tr("Follow a machine's new address"),
            tr(
                "A virtual machine of the fleet that got another address in the same network is "
                "reached there again, once its certificate is checked. Doubtful cases always "
                "wait for your approval."
            ),
        ),
        ("patch", tr("Security updates"), ""),
        ("upgrade", tr("Feature updates and firmware"), ""),
        (
            "opstend",
            tr("Update OpsTend itself"),
            tr(
                "A newer release of OpsTend, one rollout across all nodes. With “propose” you approve it; with “do it” it runs in the maintenance window."
            ),
        ),
        ("quarantine", tr("Take exposed services offline"), ""),
        ("network", tr("Network changes"), ""),
        (
            "hardening",
            tr("Fix security findings"),
            tr(
                "Changes that fix a security finding, such as allowing SSH sign-in with keys only. A fix you start from a finding always waits for your approval. With “report only”, OpsTend also offers none on its own."
            ),
        ),
        ("deploy", tr("Create and change services"), ""),
        ("backup", tr("Backups"), ""),
        ("power", tr("Power actions"), ""),
        ("sandbox", tr("Remove expired sandboxes"), ""),
        (
            "system",
            tr("Set up and repair system services"),
            tr(
                "The services OpsTend itself needs, such as the one for vulnerability data: install them, connect to them again after a move, and repair them."
            ),
        ),
        (
            "maintenance",
            tr("Maintain OpsTend's helper containers"),
            tr(
                "Settings of the containers OpsTend runs beside your applications, such as the port forwarders, that can only change by making the container anew. Always in the maintenance window."
            ),
        ),
    ]


class Automation(Group):
    key, page, gate, reads = "automation", "/settings?tab=automation", "automation", Role.VIEWER

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        own, window, limits = (
            tr("What OpsTend may do on its own"),
            tr("Maintenance window"),
            tr("Loop limits"),
        )
        levels = _options(
            ("observe", tr("Report only")), ("propose", tr("Propose")), ("auto", tr("Do it"))
        )
        often = tr("How often OpsTend may touch the same target before it asks you.")
        severity = _options((None, tr("Off")), ("critical", tr("Critical")),
                            ("high", tr("High or critical")))  # fmt: skip
        timing = _options(
            ("at_once", tr("Install at once")),
            ("exploited_at_once", tr("Known exploited at once, the rest in the window")),
            ("in_window", tr("All in the window")),
        )
        n, t = Kind.NUMBER, Kind.TEXT
        return [
            Setting("automation/kill-switch", tr("Automation kill switch"), Kind.YES_NO,
                    ("kill_switch",),
                    tr("Pauses all automatic changes. Observation and insights continue."),
                    at_once=(True,)),
            Setting("automation/cut-off-backups",
                    tr("A node cut off from the cluster backs up its applications to its own machine"),
                    Kind.YES_NO, ("island_backups",),
                    tr("Off by default: a copy on the same machine does not protect against losing the machine, it takes room there, and the application stops for a moment as with every backup. It helps when a node can be cut off for days.")),
            Setting("automation/own-update-wait", tr("Wait before proposing a new OpsTend release (days)"),
                    Kind.NUMBER, ("own_update_wait_days",),
                    tr("How long a release has been published before OpsTend proposes it. 0: at once. The button on Updates always takes the newest."),
                    {"min": 0, "max": 14}),
            Setting("automation/backup-first", tr("Back up before changes that interrupt something"),
                    Kind.YES_NO, ("require_backup_before_disruptive",)),
            *(Setting(f"automation/areas/{area}", _in(own, name), Kind.CHOICE,
                      ("autonomy", area), text, levels) for area, name, text in _areas()),
            Setting("automation/window/name", _in(window, tr("Name")), t, ("window", "name")),
            Setting("automation/window/days", _in(window, tr("Days")), Kind.LIST,
                    ("window", "days"), limits=_options(*((d, d) for d in DAYS))),
            Setting("automation/window/start", _in(window, tr("Begins at")), t,
                    ("window", "start"), limits={"format": "time"}),
            Setting("automation/window/duration", _in(window, tr("Duration (minutes)")), n,
                    ("window", "duration_minutes"),
                    tr("Reboots and updates start only here – except for acute risk."),
                    {"min": 5, "max": 1440}),
            Setting("automation/window/time-zone", _in(window, tr("Time zone")), t,
                    ("window", "timezone")),
            Setting("automation/security/timing", tr("When security updates install"), Kind.CHOICE,
                    ("security_updates", "timing"),
                    tr("When security updates of machines and applications install. Autonomy, loop limits and the kill switch still apply."),
                    timing),
            Setting("automation/security/severity",
                    _in(tr("Security updates"), tr("Also at once from severity")),
                    Kind.CHOICE, ("security_updates", "min_severity"), limits=severity),
            Setting("automation/security/likelihood",
                    _in(tr("Security updates"), tr("Also at once from EPSS")), n,
                    ("security_updates", "min_epss"),
                    tr("The probability that a flaw is exploited soon, from 0 to 1. Empty: off."),
                    {"min": 0, "max": 1, "empty": True}),
            Setting("automation/limits/changes", _in(limits, tr("At most")), n,
                    ("budget", "max_actions"), often, {"min": 1}),
            Setting("automation/limits/minutes", _in(limits, tr("per minutes")), n,
                    ("budget", "per_minutes"), often, {"min": 1}),
            Setting("automation/limits/cooldown", _in(limits, tr("Cooldown (min)")), n,
                    ("budget", "cooldown_minutes"), often, {"min": 0}),
        ]  # fmt: skip

    def read(self, rt: Runtime, subject: str) -> Doc:
        return self._whole(rt.policy)

    @staticmethod
    def _whole(policy: Policy) -> Doc:
        doc = policy.model_dump(mode="json")
        # An area a policy does not name is one a person decides (`Governor.decide`).
        doc["autonomy"] = {
            area: doc["autonomy"].get(area, Autonomy.PROPOSE.value) for area, _, _ in _areas()
        }
        return doc

    def default(self, rt: Runtime, subject: str) -> Doc:
        return Policy().model_dump(mode="json")

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        return self._whole(Policy.model_validate(doc))

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        await rt.save_policy(Policy.model_validate(new))
        if how.reviewed:
            await first_steps.mark_reviewed(rt, *how.reviewed)
        rt.audit.record(
            how.by, "policy.update", "policy", detail={"kill_switch": new["kill_switch"]}
        )


# -- Zorec and its models ---------------------------------------------------------------


def _ai_key(provider: str) -> str:
    return f"ai/keys/{provider}"


def same_server(stored: zorec.ProviderConfig | None, given: zorec.ProviderConfig) -> bool:
    """Whether a provider is still the server its stored key was given for."""
    if stored is None:
        return False
    return (stored.kind, (stored.url or "").rstrip("/")) == (
        given.kind,
        (given.url or "").rstrip("/"),
    )


class Ai(Group):
    key, page = "ai", "/settings?tab=ai"

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        search, commands = tr("Automatic model search"), tr("Commands")
        sources = [(p["id"], p.get("label") or p["id"]) for p in doc["providers"]]
        one = _options((None, tr("None")), *sources)
        runs = _options(
            ("off", tr("Off")), ("confirm", tr("Ask every time")),
            ("read_only", tr("Read-only on its own")), ("auto", tr("Everything on its own")),
        )  # fmt: skip
        patterns = tr("Names of models; * stands for any text.")
        return [
            Setting("ai/enabled", tr("Use AI"), Kind.YES_NO, ("enabled",)),
            Setting("ai/active", tr("Model source Zorec uses"), Kind.CHOICE, ("active",), limits=one),
            Setting("ai/fallback", tr("Model source when that one fails"), Kind.CHOICE,
                    ("fallback",), limits=one),
            Setting("ai/providers", tr("Model sources"), Kind.LIST, ("providers",),
                    tr("Where Zorec's answers come from. Keys are kept in OpenBao."),
                    {"items": "object"}, private=True, masks=("url", "command")),
            *(Setting(_ai_key(key), _in(label, tr("API key")), Kind.SECRET)
              for key, label in sources),
            *(Setting(f"ai/permissions/{c['id']}", _in(tr("Permissions"), c["label"]),
                      Kind.YES_NO, ("capabilities", c["id"]), c["description"])
              for c in zorec.catalog()["capabilities"]),
            Setting("ai/commands/consoles", _in(commands, tr("In consoles (@zorec)")), Kind.CHOICE,
                    ("execution", "console"), limits=runs),
            Setting("ai/commands/chat", _in(commands, tr("In the chat")), Kind.CHOICE,
                    ("execution", "chat"), limits=runs),
            Setting("ai/commands/rounds", tr("Follow-up rounds after commands"), Kind.NUMBER,
                    ("execution", "rounds"), limits={"min": 1, "max": 8}),
            Setting("ai/search/enabled", _in(search, tr("Search regularly")), Kind.YES_NO,
                    ("selection", "enabled")),
            Setting("ai/search/switch", _in(search, tr("Switch automatically")), Kind.YES_NO,
                    ("selection", "auto_switch")),
            Setting("ai/search/reach", _in(search, tr("Models from")), Kind.CHOICE,
                    ("selection", "reach"), limits=_options(
                        ("local", tr("Only my network")),
                        ("subscription", tr("My network and subscriptions")),
                        ("cloud", tr("Also cloud APIs")))),
            Setting("ai/search/prefer", _in(search, tr("Prefer")), Kind.CHOICE,
                    ("selection", "prefer"), limits=_options(
                        ("quality", tr("Best answers")), ("speed", tr("Fast answers")),
                        ("local", tr("My network first")))),
            Setting("ai/search/only", _in(search, tr("Only models matching")), Kind.LIST,
                    ("selection", "include"), patterns),
            Setting("ai/search/never", _in(search, tr("Never")), Kind.LIST,
                    ("selection", "exclude"), patterns),
            Setting("ai/search/sources", _in(search, tr("Model sources")), Kind.LIST,
                    ("selection", "providers"), tr("Empty: all of them."), _options(*sources)),
            Setting("ai/search/most", _in(search, tr("Models tested at most")), Kind.NUMBER,
                    ("selection", "max_candidates"), limits={"min": 1, "max": 20}),
            Setting("ai/search/days", _in(search, tr("Every (days)")), Kind.NUMBER,
                    ("selection", "interval_days"), limits={"min": 1, "max": 90}),
        ]  # fmt: skip

    @staticmethod
    def _open(ai: zorec.AISettings) -> Doc:
        """Without the ids of the stored keys."""
        doc = ai.model_dump(mode="json")
        for provider in doc["providers"]:
            provider.pop("secret_id", None)
        # A permission nobody gave is off (`AISettings.allowed`).
        given = doc["capabilities"]
        doc["capabilities"] = {c.value: bool(given.get(c.value)) for c in zorec.Capability}
        return doc

    def read(self, rt: Runtime, subject: str) -> Doc:
        return self._open(rt.ai)

    def default(self, rt: Runtime, subject: str) -> Doc:
        return self._open(zorec.AISettings())

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        new = zorec.AISettings.model_validate(doc)
        ids = [p.id for p in new.providers]
        if len(ids) != len(set(ids)):
            raise Refused(tr("Every provider needs its own id."))
        for ref in (new.active, new.fallback):
            if ref and ref not in ids:
                raise Refused(tr("Unknown provider {id}", id=ref))
        return self._open(new)

    def held(self, rt: Runtime, setting: str) -> bool:
        found = rt.ai.provider(setting.removeprefix("ai/keys/"))
        return bool(found and found.secret_id)

    def seal_ready(self, rt: Runtime, setting: str) -> None:
        if rt.vault.outside is not None:
            rt.vault.outside(f"zorec/{setting.removeprefix('ai/keys/')}")

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        ai, before = zorec.AISettings.model_validate(new), rt.ai
        stored = {p.id: p.secret_id for p in before.providers}
        for p in ai.providers:
            # A stored key belongs to one server: it never follows to another.
            p.secret_id = stored.get(p.id) if same_server(before.provider(p.id), p) else None
            key = how.secrets.get(_ai_key(p.id))
            if key == "":
                p.secret_id = None
            elif key:
                p.secret_id = f"zorec-{p.id}"
                doc = rt.vault.seal(
                    p.secret_id, key, label=f"Zorec: {p.label}", owner=f"zorec/{p.id}"
                )
                await rt.write({"op": "put", "kind": "secret", "id": p.secret_id, "data": doc})
        for secret_id in set(stored.values()) - {p.secret_id for p in ai.providers}:
            if secret_id:
                await rt.write({"op": "delete", "kind": "secret", "id": secret_id})
        await rt.save_ai(ai)
        had, has = ({c.value for c in zorec.Capability if x.allowed(c)} for x in (before, ai))
        rt.audit.record(
            how.by,
            "zorec.settings",
            "zorec",
            detail={
                "enabled": ai.enabled,
                "active": ai.active,
                "granted": sorted(has - had),
                "revoked": sorted(had - has),
            },
        )
        rt.publish({"type": "zorec.settings"})


# -- notifications ----------------------------------------------------------------------

TOKEN = "notifications/token"  # noqa: S105 - the id of a setting


class Notifications(Group):
    key, page = "notifications", "/settings?tab=notifications"

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        mail, text = tr("E-mail"), Kind.TEXT
        return [
            Setting("notifications/enabled", tr("Send notifications"), Kind.YES_NO, ("enabled",)),
            Setting("notifications/way", tr("Way"), Kind.CHOICE, ("kind",), limits=_options(
                ("ntfy", tr("ntfy (app for Android and iOS)")), ("email", tr("E-mail")),
                ("webhook", tr("Webhook (your own service)")))),
            Setting("notifications/server", tr("Server address"), text, ("url",),
                    limits={"max_length": 500}, private=True),
            Setting("notifications/topic", tr("Topic"), text, ("topic",),
                    tr("On a public server anyone who knows the topic can read the messages: use a long random one, your own server, or a server with access control."),
                    {"max_length": 64}, private=True),
            Setting(TOKEN, tr("Access token, signing secret or password of the channel"), Kind.SECRET,
                    help=tr("It belongs to one server: with another address it is forgotten.")),
            Setting("notifications/language", tr("Language of the messages"), Kind.CHOICE,
                    ("language",), limits=_options(*((x, x) for x in languages()))),
            Setting("notifications/app-address",
                    tr("Address of this app, for the link in messages"), text, ("app_url",),
                    limits={"max_length": 300}),
            Setting("notifications/mail/server", _in(mail, tr("Mail server")), text,
                    ("smtp_host",), limits={"max_length": 253}),
            Setting("notifications/mail/port", _in(mail, tr("Port")), Kind.NUMBER, ("smtp_port",),
                    limits={"min": 1, "max": 65535}),
            Setting("notifications/mail/encryption", _in(mail, tr("Encryption")), Kind.CHOICE,
                    ("smtp_security",), limits=_options(
                        ("starttls", tr("STARTTLS (port 587)")), ("tls", tr("TLS (port 465)")),
                        ("none", tr("None (only for a mail server on your own network)")))),
            Setting("notifications/mail/user",
                    _in(mail, tr("User name (if the server needs one)")), text, ("smtp_user",),
                    limits={"max_length": 200}, private=True),
            Setting("notifications/mail/sender", _in(mail, tr("Sender")), text, ("mail_from",),
                    limits={"max_length": 254}, private=True),
            Setting("notifications/mail/recipients", _in(mail, tr("Recipients")), text,
                    ("mail_to",), tr("Separate several addresses with commas."),
                    {"max_length": 1000}, private=True),
            Setting("notifications/approve/links", tr("Approve from the notification"),
                    Kind.YES_NO, ("approve_links",),
                    tr("Whoever holds the message can approve as this account. Browser notifications approve as the person who turned them on.")),
            Setting("notifications/approve/account", tr("Links approve as"), text, ("approve_as",),
                    limits={"max_length": 64}),
            Setting("notifications/scheduled-updates",
                    tr("Also tell when a reviewed update is scheduled"), Kind.YES_NO,
                    ("scheduled_updates",)),
        ]  # fmt: skip

    def read(self, rt: Runtime, subject: str) -> Doc:
        return rt.notification_channel.model_dump(mode="json")

    def default(self, rt: Runtime, subject: str) -> Doc:
        return notify.Channel().model_dump(mode="json")

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        channel = notify.Channel.model_validate(doc)
        if channel.enabled and (problem := channel.problem()):
            raise Refused(problem)
        if channel.approve_links:
            approver = rt.store.get("user", channel.approve_as)
            if approver is None or RANK[Role(approver["role"])] < RANK[Role.OPERATOR]:
                raise Refused(tr("Links can approve only as an operator or administrator."))
        return channel.model_dump(mode="json")

    def held(self, rt: Runtime, setting: str) -> bool:
        return rt.store.get("secret", notify.TOKEN_SECRET) is not None

    def seal_ready(self, rt: Runtime, setting: str) -> None:
        if rt.vault.outside is not None:
            rt.vault.outside("notifications")

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        async def keep(secret_id: str, value: str, label: str) -> None:
            sealed = rt.vault.seal(secret_id, value, label=label, owner="notifications")
            await rt.write({"op": "put", "kind": "secret", "id": secret_id, "data": sealed})

        channel, token = notify.Channel.model_validate(new), how.secrets.get(TOKEN)
        # A stored token belongs to one server; it must not follow to another address.
        moved = any(old.get(k) != new[k] for k in ("url", "kind", "smtp_host", "smtp_user"))
        if channel.approve_links and rt.approval_key() is None:
            await keep(approval_links.KEY_SECRET, approval_links.new_key(), "Key of approval links")
        elif not channel.approve_links and rt.approval_key() is not None:
            # Every link sent so far stops working.
            await rt.write({"op": "delete", "kind": "secret", "id": approval_links.KEY_SECRET})
        if token:
            await keep(notify.TOKEN_SECRET, token, "Notification token")
        elif token == "" or moved:
            await rt.write({"op": "delete", "kind": "secret", "id": notify.TOKEN_SECRET})
        await rt.write({"op": "meta", "key": notify.CONFIG, "value": channel.model_dump_json()})
        rt.audit.record(
            how.by,
            "notifications.save",
            "notifications",
            detail={"kind": channel.kind, "approve_links": channel.approve_links},
        )


# -- applications -----------------------------------------------------------------------


def _update_rule(at: str, prefix: str, name: str) -> list[Setting]:
    """The rule for updates and its options, of the fleet and of one application."""
    marked = tr(
        "Without this, a fix waits for you when a keyword such as “migration” marks a line in its release notes. That is safer but brings false alarms, for example for “Fixed a failed migration”. With it, such lines are only shown, and a step by hand can be missed. Only a signed-in person can switch it on, not an AI."
    )
    wider = tr(
        "Without this, a version that may reach or do more waits for one approval, with the report attached."
    )
    group = tr("Fully automatic with Zorec")
    return [
        Setting(f"{prefix}rule", name, Kind.CHOICE, (at,), limits=_options(
            ("autonomous", group),
            ("automatic", tr("Fixes by themselves, newer versions after asking")),
            ("ask", tr("Always ask")), ("off", tr("Do not offer by itself")))),
        Setting(f"{prefix}major-versions", _in(group, tr("Also new major versions")),
                Kind.YES_NO, ("options", "majors")),
        Setting(f"{prefix}wider-rights", _in(group, tr("Also when it may do more")),
                Kind.YES_NO, ("options", "wider_rights"), wider),
        Setting(f"{prefix}marked-fixes",
                _in(group, tr("Also fixes with a marked line in their notes")),
                Kind.YES_NO, ("options", "marked_fixes"), marked),
    ]  # fmt: skip


def _update_permit(rt: Runtime, s: Any, at: str, old: Doc, new: Doc, *, in_person: bool) -> bool:
    before = UpdateOptions.model_validate(old["options"])
    options = UpdateOptions.model_validate(new["options"])
    rules.allowed(rt, s, UpdatePolicy(new[at]), options, before, in_person=in_person)
    return options.marked_fixes and not before.marked_fixes


class NewApps(Group):
    """The rule for updates a new installation starts with."""

    key, page, reads = "updates", "/apps", Role.VIEWER

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        return _update_rule(
            "policy", "updates/", tr("Updates of applications you install from now on")
        )

    def read(self, rt: Runtime, subject: str) -> Doc:
        policy, options = update_settings.default(rt.store)
        return {"policy": policy.value, "options": options.model_dump(mode="json")}

    def default(self, rt: Runtime, subject: str) -> Doc:
        return {"policy": UpdatePolicy.AUTOMATIC.value,
                "options": UpdateOptions().model_dump(mode="json")}  # fmt: skip

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        return {"policy": UpdatePolicy(doc["policy"]).value,
                "options": UpdateOptions.model_validate(doc["options"]).model_dump(mode="json")}  # fmt: skip

    def permit(self, rt: Runtime, s: Any, old: Doc, new: Doc, *, in_person: bool) -> bool:
        return _update_permit(rt, s, "policy", old, new, in_person=in_person)

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        options = UpdateOptions.model_validate(new["options"])
        for command in update_settings.commands(UpdatePolicy(new["policy"]), options):
            await rt.write(command)
        rt.audit.record(how.by, "apps.update_default", "apps", detail=new)


class Agreements(Group):
    """Whether a person agrees before an application gets their subscription entry."""

    key, page = "subscriptions", "/subscriptions"

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        return [Setting(
            "subscriptions/ask-first",
            tr("Ask a person before an application gets their subscription entry"),
            Kind.YES_NO, ("ask",),
            tr("Without this, an administrator can let an application use anyone's entry, "
               "and with a terminal on its host read the value there. Only a signed-in "
               "person can switch it off."),
        )]  # fmt: skip

    def read(self, rt: Runtime, subject: str) -> Doc:
        return {"ask": agreements.on(rt.store)}

    def default(self, rt: Runtime, subject: str) -> Doc:
        return {"ask": True}

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        return {"ask": bool(doc["ask"])}

    def permit(self, rt: Runtime, s: Any, old: Doc, new: Doc, *, in_person: bool) -> bool:
        return old["ask"] and not new["ask"]

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        value = "yes" if new["ask"] else "no"
        await rt.write({"op": "meta", "key": agreements.SWITCH, "value": value})
        rt.audit.record(how.by, "subscription.agreement.rule", "subscriptions", detail=new)


class Look(Group):
    key, page = "catalog", "/apps/sources"

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        return [Setting("catalog/look-hours", tr("How often to look for new services and versions"),
                        Kind.NUMBER, ("interval_hours",),
                        tr("Hours between two looks. Empty: only when you ask."),
                        {"min": 1, "max": 24, "empty": True})]  # fmt: skip

    def read(self, rt: Runtime, subject: str) -> Doc:
        return published.look_settings(rt.store).model_dump(mode="json")

    def default(self, rt: Runtime, subject: str) -> Doc:
        return published.LookSettings().model_dump(mode="json")

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        return published.LookSettings.model_validate(doc).model_dump(mode="json")

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        look = published.LookSettings.model_validate(new)
        await rt.write({"op": "meta", "key": published.LOOK, "value": look.model_dump_json()})
        rt.audit.record(how.by, "catalog.look", "catalog/look", detail=new)


class Moves(Group):
    key, page, reads = "storage", "/settings?tab=storage", Role.VIEWER

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        return [Setting("storage/old-copy-days",
                        tr("Days the old copy of a moved application is kept"), Kind.NUMBER,
                        ("hold_days",), tr("0 deletes it as soon as the new place runs."),
                        {"min": 0, "max": relocate.MAX_HOLD_DAYS})]  # fmt: skip

    def read(self, rt: Runtime, subject: str) -> Doc:
        return {"hold_days": relocate_job.hold_days(rt.store)}

    def default(self, rt: Runtime, subject: str) -> Doc:
        return {"hold_days": relocate.DEFAULT_HOLD_DAYS}

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        days = doc["hold_days"]
        if isinstance(days, bool) or not isinstance(days, int):
            raise Refused(tr("A whole number is needed."))
        return {"hold_days": days}

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        await rt.write(
            {"op": "put", "kind": relocate_job.SETTINGS, "id": "default", "data": dict(new)}
        )
        rt.audit.record(how.by, "relocation.settings", "relocation", detail=new)


class AuditYears(Group):
    key, page = "audit", "/settings?tab=recovery"

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        places = [(loc.id, loc.name) for loc in locations.list_locations(rt.store)
                  if loc.use == "backup" and not rt.store.get(locations.SUPERSEDED, loc.id)]  # fmt: skip
        return [Setting("audit/archive-to", tr("Move finished years of the audit log to"),
                        Kind.CHOICE, ("location",),
                        tr("Off: every entry stays on its controller. With a storage location, OpsTend writes each finished year into a file there, reads it back, and only then removes those entries here."),
                        _options(("", tr("Nowhere: keep everything here")), *places))]  # fmt: skip

    def read(self, rt: Runtime, subject: str) -> Doc:
        return {"location": audit_archive.chosen(rt.store)}

    def default(self, rt: Runtime, subject: str) -> Doc:
        return {"location": ""}

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        wanted = str(doc.get("location") or "")
        loc = locations.get(rt.store, wanted) if wanted else None
        if wanted and (loc is None or loc.use != "backup"):
            raise Refused(tr("This storage location does not exist."))
        if wanted and rt.store.get(locations.SUPERSEDED, wanted):
            raise Refused(tr("This storage is already replaced and for reading only."))
        return {"location": wanted}

    def remarks(self, rt: Runtime, c: Change) -> list[str]:
        out: list[str] = []
        loc = locations.get(rt.store, c.new["location"]) if c.new["location"] else None
        if loc is not None:  # what is approved here takes entries away from then on
            out.append(
                tr(
                    "From then on, finished years of each controller's audit log are written "
                    "into files at {location}. Once a file is there and read back, those "
                    "entries are removed from the controller: its own log gets shorter.",
                    location=loc.name,
                )
            )
            out.append(self._who_starts(rt))
        if audit_archive.records(rt.store):
            out.append(
                tr(
                    "Files already moved out stay where they are. Nothing is brought back and "
                    "nothing is deleted."
                )
            )
        return out

    @staticmethod
    def _who_starts(rt: Runtime) -> str:
        level = rt.policy.autonomy.get(Category.BACKUP, Autonomy.PROPOSE)
        if level == Autonomy.AUTO:
            return tr(
                "In your automation settings “Backups” runs alone: from then on this happens "
                "by itself, each year, without asking again."
            )
        if level == Autonomy.PROPOSE:
            return tr(
                "Each year OpsTend proposes the move, and it waits for you (Settings, "
                "Automation, “Backups”)."
            )
        return tr(
            "In your automation settings “Backups” only reports: nothing is moved until that "
            "changes."
        )

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        await rt.write({"op": "meta", "key": audit_archive.SETTING, "value": new["location"]})
        rt.audit.record(how.by, "audit.archive_setting", "audit", detail=new)


class OwnProxy(Group):
    key, page, reads = "entry", "/settings?tab=entry", Role.VIEWER

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        return [Setting("entry/own-proxy", tr("I run a reverse proxy myself"), Kind.YES_NO,
                        ("enabled",),
                        tr("OpsTend lists for each public entry the host name and where to send its requests, and counts those applications as reached from the internet."))]  # fmt: skip

    def read(self, rt: Runtime, subject: str) -> Doc:
        return {"enabled": rt.store.meta(entry.PROVIDER) == "external"}

    def default(self, rt: Runtime, subject: str) -> Doc:
        return {"enabled": False}

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        if doc["enabled"] and entry.entries(rt.store, rt.adapters()):
            raise Refused(tr("OpsTend runs the entry itself. Remove it first."), 409)
        return {"enabled": bool(doc["enabled"])}

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        value = "external" if new["enabled"] else ""
        await rt.write({"op": "meta", "key": entry.PROVIDER, "value": value})
        rt.audit.record(how.by, "entry.external", "entry/public", detail=new)


# -- one machine ------------------------------------------------------------------------


class Machine(Group):
    """What a person sets for one Linux machine: its updates, its passwords over SSH, and
    whether it routes."""

    key, page, reads = "hosts", "/infra/{subject}", Role.VIEWER

    def subjects(self, rt: Runtime) -> Iterator[str]:
        yield from sorted(str(h["id"]) for h in rt.store.list("host")
                          if h.get("platform") == "linux")  # fmt: skip

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        host = rt.store.get("host", subject) or {}
        name = name_of(rt.store, subject)
        modes = [
            ("auto", tr("Automatic")),
            ("security", tr("Security updates by themselves")),
            ("all", tr("All updates by themselves")),
            ("manual", tr("Only when I start them")),
        ]
        if not host_mode.knows_security(host):
            modes.pop(1)
        found = [Setting(f"hosts/{subject}/updates",
                         _in(name, tr("Installs by itself in the maintenance window")),
                         Kind.CHOICE, ("updates",), limits=_options(*modes))]  # fmt: skip
        if subject in rt.machines:
            found.append(
                Setting(f"hosts/{subject}/keep_passwords",
                        _in(name, tr("Keep sign-in with passwords over SSH")),
                        Kind.YES_NO, ("keep_passwords",),
                        tr("OpsTend then does not offer to allow only SSH keys on this machine. Switching this changes nothing on the machine."))
            )  # fmt: skip
            found.append(
                Setting(f"hosts/{subject}/router",
                        _in(name, tr("This machine routes between networks")),
                        Kind.YES_NO, ("router",),
                        tr("If this machine routes between your networks, OpsTend shows them with their clients and can block traffic between them."))
            )  # fmt: skip
        return found

    def read(self, rt: Runtime, subject: str) -> Doc:
        kept = (rt.store.get(host_mode.KIND, subject) or {}).get("keep_passwords")
        return {"updates": host_mode.chosen(rt.store, subject).value,
                "keep_passwords": bool(kept),
                "router": rt.store.get(network_modules.KIND, subject) is not None}  # fmt: skip

    def default(self, rt: Runtime, subject: str) -> Doc:
        return {"updates": host_mode.Mode.AUTO.value, "keep_passwords": False, "router": False}

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        mode = host_mode.Mode(doc["updates"])
        host = rt.store.get("host", subject) or {}
        if mode == host_mode.Mode.SECURITY and not host_mode.knows_security(host):
            raise Refused(
                tr("This distribution does not mark security updates. Choose all or none.")
            )
        return {"updates": mode.value, "keep_passwords": bool(doc["keep_passwords"]),
                "router": bool(doc["router"])}  # fmt: skip

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        changed = [k for k in ("updates", "keep_passwords") if new[k] != old[k]]
        if changed:
            # What else is noted for the host stays (which "no" was taken over, say).
            doc = {**(rt.store.get(host_mode.KIND, subject) or {}), "id": subject,
                   **{k: new[k] for k in changed}}  # fmt: skip
            await rt.write({"op": "put", "kind": host_mode.KIND, "id": subject, "data": doc})
        if "updates" in changed:
            rt.audit.record(how.by, "host.update_mode", subject, detail={"updates": new["updates"]})
        if "keep_passwords" in changed:
            detail = {"keep_passwords": new["keep_passwords"]}
            rt.audit.record(how.by, "host.keep_passwords", subject, detail=detail)
        if new["router"] != old["router"]:
            if new["router"]:
                doc = {"id": subject, "kind": SOURCE, "host_id": subject,
                       "by": how.by, "at": utcnow().timestamp()}  # fmt: skip
                await rt.write(
                    {"op": "put", "kind": network_modules.KIND, "id": subject, "data": doc}
                )
            else:
                await rt.write({"op": "delete", "kind": network_modules.KIND, "id": subject})
            rt.audit.record(
                how.by, "network.router", f"host/{subject}", detail={"enabled": new["router"]}
            )

    def target(self, subject: str) -> str:
        return f"host/{subject}"


# -- one application --------------------------------------------------------------------


class AppRules(Group):
    """What OpsTend does with one application by itself: updates, backups, recovery."""

    key, page, gate, reads = "apps", "/apps/{subject}", "operator", Role.VIEWER
    action = CHANGE_APP

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        at, backups = f"apps/{subject}/", tr("Backups")
        return [
            *_update_rule("updates", f"{at}updates/", tr("Install updates")),
            Setting(f"{at}recovery/when-host-is-gone", tr("If its host is gone"), Kind.CHOICE,
                    ("recovery",), limits=_options(
                        ("ask", tr("Ask me to start it elsewhere")),
                        ("automatic", tr("Start it elsewhere by itself")),
                        ("off", tr("Wait for the host")))),
            Setting(f"{at}backup/enabled", _in(backups, tr("Automatically")), Kind.YES_NO,
                    ("backup", "enabled")),
            Setting(f"{at}backup/hours", _in(backups, tr("Hours between two backups")), Kind.NUMBER,
                    ("backup", "every_hours"), limits={"min": 1, "max": 744}),
            Setting(f"{at}backup/keep", _in(backups, tr("Keep")), Kind.NUMBER, ("backup", "keep"),
                    limits={"min": 1, "max": 60}),
            Setting(f"{at}backup/test-days", _in(backups, tr("Days between two restore tests")),
                    Kind.NUMBER, ("backup", "test_every_days"), tr("0: no restore tests."),
                    {"min": 0, "max": 365}),
            Setting(f"{at}backup/outside", _in(backups, tr("Copies outside the fleet")), Kind.LIST,
                    ("backup", "outside"),
                    tr("The ids of storage locations, or “all” or “none”."),
                    {"words": ["all", "none"]}),
        ]  # fmt: skip

    @staticmethod
    def _app(rt: Runtime, subject: str) -> Workload:
        doc = rt.store.get("workload", subject)
        if doc is None:
            raise Refused(tr("Application not found"), 404)
        return Workload.model_validate(doc)

    def read(self, rt: Runtime, subject: str) -> Doc:
        w = self._app(rt, subject)
        return {"updates": str(w.updates), "recovery": str(w.recovery),
                "options": w.update_options.model_dump(mode="json"),
                "backup": w.backup.model_dump(mode="json")}  # fmt: skip

    def default(self, rt: Runtime, subject: str) -> Doc:
        policy, options = update_settings.default(rt.store)
        fields = Workload.model_fields
        return {"updates": policy.value, "options": options.model_dump(mode="json"),
                "recovery": str(RecoveryPolicy(fields["recovery"].default)),
                "backup": BackupPolicy().model_dump(mode="json")}  # fmt: skip

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        return {"updates": UpdatePolicy(doc["updates"]).value,
                "options": UpdateOptions.model_validate(doc["options"]).model_dump(mode="json"),
                "recovery": RecoveryPolicy(doc["recovery"]).value,
                "backup": BackupPolicy.model_validate(doc["backup"]).model_dump(mode="json")}  # fmt: skip

    def permit(self, rt: Runtime, s: Any, old: Doc, new: Doc, *, in_person: bool) -> bool:
        if (old["updates"], old["options"]) == (new["updates"], new["options"]):
            return False
        return _update_permit(rt, s, "updates", old, new, in_person=in_person)

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        w = self._app(rt, subject)
        before = w.update_options
        w.updates = UpdatePolicy(new["updates"])
        w.update_options = UpdateOptions.model_validate(new["options"])
        w.recovery = RecoveryPolicy(new["recovery"])
        w.backup = BackupPolicy.model_validate(new["backup"])
        await rt.write(
            {"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")}
        )
        if (old["updates"], old["options"]) != (new["updates"], new["options"]):
            rt.audit.record(how.by, "workload.update_policy", f"workload/{w.id}",
                            detail={"updates": new["updates"], "options": new["options"]})  # fmt: skip
            if how.in_person:
                await again.switched_on(rt, w, before, how.by)
        if old["recovery"] != new["recovery"]:
            rt.audit.record(how.by, "workload.recovery_policy", f"workload/{w.id}",
                            detail={"recovery": new["recovery"]})  # fmt: skip
        if old["backup"] != new["backup"]:
            rt.audit.record(how.by, "workload.backup_policy", f"workload/{w.id}",
                            detail=new["backup"])  # fmt: skip

    def target(self, subject: str) -> str:
        return f"workload/{subject}"


# -- only a person ----------------------------------------------------------------------


class PersonOnly(Group):
    """Settings only a person changes, on their own pages: they are listed so that nobody
    looks for them in vain, and changed by the calls those pages have."""

    key, page, gate = "person", "", "person"

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        return [
            Setting("api/token-rights",
                    tr("Administrator tokens may make connection codes and change the automation policy"),
                    Kind.YES_NO, ("tokens",)),
            Setting("ai/share-typed", tr("Share typed values with Zorec"), Kind.YES_NO, ("typed",)),
            Setting("secrets/unsealing", tr("Unsealing after a restart"), Kind.CHOICE, ("unseal",),
                    limits=_options(("auto", tr("Let OpsTend unseal it")),
                                    ("manual", tr("Let a person unseal it")),
                                    ("external", tr("Not run by OpsTend")))),
        ]  # fmt: skip

    def read(self, rt: Runtime, subject: str) -> Doc:
        from opstend import secretstore
        from opstend.api import token_settings

        return {
            "tokens": token_settings.load(rt).connection_codes_and_automation,
            "typed": zorec.shares_typed(rt.store),
            "unseal": secretstore.load(rt).unseal,
        }

    def default(self, rt: Runtime, subject: str) -> Doc:
        return {"tokens": False, "typed": False, "unseal": "auto"}


GROUPS: dict[str, Group] = {
    g.key: g
    for g in (Automation(), Ai(), Notifications(), NewApps(), Agreements(), Look(), Moves(), OwnProxy(), AuditYears(),
              Machine(), AppRules(), PersonOnly())
}  # fmt: skip
OWN_PAGE = {
    "api": "/settings?tab=api",
    "ai": "/settings?tab=ai",
    "secrets": "/settings?tab=secrets",
}


def places(rt: Runtime, app: str = "") -> Iterator[tuple[Group, str]]:
    """The groups with what they belong to: of the fleet and its machines, or of `app`."""
    if app:
        yield GROUPS["apps"], app
        return
    for group in GROUPS.values():
        if group.key != "apps":
            yield from ((group, subject) for subject in group.subjects(rt))


def place_of(rt: Runtime, setting: str) -> tuple[Group, str]:
    """The group a setting's id belongs to, and the machine or application in it."""
    first, _, rest = setting.partition("/")
    if first in ("hosts", "apps"):
        subject = rest.rpartition("/")[0] if first == "hosts" else rest.partition("/")[0]
        if rt.store.get("host" if first == "hosts" else "workload", subject) is not None:
            return GROUPS[first], subject
    else:
        for group, subject in places(rt):
            if any(s.id == setting for s in group.settings(rt, subject, group.read(rt, subject))):
                return group, subject
        # The key of a source that is being added.
        for start, key in (("ai/", "ai"), ("catalog/tokens/", "sources")):
            if setting.startswith(start):
                return GROUPS[key], ""
    raise unknown(setting)


def unknown(setting: str) -> Refused:
    return Refused(tr("There is no setting {id}.", id=setting[:120]), 404)


def entries(rt: Runtime, role: Role, app: str = "") -> list[Doc]:
    """The list for someone with `role`: values they may not see are left out (`hidden`)."""
    out = []
    for group, subject in places(rt, app):
        doc, usual = group.read(rt, subject), group.default(rt, subject)
        hidden = RANK[role] < RANK[group.reads]
        for s in group.settings(rt, subject, doc):
            secret = s.kind is Kind.SECRET
            value = None if secret else s.of(doc)
            there = group.held(rt, s.id) if secret else value not in (None, "", [])
            changed = there if secret else value != s.of(usual)
            page = group.page or OWN_PAGE[s.id.partition("/")[0]]
            out.append(
                {
                    "id": s.id,
                    "name": s.name,
                    "help": s.help,
                    "type": s.kind.value,
                    "limits": s.limits,
                    "role": group.role.value,
                    "by": "person" if secret or group.gate == "person" else None,
                    "at_once": list(s.at_once),
                    "value": None if hidden else value,
                    "set": None if hidden else there,
                    "source": "person" if changed and not hidden else "default",
                    "hidden": hidden,
                    "why_not": None,
                    "page": page.replace("{subject}", subject),
                }
            )
    return out


# An adapter's kinds of setting (`GET /api/workloads/{id}/config`), as they are called here.
APP_KINDS = {"string": Kind.TEXT, "number": Kind.NUMBER, "boolean": Kind.YES_NO,
             "select": Kind.CHOICE, "secret": Kind.SECRET}  # fmt: skip


def of_adapter(subject: str, blocks: list[Doc]) -> list[Doc]:
    """What the adapter of an application lets a person set, in the same form."""
    out = []
    for item in (x for b in blocks if b["kind"] != "services" for x in b["items"]):
        kind = APP_KINDS.get(str(item["type"]), Kind.TEXT)
        secret = kind is Kind.SECRET
        choices = _options(*((o, str(o)) for o in item["options"])) if item["options"] else {}
        out.append(
            {
                "id": f"apps/{subject}/config/{item['name']}",
                "name": item["label"],
                "help": item["help"],
                "type": kind.value,
                "limits": choices,
                "role": Role.OPERATOR.value,
                "by": "person" if secret else None,
                "at_once": [],
                "value": None if secret else item["value"],
                "set": item["set"],
                "source": item["origin"],
                "hidden": False,
                "why_not": item["why_not"],
                "page": f"/apps/{subject}?tab=config",
            }
        )
    return cast(list[Doc], out)
