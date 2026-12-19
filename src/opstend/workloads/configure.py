"""Change the settings of an installed application.

Only what a person set can be changed: plain settings, and secrets a person typed.
Secrets OpsTend generated stay as they are (a database keeps the password its data
was created with), and secrets composed from others are recomposed.
"""

from __future__ import annotations

from typing import Any

from opstend.deploy.spec import EnvVar
from opstend.i18n import tr
from opstend.workloads.catalog import PLACEHOLDER, Adapter, Setting, SettingType, fill
from opstend.workloads.models import Workload


def editable(setting: Setting) -> bool:
    return not setting.template and not (setting.type == SettingType.SECRET and setting.generate)


def _engine_of_the_table(adapter: Adapter) -> bool:
    """An engine of the model service: it keeps the model it runs itself (its
    `state/active.json`), so its setting `model` was only the first one."""
    from opstend import model_service as ms

    return adapter.id in ms.TABLES and ms.is_engine(adapter)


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


def recomposed(adapter: Adapter, changed: set[str]) -> list[Setting]:
    """Secrets composed from something that changes."""
    return [
        s for s in adapter.settings if s.template and changed & set(PLACEHOLDER.findall(s.template))
    ]


def reconfigured(
    w: Workload, adapter: Adapter, plain: dict[str, Any], secret_ids: dict[str, str]
) -> Workload:
    """`w` with new settings. `secret_ids` names a new stored secret per changed setting."""
    out = w.model_copy(deep=True)
    services = {s.name: s for s in out.services}
    by_name = {s.name: s for s in adapter.settings}
    for name, value in plain.items():
        setting = by_name[name]
        if value in (None, ""):
            out.settings.pop(name, None)
        else:
            out.settings[name] = value
        for target in setting.targets():
            chosen = [services[target.service]] if target.service else out.services
            for service in chosen:
                service.env = [e for e in service.env if e.name != target.env]
                if value not in (None, ""):
                    service.env.append(EnvVar(name=target.env, value=str(value)))
    for name, secret_id in secret_ids.items():
        setting = by_name[name]
        targets = [t.env for t in setting.targets()] or [name]
        for env in targets:
            out.secrets[env] = secret_id
        for target in setting.targets():
            chosen = [services[target.service]] if target.service else out.services
            for service in chosen:
                if not any(e.name == target.env and e.secret for e in service.env):
                    service.env.append(EnvVar(name=target.env, secret=True, required=True))
    known = {s.name: out.settings.get(s.name, "") for s in adapter.settings}
    for spec in adapter.files:
        for file in out.files:
            if file["service"] == spec.service and file["path"] == spec.path:
                file["content"] = fill(spec.content, known)
    return Workload.model_validate(out.model_dump())
