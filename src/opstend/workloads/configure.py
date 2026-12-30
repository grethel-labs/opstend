"""Change the settings of an installed application.

Only what a person set can be changed: plain settings, and secrets a person typed.
Secrets OpsTend generated stay as they are (a database keeps the password its data
was created with), and secrets composed from others are recomposed.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from opstend import i18n
from opstend.deploy.spec import EnvVar
from opstend.i18n import tr
from opstend.subscriptions import services
from opstend.workloads import sizing
from opstend.workloads.catalog import PLACEHOLDER, Adapter, Setting, SettingType, fill
from opstend.workloads.models import Environment, Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.runtime import Runtime


def editable(setting: Setting) -> bool:
    return not setting.template and not (setting.type == SettingType.SECRET and setting.generate)


def _engine_of_the_table(adapter: Adapter) -> bool:
    """An engine of the model service: it keeps the model it runs itself (its
    `state/active.json`), so its setting `model` was only the first one."""
    from opstend import model_service as ms

    return adapter.id in ms.TABLES and ms.is_engine(adapter)


def _number(text: str) -> bool:
    try:
        return math.isfinite(float(text))
    except ValueError:
        return False


def _wrong_shape(setting: Setting, value: Any) -> str:
    """Why a value is not of the setting's kind, or nothing. Empty text takes a value out,
    whatever the kind; numbers and yes or no may come as text, as the pages send them."""
    scalar = isinstance(value, (str, int, float))
    if setting.type == SettingType.SECRET or value == "":
        return ""
    if setting.type == SettingType.NUMBER:
        number = _number(value) if isinstance(value, str) else (
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        )  # fmt: skip
        return "" if number else tr("A number is needed.")
    if setting.type == SettingType.BOOLEAN:
        yes_no = isinstance(value, bool) or str(value).lower() in ("true", "false")
        return "" if yes_no else tr("Yes or no (true or false) is needed.")
    if setting.type == SettingType.SELECT:
        chosen = scalar and str(value) in setting.options
        return "" if chosen else tr("{name}: choose one of the options.", name=setting.label)
    return "" if scalar else tr("Text is needed.")


def check_shapes(adapter: Adapter, values: dict[str, Any]) -> None:
    """Every value is of its setting's kind: before a job exists, and again when it runs
    (a job an earlier version made may hold anything). Unknown names are not judged here."""
    by_name = {s.name: s for s in adapter.settings}
    for name, value in values.items():
        setting = by_name.get(name)
        if setting is not None and (why := _wrong_shape(setting, value)):
            named = setting.type == SettingType.SELECT  # its sentence names it already
            raise ValueError(why if named else tr("{group}: {name}", group=setting.label, name=why))


def changed_settings(
    w: Workload, adapter: Adapter, values: dict[str, Any], secrets: dict[str, str]
) -> tuple[dict[str, Any], list[str]]:
    """The plain settings that really change, and the names of the secrets to replace."""
    by_name = {s.name: s for s in adapter.settings}
    for name in [*values, *secrets]:
        setting = by_name.get(name)
        if setting is None or not editable(setting):
            raise ValueError(tr("{name} cannot be changed.", name=name))
        if (setting.type == SettingType.SECRET) != (name in secrets):
            raise ValueError(tr("{name} cannot be changed.", name=name))
    plain = {}
    for name, value in values.items():
        if isinstance(value, bool):
            value = "true" if value else "false"
        setting = by_name[name]
        if value in (None, "") and setting.required:
            raise ValueError(tr("{name} cannot be empty.", name=setting.label))
        if setting.type == SettingType.SELECT and str(value) not in setting.options:
            raise ValueError(tr("{name}: choose one of the options.", name=setting.label))
        if str(value) != str(w.settings.get(name, "")):
            plain[name] = value
    if "model" in plain and _engine_of_the_table(adapter):
        raise ValueError(
            tr(
                "The model of an engine changes through the job Replace the model on the "
                "Inference page: the old model keeps answering until the new one is downloaded "
                "and checked, and it goes back if the new one fails."
            )
        )
    return plain, [name for name, value in secrets.items() if value]


def take_out(params: dict[str, Any], names: list[str]) -> None:
    """Say in a `workload.configure` step that these optional settings lose their value.
    Emptied settings do it: every version of OpsTend carries that out, so a controller of
    an earlier one cannot run the job and keep the value. `removed` only words the job."""
    params["settings"] = {**params["settings"], **dict.fromkeys(names, "")}
    params["removed"] = list(names)


def recomposed(adapter: Adapter, changed: set[str]) -> list[Setting]:
    """Secrets composed from something that changes."""
    return [
        s for s in adapter.settings if s.template and changed & set(PLACEHOLDER.findall(s.template))
    ]


def reconfigured(
    w: Workload,
    adapter: Adapter,
    plain: dict[str, Any],
    secret_ids: dict[str, str],
    subscriptions: dict[str, str] | None = None,
    memory: dict[str, int | None] | None = None,
) -> Workload:
    """`w` with new settings. `secret_ids` names a new stored secret per changed setting;
    `subscriptions` the services bound anew (`workloads.subscribed`). A plain value that is
    empty takes the setting out, also one held as a secret."""
    check_shapes(adapter, plain)  # a waiting job of an earlier version may hold anything
    out = w.model_copy(deep=True)
    out.subscriptions = {**out.subscriptions, **(subscriptions or {})}
    services = {s.name: s for s in out.services}
    by_name = {s.name: s for s in adapter.settings}
    for name, value in plain.items():
        setting = by_name[name]
        if value in (None, ""):
            out.settings.pop(name, None)
        else:
            out.settings[name] = value
        for held in setting.held_as():  # the user name of a person's entry until now
            out.secrets.pop(held, None)
        for target in setting.targets():
            chosen = [services[target.service]] if target.service else out.services
            for service in chosen:
                service.env = [e for e in service.env if e.name != target.env]
                if value not in (None, ""):
                    service.env.append(EnvVar(name=target.env, value=str(value)))
    for name, secret_id in secret_ids.items():
        setting = by_name[name]
        out.settings.pop(name, None)  # plain until now: the household's user name, or typed
        for env in setting.held_as():
            out.secrets[env] = secret_id
        for target in setting.targets():
            chosen = [services[target.service]] if target.service else out.services
            for service in chosen:
                service.env = [e for e in service.env if e.name != target.env or e.secret]
                if not any(e.name == target.env for e in service.env):
                    service.env.append(EnvVar(name=target.env, secret=True, required=True))
    known = {s.name: out.settings.get(s.name, "") for s in adapter.settings}
    for spec in adapter.files:
        for file in out.files:
            if file["service"] == spec.service and file["path"] == spec.path:
                file["content"] = fill(spec.content, known)
    if memory is not None:
        out = sizing.sized(out, adapter, sizing.merged(out, memory))
    return Workload.model_validate(out.model_dump())


def removable(rt: Runtime, workload_id: str, service: str, holder: str) -> list[str]:
    """The settings of `service` that can lose the value of `holder`'s entry: all of them
    optional, in an application in operation that runs; [] otherwise."""
    from opstend.workloads import redefine, subscribed

    doc = rt.store.get("workload", workload_id)
    if doc is None:
        return []
    w = Workload.model_validate(doc)
    if w.environment == Environment.SANDBOX or w.state != WorkloadState.RUNNING:
        return []
    if w.subscriptions.get(service) != holder:
        return []
    adapter = redefine.definition(w, rt.adapters().get(w.adapter or ""))
    settings = subscribed.bound(adapter).get(service, []) if adapter else []
    return [] if any(s.required for s in settings) else [s.name for s in settings]


async def take_value_out(
    rt: Runtime, workload_id: str, service: str, names: list[str], person: str, by: str
) -> str:
    """A job, approved like any change, that empties these settings; its id."""
    from opstend.core.jobs import Job, Step
    from opstend.workloads import subscribed

    params: dict[str, Any] = {
        "workload": workload_id,
        "settings": {},
        "secrets": {},
        "subscriptions": {service: subscribed.TYPED},
    }
    take_out(params, names)
    params["withdrawn"] = person  # only words the job
    doc = rt.store.get("workload", workload_id) or {}
    known = services.known(rt.store).get(service)
    why = tr(
        "{person} took back their yes. After this job {name} no longer has the value of "
        "their {service} entry, and what it did with {service} stops.",
        person=person,
        name=doc.get("name") or workload_id,
        service=known.name if known else service,
    )
    created = await rt.engine.preview(
        Job(
            title="",
            category="deploy",
            target=f"workload/{workload_id}",
            reason=why,
            steps=[Step(action="workload.configure", params=params)],
            requested_by=by,
        )
    )
    created.title = created.steps[0].effect
    await rt.engine._save(created)
    return str(created.id)


async def follow_source(rt: Runtime, workload_id: str, by: str, reason: str) -> str | None:
    """When an entry a subscription of the application takes values from has changed:
    one ordinary `workload.configure` job that takes the new values over (tried on a copy,
    with a way back, approved like a change by a person). Its id, or None when nothing
    differs, when the entry is gone (the application keeps its value) and when a place
    of the lookup cannot be read. Values are compared here and stored like every secret
    of the application; none goes into the job."""
    import asyncio

    from opstend.core.jobs import Job, JobState, Step
    from opstend.subscriptions import lookup
    from opstend.workloads import manager, redefine, subscribed

    doc = rt.store.get("workload", workload_id)
    if doc is None:
        return None
    w = Workload.model_validate(doc)
    if w.environment == Environment.SANDBOX:
        return None  # only an application in operation can be changed: the job would fail
    adapter = redefine.definition(w, rt.adapters().get(w.adapter or ""))
    if adapter is None:
        return None
    key = subscribed.followed_key(w.id)
    earlier = [j for j in rt.engine.list(open_only=True) if j.idempotency_key == key]
    if any(j.state not in (JobState.AWAITING_APPROVAL, JobState.SCHEDULED) for j in earlier):
        return None  # one runs: what it takes over is compared again once it is done
    try:
        taken = await subscribed.follow(rt, w, adapter)
    except lookup.SourceUnavailable:
        return None  # nothing is known now: a waiting job stays
    if taken is None:
        # The entry is gone or holds what the application has: a waiting job would set
        # a value from a source that no longer stands for it.
        for job in earlier:
            await rt.engine.withdraw(
                job.id,
                tr("The entry this job takes a value from is gone or no longer differs; "
                   "the application keeps the value it has."),
            )  # fmt: skip
        return None
    # Only the newest change waits for approval; the older job would set an older value.
    # Its stored secrets go with it (`subscribed.left_behind`). A job a person made stays.
    for job in earlier:
        await rt.engine.withdraw(
            job.id, tr("A newer change of the subscription's entry replaces this job.")
        )
    secret_ids = {name: manager.new_secret_id(w.id, name) for name in taken.secrets}
    for name, value in taken.secrets.items():
        sealed = await asyncio.to_thread(
            rt.vault.seal, secret_ids[name], value, label=f"{w.name}: {name}",
            owner=f"workload/{w.id}",
        )  # fmt: skip
        sealed["source"] = taken.sources[name]
        await rt.write({"op": "put", "kind": "secret", "id": secret_ids[name], "data": sealed})
    where = i18n.joined([reason, *subscribed.said(rt, taken)], " ")
    params = {"workload": w.id, "settings": dict(taken.plain), "secrets": secret_ids,
              "sources": taken.followed, "seen": taken.seen}  # fmt: skip
    if taken.removed:
        take_out(params, taken.removed)
    created = await rt.engine.preview(
        Job(
            title="",
            category="deploy",
            target=f"workload/{w.id}",
            steps=[Step(action="workload.configure", params=params)],
            requested_by=by,
            reason=where,
            idempotency_key=key,
        )
    )
    from opstend import actions

    brief = actions.brief(rt.store, "workload.configure", created.steps[0].params)
    created.title = brief or created.steps[0].effect
    await rt.engine._save(created)
    return str(created.id)
