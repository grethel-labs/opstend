"""The public entry on a real host: Podman, the pinned Caddy image, the host firewall.

This is the live code path on one machine: the entry's container is built from the
plan OpsTend runs, every command goes through the rules of the root agent, the
firewall rules are loaded by `opstend entry-apply`, and publishing, withdrawing and
counting run as they do in a fleet. Two things a single machine does not have are
stood in for by network namespaces: a second host with an application ("far"), and a
computer in the local network ("lan").

Changes the machine it runs on (containers, firewall table, files in /etc/opstend),
so it runs only where the job asks for it: `ENTRY_HOST=1`, with Podman, nftables and
sudo without a password. Not part of this test: a real second node, the VPN, a
certificate authority outside (names here get certificates from Caddy's own).
"""

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import pytest

from opstend import vulndata
from opstend.adapters.runner import Result, Runner
from opstend.agent import check as allowed_by_the_agent
from opstend.agent_places import with_own_folders
from opstend.agent_rules import build_environment
from opstend.config import Config
from opstend.core.jobs import JobState
from opstend.core.models import Finding, FindingKind, Host, Platform, Severity
from opstend.core.policy import Autonomy, Category, Policy
from opstend.core.store import Store
from opstend.deploy.spec import EnvVar
from opstend.entry import image, service
from opstend.runtime import Runtime
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import Workload, WorkloadState
from opstend.workloads.plan import podman_plan

pytestmark = pytest.mark.entry

CATALOG = load_builtin()
OPSTEND = str(Path(sys.executable).with_name("opstend"))
EDGE, FAR = "linux:edge", "linux:far"
FAR_GATE, FAR_ADDRESS = "10.99.1.1", "10.99.1.2"
LAN_GATE, LAN_CLIENT = "10.99.2.1", "10.99.2.2"
PORT = 8080
SUDO = shutil.which("sudo") or "/usr/bin/sudo"
CURL = shutil.which("curl") or "/usr/bin/curl"
IP = shutil.which("ip") or "/usr/sbin/ip"


def sudo(*argv: str, stdin: str | None = None, check_: bool = True, timeout: float = 300):
    done = subprocess.run(
        [SUDO, "-n", *argv], input=stdin, capture_output=True, text=True, timeout=timeout
    )
    if check_ and done.returncode != 0:
        raise AssertionError(f"{' '.join(argv)[:200]}: {done.stderr.strip()[-800:]}")
    return done


def own_address() -> str:
    out = subprocess.run([IP, "-4", "route", "get", "1.1.1.1"], capture_output=True, text=True)
    return out.stdout.split(" src ")[1].split()[0]


class Root(Runner):
    """The root agent of this machine: checks each command against its rules, then
    runs it. Commands for the second host are only kept.
    """

    def __init__(self):
        super().__init__()
        self.host = EDGE
        self.far: list[tuple[list[str], bytes | None]] = []

    def on(self, host_id: str) -> "Root":
        self.host = host_id
        return self

    async def run(self, argv, input_data=None, check=True, timeout=None, **_):
        allowed_by_the_agent(list(argv))  # what the agent would refuse fails here
        if self.host != EDGE:
            self.far.append((list(argv), input_data))
            return Result(list(argv), 0, "ok", "")
        real = [OPSTEND, *argv[1:]] if argv[0] == service.OPSTEND else list(argv)
        env = build_environment(real)
        real = with_own_folders(real)
        command = ["env", *(f"{key}={value}" for key, value in env.items()), *real] if env else real
        done = await asyncio.to_thread(
            subprocess.run, [SUDO, "-n", *command], input=input_data, capture_output=True,
            timeout=timeout or 300,
        )  # fmt: skip
        return Result(list(argv), done.returncode, done.stdout.decode(errors="replace"),
                      done.stderr.decode(errors="replace"))  # fmt: skip


def deploy(w: Workload, bind: str) -> None:
    """The steps OpsTend runs to start an application, as root."""
    for step in podman_plan(w, bind, []):
        allowed_by_the_agent(list(step.argv))
        argv = [OPSTEND, *step.argv[1:]] if step.argv[0] == service.OPSTEND else step.argv
        done = sudo(*argv, stdin=step.stdin_text, check_=False)
        if done.returncode and "--replace" in argv and "no secret data" in done.stderr:
            # Podman 4.9 (Ubuntu 24.04) cannot replace a secret that does not exist yet.
            again = [a for a in argv if a != "--replace"]
            done = sudo(*again, stdin=step.stdin_text, check_=False)
        assert done.returncode == 0 or not step.check, (step.describe, done.stderr[-800:])


def namespace(name: str, link: str, gate: str, address: str) -> None:
    sudo("ip", "netns", "add", name)
    sudo("ip", "link", "add", link, "type", "veth", "peer", "name", "eth0", "netns", name)
    sudo("ip", "addr", "add", f"{gate}/24", "dev", link)
    sudo("ip", "link", "set", link, "up")
    sudo("ip", "-n", name, "addr", "add", f"{address}/24", "dev", "eth0")
    sudo("ip", "-n", name, "link", "set", "eth0", "up")
    sudo("ip", "-n", name, "link", "set", "lo", "up")
    sudo("ip", "-n", name, "route", "add", "default", "via", gate)


class Machine:
    def __init__(self):
        self.address = own_address()
        self.root = Root()
        self.store = Store()
        self.far_servers: list[subprocess.Popen] = []
        self.shelf = tempfile.mkdtemp(prefix="opstend-far-")
        for host_id, address in ((EDGE, self.address), (FAR, FAR_ADDRESS)):
            host = Host(id=host_id, name=host_id[6:], platform=Platform.LINUX, address=address)
            self.store.put("host", host_id, host.model_dump(mode="json"))
        self.entry = CATALOG["caddy"].instantiate(
            "entry", "Public entry", {"public_addresses": self.address}, {}
        )
        self.entry.host_id, self.entry.state = EDGE, WorkloadState.RUNNING
        # Keep the integration entry on the test host address. Runner services
        # may already listen on a loopback address on the same ports.
        self.entry.listen_all = False
        self.media = self.application("media", EDGE, "public")
        far = self.application("far", FAR, "lan")
        for w in (self.entry, self.media, far):
            self.store.put("workload", w.id, w.model_dump(mode="json"))

        async def write(command):
            return self.store.apply(command)

        async def resolver(name):
            return [self.address], []

        self.ctx = service.Ctx(
            store=self.store, write=write, runner=self.root.on, adapters=lambda: CATALOG,
            wait=60, resolver=resolver,
        )  # fmt: skip

    @staticmethod
    def application(workload_id: str, host_id: str, exposure: str) -> Workload:
        w = CATALOG["whoami"].instantiate(workload_id, workload_id.title(), {}, {})
        w.host_id, w.state = host_id, WorkloadState.RUNNING
        w.services[0].ports[0].container = PORT
        w.services[0].ports[0].exposure = exposure
        w.services[0].env.append(EnvVar(name="WHOAMI_PORT_NUMBER", value=str(PORT)))
        return w

    def start(self) -> None:
        sudo(OPSTEND, "prepare-containers")
        deploy(self.entry, self.entry.bind(self.address))
        deploy(self.media, self.media.bind(self.address))
        # A second host with an application, and a computer in the local network.
        namespace("opstend-far", "ofar0", FAR_GATE, FAR_ADDRESS)
        namespace("opstend-lan", "olan0", LAN_GATE, LAN_CLIENT)
        # This machine's own firewall (Docker closes forwarding) is not what is tested.
        sudo("iptables", "-I", "FORWARD", "-i", "olan0", "-j", "ACCEPT", check_=False)
        sudo("iptables", "-I", "FORWARD", "-o", "olan0", "-j", "ACCEPT", check_=False)
        for port in (PORT, PORT + 1):
            self.far_servers.append(
                subprocess.Popen(
                    [SUDO, "-n", "ip", "netns", "exec", "opstend-far", sys.executable, "-m",
                     "http.server", str(port), "--bind", FAR_ADDRESS, "--directory", self.shelf],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            )  # fmt: skip
        self.wait(lambda: self.running("entry-server") and self.running("media-web"))
        self.wait(lambda: self.listens(443))

    def stop(self) -> None:
        for server in self.far_servers:
            sudo("pkill", "-f", "http.server", check_=False)
            server.wait(10)
        shutil.rmtree(self.shelf, ignore_errors=True)
        for argv in (
            ["podman", "rm", "-f", "entry-server", "media-web"],
            ["podman", "network", "rm", "-f", "opstend-link-entry-media", "opstend-wl-entry",
             "opstend-wl-media"],
            ["podman", "volume", "rm", "-f", "opstend-entry-data", "opstend-entry-config",
             "opstend-entry-logs"],
            ["podman", "secret", "rm", "opstend-entry-file-server-0", "opstend-entry-file-server-1"],
            ["ip", "netns", "del", "opstend-far"],
            ["ip", "netns", "del", "opstend-lan"],
            ["nft", "delete", "table", "inet", "opstend_isolation"],
            ["rm", "-f", "/etc/opstend/entry.json"],
            ["iptables", "-D", "FORWARD", "-i", "olan0", "-j", "ACCEPT"],
            ["iptables", "-D", "FORWARD", "-o", "olan0", "-j", "ACCEPT"],
        ):  # fmt: skip
            sudo(*argv, check_=False)

    # --- looking -------------------------------------------------------------------

    @staticmethod
    def wait(done, seconds: float = 90.0) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if done():
                return
            time.sleep(0.5)
        raise TimeoutError("the machine did not get there")

    @staticmethod
    def running(container: str) -> bool:
        seen = sudo("podman", "inspect", "-f", "{{.State.Running}}", container, check_=False)
        return seen.stdout.strip() == "true"

    def listens(self, port: int) -> bool:
        with socket.socket() as s:
            s.settimeout(1)
            return s.connect_ex((self.address, port)) == 0

    def inspect(self, container: str) -> dict:
        return json.loads(sudo("podman", "inspect", container).stdout)[0]

    def firewall(self) -> str:
        return sudo("nft", "list", "table", "inet", "opstend_isolation", check_=False).stdout

    def root_certificate(self) -> str:
        """The root of Caddy's own authority, from the entry's volume."""
        folder = sudo(
            "podman", "volume", "inspect", "-f", "{{.Mountpoint}}", "opstend-entry-data"
        ).stdout.strip()
        text = sudo("cat", f"{folder}/caddy/pki/authorities/local/root.crt").stdout
        path = Path("/tmp/opstend-entry-root.crt")
        path.write_text(text)
        return str(path)

    def through_the_entry(self, name: str, path: str = "/") -> tuple[int, str]:
        """From a computer in the local network, through the entry."""
        out = sudo(
            "ip", "netns", "exec", "opstend-lan", "curl", "-sS", "--max-time", "15", "--cacert",
            self.root_certificate(), "--resolve", f"{name}:443:{self.address}", "-w",
            "\n%{http_code}", f"https://{name}{path}", check_=False,
        )  # fmt: skip
        if out.returncode != 0:
            return 0, out.stderr.strip()
        body, _, code = out.stdout.rpartition("\n")
        return int(code), body

    def past_the_entry(self) -> int:
        """From a computer in the local network, straight to the application's port."""
        out = sudo(
            "ip", "netns", "exec", "opstend-lan", "curl", "-sS", "--max-time", "4", "-o",
            "/dev/null", "-w", "%{http_code}", f"http://{self.address}:{PORT}/", check_=False,
        )  # fmt: skip
        return int(out.stdout or 0) if out.returncode == 0 else 0

    def new(self, workload_id: str, hostname: str, **kw) -> dict:
        w = Workload.model_validate(self.store.get("workload", workload_id))
        fields = {"access": [], "certificate": "internal", "max_upload_mb": 1024, "user": "ci"}
        doc = service.document(
            self.store, w, service="web", port=PORT, hostname=hostname, **{**fields, **kw}
        )
        return {"publication": doc["id"], "document": doc}

    async def publish(self, workload_id: str, hostname: str, **kw) -> tuple[dict, dict]:
        p = self.new(workload_id, hostname, **kw)
        result = await service.run(self.ctx, "publication.publish", p)
        assert await service.verify(self.ctx, "publication.publish", p, result)
        return p, result


@pytest.fixture(scope="module")
def machine():
    if os.environ.get("ENTRY_HOST") != "1":
        pytest.skip("changes the machine it runs on; the CI job asks for it with ENTRY_HOST=1")
    for tool in ("podman", "nft", "ip", "curl", "sudo"):
        assert shutil.which(tool), f"{tool} is needed"
    machine = Machine()
    try:
        machine.start()
        yield machine
    finally:
        if os.environ.get("ENTRY_LOGS"):
            print(sudo("podman", "logs", "--tail", "80", "entry-server", check_=False).stderr)
            print(machine.firewall())
        machine.stop()


async def test_caddy_runs_sealed_from_the_pinned_image_and_holds_ports_80_and_443(machine):
    seen = machine.inspect("entry-server")
    assert seen["State"]["Running"] and seen["HostConfig"]["ReadonlyRootfs"]
    held = {c.removeprefix("CAP_") for c in seen["EffectiveCaps"] or []}
    sealed = {"CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE", "KILL", "NET_BIND_SERVICE"}
    assert held == sealed
    assert not seen["HostConfig"]["Privileged"]
    assert "no-new-privileges" in str(seen["HostConfig"]["SecurityOpt"])
    assert seen["ImageName"].endswith("caddy:2.11.9-alpine")
    assert machine.listens(443)
    assert not machine.listens(2019), "the admin interface is not on the network"
    # No name is published: nobody gets a connection, whatever name is asked for.
    out = subprocess.run(
        [CURL, "-sSk", "--max-time", "10", "--resolve", f"x.test.example:443:{machine.address}",
         "https://x.test.example/"], capture_output=True, text=True,
    )  # fmt: skip
    assert out.returncode != 0 and "alert" in out.stderr.lower(), out.stderr


async def test_publishing_on_the_same_host_goes_over_a_network_of_their_own(machine):
    assert machine.past_the_entry() == 200, "not published: reachable in the local network"
    await machine.publish("media", "media.test.example")
    code, body = machine.through_the_entry("media.test.example", "/hello")
    assert code == 200 and "GET /hello" in body and "media.test.example" in body, body
    networks = sudo("podman", "network", "ls", "--format", "{{.Name}}").stdout.split()
    assert "opstend-link-entry-media" in networks
    link = json.loads(sudo("podman", "network", "inspect", "opstend-link-entry-media").stdout)[0]
    assert link["internal"], "nothing leaves through it"
    # And it is closed to this host like every application's network.
    assert f'"{link["network_interface"]}"' in machine.firewall().split("chain input")[1]


async def test_a_published_port_for_the_public_is_closed_to_the_local_network(machine):
    guard = machine.firewall().split("chain guard")[1]
    assert f"ip daddr {machine.address} tcp dport {PORT}" in guard and "drop" in guard
    assert machine.past_the_entry() == 0, "only the entry opens the application's port now"
    assert machine.through_the_entry("media.test.example")[0] == 200


async def test_an_application_on_another_host_is_reached_through_one_way_out(machine):
    blocked = [
        "podman", "run", "--rm", "--network", "opstend-wl-entry", "--cap-drop=ALL",
        service._image(machine.ctx), "-sS", "--max-time", "4", "-o", "/dev/null", "-w",
        "%{http_code}",
    ]  # fmt: skip
    before = sudo(*blocked, f"http://{FAR_ADDRESS}:{PORT}/", check_=False)
    assert before.returncode != 0, "the entry's network is closed to private addresses"
    await machine.publish("far", "far.test.example")
    code, body = machine.through_the_entry("far.test.example")
    assert code == 200 and "Directory listing" in body, body
    way = f"ct original ip daddr {FAR_ADDRESS} ct original proto-dst {PORT} accept"
    assert way in machine.firewall().split("chain forward")[1]
    # Exactly that port: the one next to it stays out of reach.
    assert sudo(*blocked, f"http://{FAR_ADDRESS}:{PORT}/", check_=False).stdout == "200"
    assert sudo(*blocked, f"http://{FAR_ADDRESS}:{PORT + 1}/", check_=False).returncode != 0
    assert sudo(*blocked, f"http://{FAR_GATE}:22/", check_=False).returncode != 0


async def test_a_configuration_caddy_refuses_never_replaces_the_one_in_use(machine):
    entry = service.entries(machine.store, CATALOG)[0]
    broken = service.desired(machine.store, CATALOG).configs["entry"]
    broken["apps"]["http"]["servers"]["entry"]["no_such_field"] = True
    with pytest.raises(service.EntryError) as refused:
        await service._load(machine.ctx, entry, broken)
    assert "refused the new configuration" in str(refused.value)
    assert machine.through_the_entry("media.test.example")[0] == 200


async def test_requests_are_counted_from_the_log_in_the_entrys_volume(machine):
    for _ in range(4):
        machine.through_the_entry("media.test.example")
    await asyncio.sleep(0.5)
    await service.observe(machine.ctx, force=True)
    doc = next(d for d in machine.store.list("publication") if d["workload_id"] == "media")
    assert doc["status"]["serving"] and doc["status"]["requests"] >= 4, doc["status"]
    assert service.CADDY_ISSUER in doc["status"]["certificate_issuer"]
    assert not doc["hsts"], "never for Caddy's own authority"


async def test_withdrawing_closes_the_name_and_opens_the_port_to_the_local_network_again(machine):
    doc = next(d for d in machine.store.list("publication") if d["workload_id"] == "media")
    p = {"publication": doc["id"]}
    result = await service.run(machine.ctx, "publication.withdraw", p)
    assert await service.verify(machine.ctx, "publication.withdraw", p, result)
    assert machine.through_the_entry("media.test.example")[0] == 0
    assert machine.through_the_entry("far.test.example")[0] == 200, "the other name stays"
    assert machine.past_the_entry() == 200, "reachable in the local network, as before"
    networks = sudo("podman", "network", "ls", "--format", "{{.Name}}").stdout.split()
    assert "opstend-link-entry-media" not in networks
    # The way back: the name answers again, and the port is the entry's again.
    await service.undo(machine.ctx, "publication.withdraw", p, result)
    assert machine.through_the_entry("media.test.example")[0] == 200
    assert machine.past_the_entry() == 0


async def test_policy_withdraws_public_access_after_a_security_finding(
    machine, tmp_path, monkeypatch
):
    if not service.live_by_workload(machine.store).get("media"):
        await machine.publish("media", "media.test.example")
    if not service.live_by_workload(machine.store).get("far"):
        await machine.publish("far", "far.test.example")
    assert machine.through_the_entry("media.test.example")[0] == 200
    before = machine.inspect("media-web")["Id"]
    config = Config(data_dir=str(tmp_path))
    config.cluster.post_quantum = "preferred"
    config.listen.cluster = "127.0.0.1:0"
    config.updates.check = False
    runtime = Runtime(config)
    ctx = replace(machine.ctx, store=runtime.store, write=runtime.write)
    monkeypatch.setattr(runtime, "entry_ctx", lambda: ctx)
    await runtime.start()
    try:
        await vulndata.save(runtime, vulndata.Settings(chosen=True))
        policy = Policy()
        policy.autonomy[Category.QUARANTINE] = Autonomy.AUTO
        await runtime.save_policy(policy)
        for kind in ("host", "workload", "publication"):
            for record in machine.store.list(kind):
                await runtime.write({"op": "put", "kind": kind, "id": record["id"], "data": record})
        finding = Finding(
            id="entry-lab-finding",
            kind=FindingKind.VULNERABILITY,
            target="workload/media",
            title="Lab fixture",
            severity=Severity.CRITICAL,
            cve="CVE-2099-0001",
            kev=True,
            exposed=True,
        )
        await runtime.write({
            "op": "put", "kind": "finding", "id": finding.id, "data": finding.model_dump(mode="json"),
        })  # fmt: skip
        await runtime._reconcile()
        [job] = [j for j in runtime.engine.list() if j.category == Category.QUARANTINE]
        assert job.approved_by == "policy"
        async with asyncio.timeout(90):
            while (job := runtime.engine.get(job.id)).state in (
                JobState.SCHEDULED,
                JobState.RUNNING,
                JobState.VERIFYING,
            ):
                await asyncio.sleep(0.1)
        assert job.state == JobState.SUCCEEDED, job
        assert [step.action for step in job.steps] == ["publication.withdraw"]
        pub = job.steps[0].params["publication"]
        assert runtime.store.get("publication", pub)["state"] == "withdrawn"
        assert machine.through_the_entry("media.test.example")[0] == 0
        assert machine.through_the_entry("far.test.example")[0] == 200
        assert machine.past_the_entry() == 200
        assert machine.inspect("media-web")["Id"] == before
        await runtime.write({"op": "delete", "kind": "finding", "id": finding.id})
        await service.run(ctx, "publication.publish", {"publication": pub})
        assert machine.through_the_entry("media.test.example")[0] == 200
    finally:
        await runtime.stop()


async def test_a_restarted_entry_serves_the_same_names_with_the_same_certificates(machine):
    sudo("podman", "restart", "entry-server")
    machine.wait(lambda: machine.through_the_entry("media.test.example")[0] == 200, 60)
    assert machine.through_the_entry("far.test.example")[0] == 200
    assert not service.stale(machine.store, CATALOG)


def by_digest(reference: str) -> str:
    """The image as this host knows it by its digest."""
    seen = sudo("podman", "image", "inspect", "--format", "{{index .RepoDigests 0}}", reference)
    return seen.stdout.strip()


async def test_the_entry_shows_the_version_caddy_in_its_container_reports(machine):
    assert service.versions(machine.store) == {"entry": "2.11.9"}
    shown = service.overview(machine.store, CATALOG)["entries"][0]
    assert shown["caddy_version"] == "2.11.9" and not shown["own_image"]


async def test_an_image_of_ones_own_is_checked_on_the_host_sealed_in_and_accepted(machine):
    """The official image under its digest stands for an image of one's own: it is
    fetched, asked for its version and given the configuration of the running entry -
    with its names and Caddy's own authority - in containers sealed in like the entry.
    """
    entry = service.entries(machine.store, CATALOG)[0]
    own = by_digest(entry.services[0].image)
    assert "@sha256:" in own
    before = sudo("podman", "ps", "-a", "--format", "{{.Names}}").stdout.split()
    assert await service.check_image(machine.ctx, entry, own) == "2.11.9"
    after = sudo("podman", "ps", "-a", "--format", "{{.Names}}").stdout.split()
    assert sorted(after) == sorted(before), "the containers of the check are gone"
    assert machine.through_the_entry("far.test.example")[0] == 200, "the entry was not touched"


async def test_an_image_without_caddy_is_refused_on_the_host(machine):
    not_caddy = by_digest(machine.media.services[0].image)
    entry = service.entries(machine.store, CATALOG)[0]
    with pytest.raises(image.Refused, match="does not answer the command caddy version"):
        await service.check_image(machine.ctx, entry, not_caddy)
    with pytest.raises(image.Refused, match="digest"):
        await service.check_image(machine.ctx, entry, entry.services[0].image)


async def test_a_configuration_the_image_does_not_know_is_refused_on_the_host(machine):
    entry = service.entries(machine.store, CATALOG)[0]
    own = by_digest(entry.services[0].image)
    config = service.desired(machine.store, CATALOG).configs["entry"]
    config["apps"]["http"]["servers"]["entry"]["a_field_of_a_later_caddy"] = True
    runner = machine.ctx.runner(entry.host_id)
    with pytest.raises(image.Refused, match="refuses the configuration OpsTend writes"):
        await image.check(runner, entry, own, config, CATALOG["caddy"])


async def test_releasing_the_entry_takes_its_rules_from_the_host(machine):
    await service.run(machine.ctx, "entry.release", {"workload": "entry"})
    table = machine.firewall()
    assert "chain guard" not in table and f"ip daddr {FAR_ADDRESS}" not in table
    assert machine.past_the_entry() == 200
