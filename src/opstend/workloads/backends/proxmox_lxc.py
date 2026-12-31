"""Proxmox containers (LXC made from the application's OCI image) as the runtime of units.

P3 of issue #306. Every unit of an application (each service, and the outbound proxy)
is its own container in the pool `opstend` of the Proxmox VE server OpsTend runs on. What
only root may write (raw LXC options, ID ranges, secret files, the guest firewall) and
commands inside a guest are done by the host agent's fixed command `opstend lxc-guest`
(`proxmox.lxc_guest`); this module builds its requests and reads its answers.

Sealing, compared with Podman (see `unavailable` and `isolation_notes`):

- unprivileged container, its own ID range, only the adapter's capabilities, a
  read-only root where the adapter says so, only approved devices: as with Podman;
- a way out only through the application's outbound proxy: the firewall of the guest does
  it, and only when the data centre's firewall is on, so a host where it is off is not
  offered this runtime;
- `no_new_privs` cannot be set (Proxmox refuses the option): a residual notice.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from opstend.adapters.proxmox import guest_id
from opstend.adapters.runner import Result
from opstend.i18n import joined, said, tr, trn
from opstend.proxmox import firewall_job, lxc_guest
from opstend.proxmox.firewall_write import Change
from opstend.workloads import hashed
from opstend.workloads import plan as plans
from opstend.workloads.backends import (
    CONTEXT,
    Can,
    Kind,
    Traits,
    UnitState,
    Unknown,
    Unsupported,
)
from opstend.workloads.backends.podman import no_gateway
from opstend.workloads.models import Egress
from opstend.workloads.registry import image_parts, tag_and_digest

if TYPE_CHECKING:
    from opstend.adapters.proxmox import Proxmox
    from opstend.adapters.runner import Runner
    from opstend.core.models import Host, HostDevice
    from opstend.core.store import Store
    from opstend.deploy.spec import ServiceSpec
    from opstend.secrets import Vault
    from opstend.workloads.models import Workload
    from opstend.workloads.plan import Command

COMMAND = "lxc-guest"
HOST_KIND = "lxc_host"  # store: what a Proxmox host last said about containers (probe)
STORED_PREFIX = "@stored:"
HASHED_PREFIX = "@stored-hash:"  # the same, handed over as its hash (`workloads.hashed`)
SYSTEM = "opstend-"  # the prefix of what Podman calls a secret (`opstend-<id>-<name>`)

logger = logging.getLogger(__name__)


class LxcError(RuntimeError):
    """The host agent refused or failed a request; the text is its reason."""


def readable(reason: str) -> str:
    """The host's reason as a person reads it, where OpsTend knows what it means."""
    pattern = (
        rf"pct start \d+: {re.escape(lxc_guest.ENDED_AT_ONCE)} Wrote last: (.*) \(reported: (.*)\)"
    )
    if not (found := re.search(pattern, reason, re.DOTALL)):
        return reason
    return tr(
        "The application ended right after its start. The last it wrote: {lines} (Proxmox "
        "said: {reported})",
        lines=found[1],
        reported=found[2],
    )


# --- the host: what it offers --------------------------------------------------------------


def host_id(host: Host | dict[str, Any]) -> str:
    return str(host["id"] if isinstance(host, dict) else host.id)


def is_proxmox(host: Host | dict[str, Any]) -> bool:
    facts = host.get("facts") if isinstance(host, dict) else host.facts
    found = facts.get("proxmox") if isinstance(facts, dict) else getattr(facts, "proxmox", None)
    return bool(found)


def host_doc(store: Store, host: Host | dict[str, Any]) -> dict[str, Any]:
    return store.get(HOST_KIND, host_id(host)) or {}


def firewall_enforces(probe: dict[str, Any]) -> bool:
    """Whether Proxmox applies the rules of a guest's firewall: only with the data
    centre's firewall switched on."""
    return bool((probe.get("firewall") or {}).get("datacenter"))


def needs_starter(w: Workload) -> bool:
    """A secret, or a command or a setting that does not fit on a line of the container's
    configuration."""
    return _has_secret_env(w) or _has_odd_command(w) or _has_long_setting(w)


def _has_odd_command(w: Workload) -> bool:
    return any(not lxc_guest.on_a_line(word) for s in w.services for word in s.command or [])


def _has_long_setting(w: Workload) -> bool:
    return any(
        not e.secret and e.value is not None and not lxc_guest.ENV_VALUE.fullmatch(e.value)
        for s in w.services
        for e in s.env
    )


def _has_secret_env(w: Workload) -> bool:
    return any(e.secret and e.name in w.secrets for s in w.services for e in s.env)


def unavailable_reasons(w: Workload, host: Host | dict[str, Any], store: Store) -> list[str]:
    """Why a Proxmox container cannot run `w` on `host`, every reason, plain words."""
    if not is_proxmox(host):
        return [tr("It is not a Proxmox VE server.")]
    if w.listen_all:
        # Its configuration is loaded through Podman (`entry.service`).
        return [tr("The public entry does not run as a Proxmox container yet.")]
    probe = host_doc(store, host).get("probe") or {}
    if not probe:
        return [tr("OpsTend has not looked at the containers of this server yet.")]
    out: list[str] = []
    if probe.get("settings") is None:
        out.append(
            tr("Choose a network, an address range and a storage for containers on this server.")
        )
    if not has_api(store, host):
        out.append(
            tr(
                "OpsTend needs the Proxmox API of this server to set the firewall of the "
                "containers. Add this Proxmox system first."
            )
        )
    if not probe.get("skopeo"):
        out.append(tr("The program skopeo is not installed on this server."))
    if not firewall_enforces(probe):
        out.append(
            tr(
                "The Proxmox firewall of the data centre is off, so the way out of a "
                "container cannot be limited to the outbound proxy. Switch it on first "
                "(Security, Proxmox firewall)."
            )
        )
    if needs_starter(w) and not probe.get("starter"):
        out.append(
            tr(
                "A secret of this application goes into the program as an environment "
                "variable; that needs a small starter, and this server cannot build it "
                "(install gcc and libc6-dev)."
            )
            if _has_secret_env(w)
            else tr(
                "A setting of this application with several lines goes into the program "
                "through a small starter, and this server cannot build it (install gcc and "
                "libc6-dev)."
            )
            if _has_long_setting(w)
            else tr(
                "A command of this application with quotes or several lines starts through a "
                "small starter, and this server cannot build it (install gcc and libc6-dev)."
            )
        )
    for s in w.services:
        if s.nested_containers:
            out.append(tr("{service} starts containers of its own.", service=s.name))
        if s.image_id:
            out.append(tr("{service} is an image built on a host.", service=s.name))
        if len(w.container(s.name)) > 63:
            out.append(tr("The name {name} is too long for a container.", name=w.container(s.name)))
    if w.connections:
        out.append(tr("Paths to other applications are not possible with containers yet."))
    if w.address:
        out.append(tr("A fixed address of its own is not possible with containers yet."))
    if any(
        d.kind == "gpu" and (d.selector == "nvidia" or d.vendor == ["nvidia"]) for d in w.devices
    ):
        out.append(tr("An NVIDIA card is not possible with containers yet."))
    return out


# --- what a request holds -----------------------------------------------------------------------


def image_request(image: str) -> tuple[str, str]:
    """(name with tag, digest) of an image reference for the host agent."""
    registry, repository, suffix = image_parts(image)
    tag, digest = tag_and_digest(suffix)
    return f"{registry}/{repository}" + (f":{tag}" if tag else ""), digest


def programs_of(w: Workload, service: str) -> list[str]:
    """Programs an adapter names for a service: its actions and its checks. Shells and
    interpreters are not among them (the host refuses those, too)."""
    found: list[str] = []
    for action in (w.definition or {}).get("actions") or []:
        if action.get("service") == service and action.get("command"):
            found.append(str(action["command"][0]))
    for test in w.tests:
        if test.get("service") == service and test.get("command"):
            found.append(str(test["command"][0]))
    out: list[str] = []
    for program in found:
        try:
            lxc_guest.program_ok(program)
        except ValueError:
            continue
        if program not in out:
            out.append(program)
    return out


def proxy_environment() -> dict[str, str]:
    url = f"http://egress:{lxc_guest.PROXY_PORT}"
    return {
        "HTTP_PROXY": url,
        "HTTPS_PROXY": url,
        "http_proxy": url,
        "https_proxy": url,
        "NO_PROXY": "localhost,127.0.0.1",
    }


def unit_request(
    w: Workload, s: ServiceSpec, devices: list[HostDevice], proxy: bool
) -> dict[str, Any]:
    image, digest = image_request(plans.image_of(w, s) or s.image or "")
    env = {e.name: e.value for e in s.env if not e.secret and e.value is not None}
    if proxy:
        env.update(proxy_environment())
    as_hash = hashed.variables(w)
    secret_env = {
        e.name: f"{HASHED_PREFIX if e.name in as_hash else STORED_PREFIX}{w.secrets[e.name]}"
        for e in s.env
        if e.secret and e.name in w.secrets
    }
    chosen = [
        d
        for d in devices
        if d.only_for in (None, s.name) and d.path and not d.path.startswith("nvidia")
    ]
    return {
        "name": w.container(s.name),
        "service": s.name,
        "role": "service",
        "image": image,
        "digest": digest,
        "cpus": s.cpus,
        "memory_mb": s.memory_mb,
        "disk_gb": 2 if s.volumes else max(1, min(w.resources.storage_gb, 64)),
        "user": s.user,
        "command": s.command,
        "env": env,
        "secret_env": secret_env,
        "files": [
            {"path": f["path"], "content": f["content"], "secret": False}
            for f in w.files
            if f["service"] == s.name
        ],
        "volumes": [
            {
                "name": v.name,
                "path": v.path,
                "backup": v.backup,
                "size_gb": max(1, w.resources.storage_gb),
            }
            for v in s.volumes
        ],
        "devices": sorted({str(d.path) for d in chosen}),
        "capabilities": [c.lower() for c in s.capabilities],
        "read_only": s.read_only,
        "ports": [
            {"port": p.container, "protocol": p.protocol, "open": p.exposure in ("lan", "public")}
            for p in s.ports
        ],
        "check": plans.check_command(w, s.name),
        "allowed": programs_of(w, s.name),
        "through_proxy": proxy,
        "internet": Egress(w.network.egress) == Egress.INTERNET,
        # With the internet the local network is closed by rules, which the ways pass.
        "direct": [
            [a, p]
            for a, p in (
                w.ways() if Egress(w.network.egress) == Egress.INTERNET else w.direct_ways()
            )
        ],
        **({"lan": True} if w.network.lan else {}),
    }


def egress_request(w: Workload) -> dict[str, Any]:
    image, digest = image_request(plans.EGRESS_PROXY_IMAGE)
    return {
        "name": f"{w.id}-egress",
        "service": "egress",
        "role": "egress",
        "image": image,
        "digest": digest,
        "cpus": 0.5,
        "memory_mb": 128,
        "disk_gb": 1,
        "files": [
            {
                "path": "/etc/squid/squid.conf",
                # The proxy runs as its own user, which cannot open a container's console.
                "content": plans.squid_config(
                    w.network.egress_hosts, w.ways(), "none", deny_local=not w.network.lan
                ),
                "secret": False,
            }
        ],
        "read_only": False,
        "ports": [{"port": lxc_guest.PROXY_PORT, "protocol": "tcp", "open": False}],
        "internet": True,
        "direct": [[a, p] for a, p in w.ways()],
        **({"lan": True} if w.network.lan else {}),
        "allowed": [],
    }


def deploy_request(
    w: Workload, devices: list[HostDevice], start: bool, restart: str
) -> dict[str, Any]:
    proxy = w.through_proxy()
    units = [egress_request(w)] if proxy else []
    units += [unit_request(w, s, devices, proxy) for s in plans.startup_order(w.services)]
    return {
        "action": "deploy",
        "workload": w.id,
        "units": units,
        "hosts": dict(w.hosts_entries()),
        "start": start,
        "restart_on_boot": restart != "no",
    }


def workload_of_network(network: str) -> str:
    """`opstend-wl-<id>` -> `<id>`."""
    return network.removeprefix("opstend-wl-").removesuffix("-dir").removesuffix("-in")


# --- the firewall of a guest -----------------------------------------------------------------------
# The root side makes a guest with a closed firewall and says what it may reach (`facts`);
# the rules are made from it through the Proxmox API, with the firewall write layer.


def has_api(store: Store, host: Host | dict[str, Any]) -> bool:
    """Whether OpsTend has the API of the Proxmox system that includes this host."""
    address = host.get("address") if isinstance(host, dict) else host.address
    return any(
        doc.get("type") == "proxmox"
        and any(urlsplit(str(u)).hostname == address for u in doc.get("urls", []))
        for doc in store.list("integration")
    )


# The rule of a published port; the second form once the public entry serves it (then only the
# server, which passes it on, may open it: `workloads.entry_ports`).
OPEN = "OpsTend: published port"
ENTRY = "OpsTend: published port, entry only"


async def server_sources(runner: Runner, address: str, declared: Sequence[str]) -> list[str]:
    """The addresses the server itself comes from when it speaks to `address`."""
    found = {a for a in declared if a}
    done = await runner.run(["ip", "-j", "-4", "route", "get", address], check=False)
    if done.code == 0:
        with contextlib.suppress(ValueError):
            routes = json.loads(done.stdout or "[]")
            found |= {str(r["prefsrc"]) for r in routes if r.get("prefsrc")}
    return sorted(found)


def guest_change(
    cluster: str,
    vmid: int,
    facts: dict[str, Any],
    entry_only: frozenset[tuple[str, int]] = frozenset(),
    server: Sequence[str] = (),
) -> Change:
    """What the firewall of a guest holds: its application's other units, the server's
    checks and its published ports in; its application's other units, the outbound proxy
    and the ways it was given out; everything else dropped (or, for the guest that has
    the way out, only the incoming side)."""
    guest = guest_id(cluster, vmid)
    sources = sorted({*facts.get("peers", []), *facts.get("host_addresses", [])})
    inbound: list[dict[str, Any]] = [
        {"action": "ACCEPT", "source": a, "comment": "OpsTend: application"} for a in sources
    ]
    for p in facts.get("ports", []):
        rule = {
            "action": "ACCEPT",
            "proto": p["protocol"],
            "dport": str(p["port"]),
            "comment": OPEN,
        }
        if server and (p["protocol"], int(p["port"])) in entry_only:
            rule |= {"source": ",".join(server), "comment": ENTRY}
        inbound.append(rule)
    proxy = facts.get("proxy")
    if proxy:
        change = firewall_job.egress_only(
            guest, proxy, proxy_port=int(facts.get("proxy_port") or 3128), inbound=inbound
        )
    else:
        # Nothing to name (it is the one with the way out, or has none): the same
        # shape, without the rule for the proxy.
        change = Change(
            scope="guest",
            name=guest,
            options={"enable": 1, "policy_in": "DROP", "policy_out": "DROP", "dhcp": 0},
            rules=[{**r, "type": "in"} for r in inbound],
        )
    rules = list(change.rules or [])
    rules += [
        {"type": "out", "action": "ACCEPT", "dest": a, "comment": "OpsTend: application"}
        for a in facts.get("peers", [])
    ]
    rules += lxc_guest.way_out_rules(facts)
    options = {
        **change.options, "macfilter": 1, "ipfilter": 1,
        "policy_out": "ACCEPT" if facts.get("internet") else "DROP",
    }  # fmt: skip
    return change.model_copy(
        update={
            "rules": rules,
            "options": options,
            "ipsets": {"ipfilter-net0": [str(facts["address"])]},
        }
    )


_rules_locks: dict[tuple[int, str], asyncio.Lock] = {}


def rules_lock(guest: str) -> asyncio.Lock:
    """Held by whoever writes the rules of this guest (`pve:<cluster>:<vmid>`): a new
    guest's rules and the loop that keeps them (`guest_network`) do not write at once."""
    key = (id(asyncio.get_running_loop()), guest)
    return _rules_locks.setdefault(key, asyncio.Lock())


async def make_closed(pve: Proxmox, change: Change) -> None:
    """`firewall_job.apply_now` for a guest whose way out ends in drops: rules are changed
    one after the other, so nothing goes out until all of them are there. A call that fails
    leaves the guest closed."""
    drops = any(r.get("action") == "DROP" for r in change.rules or [])
    if change.options.get("policy_out") != "ACCEPT" or not drops:
        await firewall_job.apply_now(pve, change)
        return
    shut = Change(scope="guest", name=change.name, options={"policy_out": "DROP"})
    await firewall_job.apply_now(pve, shut)
    options = {**change.options, "policy_out": "DROP"}
    await firewall_job.apply_now(pve, change.model_copy(update={"options": options}))
    opened = Change(scope="guest", name=change.name, options={"policy_out": "ACCEPT"})
    await firewall_job.apply_now(pve, opened)


# --- the backend ----------------------------------------------------------------------------------


class ProxmoxLxcBackend:
    """Applications as unprivileged Proxmox containers made from their OCI images."""

    name: str = "proxmox-lxc"
    kind: Kind = Kind.CONTAINER
    # Its published ports are the container's own address, not ports of the host.
    publishes_on_host: bool = False
    traits: Traits = Traits(own_firewall=True, preferred=True)

    def why_not(self, what: Can, name: str) -> str:
        match what:
            case Can.FIXED_ADDRESS:
                return tr(
                    "A fixed address is not possible with Proxmox containers yet. Leave the "
                    "address empty, or run {name} with Podman.",
                    name=name,
                )
            case Can.OWN_GATEWAY:
                return no_gateway()
            case Can.PUBLISH_UDP:
                return tr(
                    "OpsTend cannot pass a UDP port on to an application in Proxmox containers "
                    "yet. To publish one, move {name} to Podman.",
                    name=name,
                )
            case Can.SEE_CALLERS:
                return tr(
                    "{name} runs in Proxmox containers, whose server passes its ports on: it "
                    "does not see the address a request comes from. Where it has to see it, "
                    "install it with Podman.",
                    name=name,
                )
            case Can.SERVE_ENTRY:
                return tr(
                    "A public entry in a Proxmox container never loads its configuration. Move "
                    "{name} to Podman: its certificates go with it.",
                    name=name,
                )
            case Can.READ_WHILE_RUNNING:
                return tr(
                    "The data of a Proxmox container cannot be read while it runs. Let {name} "
                    "stand still while its data is copied, or move it to Podman.",
                    name=name,
                )
            case Can.TRY_ONLINE:
                return tr(
                    "A copy of an application in Proxmox containers cannot reach the internet. "
                    "Check for yourself what {name} needs from there after a change.",
                    name=name,
                )
            case Can.RUN_BESIDE:
                return tr(
                    "Nothing runs beside a Proxmox container with its data. Start {name}: "
                    "commands run inside it.",
                    name=name,
                )
        return ""

    def __init__(self, proxmox: Callable[[], Sequence[Proxmox]] | None = None) -> None:
        # The Proxmox API clients OpsTend has (`backends.CONTEXT["proxmox"]`).
        self.proxmox = proxmox

    def unavailable(self, w: Workload, host: Host | dict[str, Any], store: Store) -> str:
        return " ".join(unavailable_reasons(w, host, store))

    # --- talking to the host agent -------------------------------------------------------------

    def makes(self, w: Workload, host: str) -> list[str]:
        return [
            tr(
                "Each service of {name} gets a system container of its own, made on {host}.",
                name=w.name,
                host=host,
            )
        ]

    def isolation_notes(self, w: Workload) -> list[str]:
        return [
            tr(
                "A container cannot be stopped from gaining rights through programs with special "
                "rights (no_new_privs): Proxmox does not allow the option. It has no capabilities "
                "beyond the adapter's, so such a program gains nothing."
            ),
        ]

    async def call(
        self, runner: Runner, payload: dict[str, Any], *, timeout: float = 300, check: bool = True
    ) -> dict[str, Any]:
        result = await runner.run(
            [plans.OPSTEND, COMMAND],
            check=False,
            input_data=json.dumps(payload).encode(),
            timeout=timeout,
        )
        if result.code != 0:
            if not check:
                return {}
            raise LxcError(readable(result.stderr.strip()[-400:]) or f"exit code {result.code}")
        try:
            doc = json.loads(result.stdout or "{}")
        except ValueError as exc:
            raise LxcError("the host answered something that is not JSON") from exc
        return dict(doc)

    async def probe(self, runner: Runner) -> dict[str, Any]:
        return await self.call(runner, {"action": "probe"}, timeout=60)

    async def suggest(self, runner: Runner) -> dict[str, Any]:
        """Settings that would work on a server that is not set up yet; each free address
        costs about a second of waiting for an answer."""
        return await self.call(runner, {"action": "suggest"}, timeout=300)

    async def configure(self, runner: Runner, settings: dict[str, Any]) -> dict[str, Any]:
        return await self.call(runner, {"action": "configure", "settings": settings}, timeout=60)

    async def mend_secrets(self, w: Workload, runner: Runner, vault: Vault) -> list[str]:
        """Write the secret files of containers again where the server misses them (a
        failed update of an earlier version took them): without them such a container does
        not start the next time. Returns the units written."""
        missing = {
            u["unit"] for u in await self._state(runner, workload=w.id) if u.get("secrets_missing")
        }
        if not missing:
            return []
        request = deploy_request(w, [], True, "always")
        units = [u for u in request["units"] if u["name"] in missing]
        payload = {"action": "secrets", "workload": w.id, "units": units}
        command = plans.Command(
            [plans.OPSTEND, COMMAND],
            tr("Write the missing secret files again"),
            stdin_text=json.dumps(payload),
        )
        await self.execute([command], runner, vault)
        return [u["name"] for u in units]

    # --- create, remove ---------------------------------------------------------------------------

    def create_plan(
        self,
        w: Workload,
        bind: str,
        devices: list[HostDevice],
        peers: dict[str, Workload] | None = None,
        start: bool = True,
        restart: str = "always",
        dns: Sequence[str] = (),
    ) -> list[Command]:
        payload = deploy_request(w, devices, start, restart)
        fetch = {"action": "fetch", "workload": w.id, "units": payload["units"]}
        return [
            plans.Command(
                [plans.OPSTEND, COMMAND],
                tr("Fetch the images of the Proxmox containers"),
                stdin_text=json.dumps(fetch),
                fetches=True,
            ),
            plans.Command(
                [plans.OPSTEND, COMMAND],
                trn(
                    "Make {count} Proxmox container",
                    "Make {count} Proxmox containers",
                    count=len(payload["units"]),
                ),
                stdin_text=json.dumps(payload),
            ),
        ]

    def sealed_plan(self, w: Workload, of: str, data_bytes: int) -> list[Command]:
        """`create_plan` for a trial: containers without a network card, in the server's
        sealed sandbox (`proxmox.lxc_seal`), never started with the server. A server with
        an older release refuses it, and makes nothing."""
        fetch, make = self.create_plan(w, "127.0.0.1", [], start=False, restart="no")
        payload = {**json.loads(make.stdin_text or "{}"), "sealed": True, "of": of,
                   "data_bytes": data_bytes, "hosts": {}}  # fmt: skip
        return [fetch, replace(make, stdin_text=json.dumps(payload))]

    def host_steps(self, host: Host | None) -> list[Command]:
        return []

    def removal_plan(self, w: Workload, purge_data: bool = False) -> list[Command]:
        request = {"action": "destroy", "workload": w.id, "purge": purge_data}
        remember = []
        if not purge_data:  # what is kept can be taken back into use
            # A removal must not fail because the definition cannot be written out.
            with contextlib.suppress(Exception):
                units = deploy_request(w, [], False, "no")["units"]
                said = {"action": "remember", "workload": w.id, "units": units}
                remember.append(
                    plans.Command(
                        [plans.OPSTEND, COMMAND],
                        tr("Note what the Proxmox containers were made of"),
                        stdin_text=json.dumps(said),
                        check=False,
                    )
                )
        return [
            *remember,
            plans.Command(
                [plans.OPSTEND, COMMAND],
                tr("Remove the Proxmox containers"),
                stdin_text=json.dumps(request),
                check=False,
            ),
        ]

    async def execute(
        self,
        plan: list[Command],
        runner: Runner,
        vault: Vault,
        log: Callable[[str], Awaitable[None] | None] | None = None,
        *,
        host_name: str = "",
    ) -> list[list[str]]:
        """Run the plan. The secrets are in it only as the ids of stored secrets; they are
        read here and go to the host agent on its standard input, nothing else."""
        done: list[list[str]] = []
        for cmd in plan:
            if log:
                shown = log(cmd.describe)
                if asyncio.iscoroutine(shown):
                    await shown
            payload = json.loads(cmd.stdin_text or "{}")
            for unit in payload.get("units", []):
                for name, held in list(unit.get("secret_env", {}).items()):
                    if str(held).startswith(STORED_PREFIX):
                        secret_id = str(held)[len(STORED_PREFIX) :]
                        unit["secret_env"][name] = await asyncio.to_thread(vault.reveal, secret_id)
                    elif str(held).startswith(HASHED_PREFIX):
                        secret_id = str(held)[len(HASHED_PREFIX) :]
                        value = await asyncio.to_thread(vault.reveal, secret_id)
                        unit["secret_env"][name] = await asyncio.to_thread(
                            hashed.argon2id, value, secret_id
                        )
            result = await runner.run(
                cmd.argv, check=False, input_data=json.dumps(payload).encode(), timeout=3600
            )
            if cmd.fetches and "invalid request" in result.stderr:
                continue  # an older release on the server fetches while it makes them
            if result.code != 0 and cmd.check:
                why = result.stderr.strip()[-300:] or result.code
                raise RuntimeError(tr("{step}: {reason}", step=cmd.describe, reason=why))
            if payload.get("action") == "destroy" and '"changed"' in (result.stdout or ""):
                logger.error(
                    "after a trial, data volumes are not as before it: %s",
                    result.stdout.strip()[-500:],
                )
            if result.code == 0 and payload.get("action") == "deploy":
                await self.make_firewalls(result.stdout, str(payload["workload"]), runner)
            done.append(cmd.argv)
        return done

    async def pve_of(self, node: str, vmid: int) -> Proxmox:
        """The Proxmox API client of the system that has this container. Without one it is
        said why: no access at all, an API that does not answer, or a container no API
        lists."""
        clients = self.proxmox() if self.proxmox else []
        silent: list[str] = []
        for pve in clients:
            try:
                found = await firewall_job.resources_of(pve)
            except Exception as exc:  # the next system may be the one
                logger.warning("a Proxmox API did not answer", exc_info=True)
                silent.append(said(exc, 200))
                continue
            if any(
                r.get("type") == "lxc" and int(r.get("vmid", 0)) == vmid and r.get("node") == node
                for r in found
            ):
                return pve
        if not clients:
            raise LxcError(tr("OpsTend has no access to the Proxmox API of this server."))
        if silent:
            raise LxcError(
                tr(
                    "The Proxmox API of {node} did not answer ({reason}). Check OpsTend's access to it, then try again.",
                    node=node,
                    reason=joined(silent, "; "),
                )
            )
        raise LxcError(
            tr(
                "The Proxmox API answers, but does not list container {vmid} on {node}. Check that OpsTend's access is to this server and may see its containers, then try again.",
                vmid=vmid,
                node=node,
            )
        )

    async def make_firewalls(
        self, answer: str, workload: str = "", runner: Runner | None = None
    ) -> None:
        """The rules of every container the host agent just made, through the Proxmox API.
        They start closed; until this is done nothing reaches them but the server."""
        try:
            doc = json.loads(answer or "{}")
        except ValueError as exc:
            raise LxcError("the host answered something that is not JSON") from exc
        for name, found in sorted((doc.get("units") or {}).items()):
            facts = found.get("firewall")
            if not facts:
                continue
            vmid = int(found["vmid"])
            pve = await self.pve_of(str(doc.get("node") or ""), vmid)
            only = frozenset(
                (protocol, port)
                for unit, protocol, port in CONTEXT.get("entry_only", lambda _: ())(workload)
                if unit == name
            )
            server: list[str] = []
            if only and runner is not None:
                server = await server_sources(
                    runner, str(facts["address"]), facts.get("host_addresses", [])
                )
            change = guest_change(pve.cluster, vmid, facts, only, server)
            try:
                async with rules_lock(change.name):
                    await make_closed(pve, change)
            except Exception as exc:
                raise LxcError(
                    tr("The firewall of {unit} could not be set: {error}", unit=name, error=exc)
                ) from exc

    async def fetch_ahead(self, runner: Runner, w: Workload) -> None:
        units = deploy_request(w, [], False, "no")["units"]
        for unit in units:
            unit["secret_env"] = {}
        try:
            await self.call(
                runner, {"action": "fetch", "workload": w.id, "units": units}, timeout=3600
            )
        except LxcError as exc:
            if "invalid request" not in str(exc):
                raise

    async def remove(self, w: Workload, runner: Runner, purge: bool) -> list[str]:
        from opstend.workloads import manager

        return await manager.remove(w, runner, purge)

    def units(self, w: Workload) -> list[str]:
        names = [f"{w.id}-egress"] if w.through_proxy() else []
        return [*names, *(w.container(s.name) for s in plans.startup_order(w.services))]

    def one_off_args(
        self, w: Workload, found: ServiceSpec, command: list[str], name: str, **kw: Any
    ) -> list[str]:
        raise Unsupported(
            tr("A one-off command in a Proxmox container runs inside it (run_one_off).")
        )

    # --- state -----------------------------------------------------------------------------------

    async def _state(self, runner: Runner, **selector: Any) -> list[dict[str, Any]]:
        doc = await self.call(runner, {"action": "state", **selector}, timeout=60)
        return list(doc.get("units") or [])

    async def states(
        self, runner: Runner, names: list[str], *, timeout: float = 30, strict: bool = False
    ) -> dict[str, UnitState]:
        try:
            found = await self.call(runner, {"action": "state", "names": names}, timeout=timeout)
        except (LxcError, TimeoutError) as exc:
            if strict:
                raise Unknown(str(exc)[:200]) from exc
            return {}
        return {
            u["unit"]: UnitState(
                running=u["status"] == "running",
                status=str(u["status"]),
                restarts=0,
                addresses={"lxc": str(u["address"])},
                health_every="0s" if u.get("check") else "",
                out_of_memory=u.get("out_of_memory"),  # missing: an older OpsTend there
            )
            for u in found.get("units", [])
        }

    async def exists(self, runner: Runner, name: str) -> bool:
        return bool(await self._state(runner, names=[name]))

    async def listed(self, runner: Runner, workload_id: str) -> list[str] | None:
        try:
            return [u["unit"] for u in await self._state(runner, workload=workload_id)]
        except LxcError:
            return None

    async def log_tail(self, runner: Runner, name: str, lines: int = 60) -> str:
        found = await self.call(
            runner, {"action": "logs", "names": [name], "lines": lines}, check=False
        )
        return str(found.get("text", ""))

    async def id_map(self, runner: Runner, name: str) -> list[str]:
        found = await self._state(runner, names=[name])
        return [f"0:{u['base']}:{lxc_guest.ID_RANGE}" for u in found]

    async def image_digest(self, runner: Runner, name: str) -> str:
        found = await self._state(runner, names=[name])
        return str(found[0].get("pin") or "") if found else ""

    async def local_digests(self, runner: Runner, image: str) -> list[str]:
        return []  # images are downloaded for one container, not kept on the host

    def volume_ref(self, w: Workload, volume: str, owner: str) -> str:
        """The container that holds it and the volume's own name (`transfer.LXC_VOLUME`)."""
        return f"{plans.LXC_PREFIX}{owner}/{plans.bare_volume(w, volume)}"

    async def volume_exists(self, runner: Runner, name: str) -> bool:
        try:
            found = await self._state(runner, kept=True)
        except LxcError as exc:
            if "invalid request: kept" not in str(exc):
                raise
            raise LxcError(
                tr(
                    "Update OpsTend on this node first. An earlier version cannot say where "
                    "the data of a Proxmox container is. Nothing was changed."
                )
            ) from exc
        return any(
            f"{SYSTEM}{u['workload']}-{v}" == name for u in found for v in u.get("volumes", [])
        )

    # --- lifecycle ---------------------------------------------------------------------------------

    async def start_all(
        self, runner: Runner, names: list[str], network: str = "", check: bool = True
    ) -> None:
        await self.call(runner, {"action": "power", "verb": "start", "names": names}, check=check)

    async def stop(
        self,
        runner: Runner,
        names: list[str],
        *,
        grace: int | None = None,
        timeout: int = 300,
        check: bool = False,
    ) -> None:
        await self.call(
            runner,
            {
                "action": "power",
                "verb": "stop",
                "names": names,
                "grace": 30 if grace is None else grace,
            },
            timeout=timeout,
            check=check,
        )

    async def stop_together(
        self, runner: Runner, names: list[str], *, grace: int, timeout: int
    ) -> set[str] | None:
        """Stop `names`, in that order, in one call; which of them are off. None where the
        answer does not say (a failed call, an older node): the caller looks itself."""
        found = await self.call(
            runner,
            {"action": "power", "verb": "stop", "names": names, "grace": grace},
            timeout=timeout,
            check=False,
        )
        return set(found["down"]) if "down" in found else None

    async def restart(
        self, runner: Runner, names: list[str], network: str = "", *, check: bool = True
    ) -> Result:
        argv = ["lxc-guest", "restart", *names]
        try:
            await self.call(
                runner, {"action": "power", "verb": "restart", "names": names}, timeout=600
            )
        except LxcError as exc:
            if check:
                raise
            for name in names:
                if not await self.exists(runner, name):
                    return Result(argv, 1, "", str(exc))  # gone: the caller makes it again
            # There, and it does not start: making it again would not mend that.
            raise LxcError(
                tr(
                    "Does not start: {names}. {reason}",
                    names=", ".join(names),
                    reason=said(exc, 300),
                )
            ) from exc
        return Result(argv, 0, "", "")

    async def set_restart_policy(self, runner: Runner, name: str, policy: str) -> int:
        verb = "noboot" if policy == "no" else "onboot"
        found = await self.call(
            runner, {"action": "power", "verb": verb, "names": [name]}, check=False
        )
        return 0 if found else 1

    async def discard(
        self,
        runner: Runner,
        names: list[str],
        *,
        force: bool = False,
        timeout: float | None = None,
    ) -> None:
        """Take these containers away; their data volumes stay in a stopped guest."""
        await self.call(
            runner,
            {"action": "destroy", "names": names, "purge": False},
            timeout=timeout or 300,
            check=False,
        )

    # --- checks --------------------------------------------------------------------------------------

    async def probe_tcp(
        self,
        runner: Runner,
        network: str,
        service: str,
        port: int,
        max_time: int = 5,
        *,
        image: str = "",
        write_out: str | None = None,
    ) -> Result:
        """Open a port of a container from the server (its firewall lets the server in)."""
        name = f"{workload_of_network(network)}-{service}"
        found = await self.call(
            runner,
            {"action": "probe_tcp", "names": [name], "port": port, "timeout": max_time},
            check=False,
        )
        return Result(["probe_tcp", name, str(port)], 0 if found.get("open") else 7, "", "")

    async def probe_http(
        self, runner: Runner, network: str, url: str, max_time: int = 10, *, image: str = ""
    ) -> Result:
        parts = urlsplit(url)
        name = f"{workload_of_network(network)}-{parts.hostname}"
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        found = await self.call(
            runner,
            {
                "action": "probe_http",
                "names": [name],
                "port": parts.port or 80,
                "path": path,
                "timeout": max_time,
            },
            check=False,
        )
        status = int(found.get("status") or 0)
        return Result(
            ["probe_http", url], 0 if status else 7, f"{found.get('body', '')}\n{status}", ""
        )

    async def probe_https(
        self, runner: Runner, network: str, url: str, service: str, ca_pem: str, max_time: int = 10
    ) -> Result:
        raise Unsupported("the server's helper asks containers over plain HTTP only")

    async def fetch_probe(self, runner: Runner) -> None:
        return None  # checks run from the server itself

    async def run_check(self, runner: Runner, name: str, *, timeout: float) -> Result:
        found = await self.call(
            runner,
            {"action": "exec", "mode": "check", "names": [name], "timeout": timeout},
            timeout=timeout + 30,
            check=False,
        )
        if not found:
            return Result(["check", name], 1, "", "the check could not run")
        return Result(["check", name], int(found["code"]), found["stdout"], found["stderr"])

    async def last_check(self, runner: Runner, name: str) -> tuple[int | None, str]:
        found = await self._state(runner, names=[name])
        last = (found[0].get("last_check") if found else None) or {}
        return (int(last["code"]) if "code" in last else None), str(last.get("output") or "")

    async def check_interval(self, runner: Runner, name: str) -> str | None:
        found = await self._state(runner, names=[name])
        if not found:
            return None
        return "0s" if found[0].get("check") else ""

    # --- commands inside a container (one-off, checks, dumps) ----------------------------------------

    async def run_one_off(
        self,
        runner: Runner,
        name: str,
        argv: list[str],
        *,
        stdin: bytes | None = None,
        mode: str = "oneoff",
        timeout: float = 60,
        env: dict[str, str] | None = None,
    ) -> Result:
        """One command in a running container, as the user of its image. Only programs the
        adapter named, never a shell; the host agent checks it and writes it to its audit log.
        A command of a panel (`mode="panel"`) that runs out of time raises TimeoutError."""
        found = await self.call(
            runner,
            {
                "action": "exec",
                "mode": mode,
                "names": [name],
                "argv": argv,
                "stdin": base64.b64encode(stdin).decode() if stdin else "",
                "timeout": timeout,
                **({"env": env} if env else {}),
            },
            timeout=timeout + 30,
        )
        if found.get("timed_out"):
            raise TimeoutError("the command did not finish in time")
        return Result(argv, int(found["code"]), found["stdout"], found["stderr"])

    def console_argv(self, name: str, command: str | None) -> list[str]:
        """Asked on the server itself, by its root agent (`opstend.console`)."""
        from opstend.proxmox import lxc_console

        if argv := lxc_console.argv(name, command):
            return argv
        raise lxc_guest.Refused(f"{name}: there is no container of OpsTend of this name")

    # --- backups of a container ------------------------------------------------------------------------

    async def backup(self, runner: Runner, name: str, folder: str) -> str:
        found = await self.call(
            runner, {"action": "backup", "names": [name], "destination": folder}, timeout=3700
        )
        return str(found["file"])

    async def restore(
        self, runner: Runner, name: str, archive: str, new_name: str
    ) -> dict[str, Any]:
        return await self.call(
            runner,
            {"action": "restore", "names": [name], "destination": archive, "new_name": new_name},
            timeout=3700,
        )

    # --- secrets ------------------------------------------------------------------------------------------

    async def secret_exists(self, runner: Runner, name: str) -> bool:
        return any(
            f"{SYSTEM}{u['workload']}-{var.lower()}" == name
            for u in await self._state(runner)
            for var in u.get("secret_env", [])
        )

    async def discard_secret(self, runner: Runner, name: str) -> None:
        return None  # a container's secrets go with it, and are written anew at each deploy


def backend(context: dict[str, Any]) -> ProxmoxLxcBackend:
    """The backend for the runtime registry. From the context it takes `proxmox`: a
    function that gives the Proxmox API clients (for the firewall of the containers)."""
    return ProxmoxLxcBackend(context.get("proxmox"))
