"""Simulated hosts for adding them in the demo. The real onboarding code runs against
these: only SSH, the Proxmox login and the VPN agent are stand-ins."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from typing import Any

from opstend.adapters.runner import Result, Runner
from opstend.core.models import Host, Node, NodeState, Platform, Resources, Usage
from opstend.onboarding.ssh import Output
from opstend.vpn import system

SCAN: list[dict[str, Any]] = [
    {
        "address": "10.20.10.66",
        "kind": "opstend-node",
        "name": "storeroom",
        "os": None,
        "detail": {"state": "fresh", "version": "0.6.0"},
        "managed": None,
    },
    {
        "address": "10.20.10.31",
        "kind": "proxmox",
        "name": "pve-new",
        "os": None,
        "detail": {"server": "pve-api-daemon/3.0"},
        "managed": None,
    },
    {
        "address": "10.20.10.44",
        "kind": "linux",
        "name": "minipc",
        "os": "Debian 13",
        "detail": {"ssh": "SSH-2.0-OpenSSH_10.0p2 Debian-7+deb13u1"},
        "managed": None,
    },
    {
        "address": "10.20.10.57",
        "kind": "linux",
        "name": "raspi-cellar",
        "os": "Raspberry Pi OS",
        "detail": {"ssh": "SSH-2.0-OpenSSH_9.2p1 Raspbian-2+deb12u3"},
        "managed": None,
    },
    {
        "address": "10.20.10.1",
        "kind": "unifi",
        "name": "gw-workshop",
        "os": None,
        "detail": {"version": "9.4.19"},
        "managed": "unifi",
    },
    {
        "address": "10.20.10.13",
        "kind": "linux",
        "name": "nuc-c",
        "os": "Debian 13",
        "detail": {"ssh": "SSH-2.0-OpenSSH_10.0p2"},
        "managed": "nuc-c",
    },
]
FINGERPRINT = "SHA256:pQ7d0Jw4kq3Cq0yq1lS2xV0m8qjv1n7bq9m2y4o3aXk"


class DemoRunner(Runner):
    """The VPN agent of a demo node."""

    def __init__(self, store: Any, delay: float) -> None:
        super().__init__()
        self.store = store
        self.delay = delay

    def available(self, program: str) -> bool:
        return True

    async def run(
        self,
        argv: list[str],
        *,
        check: bool = True,
        input_data: bytes | None = None,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
    ) -> Result:
        await asyncio.sleep(self.delay)
        out = ""
        if argv[-1] == "vpn-status":
            vpn = self.store.get("vpn", "site") or {}
            peers = [
                {
                    "public_key": p["public_key"],
                    "endpoint": "198.51.100.7:41820",
                    "latest_handshake": int(time.time()) + 1,
                }
                for p in vpn.get("peers", [])
            ]
            out = json.dumps({"role": "hub", "peers": peers})
        elif argv[:3] == ["ip", "-j", "route"]:
            out = json.dumps([{"dev": "enp1s0", "gateway": "10.20.10.1"}])
        elif argv[0] == "cat":
            out = "1000"
        return Result(argv, 0, out, "")


class DemoSession:
    """The new host as SSH would see it."""

    def __init__(self, runtime: Any, address: str, delay: float) -> None:
        self.rt = runtime
        self.address = address
        self.delay = delay
        found = next((s for s in SCAN if s["address"] == address), None)
        self.hostname = str(found["name"]) if found else "edge-new"
        self.join_args: list[str] = []

    async def run(
        self,
        command: str,
        *,
        root: bool = False,
        timeout: float = 600,
        check: bool = True,
        stdin: str | None = None,
    ) -> Output:
        await asyncio.sleep(self.delay)
        if command == "hostname -s":
            return Output(0, self.hostname, "")
        if 'echo "arch=' in command:
            return Output(
                0,
                f"arch=x86_64\nos=Debian GNU/Linux 13 (trixie)\nhostname={self.hostname}\ninit=systemd\nfree_mb=20480\nnet=yes\nmember=no\n",
                "",
            )
        if "mktemp" in command:
            return Output(0, "/tmp/opstend-install.demo01\n", "")  # noqa: S108
        if command.endswith("vpn-keygen"):
            return Output(0, system.public_key(system.new_private_key()) + "\n", "")
        if command == "ip -4 -o addr show":
            return Output(0, "2: wt0    inet 100.92.14.7/16 scope global wt0\n", "")
        if command.startswith("ping"):
            return Output(0, "64 bytes from 10.213.0.1: icmp_seq=1 ttl=64 time=18.4 ms", "")
        if "sh install.sh" in command and stdin:
            await self._register(command)
        return Output(0, "", "")

    async def _register(self, command: str) -> None:
        words = command.split()
        name = words[words.index("--name") + 1] if "--name" in words else self.hostname
        address = words[words.index("--address") + 1] if "--address" in words else self.address
        external = "external=yes" in words
        host_id = f"linux:{name}"
        node = Node(
            id=f"node-{name}",
            name=name,
            address=address,
            version=self.rt.version,
            state=NodeState.HEALTHY,
            site="external" if external else "Workshop",
            labels={"external": "yes", "voter": "no"} if external else {},
            capacity=Resources(cpu_cores=4, memory_mb=8192, disk_gb=120),
            usage=Usage(cpu_pct=3, memory_mb=620),
            last_seen=datetime.now(UTC),
            host_id=host_id,
        )
        host = Host(
            id=host_id,
            name=name,
            platform=Platform.LINUX,
            address=address,
            os="Debian GNU/Linux 13 (trixie) (amd64)",
            site=node.site,
            capacity=node.capacity,
            usage=node.usage,
            tags=["arch=amd64", "pkg=apt", "init=systemd"],
        )
        await self.rt.write(
            {"op": "put", "kind": "node", "id": node.id, "data": node.model_dump(mode="json")}
        )
        await self.rt.write(
            {"op": "put", "kind": "host", "id": host.id, "data": host.model_dump(mode="json")}
        )

    async def probe_back(self, _address: str, _port: int) -> bool:
        return True

    async def upload(self, data: bytes, path: str, mode: int = 0o600) -> None:
        await asyncio.sleep(self.delay)

    async def close(self) -> None:
        return None


async def no_ping(_address: str) -> bool:
    return False


async def connect_node(rt: Any, address: str, name: str, progress: Any) -> dict[str, Any]:
    """The demo's version of connecting a freshly installed OpsTend."""
    from opstend.i18n import tr

    name = name or "storeroom"
    steps = (
        (tr("Check the new OpsTend"), tr("{name}, version {version}", name=name, version="0.6.0")),
        (tr("Hand over a one-time connection code"), tr("The node accepted it and restarts")),
        (tr("Wait until the node is part of the cluster"), tr("{name} is healthy", name=name)),
    )
    progress.plan(*(title for title, _ in steps))
    for i, (_, detail) in enumerate(steps):

        async def done(text: str = detail) -> str:
            await asyncio.sleep(rt.demo_delay)
            return text

        await progress.step(i, done)
    node = Node(
        id=f"node-{name}",
        name=name,
        address=address,
        state=NodeState.HEALTHY,
        capacity=Resources(cpu_cores=4, memory_mb=8192, disk_gb=128),
        usage=Usage(cpu_pct=2, memory_mb=700),
        last_seen=datetime.now(UTC),
        host_id=f"linux:{name}",
    )
    host = Host(
        id=f"linux:{name}",
        name=name,
        platform=Platform.LINUX,
        address=address,
        capacity=node.capacity,
        usage=node.usage,
    )
    rt.store.put("node", node.id, node.model_dump(mode="json"))
    rt.store.put("host", host.id, host.model_dump(mode="json"))
    return {"node_id": node.id, "name": name, "host_id": host.id}
