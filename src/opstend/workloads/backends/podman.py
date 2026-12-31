"""Podman as the backend of applications: every container argument list the controller
runs for an application lives here (or in `plan`, which builds the create and remove
plans). The host's agent runs them; nothing here needs more than the agent allows.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from opstend.adapters.runner import CommandError, Result
from opstend.core import inflight
from opstend.i18n import tr
from opstend.workloads import ingress
from opstend.workloads import plan as podman_plans
from opstend.workloads.backends import Can, Kind, Recovered, Traits, UnitState
from opstend.workloads.backends.podman_restart import COLUMN

if TYPE_CHECKING:
    from opstend.adapters.runner import Result, Runner
    from opstend.core.models import Host, HostDevice
    from opstend.core.store import Store
    from opstend.deploy.spec import ServiceSpec
    from opstend.secrets import Vault
    from opstend.workloads.models import Workload
    from opstend.workloads.plan import Command

# The image that checks an application's ports from inside its network.
PROBE_IMAGE = "docker.io/curlimages/curl:8.16.0"

# One look at every unit: name, running, status, restarts, networks, health check interval,
# start, and how it ended.
STATES = (
    "{{.Name}}\t{{.State.Running}}\t{{.State.Status}}\t{{.RestartCount}}"
    "\t{{json .NetworkSettings.Networks}}"
    "\t{{if .Config.Healthcheck}}{{.Config.Healthcheck.Interval}}{{end}}"
    "\t{{.State.StartedAt}}"
    "\t{{.State.ExitCode}}\t{{.State.OOMKilled}}"
    "\t" + COLUMN  # the agent says here what it started again
)
ENDED = ("exited", "stopped", "dead")  # what Podman calls a container that ran and ended
INTERACTIVE = "command -v bash >/dev/null 2>&1 && exec bash -l || exec sh -l"
log = logging.getLogger("opstend.podman")
PROXY_PATIENCE = 60  # looks, a second apart, until a started outbound proxy answers


# What an application gets to end, wherever its data stays.
GRACE_S = 30
HELD_S = 4  # for what the containers hold themselves; without it, stats alone counts


def is_podman(argv: list[str]) -> bool:
    """Whether a plan's command is Podman's: what it says when it fails is its log."""
    return argv[:1] == ["podman"]


def is_network_removal(argv: list[str]) -> bool:
    return argv[:3] == ["podman", "network", "rm"]


def made(argv: list[str]) -> str:
    """The container a plan's command creates or runs, or nothing."""
    return argv[argv.index("--name") + 1] if is_podman(argv) and "--name" in argv else ""


def started(argv: list[str]) -> str:
    """The container a plan's command starts, or nothing."""
    if argv[:2] == ["podman", "start"]:
        return argv[-1]
    return made(argv) if "run" in argv[:4] else ""


def is_pull(argv: list[str]) -> bool:
    """Whether a plan's command downloads an image."""
    return argv[:2] == ["podman", "pull"]


async def image_exists(runner: Runner, image: str) -> bool:
    found = await runner.run(["podman", "image", "exists", image], check=False, timeout=60)
    return found.code == 0


async def pinned_here(runner: Runner, image: str) -> bool:
    """Whether the image is named by its digest and that digest is here under that
    repository: the same bytes, so no registry has to be asked."""
    return "@sha256:" in image and await image_exists(runner, image)


async def pull_once(runner: Runner, image: str) -> Result:
    """One attempt to download an image; the caller reads how it went."""
    with inflight.stoppable():
        return await runner.run(["podman", "pull", "--quiet", image], check=False, timeout=600)


async def storage_free(runner: Runner) -> int | None:
    """Bytes free where images are kept; None where Podman does not say."""
    shown = "{{.Store.GraphRootAllocated}} {{.Store.GraphRootUsed}}"
    found = await runner.run(["podman", "info", "--format", shown], check=False, timeout=60)
    try:
        allocated, used = (int(x) for x in found.stdout.split())
    except (AttributeError, ValueError):
        return None
    return allocated - used if found.code == 0 else None


async def remove_image(runner: Runner, image: str) -> None:
    await runner.run(["podman", "image", "rm", image], check=False, timeout=300)


def networks_command(name: str) -> list[str]:
    """Read one container's networks, as JSON."""
    return ["podman", "inspect", "--format", "{{json .NetworkSettings.Networks}}", name]


def gateways_command(network: str) -> list[str]:
    """Read the host's own addresses on one network."""
    shown = "{{range .Subnets}}{{.Gateway}} {{end}}"
    return ["podman", "network", "inspect", "--format", shown, network]


def _recovered(said: str) -> Recovered | None:
    """The agent's column; None where nothing was, or an earlier agent left it as asked."""
    values = said.strip().split(",")
    if len(values) != 4 or not all(v.isdigit() for v in values):
        return None
    times, exit_code, at, looping = map(int, values)
    return Recovered(times, exit_code, at, bool(looping))


def parse_states(text: str) -> dict[str, UnitState]:
    """The lines of `podman inspect --format STATES`; lines it cannot read are left out
    (a missing container gives none, the others still do)."""
    out: dict[str, UnitState] = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) not in (5, 6, 7, 9, 10):
            continue
        try:
            networks = json.loads(parts[4]) or {}
        except ValueError:
            networks = {}
        restarts = parts[3].strip()
        ended = parts[7:9] if parts[2].strip() in ENDED else []
        out[parts[0].lstrip("/")] = UnitState(
            running=parts[1] == "true",
            status=parts[2].strip(),
            restarts=int(restarts) if restarts.isdigit() else 0,
            addresses={name: str((n or {}).get("IPAddress") or "") for name, n in networks.items()},
            health_every=parts[5].strip() if len(parts) > 5 else "",
            started=parts[6].strip() if len(parts) > 6 else "",
            exit_code=int(ended[0]) if ended else None,
            out_of_memory=ended[1].strip() == "true" if ended else None,
            recovered=_recovered(parts[9]) if len(parts) > 9 else None,
        )
    return out


def no_gateway() -> str:
    return tr(
        "A gateway is only used with a fixed address of a virtual machine on Proxmox VE. "
        "Leave the gateway empty."
    )


class PodmanBackend:
    """Applications as rootful Podman containers on a Linux host."""

    name: str = "podman"
    kind: Kind = Kind.CONTAINER
    traits: Traits = Traits(
        shares_host_ports=True,
        volumes_on_host=True,
        held_at_boot=True,
        restarts_crashed=True,
        on_any_host=True,
    )

    def why_not(self, what: Can, name: str) -> str:
        if what == Can.OWN_GATEWAY:
            return no_gateway()
        return ""

    def behind_forwarder(self, w: Workload) -> str:
        """Why `w` does not see who asks although Podman could show it, "" when it does."""
        if all(port.proxy_protocol for _, port in ingress.ports(w)):
            return ""
        return tr(
            "{name} has no internet access, so a forwarder stands in front of its ports and "
            "it does not see the address a request comes from. Where it has to see it, give "
            "it internet access under its network rules.",
            name=w.name,
        )

    def unavailable(self, w: Workload, host: Host | dict[str, Any], store: Store) -> str:
        """Podman runs wherever the host does: `plan.candidates` says what the host lacks."""
        return ""

    # --- create, remove ------------------------------------------------------------

    def makes(self, w: Workload, host: str) -> list[str]:
        return []

    def isolation_notes(self, w: Workload) -> list[str]:
        return []

    async def fetch_ahead(self, runner: Runner, w: Workload) -> None:
        """What the create plan of `w` downloads, and what `podman run` would fetch for its
        proxy and its forwarders; a VM's backend does it in the guest."""
        from opstend.workloads import manager

        wanted = [
            image
            for s in podman_plans.startup_order(w.services)
            if not s.image_id and (image := podman_plans.image_of(w, s))
            if not await pinned_here(runner, image)
        ]
        beside = [podman_plans.EGRESS_PROXY_IMAGE] if w.through_proxy() else []
        beside += [ingress.IMAGE] if ingress.ports(w) else []
        wanted += [image for image in beside if not await image_exists(runner, image)]
        await manager.fetch_images(runner, dict.fromkeys(wanted))

    def host_steps(self, host: Host | None) -> list[Command]:
        """What `host` needs changed before an application can be set up on it; shown
        in the preview and run before the create plan."""
        return podman_plans.widen_steps(host)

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
        return podman_plans.podman_plan(w, bind, devices, peers, start, restart, dns)

    def removal_plan(self, w: Workload, purge_data: bool = False) -> list[Command]:
        return podman_plans.removal_plan(w, purge_data)

    async def execute(
        self,
        plan: list[Command],
        runner: Runner,
        vault: Vault,
        log: Callable[[str], Awaitable[None] | None] | None = None,
        *,
        host_name: str = "",
    ) -> list[list[str]]:
        from opstend.workloads import manager

        return await manager.execute(plan, runner, vault, log, host_name=host_name)

    async def remove(self, w: Workload, runner: Runner, purge: bool) -> list[str]:
        from opstend.workloads import manager

        return await manager.remove(w, runner, purge)

    def units(self, w: Workload) -> list[str]:
        return podman_plans.container_names(w)

    async def stop_time(self, runner: Runner, names: list[str]) -> int:
        """The longest stop time any of these containers asks for, within 30 s and 10 min."""
        argv = ["podman", "inspect", "--format", "{{.Config.StopTimeout}}", *names]
        result = await runner.run(argv, timeout=30, check=False)
        asked = [int(line) for line in result.stdout.split() if line.isdigit()]
        return max(GRACE_S, min(max(asked, default=0), 600))

    def one_off_args(
        self, w: Workload, found: ServiceSpec, command: list[str], name: str, **kw: Any
    ) -> list[str]:
        return podman_plans.one_off_args(w, found, command, name, **kw)

    # --- state ---------------------------------------------------------------------

    async def states(
        self, runner: Runner, names: list[str], *, timeout: float = 30, strict: bool = False
    ) -> dict[str, UnitState]:
        """The units of these names that exist. Podman fails (125) when one is missing and
        still reports the others. Any other failure, such as the agent's timeout (124),
        means Podman could not say: with `strict` that raises `Unknown`."""
        result = await runner.run(
            ["podman", "inspect", "--format", STATES, *names], check=False, timeout=timeout
        )
        if strict and result.code not in (0, 125):
            from opstend.workloads.backends import Unknown

            raise Unknown(result.stderr.strip()[:200] or str(result.code))
        return parse_states(result.stdout)

    async def exists(self, runner: Runner, name: str) -> bool:
        found = await runner.run(["podman", "container", "exists", name], check=False, timeout=60)
        return found.code == 0

    async def listed(self, runner: Runner, workload_id: str) -> list[str] | None:
        """Every container labelled as the application's; None when Podman could not say."""
        found = await runner.run(
            [
                "podman",
                "ps",
                "--all",
                "--format",
                "{{.Names}}",
                "--filter",
                f"label=opstend.workload={workload_id}",
            ],
            check=False,
            timeout=60,
        )
        if found.code != 0:
            return None
        return found.stdout.split()

    async def log_tail(self, runner: Runner, name: str, lines: int = 60) -> str:
        """The last lines of a unit's log, what it printed and its errors."""
        logs = await runner.run(
            ["podman", "logs", "--tail", str(lines), name], check=False, timeout=30
        )
        return f"{logs.stdout}\n{logs.stderr}"

    async def id_map(self, runner: Runner, name: str) -> list[str]:
        """The user ID mapping of a container (its `UidMap`), checked."""
        from opstend.workloads.transfer import parse_idmap

        result = await runner.run(
            ["podman", "inspect", "--format", "{{json .HostConfig.IDMappings}}", name]
        )
        data = json.loads(result.stdout or "null") or {}
        entries = [str(x) for x in data.get("UidMap") or []]
        parse_idmap(entries)  # validate
        return entries

    async def image_digest(self, runner: Runner, name: str) -> str:
        """The digest of the image a container runs, "" when unknown."""
        result = await runner.run(
            ["podman", "inspect", "--format", "{{.ImageDigest}}", name], check=False, timeout=60
        )
        return result.stdout.strip() if result.code == 0 else ""

    async def local_digests(self, runner: Runner, image: str) -> list[str]:
        """Every digest the host knows the image by."""
        result = await runner.run(
            [
                "podman",
                "image",
                "inspect",
                "--format",
                "{{range .RepoDigests}}{{println .}}{{end}}",
                image,
            ],
            check=False,
            timeout=60,
        )
        return [line.rpartition("@")[2] for line in result.stdout.split() if "@sha256:" in line]

    def volume_ref(self, w: Workload, volume: str, owner: str) -> str:
        return volume

    async def volume_exists(self, runner: Runner, name: str) -> bool:
        argv = ["podman", "volume", "exists", name]
        found = await runner.run(argv, check=False)
        if found.code not in (0, 1):  # 1 says "no"; anything else is Podman failing
            raise CommandError(argv, found.code, found.stderr)
        return found.code == 0

    async def volume_application(self, runner: Runner, name: str) -> str:
        """The application a volume says it belongs to; "" when it says none."""
        show = '{{index .Labels "opstend.workload"}}'
        found = await runner.run(
            ["podman", "volume", "inspect", name, "--format", show], check=False
        )
        return found.stdout.strip() if found.code == 0 else ""

    # --- lifecycle -----------------------------------------------------------------

    async def start_all(
        self, runner: Runner, names: list[str], network: str = "", check: bool = True
    ) -> None:
        """Start an application's containers in order. Its outbound proxy comes first, and
        the others only once it answers (or after `PROXY_PATIENCE` looks): software that
        downloads at its start would otherwise find no way out yet and stop.
        """
        proxy = [n for n in names if n.endswith("-egress")]
        await self.settle(runner, [n for n in names if n not in proxy], check=check)
        for name in proxy:
            await runner.run(["podman", "start", name], check=check, timeout=300)
        if proxy and network:
            await self._proxy_answers(runner, network)
        for name in names:
            if name not in proxy:
                await runner.run(["podman", "start", name], check=check, timeout=300)

    async def _proxy_answers(self, runner: Runner, network: str) -> None:
        for _ in range(PROXY_PATIENCE):
            found = await self.probe_tcp(runner, network, "egress", 3128)
            if found.code in (0, 28, 49):  # connected; the telnet scheme ends with a timeout
                return
            await asyncio.sleep(1)

    async def stop(
        self,
        runner: Runner,
        names: list[str],
        *,
        grace: int | None = None,
        timeout: int = 300,
        check: bool = False,
    ) -> None:
        """Stop these units, each kind with one command, `grace` seconds each before they are
        killed (`GRACE_S` without); see `_by_kind`."""
        for some, most in await self._by_kind(runner, names, GRACE_S if grace is None else grace):
            argv = ["podman", "stop", "--time", str(most), *some]
            await runner.run(argv, check=check, timeout=timeout)

    async def _by_kind(
        self, runner: Runner, names: list[str], grace: int
    ) -> list[tuple[list[str], int]]:
        """These units in the order they stop, and the seconds each kind gets to end: the
        forwarders at most `ingress.STOP_S`; then the application; then its outbound proxy,
        which is killed at once. That one keeps no data, and the first process of its image
        is a script that does not pass the signal on: it never ends by itself."""
        ways = [n for n in names if ingress.is_forwarder(n)]
        proxy = [n for n in names if n.endswith("-egress") and await self._is_proxy(runner, n)]
        rest = [n for n in names if n not in ways and n not in proxy]
        kinds = ((ways, min(ingress.STOP_S, grace)), (rest, grace), (proxy, 0))
        return [(some, most) for some, most in kinds if some]

    async def _is_proxy(self, runner: Runner, name: str) -> bool:
        """An adapter may call a service of its own `egress`: that one says so."""
        show = 'service={{index .Config.Labels "opstend.service"}}'
        found = await runner.run(
            ["podman", "inspect", "--format", show, name], check=False, timeout=30
        )
        return found.code == 0 and found.stdout.strip() in ("service=", "service=<no value>")

    async def restart(
        self, runner: Runner, names: list[str], network: str = "", *, check: bool = True
    ) -> Result:
        await self.settle(runner, names, check=check)
        done = Result(["podman", "restart"], 0, "", "")
        # The way out first, for the application asks for it when it starts; the forwarders
        # last, for what they pass on ends with the application behind them.
        for some, most in reversed(await self._by_kind(runner, names, GRACE_S)):
            argv = ["podman", "restart", "--time", str(most), *some]
            done = await runner.run(argv, check=check, timeout=300)
            if done.code != 0:
                break  # the caller makes it all again
            if network and most == 0:
                await self._proxy_answers(runner, network)
        return done

    async def settle(self, runner: Runner, names: list[str], *, check: bool = True) -> None:
        """Before containers start: data a plan closed for one of them and did not give
        to it yet (the agent died or the host rebooted between `prepare` and `follow`)
        is given to it now (`volume_owner.settle`); otherwise the start would find its
        data closed. Volumes that wait for nothing are not touched. An agent of an
        earlier version does not know the command: it closed nothing either."""
        from opstend.workloads import volume_owner

        for name in names:
            try:
                res = await runner.run(
                    [podman_plans.OPSTEND, "volume-owner"],
                    check=False,
                    input_data=podman_plans.volume_owner_request("settle", name, []).encode(),
                    timeout=900,
                )
            except PermissionError:
                return
            if res.code == volume_owner.REFUSED and check:
                raise RuntimeError(volume_owner.explain(res.stderr, name))

    async def set_restart_policy(self, runner: Runner, name: str, policy: str) -> int:
        """Change a container's restart policy in place (Podman 5.1 and later); its exit
        code. An agent that does not allow it raises `PermissionError`."""
        changed = await runner.run(
            ["podman", "update", f"--restart={policy}", name], check=False, timeout=60
        )
        return changed.code

    async def discard(
        self,
        runner: Runner,
        names: list[str],
        *,
        force: bool = False,
        timeout: float | None = None,
    ) -> None:
        """Remove these containers; `force` also running ones, and none is no error."""
        flags = ["-f", "--ignore"] if force else []
        argv = ["podman", "rm", *flags, *names]
        if timeout is None:
            await runner.run(argv, check=False)
        else:
            await runner.run(argv, check=False, timeout=timeout)

    # --- checks --------------------------------------------------------------------

    async def probe_tcp(
        self,
        runner: Runner,
        network: str,
        service: str,
        port: int,
        max_time: int = 5,
        *,
        image: str = PROBE_IMAGE,
        write_out: str | None = None,
    ) -> Result:
        """Open a port from inside the application's network (curl's telnet scheme ends
        with a timeout once connected: exit codes 0, 28 and 49 mean it opened)."""
        shown = ["-w", write_out] if write_out is not None else []
        return await runner.run(
            ["podman", "run", "--rm", "--network", network, "--cap-drop=ALL",
             "--security-opt=no-new-privileges", "--userns=auto", image,
             "-sS", "--max-time", str(max_time), "-o", "/dev/null", *shown,
             f"telnet://{service}:{port}"],
            check=False,
            timeout=60,
        )  # fmt: skip

    async def probe_http(
        self,
        runner: Runner,
        network: str,
        url: str,
        max_time: int = 10,
        *,
        image: str = PROBE_IMAGE,
    ) -> Result:
        """Ask an HTTP address from inside the application's network; the body, then
        the status code on the last line."""
        return await runner.run(
            ["podman", "run", "--rm", "--network", network, "--cap-drop=ALL",
             "--security-opt=no-new-privileges", "--userns=auto", image,
             "-sS", "--max-time", str(max_time), "-w", "\n%{http_code}", url],
            check=False,
            timeout=60,
        )  # fmt: skip

    async def probe_https(
        self, runner: Runner, network: str, url: str, service: str, ca_pem: str, max_time: int = 10
    ) -> Result:
        """Ask an HTTPS address as `probe_http` does. The certificate must be valid for
        the name in `url` and come from `ca_pem`; the connection goes to `service`."""
        return await runner.run(
            ["podman", "run", "--rm", "--interactive", "--network", network, "--cap-drop=ALL",
             "--security-opt=no-new-privileges", "--userns=auto", PROBE_IMAGE,
             "-q", "-sS", "--globoff", "--noproxy", "*", "--proto", "=https",
             "--cacert", "/dev/stdin", "--connect-to", f"::{service}:{urlsplit(url).port or 443}",
             "--max-time", str(max_time), "-w", "\n%{http_code}", url],
            check=False,
            input_data=ca_pem.encode(),
            timeout=60,
        )  # fmt: skip

    async def fetch_probe(self, runner: Runner) -> None:
        """Download the check image ahead, so that checks do not wait for it later."""
        with inflight.stoppable():
            await runner.run(["podman", "pull", "--quiet", PROBE_IMAGE], check=False, timeout=600)

    async def replace_egress_proxy(self, runner: Runner, w: Workload, vault: Vault) -> None:
        """Replace only the outbound proxy, keeping the application units and volumes."""
        name = f"{w.id}-egress"
        out = f"{w.network_name}-out"
        plan = podman_plans.egress_proxy_plan(w)
        # `--replace` would wait for the one there is, which never ends by itself (`_by_kind`).
        at = next(i for i, c in enumerate(plan) if c.argv[1] == "run")
        stop = podman_plans.Command(["podman", "stop", "--time", "0", name], "", check=False)
        plan.insert(at, stop)
        plan.append(podman_plans.Command(
            ["podman", "network", "connect", out, name],
            tr("Let only the proxy reach the internet"),
        ))  # fmt: skip
        await self.execute(plan, runner, vault)
        for _ in range(5):
            probe = await self.probe_tcp(
                runner, w.network_name, "egress", 3128, max_time=1, write_out="%{remote_ip}"
            )
            if probe.code in (0, 28, 49) and probe.stdout.strip():
                return
        raise RuntimeError(tr("The outbound proxy did not answer."))

    async def probe_https_egress(
        self, runner: Runner, network: str, host: str, *, proxy: bool
    ) -> dict[str, int | None]:
        """Check TLS and the HTTP status from the app's network with a fixed, local
        probe image. No application files or credentials are mounted or read.
        """
        route = ["--proxy", "http://egress:3128", "--noproxy", ""] if proxy else ["--noproxy", "*"]
        result = await runner.run(
            [
                "podman", "run", "--rm", "--pull=never", "--network", network,
                "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--userns=auto", "--read-only", PROBE_IMAGE, "-q", "-sS", "--head", "--max-time", "6",
                "--proto", "=https", *route, "--output", "/dev/null",
                "--write-out", "%{http_code} %{http_connect}", f"https://{host}/",
            ],
            check=False,
            timeout=15,
        )  # fmt: skip
        codes = result.stdout.split()
        http, tunnel = (
            (int(s) for s in codes)
            if len(codes) == 2 and all(len(s) == 3 and s.isascii() and s.isdecimal() for s in codes)
            else (0, 0)
        )
        return {
            "exit_code": result.code,
            "http_status": http or None,
            "proxy_status": tunnel or None,
        }

    async def published_ports(self, runner: Runner, workload: str) -> set[tuple[str, int, str]]:
        """(address, port, protocol) the application's containers publish on the host,
        found by their label; empty when that cannot be read, so nothing is taken as its own.
        """
        listed = await runner.run(
            ["podman", "ps", "--filter", f"label=opstend.workload={workload}", "--format", "json"],
            check=False,
            timeout=30,
        )
        try:
            # Consecutive ports are one entry: the first and how many ("range").
            return {
                (port["host_ip"] or "0.0.0.0", port["host_port"] + n, port["protocol"])  # noqa: S104
                for container in json.loads(listed.stdout or "[]")
                for port in container.get("Ports") or []
                for n in range(port.get("range") or 1)
            }
        except (ValueError, KeyError, TypeError, AttributeError):
            return set()

    async def run_check(self, runner: Runner, name: str, *, timeout: float) -> Result:
        """Run a container's health check now (its command check)."""
        return await runner.run(
            ["podman", "healthcheck", "run", name], check=False, timeout=timeout
        )

    async def last_check(self, runner: Runner, name: str) -> tuple[int | None, str]:
        """Exit code and output of the newest run of a container's health check."""
        found = await runner.run(
            ["podman", "inspect", "--format", "{{json .State.Health}}", name],
            check=False,
            timeout=30,
        )
        try:
            log = (json.loads(found.stdout or "null") or {}).get("Log") or []
            last = log[-1]
            return int(last.get("ExitCode")), str(last.get("Output") or "")
        except (ValueError, TypeError, AttributeError, IndexError):
            return None, ""

    async def check_interval(self, runner: Runner, name: str) -> str | None:
        """How often a container's health check runs ("0s": never); None when it is gone."""
        found = await runner.run(
            ["podman", "container", "inspect", "--format",
             "{{.Config.Healthcheck.Interval}}", name],
            check=False,
            timeout=30,
        )  # fmt: skip
        return None if found.code else found.stdout.strip()

    # --- consoles ------------------------------------------------------------------

    def console_argv(self, name: str, command: str | None) -> list[str]:
        """A console in a container (None: an interactive login shell), or one command."""
        if command is None:
            return ["podman", "exec", "-it", "--env", "TERM=xterm-256color", name,
                    "sh", "-c", INTERACTIVE]  # fmt: skip
        return ["podman", "exec", name, "sh", "-c", command]

    # --- secrets -------------------------------------------------------------------

    async def secret_exists(self, runner: Runner, name: str) -> bool:
        # Not `secret exists`: Podman 4.3 (Debian 12) does not know it.
        found = await runner.run(
            ["podman", "secret", "inspect", "--format", "{{.ID}}", name], check=False
        )
        return found.code == 0

    async def discard_secret(self, runner: Runner, name: str) -> None:
        await runner.run(["podman", "secret", "rm", name], check=False)

    # --- memory --------------------------------------------------------------------

    async def memory_used(self, runner: Runner, w: Workload) -> dict[str, int]:
        """What each service's container holds just now, in MB, a MB begun counting as one:
        the larger of what `podman stats` counts and of its own and shared memory, which
        stats leaves out. A service neither says, or says 0 of, is left out: that is no
        reading, not nothing used."""
        names = {f"{w.id}-{s.name}": s.name for s in w.services}
        show = "{{.Name}}\t{{.MemUsage}}"
        seen = await runner.run(
            ["podman", "stats", "--no-stream", "--format", show, *names], check=False, timeout=5
        )
        units = {"B": 1, "kB": 1000, "MB": 1000**2, "GB": 1000**3,
                 "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}  # fmt: skip
        out = {}
        for line in seen.stdout.splitlines():
            name, _, said = line.partition("\t")
            found = re.match(r"\s*([\d.]+)\s*([A-Za-z]+)", said)
            if name in names and found and found[2] in units and float(found[1]):
                out[names[name]] = math.ceil(float(found[1]) * units[found[2]] / 1024**2)
        for name, mb in (await self._held_itself(runner)).items():
            if name in names:
                out[names[name]] = max(out.get(names[name], 0), mb)
        return out

    async def _held_itself(self, runner: Runner) -> dict[str, int]:
        """Own and shared memory of each container of the host in MB, from OpsTend's own
        command; {} where it cannot say: an older agent, a host without it, too slow."""
        try:
            said = await asyncio.wait_for(
                runner.run([podman_plans.OPSTEND, "memory-facts"], check=False, timeout=HELD_S),
                HELD_S,
            )
            found = json.loads(said.stdout) if said.code == 0 else None
            if not found or found.get("format") != 1:
                return {}
            return {
                str(g["name"]): int(g["own_mb"])
                for g in found["groups"]
                if g["kind"] == "container" and g.get("own_mb")
            }
        except Exception as exc:  # what stats counts still stands
            log.info("could not read what the containers hold themselves: %s", exc)
            return {}


PODMAN = PodmanBackend()


def backend(context: dict[str, Any]) -> PodmanBackend:
    """The backend for the runtime registry; it needs nothing from the context."""
    return PODMAN
