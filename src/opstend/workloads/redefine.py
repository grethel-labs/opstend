"""Adapter updates: an application built again from a newer version of its adapter.

An application keeps the adapter definition it was installed with
(`Workload.definition`): its network policy, checks, commands, resources, volumes,
services and files. An image update changes only images, so a newer adapter (a new
setting, another host it must reach) would never reach applications that already run.
An adapter update closes that gap. It is a kind of application update:

* `offer` says what the catalog's newer version would change, in plain words, with the
  exact images (by digest) it would run;
* `rebuilt` is the application as that version describes it, with what is the person's
  kept: settings, generated secrets, data volumes, host, fixed address, connections and
  the choices a person made against the old definition (network, resources, devices,
  how each port is reachable);
* `workloads.update_ops.UpdateOps.update_adapter` tries it on a copy of the data first,
  switches, checks and goes back on failure, as for a new image.

What an adapter author must keep between versions (setting names, volume names) is in
docs/adapters.md.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import Field

from opstend import i18n
from opstend.core.models import Host, Model, Node, NodeState
from opstend.core.store import Store
from opstend.deploy.spec import Exposure, ServiceSpec
from opstend.i18n import tr, trn
from opstend.workloads import ingress, pending, requirements, sizing, stored_adapters, uses
from opstend.workloads.catalog import Adapter, AdapterStatus, Setting, SettingType, sealed
from opstend.workloads.models import (
    DIRECTORY_SCOPES,
    SCOPES,
    DeviceRequest,
    Egress,
    NetworkPolicy,
    Resources,
    Workload,
    scope_text,
)
from opstend.workloads.plan import candidates, match_devices, reservations
from opstend.workloads.registry import image_parts, parse_version, tag_and_digest
from opstend.workloads.updates import ImageUpdate, pinned, reference

READY = (AdapterStatus.CURATED, AdapterStatus.APPROVED)
WIDTH = {Egress.NONE: 0, Egress.ALLOWLIST: 1, Egress.INTERNET: 2}
REACH = {"internal": 0, "lan": 1, "public": 2}


def failed_key(version: str) -> str:
    """How a failed adapter update is remembered in `AppUpdates.failed`."""
    return f"adapter {version}"


def version_keys(images: dict[str, str], adapter: str = "") -> list[str]:
    """How `AppUpdates` names a version it remembers something about: a version of the
    adapter, else each new image."""
    return [failed_key(adapter)] if adapter else [f"{n} {i}" for n, i in images.items()]


class AdapterUpdate(Model):
    """A newer version of an application's adapter, as offered."""

    current: str | None = None  # the version the application runs
    version: str
    # Every service whose image changes, to exactly this image.
    images: dict[str, str] = Field(default_factory=dict)
    # In plain words. `Any`: a translated sentence keeps its template.
    changes: list[Any] = Field(default_factory=list)
    # More than before: way out, ports, devices, capabilities or containers of its
    # own. Always a person.
    asks: bool = False
    # Only images within fix releases or the checks change: the rule for fixes applies.
    fixes_only: bool = False
    blocked: str = ""  # why it cannot be installed; empty when it can
    # Services whose new image is built from source: the `repository` and `commit` they
    # are built from, and the `services`. The update brings the image the build made to
    # the application's host, or builds that commit there. None: nothing is built.
    source: dict[str, Any] | None = None


@dataclass
class Notes:
    """What `rebuilt` had to decide, for the preview."""

    dropped: dict[str, Any] = field(default_factory=dict)  # removed settings, old values
    reset: dict[str, Any] = field(default_factory=dict)  # settings back to their default
    kept_images: dict[str, str] = field(default_factory=dict)  # newer than the adapter's
    unresolved: list[str] = field(default_factory=list)  # images without a known digest
    lost_volumes: list[str] = field(default_factory=list)  # data volumes it no longer has
    missing: list[str] = field(default_factory=list)  # required settings without a value


# -- the definition an application runs --------------------------------------------------


def from_source(service: ServiceSpec) -> bool:
    """Whether OpsTend builds the service's image from source (`builder.built`)."""
    return bool(service.build_context or service.dockerfile)


def new_install_exposures(w: Workload) -> dict[tuple[str, int, str], Exposure]:
    """How each port is reachable in a new installation, by the adapter the application was
    set up from; empty where that was not kept."""
    adapter = _kept(w)
    return {
        (s.name, p.container, p.protocol): p.exposure
        for s in (adapter.services if adapter else [])
        for p in s.ports
    }


def _kept(w: Workload) -> Adapter | None:
    if not w.definition:
        return None
    try:
        # A newer version may have written a key this one does not know: enough to show
        # the application, stop, back up and remove it. Whether it may run is asked
        # where it would (`stored_adapters.blocked`).
        data = {k: v for k, v in w.definition.items() if k != stored_adapters.LIST}
        return Adapter.model_validate(data, extra="ignore")
    except ValueError:
        return None


def stored(w: Workload) -> Adapter | None:
    """The definition stored with the application, or None (installed before it was kept).
    What is a secret in it follows the application's bindings (`catalog.sealed`)."""
    kept = _kept(w)
    return sealed(kept, w.subscriptions, w.secrets) if kept is not None else None


def carried(w: Workload, adapter: Adapter) -> set[str]:
    """Names of the adapter's settings the application holds a value for."""
    out = set()
    for s in adapter.settings:
        secret = s.type == SettingType.SECRET and (
            s.name in w.secrets or any(t.env in w.secrets for t in s.targets())
        )
        if s.name in w.settings or secret:
            out.add(s.name)
    return out


def definition(w: Workload, catalog: Adapter | None) -> Adapter | None:
    """The adapter definition the application runs. For one installed before OpsTend
    kept definitions: the catalog's adapter of the same version, or, from an older
    version, the catalog's with only the settings the application holds a value for:
    a setting it does not hold may be one that only the newer version has.
    What is a secret in it follows the application's bindings (`catalog.sealed`).
    """
    found = declared(w, catalog)
    return sealed(found, w.subscriptions, w.secrets) if found is not None else None


def declared(w: Workload, catalog: Adapter | None) -> Adapter | None:
    """`definition` as its author wrote it, whatever the application is bound to."""
    kept = _kept(w)
    if kept is not None:
        return kept
    if w.definition:
        return None  # one a newer version wrote: the catalog's is not what runs here
    if catalog is None or w.adapter_version in (None, catalog.version):
        return catalog
    held = carried(w, catalog)
    return catalog.model_copy(
        update={
            "version": w.adapter_version,
            "settings": [s for s in catalog.settings if s.name in held],
        }
    )


def is_newer(w: Workload, found: Adapter | None) -> bool:
    """Whether the catalog has a newer version of the application's adapter that may run
    in production (shipped with OpsTend, or approved by a person)."""
    if found is None or found.status not in READY or not w.adapter_version:
        return False
    if found.id != w.adapter or found.version == w.adapter_version:
        return False
    return pending.higher(found.version, w.adapter_version, unnumbered=True)


# -- building it again -------------------------------------------------------------------


def fits(setting: Setting, value: Any) -> bool:
    """Whether a value kept from before is one the setting can take now."""
    if value is None:
        return True
    if setting.type == SettingType.SELECT:
        return str(value) in setting.options
    if setting.type == SettingType.BOOLEAN:
        return str(value).lower() in ("true", "false")
    if setting.type == SettingType.NUMBER:
        try:
            float(str(value))
        except ValueError:
            return False
    return True


def held_secret(w: Workload, setting: Setting, before: Setting | None) -> str | None:
    """The id of the secret the application holds for a secret setting, if any."""
    names = [t.env for t in (before or setting).targets()]
    names += [t.env for t in setting.targets()]
    names.append(setting.name)
    return next((w.secrets[n] for n in names if n in w.secrets), None)


def _hosts(policy: NetworkPolicy) -> set[str]:
    return set(policy.egress_hosts) if policy.egress == Egress.ALLOWLIST else set()


def merged_network(
    mine: NetworkPolicy, base: NetworkPolicy | None, new: NetworkPolicy
) -> NetworkPolicy:
    """The new adapter's way out with the person's own choices kept. Without the old
    definition every choice is unknown, so what the application may reach stays."""
    if base is None:
        egress = max(Egress(mine.egress), Egress(new.egress), key=lambda e: WIDTH[e])
        hosts = sorted(set(mine.egress_hosts) | set(new.egress_hosts))
        return NetworkPolicy(egress=egress, egress_hosts=hosts, lan=mine.lan or new.lan)
    egress = Egress(mine.egress) if mine.egress != base.egress else Egress(new.egress)
    added = set(mine.egress_hosts) - set(base.egress_hosts)
    removed = set(base.egress_hosts) - set(mine.egress_hosts)
    hosts = sorted((set(new.egress_hosts) | added) - removed)
    lan = mine.lan if mine.lan != base.lan else new.lan
    return NetworkPolicy(egress=egress, egress_hosts=hosts, lan=lan)


def merged_resources(mine: Resources, base: Resources | None, new: Resources) -> Resources:
    """The new adapter's resources, except where a person chose others. Without the old
    definition: the larger of both, so that nothing gets less than it had."""
    out = {}
    for name in ("cpus", "memory_mb", "storage_gb"):
        here, there = getattr(mine, name), getattr(new, name)
        if base is None:
            out[name] = max(here, there)
        else:
            out[name] = here if here != getattr(base, name) else there
    return Resources(**out)


def merged_devices(
    mine: list[DeviceRequest], base: list[DeviceRequest] | None, new: list[DeviceRequest]
) -> list[DeviceRequest]:
    if base is None:
        known = {(d.kind, d.selector) for d in mine}
        return [*mine, *(d for d in new if (d.kind, d.selector) not in known)]
    return list(mine) if mine != base else list(new)


def _port_key(service: str, port: Any) -> tuple[str, int, str]:
    return service, int(port.container), str(port.protocol)


def _newer_image(running: str, offered: str) -> bool:
    """Whether the image that runs is a newer version of the same image than the
    adapter's: an image update went beyond it, and the adapter update keeps it."""
    if reference(running)[0] != reference(offered)[0]:
        return False
    here, there = parse_version(reference(running)[1]), parse_version(reference(offered)[1])
    if here is None or there is None or here[1] != there[1]:
        return False
    return here[0] > there[0]


def rebuilt(
    current: Workload,
    new: Adapter,
    base: Adapter | None,
    *,
    digests: dict[str, str] | None = None,
    values: dict[str, Any] | None = None,
    secret_ids: dict[str, str] | None = None,
) -> tuple[Workload, Notes]:
    """`current` as the adapter `new` describes it. `base` is the definition it was
    built from (None when unknown). `digests` names the digest of images the adapter
    names by tag alone (from the registry check), `values` sets settings (a slot's
    own, such as the names in a certificate), `secret_ids` names stored secrets for
    secret settings the application does not hold yet. A secret the application lacks
    and that OpsTend makes is given a stand-in id unless named there.
    """
    notes = Notes()
    written, new = new, sealed(new, current.subscriptions, current.secrets)
    by_name = {s.name: s for s in new.settings}
    before = {s.name: s for s in base.settings} if base else {}
    kept: dict[str, Any] = {}
    for name, value in current.settings.items():
        setting = by_name.get(name)
        if setting is None:
            if name not in before or before[name].type != SettingType.SECRET:
                notes.dropped[name] = value
        elif (name in before and before[name].type != setting.type) or not fits(setting, value):
            notes.reset[name] = setting.default
        else:
            kept[name] = value
    kept.update(values or {})
    ids: dict[str, str] = {}
    for s in new.settings:
        if s.type != SettingType.SECRET:
            if s.required and s.default is None and kept.get(s.name) in (None, ""):
                notes.missing.append(s.name)
            continue
        held = held_secret(current, s, before.get(s.name))
        if held:
            ids[s.name] = held
        elif s.generate or s.template or s.name in kept:
            # In `kept`: a person's user name an earlier version of OpsTend stored in the
            # clear; the update stores it as the secret it is (`UpdateOps._new_secrets`).
            ids[s.name] = f"new-{s.name}"
        elif s.required:
            notes.missing.append(s.name)
    ids.update(secret_ids or {})
    if notes.missing:
        # Built without them, only to say what else would change.
        relaxed = new.model_copy(
            update={
                "settings": [
                    s.model_copy(update={"required": False}) if s.name in notes.missing else s
                    for s in new.settings
                ]
            }
        )
        built = relaxed.instantiate(current.id, current.name, kept, ids)
    else:
        built = new.instantiate(current.id, current.name, kept, ids)

    target = current.model_copy(deep=True)
    target.adapter = new.id
    target.adapter_version = new.version
    target.definition = written.definition()
    target.services = built.services
    target.settings = built.settings
    target.secrets = built.secrets
    target.files = built.files
    target.uses = list(new.uses)
    target.tests = built.tests
    target.network = merged_network(current.network, base.network if base else None, new.network)
    # Without a chosen memory limit: that is put back on the new adapter's services.
    mine = sizing.sized(current, base, {}) if current.memory and base else current
    target.resources = merged_resources(
        mine.resources, base.resources if base else None, new.resources
    )
    sizing.put_on(target, current.memory)
    # Devices come from `devices` and from `requires`; the record of the latter tells a
    # person's own choice from the adapter's.
    before_devices = (
        [*base.devices, *(current.needs.devices if current.needs else [])] if base else None
    )
    needs, added = new.needs()
    target.needs = needs
    target.devices = merged_devices(current.devices, before_devices, [*new.devices, *added])

    # How each port is reachable is the person's where the port stays (a port closed
    # off stays closed, and a new one of a closed application is closed too).
    was = {_port_key(s.name, p): p for s in current.services for p in s.ports}
    for service in target.services:
        for port in service.ports:
            old = was.get(_port_key(service.name, port))
            if old is not None:
                port.exposure, port.hostname = old.exposure, old.hostname
            elif target.closed_off is not None:
                key = f"{port.container}/{port.protocol}"
                target.closed_off.setdefault(service.name, {})[key] = {
                    "exposure": str(port.exposure),
                    "hostname": port.hostname,
                }
                port.exposure, port.hostname = Exposure.INTERNAL, None

    running = {s.name: s for s in current.services}
    for service in target.services:
        prev = running.get(service.name)
        if from_source(service):
            # Named by what the build made (its image ID), never by a registry digest;
            # one not built yet gets the name the build of the adapter's commit gives it.
            target.pins.pop(service.name, None)
            if not service.image_id and new.build is not None:
                from opstend.builder.image import image_name

                service.image = image_name(
                    new.id, service.name, new.build.commit, new.build.version
                )
            continue
        if not service.image:
            continue
        if prev is not None and prev.image and prev.image == service.image:
            continue
        if prev is not None and prev.image and _newer_image(prev.image, service.image):
            notes.kept_images[service.name] = service.image
            service.image = prev.image
            continue
        target.pins.pop(service.name, None)
        if not pinned(service.image):
            digest = (digests or {}).get(service.image)
            if digest:
                target.pins[service.name] = f"{reference(service.image)[0]}@{digest}"
            else:
                notes.unresolved.append(service.image)
    names = {s.name for s in target.services}
    target.pins = {k: v for k, v in target.pins.items() if k in names}

    volumes = {v.name for s in target.services for v in s.volumes}
    notes.lost_volumes = sorted(
        {v.name for s in current.services for v in s.volumes if v.backup} - volumes
    )
    # What it was given for the services it uses is not in the adapter: it stays.
    target = uses.apply(
        target, [x for x in current.wiring if x.service is None or x.service in names]
    )
    return Workload.model_validate(target.model_dump()), notes


# -- what changes, in plain words ------------------------------------------------------


def _version(image: str) -> str:
    """An image as a preview names it: its tag and the start of its digest."""
    tag, digest = tag_and_digest(image_parts(image)[2])
    return f"{tag} ({digest[:19]})" if digest and tag else (digest[:19] or tag or image)


def image_kind(before: str, after: str) -> str:
    """rebuild, patch, minor, major, or other (another image altogether)."""
    if reference(before)[0] != reference(after)[0]:
        return "other"
    old, new = reference(before)[1], reference(after)[1]
    if old == new:
        return "rebuild"
    here, there = parse_version(old), parse_version(new)
    if here is None or there is None or here[1] != there[1]:
        return "other"
    if here[0][0] != there[0][0]:
        return "major"
    if len(here[0]) > 2 and here[0][:2] == there[0][:2]:
        return "patch"
    return "minor"


def _shown(value: Any) -> str:
    return "–" if value in (None, "") else str(value)


def _list(items: Any) -> str:
    return ", ".join(sorted(str(i) for i in items))


def _exact(target: Workload, service: ServiceSpec) -> str:
    """The image a service runs after the update, by digest where one is known, and by
    the image ID the build made for one built from source."""
    image = service.image or ""
    if service.image_id and from_source(service):
        return f"{image}@{service.image_id}"
    pin = target.pins.get(service.name)
    if pin and not pinned(image):
        return f"{image}@{pin.rpartition('@')[2]}"
    return image


def _new_port(reach: str, port: int, service: str) -> str:
    if reach == "public":
        return tr("New port {port} of {service}, reachable from the internet", port=port,
                  service=service)  # fmt: skip
    if reach == "lan":
        return tr("New port {port} of {service}, reachable in your network", port=port,
                  service=service)  # fmt: skip
    return tr("New port {port} of {service}, reachable only inside the application", port=port,
              service=service)  # fmt: skip


def _wider_port(reach: str, port: int, service: str) -> str:
    if reach == "public":
        return tr("Port {port} of {service} becomes reachable from the internet", port=port,
                  service=service)  # fmt: skip
    return tr("Port {port} of {service} becomes reachable in your network", port=port,
              service=service)  # fmt: skip


def describe(
    current: Workload, target: Workload, notes: Notes, base: Adapter | None, new: Adapter
) -> tuple[list[str], bool, bool]:
    """(what changes in plain words, whether a person must decide, whether only fixes
    change). A person decides when the application may reach more than before: another
    host or the internet, the local network, a port, a device or a capability."""
    lines: list[str] = []
    grows = False
    fixes = True
    before = {s.name: s for s in current.services}
    after = {s.name: s for s in target.services}
    for name, service in after.items():
        prev = before.get(name)
        if prev is None:
            lines.append(tr("New service {service}: {image}", service=name,
                            image=_version(_exact(target, service))))  # fmt: skip
            fixes = False
        elif prev.image != service.image:
            kind = image_kind(prev.image or "", service.image or "")
            fixes = fixes and kind in ("rebuild", "patch")
            lines.append(tr("{service}: {before} → {after}", service=name,
                            before=_version(prev.image or ""),
                            after=_version(_exact(target, service))))  # fmt: skip
    for name in sorted(set(before) - set(after)):
        lines.append(tr("The service {service} is removed", service=name))
        fixes = False
    if (source := built_from(current, target, new)) is not None:
        lines.append(tr("Builds {services} from source at commit {commit} of {repository}",
                        services=", ".join(source["services"]), commit=source["commit"][:12],
                        repository=source["repository"]))  # fmt: skip
    for name, image in sorted(notes.kept_images.items()):
        lines.append(tr("{service} keeps {running}, newer than the adapter's {image}",
                        service=name, running=_version(after[name].image or ""),
                        image=_version(image)))  # fmt: skip

    old_settings = set(current.settings) | {
        s.name for s in (base.settings if base else []) if s.type == SettingType.SECRET
    }
    labels = {s.name: s.label for s in new.settings}
    for s in new.settings:
        if s.name in old_settings or s.name in notes.missing:
            continue
        if s.type == SettingType.SECRET:
            if held_secret(current, s, None) or not (s.generate or s.template):
                continue
            lines.append(tr("New secret {setting}, made by OpsTend", setting=tr(s.label)))
        elif base is None and target.settings.get(s.name) in (None, ""):
            # Without the old definition an empty one may have been there all along.
            continue
        elif base is None or s.name not in {x.name for x in base.settings}:
            lines.append(tr("New setting {setting}: {value}", setting=tr(s.label),
                            value=_shown(target.settings.get(s.name))))  # fmt: skip
        else:
            continue
        fixes = False
    from opstend.workloads.clone_address import ANNOUNCE  # it reads definitions from here

    announce = ANNOUNCE.get(new.id)
    # The version that brings the address for clones also brings a server that answers
    # them; the image's own could not sign anybody in under Podman.
    had = {s.name for s in (base.settings if base else [])}
    if announce and announce.address_setting not in had:
        if current.runtime == "proxmox-lxc":
            # There it may have worked, and its keys (root's) cannot be taken over.
            lines.append(tr("The SSH server gets a new SSH key with this version, so clients "
                            "that clone over SSH will warn that the key changed. After the "
                            "update the new public key is in {file}.",
                            file=announce.host_key))  # fmt: skip
            grows = True  # a person reads this before clients are asked
        elif base is not None:
            lines.append(tr("Cloning over SSH works only from this version on."))
    hashed_before = {s.name for s in (base.settings if base else []) if s.hash}
    for s in new.settings:
        if s.hash and s.name not in hashed_before and held_secret(current, s, None):
            lines.append(tr("{setting} is handed to the application as a hash from now on; the "
                            "password stays the same", setting=s.label))  # fmt: skip
    for name, value in sorted(notes.dropped.items()):
        lines.append(tr("The setting {setting} is dropped; it was {value}", setting=name,
                        value=_shown(value)))  # fmt: skip
        fixes = False
    for name, value in sorted(notes.reset.items()):
        lines.append(tr("The setting {setting} takes other values now and is reset to {value}",
                        setting=labels.get(name, name), value=_shown(value)))  # fmt: skip
        fixes = False
    for name in notes.missing:
        lines.append(tr("The new setting {setting} needs a value", setting=labels.get(name, name)))
        fixes = False

    mine, theirs = current.network, target.network
    if (
        WIDTH[Egress(theirs.egress)] > WIDTH[Egress(mine.egress)]
        and theirs.egress == Egress.INTERNET
    ):
        lines.append(tr("May reach the internet"))
        grows = True
    elif theirs.egress == Egress.ALLOWLIST and mine.egress != Egress.INTERNET:
        added = _hosts(theirs) - _hosts(mine)
        if added:
            lines.append(tr("May also reach {hosts}", hosts=_list(added)))
            grows = True
    gone = _hosts(mine) - _hosts(theirs) if theirs.egress != Egress.INTERNET else set()
    if theirs.egress == Egress.NONE and mine.egress != Egress.NONE:
        lines.append(tr("Reaches nothing outside any more"))
    elif gone:
        lines.append(tr("No longer reaches {hosts}", hosts=_list(gone)))
    if mine.egress == Egress.INTERNET and theirs.egress == Egress.ALLOWLIST:
        lines.append(tr("Reaches only {hosts} instead of the internet",
                        hosts=_list(theirs.egress_hosts) or "–"))  # fmt: skip
    if theirs.lan and not mine.lan:
        lines.append(tr("May reach devices in your local network"))
        grows = True
    if (theirs.egress, set(theirs.egress_hosts), theirs.lan) != (
        mine.egress,
        set(mine.egress_hosts),
        mine.lan,
    ):
        fixes = False

    was = {_port_key(n, p): p for n, s in before.items() for p in s.ports}
    now = {_port_key(n, p): p for n, s in after.items() for p in s.ports}
    for key, port in sorted(now.items()):
        old = was.get(key)
        if old is None:
            lines.append(_new_port(str(port.exposure), key[1], key[0]))
            fixes = False
            grows = grows or str(port.exposure) != "internal"
        elif REACH.get(str(port.exposure), 0) > REACH.get(str(old.exposure), 0):
            lines.append(_wider_port(str(port.exposure), key[1], key[0]))
            fixes = False
            grows = True
    for key in sorted(set(was) - set(now)):
        lines.append(tr("The port {port} of {service} is removed", port=key[1], service=key[0]))
        fixes = False

    old_volumes = {(n, v.name): v for n, s in before.items() for v in s.volumes}
    new_volumes = {(n, v.name): v for n, s in after.items() for v in s.volumes}
    for owner, name in sorted(set(new_volumes) - set(old_volumes)):
        lines.append(tr("New volume {volume} of {service}", volume=name, service=owner))
        fixes = False
    for owner, name in sorted(set(old_volumes) - set(new_volumes)):
        if name in notes.lost_volumes:
            continue
        lines.append(tr("The volume {volume} of {service} is no longer used", volume=name,
                        service=owner))  # fmt: skip
        fixes = False

    known = {(d.kind, d.selector) for d in current.devices}
    for d in target.devices:
        if (d.kind, d.selector) not in known:
            lines.append(tr("Asks for a device: {device}", device=f"{d.kind} {d.selector}".strip()))
            grows = True
            fixes = False
    for name, service in after.items():
        prev = before.get(name)
        extra = set(service.capabilities) - set(prev.capabilities if prev else [])
        if extra:
            lines.append(tr("{service} gets the capability {capability}", service=name,
                            capability=_list(extra)))  # fmt: skip
            grows = True
            fixes = False
        if service.nested_containers and not (prev and prev.nested_containers):
            lines.append(tr("{service} starts containers of its own", service=name))
            grows = True
            fixes = False
        if prev is not None and prev.read_only and not service.read_only:
            lines.append(tr("{service} may write to its own image", service=name))
            grows = True
            fixes = False

    if target.resources != current.resources:
        r = target.resources
        lines.append(trn('Resources: {cpus} CPU, {memory} MB memory, {storage} GB storage', "Resources: {cpus} CPUs, {memory} MB memory, {storage} GB storage",
                        cpus=r.cpus, memory=r.memory_mb, storage=r.storage_gb, by='cpus'))  # fmt: skip
        fixes = False
    for name, service in after.items():
        prev = before.get(name)
        if prev is not None and (prev.memory_mb, prev.cpus) != (service.memory_mb, service.cpus):
            lines.append(trn('{service}: at most {cpus} CPU and {memory} MB memory', "{service}: at most {cpus} CPUs and {memory} MB memory",
                            service=name, cpus=service.cpus, memory=service.memory_mb, by='cpus'))  # fmt: skip
            fixes = False
        suggested = next((s.memory_mb for s in new.services if s.name == name), 0)
        if (chosen := target.memory.get(name)) and suggested > chosen:
            lines.append(
                tr(
                    "{service} stays at the {chosen} MB you chose; the new version suggests "
                    "{suggested} MB",
                    service=name,
                    chosen=chosen,
                    suggested=suggested,
                )
            )
        if prev is not None and (prev.env, prev.command, prev.health, prev.user) != (
            service.env,
            service.command,
            service.health,
            service.user,
        ):
            fixes = False
    if target.files != current.files:
        lines.append(tr("Its configuration files change"))
        fixes = False

    if [_plain_test(t) for t in current.tests] != [_plain_test(t) for t in target.tests]:
        names = ", ".join(str(t.get("name")) for t in target.tests)
        lines.append(tr("Checks: {checks}", checks=names or "–"))
    old_actions = {a.id: a for a in base.actions} if base else {}
    for a in new.actions:
        if base is not None and a.id not in old_actions:
            lines.append(tr("New command: {command}", command=a.label))
    for a in old_actions.values():
        if a.id not in {x.id for x in new.actions}:
            lines.append(tr("The command {command} is removed", command=a.label))
    return lines, grows, fixes


# What of an application decides what a new version of its adapter becomes on it.
_BASIS = {
    "adapter", "adapter_version", "definition", "host_id", "runtime", "address", "services",
    "settings", "secrets", "subscriptions", "files", "resources", "devices", "needs",
    "network", "connections", "uses", "wiring", "listen_all", "host_ports", "chosen_ports", "opens",
}  # fmt: skip


def tried_basis(current: Workload, found: Adapter) -> str:
    """A fingerprint of what a trial built and tried for: the version of the adapter as
    it is (its commit, its rights) and the application it was tried for (its settings,
    its host). Another fingerprint at the takeover means the trial says nothing."""
    seen = {
        "adapter": found.model_dump(mode="json", exclude={"status"}),
        "application": current.model_dump(mode="json", include=_BASIS),
    }
    return hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()


def built_from(current: Workload, target: Workload, new: Adapter) -> dict[str, Any] | None:
    """The source the update builds new images from: the adapter's repository and commit,
    and the services whose built image changes; None when no built image changes."""
    before = {s.name: (s.image, s.image_id) for s in current.services}
    services = [
        s.name
        for s in target.services
        if from_source(s) and before.get(s.name) != (s.image, s.image_id)
    ]
    if not services or new.build is None:
        return None
    return {"repository": new.build.repository, "commit": new.build.commit, "services": services}


def _plain_test(t: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in t.items() if k not in ("ok", "detail")}


def _scope_rank(scope: str | None) -> int:
    for order in (SCOPES, DIRECTORY_SCOPES):
        if scope in order:
            return order.index(scope)
    return 0


def widens(old: Adapter, new: Adapter) -> list[str]:
    """What a newer version of an adapter may reach or do that the older one may not, in
    plain words; empty when it gets no wider rights. The rules by which `describe` lets a
    person decide an update, read from the two definitions instead of an application, plus
    the services of the fleet a version fills (`provides`) or uses (`uses`), and a wider key
    for one it uses already. What it gives up is never a reason."""
    lines: list[str] = []
    mine, theirs = old.network, new.network
    if WIDTH[Egress(theirs.egress)] > WIDTH[Egress(mine.egress)] and (
        theirs.egress == Egress.INTERNET
    ):
        lines.append(tr("May reach the internet"))
    elif theirs.egress == Egress.ALLOWLIST and mine.egress != Egress.INTERNET:
        if added := _hosts(theirs) - _hosts(mine):
            lines.append(tr("May also reach {hosts}", hosts=_list(added)))
    if theirs.lan and not mine.lan:
        lines.append(tr("May reach devices in your local network"))
    before = {s.name: s for s in old.services}
    was = {_port_key(n, p): p for n, s in before.items() for p in s.ports}
    for service in new.services:
        for port in service.ports:
            key = _port_key(service.name, port)
            reach, had = str(port.exposure), was.get(key)
            if had is None and reach != "internal":
                lines.append(_new_port(reach, key[1], key[0]))
            elif had is not None and REACH.get(reach, 0) > REACH.get(str(had.exposure), 0):
                lines.append(_wider_port(reach, key[1], key[0]))
    known = {(d.kind, d.selector) for d in old.devices}
    for d in new.devices:
        if (d.kind, d.selector) not in known:
            lines.append(tr("Asks for a device: {device}", device=f"{d.kind} {d.selector}".strip()))
    for service in new.services:
        prev = before.get(service.name)
        if extra := set(service.capabilities) - set(prev.capabilities if prev else []):
            lines.append(tr("{service} gets the capability {capability}",
                            service=service.name, capability=_list(extra)))  # fmt: skip
        if service.nested_containers and not (prev and prev.nested_containers):
            lines.append(tr("{service} starts containers of its own", service=service.name))
        if prev is not None and prev.read_only and not service.read_only:
            lines.append(tr("{service} may write to its own image", service=service.name))
    if filled := {str(s) for s in new.provides} - {str(s) for s in old.provides}:
        lines.append(tr("Fills {slots} for the whole fleet", slots=_list(filled)))
    used = {str(u.slot): u for u in old.uses}
    if added := {str(u.slot) for u in new.uses} - set(used):
        lines.append(tr("Uses {slots} of the fleet, with a key of its own", slots=_list(added)))
    for u in new.uses:
        prev_use = used.get(str(u.slot))
        if prev_use is not None and _scope_rank(u.scope) > _scope_rank(prev_use.scope):
            lines.append(scope_text(u.scope))
    return lines


def fleet_of(store: Store) -> tuple[list[Host], list[Workload], list[Node]]:
    """The hosts, applications and nodes of the fleet, as `offer` judges an update by them."""
    return (
        [Host.model_validate(d) for d in store.list("host")],
        [Workload.model_validate(d) for d in store.list("workload")],
        [Node.model_validate(d) for d in store.list("node")],
    )


def _older_than(target: Workload, w: Workload, nodes: list[Node]) -> str:
    """Why nodes of an earlier version hold the update back (see `workloads.holdback`)."""
    from opstend.workloads import holdback

    def says(x: Workload) -> bool:
        return any(p.proxy_protocol for s in x.services for p in s.ports)

    old = sorted(
        n.name
        for n in nodes
        if n.state != NodeState.LEFT and ingress.PROXY_FEATURE not in n.features
    )
    if not old or says(w) or not says(target):
        return ""
    return holdback.proxy_wait(", ".join(old))


def not_here(
    w: Workload, target: Workload, found: Adapter, hosts: list[Host], others: list[Workload]
) -> str:
    """Why the host the application runs on cannot take the version of the adapter, and
    where it could move first; empty when it can, or when the host is not known."""
    here = next((h for h in hosts if h.id == w.host_id), None)
    if here is None:
        return ""
    problems = [
        c["text"]
        for c in requirements.check(target, here, staying=w.has_data)
        if c["outcome"] in requirements.BLOCKING
    ]
    problems += match_devices(target.devices, here.devices, w.id)[1]
    if (arch := requirements.arch_of(here)) not in found.architectures:
        problems.append(tr("the images do not support {arch}", arch=arch))
    if not problems:
        return ""
    rest = [x for x in others if x.id != w.id]
    ranked = candidates(
        target.model_copy(update={"has_data": False}),
        [h for h in hosts if h.id != here.id],
        [],
        reservations(rest),
        found.architectures,
        rest,
    )
    reasons = i18n.joined(problems, "; ")
    if where := [c.name for c in ranked if c.fits]:
        return tr(
            "{host} does not meet what version {version} needs: {reasons}. Move {name} to "
            "one of these first, then update it: {hosts}.",
            host=here.name,
            version=found.version,
            reasons=reasons,
            name=w.name,
            hosts=", ".join(where),
        )
    return tr(
        "{host} does not meet what version {version} needs: {reasons}. No other host of the "
        "fleet meets it either; {name} keeps running as it is.",
        host=here.name,
        version=found.version,
        reasons=reasons,
        name=w.name,
    )


def offer(
    w: Workload,
    found: Adapter | None,
    digests: dict[str, str] | None = None,
    hosts: list[Host] | None = None,
    others: list[Workload] | None = None,
    nodes: list[Node] | None = None,
) -> AdapterUpdate | None:
    """The adapter update the catalog offers for `w`, or None. With the `hosts` of the
    fleet, one whose requirements its host cannot meet is offered as blocked."""
    if found is None or not is_newer(w, found):
        return None
    base = stored(w)
    try:
        target, notes = rebuilt(w, found, base, digests=digests)
    except ValueError as exc:  # a definition that cannot describe this application
        return AdapterUpdate(current=w.adapter_version, version=found.version,
                             blocked=str(exc)[:300])  # fmt: skip
    lines, grows, fixes = describe(w, target, notes, base, found)
    running = {s.name: s.image for s in w.services}
    images = {
        s.name: _exact(target, s)
        for s in target.services
        if s.image and running.get(s.name) != s.image
    }
    blocked = ""
    labels = {s.name: s.label for s in found.settings}
    if notes.lost_volumes:
        blocked = tr(
            "Version {version} of the adapter no longer has the volume {volume}, which holds "
            "the application's data. Its author has to keep the volume's name between versions.",
            version=found.version,
            volume=_list(notes.lost_volumes),
        )
    elif notes.missing:
        blocked = tr(
            "Version {version} of the adapter needs a value for {setting}, which the "
            "application does not have. Install the application again from the catalog "
            "with that value.",
            version=found.version,
            setting=", ".join(labels.get(n, n) for n in notes.missing),
        )
    elif notes.unresolved:
        blocked = tr(
            "OpsTend does not know the exact image of {image} yet. Look for new versions first.",
            image=_list(notes.unresolved),
        )
    blocked = blocked or _older_than(target, w, nodes or [])
    blocked = blocked or not_here(w, target, found, hosts or [], others or [])
    return AdapterUpdate(
        current=w.adapter_version,
        version=found.version,
        images=images,
        changes=lines,
        asks=grows,
        fixes_only=fixes and not grows,
        blocked=blocked,
        source=built_from(w, target, found),
    )


def covered(
    items: list[ImageUpdate], update: AdapterUpdate | None, curated: bool
) -> list[ImageUpdate]:
    """The image updates still offered beside an adapter update. One for a service whose
    image the adapter update changes is covered by it. For an adapter shipped with
    OpsTend none is offered on its own: its images are tried together, in the versions
    the adapter names, and a later image is offered once the application runs that
    version of the adapter."""
    if update is None or update.blocked:
        return items
    if curated:
        return []
    return [i for i in items if i.service not in update.images]


def unpinned_images(found: Adapter) -> list[str]:
    """Images of an adapter named by their tag alone: their digest comes from the
    registry, so that the offer names exact bytes. An image built from source is in no
    registry: it is named by the image ID its build made."""
    return [
        s.image for s in found.services if s.image and not pinned(s.image) and not from_source(s)
    ]
