"""Changing settings of OpsTend, as a job a person approves.

A step holds the settings of one group (`opstend.settings_index`) with their new values,
and nothing else of the group: two waiting jobs for different settings do not disturb each
other. The preview shows every value before and after; when one of them changed since, the
approval is refused, as for any job.

Everybody who is signed in reads a job's parameters, so a secret is not among them, nor a
value only administrators see (`Setting.private`): it waits sealed with the cluster's data
key in a document of its own (`WAITING`), and that goes when the job ends, however it ends.

The policy never approves these jobs: they can change the policy.
"""

from __future__ import annotations

import copy
import json
import re
import secrets
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from pydantic import ValidationError

from opstend import i18n, settings_control
from opstend.api.auth import RANK
from opstend.core.jobs import (
    ASKS,
    PERSON,
    TERMINAL,
    Context,
    Job,
    JobError,
    JobState,
    Kept,
    Step,
    Untouched,
)
from opstend.i18n import joined, tr
from opstend.secrets import SETTINGS_WAITING, MissingKey
from opstend.settings_connections import CONNECT
from opstend.settings_index import (
    CHANGE,
    CHANGE_APP,
    GROUPS,
    Doc,
    Group,
    Kind,
    Refused,
    Saving,
    Setting,
    place_of,
    unknown,
)
from opstend.workloads.holdback import HeldBack, old_nodes

if TYPE_CHECKING:
    from opstend.runtime import Runtime

FEATURE = "settings-job"
CONNECTIONS_FEATURE = "settings-job-2"
# A node without it would approve a job that asks for a proof without the proof.
PROOF_FEATURE = "settings-job-proof"
ACTIONS = {CHANGE: FEATURE, CHANGE_APP: FEATURE, CONNECT: CONNECTIONS_FEATURE}
WAITING = SETTINGS_WAITING  # store: a value of a job that waits, sealed
SEALED = ("private", "secrets")  # parts of a step whose values wait there
PARTS = ("set", *SEALED, "clear")
BEING_MADE = timedelta(minutes=5)  # a value this young may not have its job yet
LONGEST = 500  # characters of one value in a preview


@dataclass
class Change:
    """What is to change in one group."""

    group: Group
    subject: str
    old: Doc
    new: Doc
    values: Doc = field(default_factory=dict)  # setting -> value
    secrets: dict[str, str] = field(default_factory=dict)  # setting -> secret; "" removes it
    person: bool = False  # only a signed-in person may approve it
    tried: Doc | None = None  # what `Group.ready` found, once it was asked
    asks: str = ""  # the proof the approval asks for, see `Group.asks`


# -- what is asked for ------------------------------------------------------------------


def _said_wrong(exc: ValidationError, settings: list[Setting]) -> Refused:
    """The first thing wrong, with the name of its setting."""
    first = exc.errors()[0]
    at = tuple(str(x) for x in first["loc"])
    about = next((s for s in settings if s.at and s.at == at[: len(s.at)]), None)
    text = str(first["msg"]).removeprefix("Value error, ")
    return Refused(tr("{group}: {name}", group=about.name, name=text) if about else text)


def _chosen(item: Any, limits: dict[str, Any]) -> Any:
    """What an item of a list is chosen by: in a list of objects its `id`."""
    if limits.get("items") == "object" and isinstance(item, dict):
        return item.get("id")
    return item


def _within(s: Setting, value: Any) -> None:
    """The limits the list names. The models behind it check the rest."""
    limits, why = s.limits, ""
    options = [o["value"] for o in limits.get("options") or []]
    if s.kind is Kind.YES_NO and not isinstance(value, bool):
        why = tr("Yes or no (true or false) is needed.")
    elif s.kind is Kind.NUMBER and value is None:
        why = "" if limits.get("empty") else tr("A number is needed.")
    elif s.kind is Kind.NUMBER:
        low, high = limits.get("min"), limits.get("max")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            why = tr("A number is needed.")
        elif low is not None and value < low:
            why = tr("At least {low} is needed.", low=low)
        elif high is not None and value > high:
            why = tr("At most {high} is possible.", high=high)
    elif s.kind is Kind.CHOICE and value not in options:
        why = tr("“{value}” is not possible. Choose one of: {options}.", value=str(value)[:200],
                 options=", ".join("null" if o is None else str(o) for o in options))  # fmt: skip
    elif s.kind is Kind.LIST and value not in limits.get("words", []):
        if not isinstance(value, list):
            why = tr("A list is needed.")
        elif options and (wrong := [str(v) for v in value if _chosen(v, limits) not in options]):
            why = tr("Not possible: {values}.", values=", ".join(wrong)[:200])
    if why:
        raise Refused(tr("{group}: {name}", group=s.name, name=why))


def _checked(rt: Runtime, group: Group, subject: str, doc: Doc) -> Doc:
    try:
        return group.check(rt, subject, doc)
    except ValidationError as exc:
        raise _said_wrong(exc, group.settings(rt, subject, group.read(rt, subject))) from exc


def compared(
    rt: Runtime, group: Group, subject: str, doc: Doc, given: dict[str, str] | None = None
) -> Change:
    """What a whole document, as the earlier `PUT`s take it, changes."""
    old, new = group.read(rt, subject), _checked(rt, group, subject, doc)
    found = [s for s in group.settings(rt, subject, new) if s.at]
    values = {s.id: s.of(new) for s in found if s.of(new) != s.of(old)}
    c = Change(group, subject, old, new, values, _secrets(rt, group, new, subject, given or {}))
    group.fits(rt, c)
    return c


def _offered(rt: Runtime, group: Group, subject: str, doc: Doc) -> dict[str, Setting]:
    """The settings as `doc`, not checked yet, describes them: a choice may name what the
    same change adds, such as a new model source, and not what it takes away."""
    try:
        return {s.id: s for s in group.settings(rt, subject, doc)}
    except (AttributeError, KeyError, TypeError):  # no such list: its own limits say so
        return {}


def asked(rt: Runtime, values: Doc, given: dict[str, str]) -> list[Change]:
    """What single settings, named by their ids, change."""
    places: dict[tuple[str, str], tuple[Doc, dict[str, str]]] = {}
    for key in [*values, *given]:
        group, subject = place_of(rt, key)
        if group.gate == "person":
            raise Refused(tr("Only a person changes this, on its page."), 403)
        mine = places.setdefault((group.key, subject), ({}, {}))
        if key in values:
            mine[0][key] = values[key]
        else:
            mine[1][key] = given[key]
    out = []
    for (name, subject), (wanted, typed) in places.items():
        group = GROUPS[name]
        old = group.read(rt, subject)
        known = {s.id: s for s in group.settings(rt, subject, old)}
        doc = copy.deepcopy(old)
        for key, value in wanted.items():
            if (s := known.get(key)) is None:
                raise unknown(key)
            if s.kind is Kind.SECRET:
                raise Refused(tr("Only a person types a secret, on its page."), 403)
            s.put(doc, value)
        offered = known | _offered(rt, group, subject, doc)
        for key, value in wanted.items():
            _within(offered[key], value)
        new = _checked(rt, group, subject, doc)
        # As stored: an address without its last slash, a day by its short name.
        changed = {k: known[k].of(new) for k in wanted if known[k].of(new) != known[k].of(old)}
        c = Change(group, subject, old, new, changed, _secrets(rt, group, new, subject, typed))
        if c.values or c.secrets:
            group.fits(rt, c)
        out.append(c)
    return [c for c in out if c.values or c.secrets]


def _secrets(
    rt: Runtime, group: Group, doc: Doc, subject: str, given: dict[str, str]
) -> dict[str, str]:
    kinds = {s.id: s.kind for s in group.settings(rt, subject, doc)}
    out = {}
    for key, value in given.items():
        if kinds.get(key) is not Kind.SECRET:
            raise unknown(key)
        if value:
            group.seal_ready(rt, key)
        if value or group.held(rt, key):
            out[key] = value
    return out


# -- what it says -----------------------------------------------------------------------


def said(s: Setting, value: Any) -> str:
    """A value as its setting shows it."""
    if s.shows and value:
        return s.shows(value)
    if isinstance(value, bool):
        return tr("yes") if value else tr("no")
    for option in s.limits.get("options") or []:
        if option["value"] == value:
            return cast(str, option["label"])
    if value in (None, "", []):
        return tr("empty")
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)[:LONGEST]
    return str(value)[:LONGEST]


def _objects(old: Any, new: Any, masks: tuple[str, ...], names: dict[str, str]) -> list[str]:
    """A list of objects with ids: which come, go or change, and in what. Of the fields in
    `masks` only the beginning. `names`: how to call them, where they do not say it."""

    def text(o: Doc, k: str) -> str:
        v = o.get(k)
        return json.dumps(_beginning(v) if v and k in masks else v, ensure_ascii=False)

    def changes(a: Doc, b: Doc, k: str) -> list[str]:
        if k not in masks and (isinstance(a.get(k), dict) or isinstance(b.get(k), dict)):
            return _inside(k, a.get(k) or {}, b.get(k) or {}, bool(a))
        return [f"{k}: {text(a, k)} → {text(b, k)}" if a else f"{k}: {text(b, k)}"]

    had, has = ({str(o["id"]): o for o in x or []} for x in (old, new))
    out: list[str] = []
    for key in dict.fromkeys([*had, *has]):
        a, b = had.get(key, {}), has.get(key, {})
        name = str((b or a).get("label") or names.get(key, key))
        shown = joined((x for k in b if a.get(k) != b.get(k) for x in changes(a, b, k)), "; ")
        if len(shown) > LONGEST:
            shown = shown[:LONGEST]
        if not b:
            out.append(tr("{name} is removed", name=name))
        elif not a:
            out.append(tr("{name} is added ({details})", name=name, details=shown))
        elif shown:
            out.append(tr("{name} changes ({details})", name=name, details=shown))
    if not out and old != new:
        out.append(tr("another order"))
    return out


def _named(path: str) -> str:
    """The words for a field inside a field; its own name where there are none."""
    words = {
        "keep.daily": tr("daily copies"),
        "keep.weekly": tr("weekly copies"),
        "keep.monthly": tr("monthly copies"),
    }
    return words.get(path) or path.replace(".", " ").replace("_", " ")


def _inside(path: str, old: Any, new: Any, changed: bool) -> list[str]:
    """What changes inside a field that is itself an object, field by field in words.
    `changed`: there is a before to say."""
    if isinstance(old, dict) or isinstance(new, dict):
        old, new = old or {}, new or {}
        return [
            line
            for k in dict.fromkeys([*old, *new])
            if not changed or old.get(k) != new.get(k)
            for line in _inside(f"{path}.{k}", old.get(k), new.get(k), changed)
        ]
    before, after = (_plainly(v) for v in (old, new))
    if not changed:
        return [tr("{setting}: {after}", setting=_named(path), after=after)]
    return [tr("{setting}: {before} → {after}", setting=_named(path), before=before, after=after)]


def _plainly(value: Any) -> str:
    if isinstance(value, bool):
        return tr("yes") if value else tr("no")
    if value in (None, "", []):
        return tr("empty")
    if isinstance(value, list):
        return ", ".join(map(str, value))
    return str(value)


def _beginning(value: Any) -> str:
    """Of a private value, enough to recognise it: the server of an address, else four
    characters, and of a short one none."""
    text = str(value)
    server = re.match(r"https?://[^/?#@]+(?=[/?#]|$)", text)
    shown = server.group() if server else text[: 4 if len(text) > 8 else 0]
    return shown if server and text.rstrip("/") == shown else shown + "…"


def lines(rt: Runtime, c: Change, *, whole: bool = False) -> list[str]:
    """Every value before and after, and which secrets change. `whole`: private values too,
    for who may read them on their page; never a secret."""
    known = {s.id: s for s in c.group.settings(rt, c.subject, c.old)}
    # With what the change adds: a new model source and its key are named by it.
    known |= {s.id: s for s in c.group.settings(rt, c.subject, c.new)}
    out: list[str] = []
    for key, value in c.values.items():
        s, before = known[key], known[key].of(c.old)
        if s.limits.get("items") == "object":
            names = {str(o["value"]): str(o["label"]) for o in s.limits.get("options") or []}
            found = _objects(before, value, () if whole else s.masks, names)
            out += [tr("{group}: {name}", group=s.name, name=x) for x in found]
            continue
        a, b = (
            _beginning(v) if s.private and v and not s.shows and not whole else said(s, v)
            for v in (before, value)
        )
        out.append(tr("{setting}: {before} → {after}", setting=s.name, before=a, after=b))
    for key, typed in c.secrets.items():
        text = "{setting}: a new value, not shown" if typed else "{setting}: is removed"
        out.append(tr(text, setting=known[key].name))
    moved = settings_control.notes(c.group.key, [*c.values, *c.secrets])
    return out + _now_in_effect(c, known) + moved + c.group.remarks(rt, c)


def _now_in_effect(c: Change, known: dict[str, Setting]) -> list[str]:
    """What starts to count with the change although its value stays: whom notifications
    go to, when they are switched on or take another way (#789). The default is a public
    server, and whoever approves should read where messages will go."""
    if c.group.key != "notifications" or not c.new["enabled"]:
        return []
    if c.old["enabled"] and c.old["kind"] == c.new["kind"]:
        return []
    mail = c.new["kind"] == "email"
    key = "notifications/mail/server" if mail else "notifications/server"
    if key in c.values:
        return []
    address = str(known[key].of(c.new))
    return [
        tr(
            "Messages are sent by {way} through {server}",
            server=_beginning(address) if known[key].private else address,
            way=said(known["notifications/way"], c.new["kind"]),
        )
    ]


# -- the job ----------------------------------------------------------------------------


def _held_back(rt: Runtime, changes: list[Change]) -> None:
    # Every node, also one that is down: it may lead when the job is approved.
    if any(c.asks for c in changes) and (behind := old_nodes(rt, PROOF_FEATURE)):
        raise HeldBack(
            tr(
                "Update OpsTend on these nodes first: {names}. An older version would approve "
                "this change without your proof.",
                names=", ".join(behind),
            )
        )
    needed = {ACTIONS[c.group.action] for c in changes}
    if old := sorted({n for f in needed for n in old_nodes(rt, f, up_only=True)}):
        raise HeldBack(
            tr(
                "Update OpsTend on these nodes first: {names}. An older version could not "
                "carry out a change of settings.",
                names=", ".join(old),
            )
        )


async def _parameters(rt: Runtime, c: Change, staged: list[str]) -> dict[str, Any]:
    """What the job holds for everybody to read; the rest waits sealed (`staged`)."""

    async def seal(value: Any) -> str:
        staged.append(key := secrets.token_hex(12))
        doc = rt.vault.inside(key, json.dumps(value), "Setting waiting for approval", WAITING)
        await rt.write({"op": "put", "kind": WAITING, "id": key, "data": doc})
        return key

    settings = c.group.settings(rt, c.subject, c.new)
    private = {s.id: s.of(c.old) for s in settings if s.private and s.id in c.values}
    return {
        "group": c.group.key,
        "subject": c.subject,
        "set": {k: v for k, v in c.values.items() if k not in private},
        # With the value from before, for the way back: the result of a step is read too.
        "private": {k: await seal([old, c.values[k]]) for k, old in private.items()},
        "secrets": {k: await seal(v) for k, v in c.secrets.items() if v},
        "clear": [k for k, v in c.secrets.items() if not v],
    }


async def prepare(
    rt: Runtime,
    changes: Iterable[Change],
    user: str,
    *,
    in_person: bool = False,
    reviewed: tuple[str, ...] = (),
    proven: Collection[str] = (),
) -> Job:
    """The job for what is to change, waiting for approval. `proven`: the proofs a signed-in
    administrator gave in this very request; the approval does not ask for them again."""
    changes = list(changes)
    for c in changes:
        asks = c.group.asks(rt, c)
        c.asks = "" if asks in proven else asks
        c.person = c.person or bool(c.asks)
    _held_back(rt, changes)
    for c in changes:
        if c.asks == "key":
            c.tried = {}  # the service is asked once there is a key
        elif c.tried is None:
            c.tried = await c.group.ready(rt, c.new, c.secrets)
    await _replace_earlier(rt, user, {k for c in changes for k in [*c.values, *c.secrets]})
    steps: list[Step] = []
    staged: list[str] = []
    try:
        for c in changes:
            params = {
                **await _parameters(rt, c, staged),
                "in_person": in_person,
                "reviewed": list(reviewed) if c.group.key == "automation" else [],
                **({PERSON: True} if c.person else {}),
                **({ASKS: c.asks, "shown": c.group.shown(rt, c)} if c.asks else {}),
            }
            steps.append(Step(action=c.group.action, params=params))
        one = len(changes) == 1
        return await rt.engine.preview(
            Job(
                title=tr("Change settings"),
                category="deploy",
                target=changes[0].group.target(changes[0].subject) if one else "settings",
                requested_by=user,
                steps=steps,
            )
        )
    except Exception:
        for key in staged:
            await _drop(rt, key)
        raise


def _settings_of(job: Job) -> set[str]:
    return {k for s in job.steps for part in PARTS for k in s.params[part]}


def _staged(job: Job) -> list[str]:
    return [str(v) for s in job.steps for p in SEALED for v in s.params[p].values()]


def proof_of(job_id: str) -> str:
    """Where the key given with the approval of a job waits for its run."""
    return f"proof-{job_id}"


async def keep_proof(rt: Runtime, job_id: str, typed: dict[str, str]) -> None:
    key = proof_of(job_id)
    doc = rt.vault.inside(key, json.dumps(typed), "Setting waiting for approval", WAITING)
    await rt.write({"op": "put", "kind": WAITING, "id": key, "data": doc})


def proposed(rt: Runtime, step: Step) -> Doc:
    """What a step would save, for whoever checks a proof against it."""
    return cast(_Change, rt.engine.registry.get(step.action)).change(step.params).new


def readers(job: Job) -> int:
    """The rank of who may read every value of the job on its page."""
    return max(RANK[GROUPS[s.params["group"]].reads] for s in job.steps)


def whole(rt: Runtime, job: Job) -> list[str] | None:
    """What each step changes, with private values in full: for a person who decides. None
    for any other job, and once this one ended, its values are gone or this node has not
    (yet) the key for them."""
    if not _mine(job) or job.state in TERMINAL:
        return None
    try:
        steps = [(cast(_Change, rt.engine.registry.get(s.action)), s.params) for s in job.steps]
        return [joined(lines(rt, a.change(p), whole=True), "; ") for a, p in steps]
    except (JobError, MissingKey):
        return None


def _mine(job: Job) -> bool:
    return bool(job.steps) and all(s.action in ACTIONS for s in job.steps)


async def _replace_earlier(rt: Runtime, user: str, now: set[str]) -> None:
    """The same person's waiting job for settings this one changes too, and no others: of
    two that contradict each other nobody could say which one is meant."""
    for job in rt.engine.list(open_only=True):
        if (
            _mine(job)
            and job.state == JobState.AWAITING_APPROVAL
            and job.requested_by == user
            and _settings_of(job) <= now
        ):
            await rt.engine.withdraw(job.id, tr("Replaced by a newer request."))


async def at_once(rt: Runtime, changes: list[Change], user: str) -> list[str]:
    """Save now what holds at once when a person sets it (`Setting.at_once`), and take it
    out of `changes`: stopping the automation must not wait for anything."""
    done: list[str] = []
    for c in changes:
        known = {s.id: s for s in c.group.settings(rt, c.subject, c.old)}
        now = {k: v for k, v in c.values.items() if v in known[k].at_once}
        if not now:
            continue
        doc = copy.deepcopy(c.old)
        for key, value in now.items():
            known[key].put(doc, value)
            del c.values[key]
        await c.group.save(rt, c.subject, c.old, doc, Saving(by=user, in_person=True))
        c.old = c.group.read(rt, c.subject)
        done += now
    changes[:] = [c for c in changes if c.values or c.secrets]
    return done


async def _drop(rt: Runtime, key: str) -> None:
    if rt.store.get(WAITING, key) is not None:
        await rt.write({"op": "delete", "kind": WAITING, "id": key})


class _Change:
    category = "deploy"
    reversible = True
    take_back_unconfirmed = True  # half a change of settings must not stay

    def __init__(self, rt: Runtime, name: str) -> None:
        self.rt, self.name = rt, name

    def change(self, p: dict[str, Any]) -> Change:
        """The step's change, on what holds now."""
        rt, group, subject = self.rt, GROUPS[p["group"]], str(p["subject"])
        if group.action != self.name:
            raise JobError(f"{group.key} is not changed by {self.name}")
        try:
            old = group.read(rt, subject)
        except Refused as exc:  # what it belongs to is gone
            raise JobError(i18n.said(exc)) from exc
        values = {**p["set"], **{k: self._open(v)[1] for k, v in p["private"].items()}}
        typed = {k: self._open(v) for k, v in p["secrets"].items()}
        new, known = copy.deepcopy(old), {s.id: s for s in group.settings(rt, subject, old)}
        for key, value in values.items():
            if key not in known:
                raise JobError(tr("There is no setting {id}.", id=key))
            known[key].put(new, value)
        return Change(group, subject, old, new, values, typed | dict.fromkeys(p["clear"], ""))

    def _open(self, staged: str) -> Any:
        doc = self.rt.store.get(WAITING, staged)
        if doc is None:
            raise JobError(tr("The value is no longer there. Enter it again."))
        return json.loads(self.rt.vault.open(staged, doc["sealed"]))

    def _now(self, c: Change, keys: Iterable[str]) -> Doc:
        doc = c.group.read(self.rt, c.subject)
        known = {s.id: s for s in c.group.settings(self.rt, c.subject, doc)}
        return {k: known[k].of(doc) if k in known else None for k in keys}

    def fingerprint(self, params: dict[str, Any], store: Any) -> Any:
        try:
            c = self.change(params)
            # Whether it is as it was, not the value: everybody reads the fingerprint.
            private = {k: self._open(v)[0] for k, v in params["private"].items()}
        except JobError as exc:
            return str(exc)
        same = self._now(c, private) == private
        # Which values were typed, by the ids they wait under: each request has its own.
        typed = [params[part] for part in SEALED]
        return [params["set"], self._now(c, params["set"]), same, typed, params["clear"]]

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        return joined(lines(self.rt, self.change(params)), "; ")

    async def _save(self, c: Change, how: Saving) -> None:
        try:
            new = _checked(self.rt, c.group, c.subject, c.new)
            await c.group.save(self.rt, c.subject, c.old, new, how)
        except Refused as exc:
            raise JobError(i18n.said(exc)) from exc
        self.rt.publish({"type": "settings", "group": c.group.key})

    async def _ready(self, params: dict[str, Any], job_id: str) -> Change:
        """The change, checked and tried again; until here nothing is written."""
        try:
            c = self.change(params)
            if params.get(ASKS) == "key":
                c.secrets |= self._open(proof_of(job_id))
            c.new = _checked(self.rt, c.group, c.subject, c.new)
            await c.group.ready(self.rt, c.new, c.secrets)
        except (JobError, Refused) as exc:
            raise Untouched(i18n.said(exc)) from exc
        return c

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        c = await self._ready(params, ctx.job.id)
        before = self._now(c, params["set"])
        by = ctx.job.approved_by or ctx.job.requested_by
        await self._save(c, Saving(by=by, secrets=c.secrets, in_person=params["in_person"],
                                   reviewed=tuple(params["reviewed"])))  # fmt: skip
        return {"before": before, "after": self._now(c, params["set"])}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        c = self.change(params)
        kept = all(c.group.held(self.rt, k) == bool(v) for k, v in c.secrets.items())
        return kept and self._now(c, c.values) == c.values

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        c = self.change(params)
        private = {k: self._open(v)[0] for k, v in params["private"].items()}
        known = {s.id: s for s in c.group.settings(self.rt, c.subject, c.old)}
        c.new = copy.deepcopy(c.old)
        for key, value in {**result.get("before", {}), **private}.items():
            known[key].put(c.new, value)
        await self._save(c, Saving(by="opstend"))
        if c.secrets or params.get(ASKS) == "key":
            raise Kept  # the secret that was there before is not known any more


def register(rt: Runtime) -> None:
    for name in ACTIONS:
        rt.engine.registry.register(_Change(rt, name))

    async def ended(job: Job) -> None:
        if job.state in TERMINAL and _mine(job):
            for staged in [*_staged(job), proof_of(job.id)]:
                await _drop(rt, staged)

    rt.engine.on_change(ended)


async def tick(rt: Runtime) -> None:
    """Now and then on the leader: clear a value no job waits for (a leader that stopped
    between the two writes). A young one is left: `prepare` writes it before its job."""
    open_jobs = [j for j in rt.engine.list(open_only=True) if _mine(j)]
    waiting = {x for j in open_jobs for x in [*_staged(j), proof_of(j.id)]}
    for doc in rt.store.list(WAITING):
        young = datetime.now(UTC) - datetime.fromisoformat(doc["updated_at"]) < BEING_MADE
        if doc["id"] not in waiting and not young:
            await _drop(rt, doc["id"])
