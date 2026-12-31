"""A stand-in for Podman on a host: it keeps containers, volumes, networks and secrets, and
answers the commands OpsTend's plans and backends run. It knows one program, the
application of the contract tests, and the forwarder of its port.

What it says is worth as much as real Podman saying the same: CI runs the same cases
against Podman itself (`contract_real.PodmanHere`). A command it does not know fails.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import contract_application as app

from opstend.adapters.runner import Result, Runner
from opstend.workloads import ingress, manager, plan
from opstend.workloads.backends import podman

DIGEST = "sha256:" + "d" * 64


@dataclass
class Container:
    name: str
    image: str
    options: dict[str, list[str]]
    args: list[str]
    running: bool = False
    checked: tuple[int, str] | None = None
    log: list[str] = field(default_factory=list)

    @property
    def workload(self) -> str:
        found = [v for v in self.options["label"] if v.startswith("opstend.workload=")]
        return found[0].partition("=")[2] if found else ""

    @property
    def networks(self) -> list[str]:
        return [n.partition(":")[0] for n in self.options["network"]]

    @property
    def volumes(self) -> list[str]:
        return [v.partition(":")[0] for v in self.options["volume"]]


VALUED = ("name", "label", "network", "volume", "secret", "env", "publish", "log-opt",
          "health-cmd", "volumes-from")  # fmt: skip


def parse(args: list[str]) -> Container:
    """The options, the image and what follows it, of `podman run`."""
    options: dict[str, list[str]] = {name: [] for name in VALUED}
    rest = iter(args)
    for arg in rest:
        if not arg.startswith("-"):
            return Container((options["name"] or [""])[-1], arg, options, list(rest))
        name, _, value = arg.lstrip("-").partition("=")
        if name in VALUED:
            options[name].append(value or next(rest))
        else:
            options.setdefault(name, []).append(value)
    raise AssertionError(f"no image in {args}")


class PodmanHost(Runner):
    def __init__(self) -> None:
        super().__init__()
        self.containers: dict[str, Container] = {}
        self.volumes: dict[str, dict[str, Any]] = {}
        self.networks: set[str] = set()
        self.secrets: dict[str, str] = {}

    async def run(  # type: ignore[override]
        self, argv: list[str], *, input_data: bytes | None = None, check: bool = True, **_: Any
    ) -> Result:
        if argv[0] == plan.OPSTEND:
            assert argv[1] in ("prepare-containers", "isolate", "volume-owner"), argv
            return Result(argv, 0, "", "")
        assert argv[0] == "podman", argv
        code, out, err = self.podman(argv[1:], (input_data or b"").decode())
        assert not (check and code), (argv, err)
        return Result(argv, code, out, err)

    # --- the program -------------------------------------------------------------------

    def start(self, c: Container) -> None:
        if c.running:
            return
        for secret in c.options["secret"]:
            assert secret.partition(",")[0] in self.secrets, "it does not start without its secret"
        c.running = True
        if c.name == app.UNIT:
            c.log += [app.STARTED, f"argument: {c.args[-1]}"]
            self.volumes[c.volumes[0]]["starts"] += 1

    def page(self, path: str) -> str:
        """What the running application answers."""
        c = self.containers[app.UNIT]
        if path == "/secret":
            return self.secrets[c.options["secret"][0].partition(",")[0]]
        return "start\n" * int(self.volumes[c.volumes[0]]["starts"])

    def answers(self, network: str, service: str, port: int) -> bool:
        c = self.containers.get(f"{app.ID}-{service}")
        return bool(c and c.running and network in c.networks and port == app.PORT)

    def outside(self, path: str) -> str | None:
        """From another computer: through the forwarder of the published port."""
        door = self.containers.get(ingress.container_name(app.ID, app.PORT))
        if not (door and door.running and door.options["publish"]):
            return None
        return self.page(path) if self.answers(door.networks[-1], app.SERVICE, app.PORT) else None

    # --- the commands ------------------------------------------------------------------

    def podman(self, a: list[str], stdin: str) -> tuple[int, str, str]:
        what, verb = a[0], a[1] if len(a) > 1 else ""
        if what in ("network", "volume", "secret"):
            return self.thing(what, verb, a[2:], stdin)
        if what == "image":
            assert verb == "exists", (what, verb)
            return 1, "", ""  # it keeps no image, so each one is downloaded
        if what == "container":
            if verb == "exists":
                return (0 if a[2] in self.containers else 1), "", ""
            return self.inspect(a[2:])
        if what == "healthcheck":
            c = self.containers[a[2]]
            c.checked = (0, "") if c.running else (125, "not running")
            return c.checked[0], "", c.checked[1]
        handler = {"run": self.run_, "create": self.create, "inspect": self.inspect, "ps": self.ps, "rm": self.rm,
                   "start": self.power, "stop": self.power, "restart": self.power}  # fmt: skip
        if what == "pull":
            return 0, DIGEST, ""
        if what == "logs":
            return 0, "\n".join(self.containers[a[-1]].log), ""
        if what == "stats":
            shown = [f"{n}\t12.5MB / 512MB" for n in a if n in self.containers]
            return 0, "\n".join(shown), ""
        if what == "update":
            return 0, "", ""
        return handler[what](a if what in ("start", "stop", "restart") else a[1:])

    def thing(self, what: str, verb: str, a: list[str], stdin: str) -> tuple[int, str, str]:
        kept: Any = {"network": self.networks, "volume": self.volumes, "secret": self.secrets}[what]
        name = next((x for x in reversed(a) if x != "-" and x in kept), a[-1])
        if verb == "create":
            name = a[0] if what == "secret" else a[-1]
            if name in kept:
                return 125, "", f"{what} {name} already exists"
            if what == "network":
                self.networks.add(name)
            elif what == "volume":
                label = a[a.index("--label") + 1].partition("=")[2]
                self.volumes[name] = {"label": label, "starts": 0}
            else:
                self.secrets[name] = stdin
            return 0, name, ""
        if name not in kept:
            return 1, "", f"no such {what}"
        if verb == "rm":
            if what == "volume" and any(name in c.volumes for c in self.containers.values()):
                return 2, "", "volume is being used"
            kept.discard(name) if what == "network" else kept.pop(name)
            return 0, "", ""
        assert verb in ("exists", "inspect", "connect", "disconnect"), (what, verb)
        return 0, (self.volumes[name]["label"] if what == "volume" else name), ""

    def create(self, a: list[str]) -> tuple[int, str, str]:
        c = parse(a)
        self.containers[c.name] = c
        return 0, "", ""

    def run_(self, a: list[str]) -> tuple[int, str, str]:
        c = parse(a)
        if "detach" in c.options:
            self.containers[c.name] = c
            self.start(c)
            return 0, "", ""
        if c.image == manager.PROBE_IMAGE:
            url = urlsplit(c.args[-1])
            if not self.answers(c.networks[0], str(url.hostname), url.port or 80):
                return 7, "\n000", "could not connect"
            if url.scheme == "telnet":
                return 28, "", ""
            return 0, f"{self.page(url.path)}\n200", ""
        # A one-off command beside the service, with its volumes.
        program = json.loads(c.options["entrypoint"][0])[0]
        beside = self.containers[c.options["volumes-from"][0]]
        assert [program, *c.args] == ["cat", "/data/starts"], (program, c.args)
        return 0, "start\n" * int(self.volumes[beside.volumes[0]]["starts"]), ""

    def inspect(self, a: list[str]) -> tuple[int, str, str]:
        shape, names = a[a.index("--format") + 1], [n for n in a if n in self.containers]
        asked = [n for i, n in enumerate(a) if not n.startswith("-") and a[i - 1] != "--format"]
        out = []
        for c in (self.containers[n] for n in names):
            code, said = c.checked or (0, "")
            health = {"Log": [{"ExitCode": code, "Output": said}] if c.checked else []}
            out.append({
                podman.STATES: "\t".join([
                    c.name, str(c.running).lower(), "running" if c.running else "exited", "0",
                    json.dumps({n: {"IPAddress": "10.89.0.2"} for n in c.networks}), "0s",
                    "2026-01-01 00:00:00 +0000 UTC", "0" if c.running else "143", "false",
                ]),
                "{{.ImageDigest}}": DIGEST,
                "{{.Config.StopTimeout}}": "10",
                "{{json .State.Health}}": json.dumps(health),
                "{{.Config.Healthcheck.Interval}}": "0s",
                "{{json .HostConfig.IDMappings}}": json.dumps({"UidMap": ["0:100000:1024"]}),
            }[shape])  # fmt: skip
        return (0 if len(names) == len(asked) else 125), "\n".join(out), ""

    def ps(self, a: list[str]) -> tuple[int, str, str]:
        wanted = a[a.index("--filter") + 1].removeprefix("label=opstend.workload=")
        found = [c for c in self.containers.values() if c.workload == wanted]
        if a[a.index("--format") + 1] != "json":
            return 0, "\n".join(c.name for c in found), ""
        ports = []
        for published in (p for c in found if c.running for p in c.options["publish"]):
            address, outside, _inside = published.rsplit(":", 2)
            ports.append({"host_ip": address, "host_port": int(outside), "protocol": "tcp"})
        return 0, json.dumps([{"Ports": ports}]), ""

    def rm(self, a: list[str]) -> tuple[int, str, str]:
        for name in [n for n in a if n in self.containers]:
            assert "-f" in a or not self.containers[name].running, "it still runs"
            del self.containers[name]
        return 0, "", ""

    def power(self, a: list[str]) -> tuple[int, str, str]:
        for name in [n for n in a[1:] if n in self.containers]:
            if a[0] != "start":
                self.containers[name].running = False
            if a[0] != "stop":
                self.start(self.containers[name])
        return 0, "", ""

    # --- the machine it is on ----------------------------------------------------------

    def switched(self, on: bool) -> None:
        """The machine goes off, or comes back: `--restart=always` starts them again."""
        for c in self.containers.values():
            c.running = False
        if on:
            for c in self.containers.values():
                if "always" in c.options.get("restart", []):
                    self.start(c)
