"""Everything an installed application is given, in one view (docs/design-app-config.md).

A view over what exists: the adapter definition the application runs, the workload's
settings and secret ids, the metadata of its secrets, the services it uses and its jobs.
Nothing is kept for it, and a secret's value is never part of it (`value` is null; only
the recorded Reveal shows one), but for the user name of a person's own subscription,
which that person alone sees.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from opstend.i18n import tr
from opstend.workloads import uses
from opstend.workloads.catalog import Adapter, Setting, SettingType, localized
from opstend.workloads.configure import editable
from opstend.workloads.models import Workload

BLOCKS = ("settings", "secrets", "subscriptions", "services")
HISTORY = 20  # the newest changes shown; older ones stay in the audit log


def held(w: Workload, setting: Setting) -> str | None:
    """The id of the stored secret the application holds for `setting`, if any."""
    return next((w.secrets[n] for n in setting.held_as() if n in w.secrets), None)


def _shown(setting: Setting, raw: Any) -> Any:
    """A plain value as its type says (stored settings are strings)."""
    if raw is None:
        return None
    if setting.type == SettingType.BOOLEAN:
        return raw if isinstance(raw, bool) else str(raw).lower() == "true"
    if setting.type == SettingType.NUMBER and isinstance(raw, str):
        try:
            return int(raw)
        except ValueError:
            try:
                return float(raw)
            except ValueError:
                return raw
    return raw


def _targets(setting: Setting, adapter: Adapter) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [
        {"kind": "env", "name": t.env, "service": t.service} for t in setting.targets()
    ]
    if setting.type == SettingType.SECRET and not setting.targets():
        out.append({"kind": "env", "name": setting.name, "service": None})
    mark = "{" + setting.name + "}"
    out += [
        {"kind": "file", "name": f.path, "service": f.service}
        for f in adapter.files
        if mark in f.content
    ]
    if setting.apply is not None:
        action = next((a for a in adapter.actions if a.id == setting.apply.action), None)
        out.append(
            {"kind": "action", "name": setting.apply.action, "service": action and action.service}
        )
    return out


def _why_not(setting: Setting) -> str | None:
    if setting.template:
        return tr(
            "Composed from other values; it follows when they change.",
        )
    if setting.type == SettingType.SECRET and setting.generate:
        return tr(
            "Made up by OpsTend at installation and kept: the application's data was created "
            "with it."
        )
    return None


def _origin(setting: Setting, w: Workload, secret: str | None) -> str:
    if (
        setting.subscription is not None
        and w.subscriptions.get(setting.subscription.service, "typed") != "typed"
    ):
        return "subscription"
    if setting.type == SettingType.SECRET:
        if setting.template:
            return "composed"
        if setting.generate:
            return "generated"
        return "person" if secret else "default"
    if setting.name in w.settings and str(w.settings[setting.name]) != str(
        _stored(setting.default)
    ):
        return "person"
    return "default"


def _stored(value: Any) -> Any:
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def _item(
    setting: Setting,
    w: Workload,
    adapter: Adapter,
    secrets: Mapping[str, Mapping[str, Any]],
    changed: Mapping[str, str],
    subscriptions: Mapping[str, Mapping[str, Any]],
    names: Mapping[str, str],
) -> dict[str, Any]:
    secret = held(w, setting) if setting.type == SettingType.SECRET else None
    is_secret = setting.type == SettingType.SECRET
    may = editable(setting)
    if is_secret:
        # Held only when the stored secret is there too (it may be lost with a restore).
        # A name in the settings: `subscribed.in_the_clear`, never shown.
        value = names.get(setting.name)
        is_set = (bool(secret) and secret in secrets) or setting.name in w.settings
        at = (secrets.get(secret or "") or {}).get("updated_at") or changed.get(setting.name)
    else:
        is_set = setting.name in w.settings
        value = _shown(setting, w.settings.get(setting.name, setting.default))
        at = changed.get(setting.name)
    return {
        "name": setting.name,
        "label": setting.label,
        "help": setting.help,
        "type": setting.type,
        "options": list(setting.options),
        "value": value,
        "set": is_set,
        "required": setting.required,
        "origin": _origin(setting, w, secret),
        "editable": may,
        "why_not": None if may else _why_not(setting),
        "revealable": bool(is_secret and setting.generate and not setting.template and is_set),
        "changed_at": at,
        "targets": _targets(setting, adapter),
        "subscription": _subscription(setting, subscriptions),
    }


def _subscription(
    setting: Setting, found: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any] | None:
    """Where a setting bound to a subscription takes its value from
    (`subscribed.state`): `{service, field, bound_to, found_in, state, note}`."""
    if setting.subscription is None:
        return None
    service = setting.subscription.service
    now = found.get(service) or {"bound_to": "typed", "found_in": "typed"}
    return {
        "service": service,
        "field": setting.subscription.field,
        "bound_to": now["bound_to"],
        "found_in": now["found_in"],
        # null, "changed", "gone", "waits" (OpenBao) or "unreadable" (password manager);
        # `note` says it in the reader's language.
        "state": now.get("state"),
        "note": now.get("note"),
        # Whether the value can be asked for (`POST /api/subscriptions/follow/{id}`).
        "take": bool(now.get("take")),
    }


def _block_of(setting: Setting) -> str:
    if setting.subscription is not None:
        return "subscriptions"
    return "secrets" if setting.type == SettingType.SECRET else "settings"


def _newer(setting: Setting, catalog: Adapter, w: Workload) -> dict[str, Any]:
    """A setting only a newer version of the adapter has: shown, not changeable yet."""
    return {
        "name": setting.name,
        "label": setting.label,
        "help": setting.help,
        "type": setting.type,
        "options": list(setting.options),
        "value": None,
        "set": False,
        "required": setting.required,
        "origin": "default",
        "editable": False,
        "why_not": tr(
            "{setting} comes with version {version} of the adapter; the application runs "
            "version {running}. Update the application to adapter version {version} first.",
            setting=setting.label,
            version=catalog.version,
            running=w.adapter_version or "–",
        ),
        "revealable": False,
        "changed_at": None,
        "targets": [],
        "subscription": None,
    }


def _orphans(w: Workload) -> dict[str, list[dict[str, Any]]]:
    """What an application holds whose adapter is gone: shown, not changeable."""
    why = tr("The adapter of this application is gone. Install it again from the catalog.")
    base = {
        "help": "",
        "options": [],
        "required": False,
        "origin": "person",
        "editable": False,
        "why_not": why,
        "revealable": False,
        "changed_at": None,
        "subscription": None,
    }
    settings = [
        {**base, "name": k, "label": k, "type": "string", "value": v, "set": True,
         "targets": []}
        for k, v in sorted(w.settings.items())
    ]  # fmt: skip
    secrets = [
        {**base, "name": k, "label": k, "type": "secret", "value": None, "set": True,
         "targets": [{"kind": "env", "name": k, "service": None}]}
        for k in sorted(w.secrets)
        if not any(x.secret_id == w.secrets[k] for x in w.wiring)
    ]  # fmt: skip
    return {"settings": settings, "secrets": secrets}


def _services(
    w: Workload, status: Iterable[Mapping[str, Any]], providers: Mapping[str, str]
) -> list[dict[str, Any]]:
    """What `uses` gave the application. `value` says what it is connected to (the
    application that runs the service and its address), never the key; `help` says how
    far its key reaches, or why it is not connected."""
    out = []
    for entry in status:
        slot = str(entry["service"])
        use = next((u for u in w.uses if u.slot == slot), None)
        names = uses.names(slot)
        given = [x for x in w.wiring if x.slot == slot]
        connected = bool(entry.get("connected")) and bool(given)
        shown = ", ".join(f"{providers.get(x.provider, x.provider)} ({x.url})" for x in given)
        out.append(
            {
                "name": slot,
                "label": str(entry.get("title") or slot),
                "help": str(entry.get("may") or "") if connected else str(entry.get("text") or ""),
                "type": "string",
                "options": [],
                "value": shown if connected else None,
                "set": connected,
                "required": bool(entry.get("required")),
                "origin": "service",
                "editable": False,
                "why_not": tr("Set by OpsTend; it changes on the page of that service."),
                "revealable": False,
                "changed_at": None,
                "targets": [
                    {"kind": "env", "name": n, "service": use.service if use else None}
                    for n in (names.url, names.token)
                ],
                "subscription": None,
            }
        )
    return out


def view(
    w: Workload,
    adapter: Adapter | None,
    catalog: Adapter | None,
    *,
    secrets: Mapping[str, Mapping[str, Any]],
    services: Iterable[Mapping[str, Any]],
    history: list[dict[str, Any]],
    openbao: dict[str, str],
    providers: Mapping[str, str] | None = None,
    subscriptions: Mapping[str, Mapping[str, Any]] | None = None,
    names: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """`GET /api/workloads/{id}/config`. `adapter` is the definition it runs, `catalog`
    the catalog's (for settings a newer version brings), `secrets` the metadata of stored
    secrets by id, `services` `uses.status`, `history` from `history_of`, `names` the
    reader's own user names (`subscribed.own_names`), the only values of secrets in it."""
    changed: dict[str, str] = {}
    for entry in reversed(history):  # oldest first, so the newest wins
        for name in [*entry["settings"], *entry["secrets"]]:
            changed[name] = entry["at"]
    blocks: dict[str, list[dict[str, Any]]] = {k: [] for k in BLOCKS}
    needs: list[dict[str, Any]] = []
    if adapter is None:
        blocks.update(_orphans(w))
    else:
        for setting in adapter.settings:
            item = _item(setting, w, adapter, secrets, changed, subscriptions or {}, names or {})
            blocks[_block_of(setting)].append(item)
            automatic = setting.generate or setting.template
            if (
                setting.required
                and not item["set"]
                and not automatic
                and item["value"]
                in (
                    None,
                    "",
                )
            ):
                needs.append(
                    {
                        "name": setting.name,
                        "kind": "missing",
                        "text": tr(
                            "{setting} is required and has no value.", setting=setting.label
                        ),
                    }
                )
        if catalog is not None and catalog.version != adapter.version:
            runs = {s.name for s in adapter.settings}
            for setting in catalog.settings:
                if setting.name in runs:
                    continue
                item = _newer(setting, catalog, w)
                blocks[_block_of(setting)].append(item)
                if setting.required and not (setting.generate or setting.template):
                    needs.append({"name": setting.name, "kind": "newer", "text": item["why_not"]})
    blocks["services"] = _services(w, services, providers or {})
    return {
        "application": w.name,
        "adapter_version": w.adapter_version,
        "openbao": openbao,
        "blocks": [{"kind": k, "items": blocks[k]} for k in BLOCKS if blocks[k]],
        "needs": needs,
        "history": history,
    }


def history_of(
    jobs: Iterable[Mapping[str, Any]], workload_id: str, limit: int = HISTORY
) -> list[dict[str, Any]]:
    """The newest changes of settings of an application, from its jobs: who, when, the
    names of the settings and secrets (never a value), and how it ended."""
    ended = {"succeeded": "done", "rolled_back": "taken_back", "failed": "failed"}
    out = []
    for job in jobs:
        state = ended.get(str(job.get("state")))
        if state is None:
            continue
        for step in job.get("steps") or []:
            params = step.get("params") or {}
            if step.get("action") != "workload.configure" or params.get("workload") != workload_id:
                continue
            out.append(
                {
                    "at": job.get("updated_at") or job.get("created_at"),
                    "by": job.get("requested_by") or "",
                    "settings": sorted(params.get("settings") or {}),
                    "secrets": sorted(params.get("secrets") or {}),
                    "job": job.get("id"),
                    "state": state,
                }
            )
    out.sort(key=lambda e: str(e["at"] or ""), reverse=True)
    return out[:limit]


def path_of(w: Workload) -> str:
    """Where the application's secrets lie in OpenBao (`secrets.outside_path`)."""
    from opstend import openbao

    return f"{openbao.MOUNT}/apps/{w.id}/"


def openbao_state(rt: Any) -> str:
    """`ready`, `sealed`, `down`, or `none` while the fleet keeps its secrets without
    OpenBao. The same for OpsTend's OpenBao and for your own OpenBao or Vault: one store
    for the whole fleet. Asks OpenBao (blocking)."""
    from opstend import openbao, secretstore

    settings = secretstore.load(rt)
    if not settings.active:
        return "none"
    if rt.demo:
        return "ready"
    bao = secretstore.client(rt, settings)
    if bao is None:
        return "down"
    try:
        return "sealed" if bao.status().sealed else "ready"
    except openbao.Unavailable:
        return "down"


def _localized(adapter: Adapter | None) -> Adapter | None:
    """The adapter with labels and help in the request's language."""
    if adapter is None:
        return None
    return Adapter.model_validate(localized(adapter.model_dump(mode="json")))


def _where(rt: Any, w: Workload, state: str) -> dict[str, str]:
    """Where the application's secrets lie. OpenBao's own are OpsTend's access data and
    never in OpenBao, so OpenBao can always start again: no path, and nothing to wait for."""
    from opstend import secretstore

    if f"workload/{w.id}" in secretstore.providers(rt):
        return {"path": "", "state": "none"}
    return {"path": path_of(w), "state": state}


async def compose(
    rt: Any, w: Workload, state: str, jobs: Iterable[Any], person: str | None = None
) -> dict[str, Any]:
    """`view` from what the fleet holds: the definition the application runs, the
    metadata of its secrets (when each changed; never a value), the services it uses, its
    jobs and where its subscriptions are found now. `state`: `openbao_state`, asked once.
    `person`: the reader's Directory name; they see the user name of their own entry."""
    from opstend.workloads import redefine, subscribed

    found = rt.adapters().get(w.adapter or "")
    running = redefine.definition(w, found)
    stored = {sid: rt.store.get("secret", sid) for sid in w.secrets.values()}
    secrets = {sid: {"updated_at": doc.get("updated_at")} for sid, doc in stored.items() if doc}
    mine = [j.model_dump(mode="json") for j in jobs if j.target == f"workload/{w.id}"]
    found_view = view(
        w,
        _localized(running),
        _localized(found),
        secrets=secrets,
        services=uses.status(rt, w),
        history=history_of(mine, w.id),
        openbao=_where(rt, w, state),
        providers={
            x.provider: (rt.store.get("workload", x.provider) or {}).get("name", x.provider)
            for x in w.wiring
        },
        subscriptions=await subscribed.state(rt, w, running) if running else {},
        names=await subscribed.own_names(rt, w, running, person) if running and person else {},
    )
    # The count of "Where it lies", as Settings, Secrets counts it: the stored secrets of
    # the application, also those of its subscriptions and services.
    found_view["secrets_held"] = held_by(rt.store).get(f"workload/{w.id}", 0)
    return found_view


def summary(w: Workload, found: dict[str, Any], held: Mapping[str, int]) -> dict[str, Any]:
    """One row of the overview under Settings, Secrets (`GET /api/secrets/applications`).
    `held`: stored secrets per owner (`held_by`). The row counts the values the
    application holds, from the same records as the count of the page above it, with the
    keys of the services it uses; one that is declared but missing is under `needs`."""
    count = {b["kind"]: len(b["items"]) for b in found["blocks"]}
    secrets = held.get(f"workload/{w.id}", 0)
    waits = found["openbao"]["state"] in ("sealed", "down") and secrets > 0
    return {
        "id": w.id,
        "name": w.name,
        "settings": count.get("settings", 0),
        "secrets": secrets,
        "subscriptions": count.get("subscriptions", 0),
        "state": "waits" if waits else "needs_you" if found["needs"] else "complete",
        "path": found["openbao"]["path"],
        "needs": found["needs"],
    }


ORDER = {"needs_you": 0, "waits": 1, "complete": 2}


def held_by(store: Any) -> dict[str, int]:
    """How many stored secrets each owner has (`secretstore.overview` counts the same),
    and for an application also those it holds that are filed under another name: a
    sandbox taken into operation has its secrets under the sandbox's until `refile` moves
    them."""
    out: dict[str, int] = {}
    owners: dict[str, str] = {}
    for doc in store.list("secret"):
        owner = owners[str(doc.get("id"))] = str(doc.get("owner", ""))
        out[owner] = out.get(owner, 0) + 1
    for w in store.list("workload"):
        mine = f"workload/{w.get('id')}"
        held = set((w.get("secrets") or {}).values())
        more = sum(1 for sid in held if owners.get(sid, mine) != mine)
        if more:
            out[mine] = out.get(mine, 0) + more
    return out


def export(w: Workload, adapter: Adapter | None) -> dict[str, Any]:
    """`GET /api/workloads/{id}/config/export`: the plain settings it holds; every secret
    and every value of a subscription is only named in `left_out`."""
    settings = adapter.settings if adapter else []
    plain = [s for s in settings if s.type != SettingType.SECRET and s.subscription is None]
    return {
        "adapter": w.adapter,
        "adapter_version": w.adapter_version,
        "settings": {s.name: w.settings[s.name] for s in plain if s.name in w.settings},
        "left_out": sorted(
            s.name for s in settings if s.type == SettingType.SECRET or s.subscription is not None
        ),
    }
