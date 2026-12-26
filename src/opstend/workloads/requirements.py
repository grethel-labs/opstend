"""Whether a host meets what an application requires of it (`Workload.needs`).

`workloads.plan.candidates` is the one place that asks when a host is chosen, so that a
preview, an installation, a move and a host failure answer alike; `verify` asks the host
itself once more before the first command. Every check has an outcome:

* `met`,
* `unmet`, with the reason,
* `unknown`: not read yet. It counts as not met: the answer is not guessed,
* `advice`: something OpsTend cannot read, said to the person and never excluding.
"""

from __future__ import annotations

import contextlib
import re
from typing import TYPE_CHECKING, Any

from opstend import i18n
from opstend.core.host_names import shown
from opstend.core.models import Facts, Host, HostDevice
from opstend.deploy.needs import DeviceRequest, Other
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.adapters.runner import Runner
    from opstend.core.store import Store
    from opstend.workloads.models import Workload

FEATURE = "placement-requirements"  # in a node's feature list: it checks them
BLOCKING = ("unmet", "unknown")
VENDORS = {"1002": "amd", "8086": "intel", "10de": "nvidia"}  # PCI ids
VENDOR_NAMES = {"amd": "AMD", "intel": "Intel", "nvidia": "NVIDIA"}
# What a card of each maker offers with its usual driver.
APIS = {
    "amd": ("vulkan", "opengl"),
    "intel": ("vulkan", "opengl"),
    "nvidia": ("cuda", "vulkan", "opengl"),
}
API_NAMES = {"vulkan": "Vulkan", "cuda": "CUDA", "opengl": "OpenGL"}


def result(part: str, kind: str, outcome: str, text: Any, host: str = "") -> dict[str, Any]:
    """One check as plain data, its text naming the part it is about."""
    if outcome == "unknown" and host:
        text = tr("{what} (if it stays so, update OpsTend on {host})", what=text, host=host)
    if part:
        text = tr("{part}: {what}", part=part, what=text)
    return {"part": part, "kind": kind, "outcome": outcome, "text": text}


def asks_something(w: Workload) -> bool:
    return w.needs is not None or any(d.vendor or d.api or d.memory_mb for d in w.devices)


def arch_of(host: Host) -> str:
    return next((t.split("=", 1)[1] for t in host.tags if t.startswith("arch=")), "amd64")


def _number(text: str) -> tuple[int, ...]:
    found = re.match(r"\d+(\.\d+)*", text)
    return tuple(int(x) for x in found.group(0).split(".")) if found else ()


def _newer_enough(have: str, needed: str) -> bool:
    here, there = _number(have), _number(needed)
    width = max(len(here), len(there))
    return here + (0,) * (width - len(here)) >= there + (0,) * (width - len(there))


def check(w: Workload, host: Host, staying: bool = False) -> list[dict[str, Any]]:
    """Every requirement of `w` but its devices (see `plan.choose_devices`) judged for
    `host`. `staying`: it already runs there, so the space its data takes is not asked
    for a second time."""
    if w.needs is None:
        return []
    facts = host.facts or Facts()
    out: list[dict[str, Any]] = []

    def add(part: str, kind: str, outcome: str, text: Any) -> None:
        out.append(result(part, kind, outcome, text, host.name))

    for p in w.needs.parts:
        needs = p.requires
        if needs.arch:
            arch = arch_of(host)
            add(
                p.part,
                "arch",
                "met" if arch in needs.arch else "unmet",
                tr(
                    "it is {arch}, and {wanted} is needed",
                    arch=arch,
                    wanted=", ".join(needs.arch),
                ),
            )
        if needs.cpu_features:
            if facts.cpu_features is None:
                add(
                    p.part,
                    "cpu_features",
                    "unknown",
                    tr("its processor's instruction sets have not been read yet"),
                )
            else:
                missing = sorted(set(needs.cpu_features) - set(facts.cpu_features))
                add(
                    p.part,
                    "cpu_features",
                    "unmet" if missing else "met",
                    tr("its processor lacks {features}", features=", ".join(missing))
                    if missing
                    else tr("its processor has {features}", features=", ".join(needs.cpu_features)),
                )
        if needs.os and needs.os.podman_min:
            wanted = needs.os.podman_min
            if facts.podman is None:
                add(p.part, "podman", "unknown", tr("its Podman version has not been read yet"))
            elif not facts.podman:
                # It comes with the first application of a host, so the host is not left
                # out: `verify` installs it and judges its version before anything starts.
                add(
                    p.part,
                    "podman",
                    "advice",
                    tr(
                        "Podman is not installed on it yet: it is installed with the "
                        "application, and its version must then be {needed} or newer",
                        needed=wanted,
                    ),
                )
            else:
                add(
                    p.part,
                    "podman",
                    "met" if _newer_enough(facts.podman, wanted) else "unmet",
                    tr(
                        "it has Podman {have}, {needed} or newer is needed",
                        have=facts.podman,
                        needed=wanted,
                    ),
                )
        if needs.os and needs.os.kernel_min:
            wanted = needs.os.kernel_min
            if not _number(host.version):
                add(p.part, "kernel", "unknown", tr("its kernel version has not been read yet"))
            else:
                add(
                    p.part,
                    "kernel",
                    "met" if _newer_enough(host.version, wanted) else "unmet",
                    tr(
                        "its kernel is {have}, {needed} or newer is needed",
                        have=host.version,
                        needed=wanted,
                    ),
                )
        # A sandbox is sealed: it has no way to the internet, so none is asked for.
        sealed = w.environment == "sandbox"
        for name in (needs.reach.internet if needs.reach and not sealed else None) or []:
            if name.startswith("*."):
                continue  # a pattern cannot be tried
            seen = (facts.reach or {}).get(name)
            if seen is None:
                add(
                    p.part,
                    "reach",
                    "unknown",
                    tr("whether it reaches {name} has not been checked yet", name=name),
                )
            elif seen:
                add(p.part, "reach", "met", tr("it reaches {name}", name=name))
            else:
                add(p.part, "reach", "unmet", tr("it cannot reach {name}", name=name))
        for key, value in needs.labels.items():
            label = f"{key}={value}"
            if facts.labels is None:
                add(p.part, "labels", "unknown", tr("its node's labels have not been read yet"))
            else:
                has = facts.labels.get(key) == value
                add(
                    p.part,
                    "labels",
                    "met" if has else "unmet",
                    tr("its node has the label {label}", label=label)
                    if has
                    else tr("its node has no label {label}", label=label),
                )
    asking = [p for p in w.needs.parts if p.requires.storage_gb]
    if asking and not staying:
        # The parts run together: the sum, said for the part that asks when only one does.
        needed = sum(p.requires.storage_gb for p in asking)
        part = asking[0].part if len(asking) == 1 else ""
        if facts.storage_free_gb is None:
            add(part, "storage", "unknown", tr("its free space has not been read yet"))
        else:
            free = facts.storage_free_gb
            add(
                part,
                "storage",
                "met" if free >= needed else "unmet",
                tr("{free} GB free for containers, {needed} GB needed", free=free, needed=needed)
                if free >= needed
                else tr(
                    "only {free} GB free for containers, {needed} GB needed",
                    free=free,
                    needed=needed,
                ),
            )
    return out


def device_problem(request: DeviceRequest, free: list[HostDevice]) -> tuple[str, Any]:
    """(outcome, text) why none of the `free` devices of the kind serves the request."""
    kind = str(request.kind)
    if free and (request.vendor or request.api) and any(d.vendor is None for d in free):
        return "unknown", tr("the maker of its {kind} has not been read yet", kind=kind)
    makers: list[str] = list(request.vendor) or [
        v for v, offers in APIS.items() if request.api and request.api in offers
    ]
    if free and request.vendor and request.api:
        return "unmet", tr(
            "no free {kind} of {vendors} with {api}",
            kind=kind,
            vendors=" / ".join(VENDOR_NAMES[v] for v in makers),
            api=API_NAMES[request.api],
        )
    if free and request.vendor:
        return "unmet", tr(
            "no free {kind} of {vendors}",
            kind=kind,
            vendors=" / ".join(VENDOR_NAMES[v] for v in makers),
        )
    return "unmet", tr("no free {kind} device", kind=kind)


def serves(device: HostDevice, request: DeviceRequest) -> bool:
    """Whether the card is of a wanted maker and offers the wanted interface."""
    if not (request.vendor or request.api):
        return True
    maker = VENDORS.get((device.vendor or "").lower())
    if maker is None:
        return False
    if request.vendor and maker not in request.vendor:
        return False
    return not request.api or request.api in APIS[maker]


def memory_advice(w: Workload) -> list[dict[str, Any]]:
    return [
        result(
            d.service or "",
            "device_memory",
            "advice",
            tr(
                "needs {mb} MB of device memory, which OpsTend cannot read yet; check it yourself",
                mb=d.memory_mb,
            ),
        )
        for d in w.devices
        if d.memory_mb
    ]


def _there(other: Other, apps: list[Workload]) -> bool:
    return any(
        x.adapter == other.adapter
        if other.adapter
        else other.slot in ((x.definition or {}).get("provides") or [])
        for x in apps
    )


def preference(w: Workload, host: Host, others: list[Workload]) -> int:
    """How much `host` is to be preferred: the number of preferences it meets, less those
    it goes against. It never excludes a host."""
    if w.needs is None:
        return 0
    from opstend.workloads.plan import holds_room

    here = [x for x in others if x.id != w.id and x.host_id == host.id and holds_room(x)]
    facts = host.facts or Facts()
    score = 0
    for p in w.needs.parts:
        wish = p.prefers
        score += sum((facts.labels or {}).get(k) == v for k, v in wish.labels.items())
        score += sum(f in (facts.cpu_features or []) for f in wish.cpu_features)
        score -= sum(_there(o, here) for o in wish.apart_from)
        score += sum(_there(o, here) for o in wish.together)
    return score


def deploy_facts(params: dict[str, Any], store: Store) -> dict[str, Any]:
    """What of the chosen host an installation was judged by (`actions.FACTS`): the
    outcomes, not the numbers, so that an approval goes stale only when one flips."""
    from opstend.workloads.models import Workload
    from opstend.workloads.plan import choose_devices

    doc = store.get("workload", params["workload"]) or {}
    if not doc.get("needs") and not doc.get("devices"):
        return {}
    w = Workload.model_validate(doc)
    found = store.get("host", params.get("host") or w.host_id or "")
    if not asks_something(w) or found is None:
        return {}
    host = shown(store, Host.model_validate(found))
    _chosen, missing = choose_devices(w.devices, host.devices, w.id)
    judged = [*check(w, host), *(result(d.service or "", "devices", o, t) for d, o, t in missing)]
    return {"host_facts": sorted(f"{c['part']} {c['kind']} {c['outcome']}" for c in judged)}


async def _read(host: Host, runner: Runner) -> Host:
    """`host` as it answers now. What cannot be read is unknown."""
    from opstend.adapters import linux
    from opstend.workloads.plan import parse_udev

    async def said(argv: list[str]) -> str | None:
        with contextlib.suppress(Exception):  # refused, not there, or too slow
            answer = await runner.run(argv, check=False, timeout=30)
            return answer.stdout if answer.code == 0 else ""
        return None

    cpuinfo = await said(["cat", "/proc/cpuinfo"])
    podman = await said(["podman", "--version"])
    kernel = await said(["uname", "-r"])
    table = await said(["df"])
    udev = await said(["udevadm", "info", "--export-db"])
    storage = linux.parse_df(table, linux.CONTAINER_STORAGE) if table else None
    known = host.facts or Facts()
    return host.model_copy(
        update={
            "version": (kernel or "").strip(),
            "devices": await linux.with_files(runner, parse_udev(udev)) if udev else host.devices,
            "facts": known.model_copy(
                update={
                    "cpu_features": linux.parse_cpuinfo(cpuinfo) if cpuinfo else None,
                    "podman": None if podman is None else linux.parse_podman_version(podman),
                    "storage_free_gb": storage[0] - storage[1] if storage else None,
                }
            ),
        }
    )


async def verify(w: Workload, host: Host, runner: Runner, staying: bool = False) -> None:
    """Ask the host itself before the first command, so that an old inventory cannot
    start a part that cannot run. Raises with the reasons; nothing was started."""
    if not asks_something(w):
        return
    from opstend.workloads.plan import OPSTEND, choose_devices

    async def judged() -> tuple[Host, list[Any]]:
        now = await _read(host, runner)
        _chosen, missing = choose_devices(w.devices, now.devices, w.id)
        problems = [c["text"] for c in check(w, now, staying) if c["outcome"] in BLOCKING]
        problems += [result(d.service or "", "devices", o, t)["text"] for d, o, t in missing]
        return now, problems

    now, problems = await judged()
    versions = [
        (p.part, p.requires.os.podman_min)
        for p in (w.needs.parts if w.needs else [])
        if p.requires.os and p.requires.os.podman_min
    ]
    if versions and not problems and now.facts and now.facts.podman == "":
        # Only now is its version known: install what the first application brings anyway.
        from opstend.workloads import prep_diagnostics

        prepared = await runner.run([OPSTEND, "prepare-containers"], check=False, timeout=900)
        if prepared.code:
            raise RuntimeError(prep_diagnostics.message(prepared.code, host.name))
        now, problems = await judged()
        if now.facts and now.facts.podman == "":
            problems += [
                result(
                    part,
                    "podman",
                    "unmet",
                    tr("Podman is not installed on it, {needed} or newer is needed", needed=wanted),
                )["text"]
                for part, wanted in versions
            ]
    if problems:
        raise RuntimeError(
            tr(
                "{host} does not meet what {name} needs, so nothing was started: {reasons}",
                host=host.name,
                name=w.name,
                reasons=i18n.joined(problems, "; "),
            )
        )


def reach_names(adapters: list[Any], workloads: list[Workload]) -> list[str]:
    """The names hosts are asked to reach: those that an approved adapter of the catalog
    or an installed application requires."""
    found: set[str] = set()
    for adapter in adapters:
        needs, _devices = adapter.needs()
        for p in needs.parts if needs else []:
            found.update((p.requires.reach.internet if p.requires.reach else None) or [])
    for w in workloads:
        if w.environment == "sandbox":
            continue  # sealed: its adapter may not be approved, and it reaches nothing
        for p in w.needs.parts if w.needs else []:
            found.update((p.requires.reach.internet if p.requires.reach else None) or [])
    return sorted(n for n in found if not n.startswith("*."))
