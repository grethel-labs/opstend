"""A change tried on a copy, on a real host: Podman, the outbound proxy, the host firewall.

The copy of an application that needs its allowed hosts at its start (as the model
service downloads its model) must get the same way out as the application, and nothing
more: not another host on the internet, not the local network, not the host itself. Then
everything of it is gone. This runs `backups.try_out`, which tries updates, settings and
restore tests, with every command checked against the rules of the root agent.

Changes the machine it runs on (containers, a network namespace, the firewall table), so
it runs only where the job asks for it: `ENTRY_HOST=1`, with Podman, nftables and sudo
without a password, and a way to github.com.
"""

import functools
import os
import shutil
import subprocess
import sys
import time

import pytest
from test_entry_host import CURL, IP, SUDO, Root, namespace, own_address, sudo

from opstend.builder import trial
from opstend.core.store import Store
from opstend.secrets import DataKey, Vault
from opstend.workloads import backups, manager
from opstend.workloads.models import Workload, WorkloadState
from opstend.workloads.move import Side

pytestmark = pytest.mark.entry

LAN_GATE, LAN_CLIENT = "10.98.2.1", "10.98.2.2"
PORT = 8099
ALLOWED = "github.com"


def script(host: str) -> str:
    """Starts only with its allowed host, like a service that downloads first; then
    says what else it reached, and stays up."""
    lines = [
        f"curl -fsS --max-time 30 -o /dev/null https://{ALLOWED}/ || {{ echo 'no way out'; exit 1; }}",
        "echo 'reached the allowed host'",
    ]
    for name, url in (
        ("other", "https://www.wikipedia.org/"),
        ("lan", f"http://{LAN_CLIENT}:{PORT}/"),
        ("host", f"http://{host}:{PORT}/"),
    ):
        for how, flag in (("proxy", ""), ("direct", "--noproxy '*' ")):
            lines.append(
                f"if curl -fsS {flag}--max-time 8 -o /dev/null {url}; "
                f"then echo 'reached {name} {how}'; else echo 'refused {name} {how}'; fi"
            )
    lines.append(f"if curl -fsS --noproxy '*' --max-time 8 -o /dev/null https://{ALLOWED}/; "
                 "then echo 'reached allowed direct'; else echo 'refused allowed direct'; fi")  # fmt: skip
    lines += ["echo finished", "exec sleep 600"]
    return "\n".join(lines)


def application(workload_id: str, network: dict, host: str) -> Workload:
    return Workload.model_validate(
        {
            "id": workload_id,
            "name": "Downloader",
            "state": WorkloadState.RUNNING,
            "host_id": "linux:here",
            "network": network,
            "services": [
                {
                    "name": "app",
                    "image": manager.PROBE_IMAGE,
                    "command": ["sh", "-c", script(host)],
                    "volumes": [{"name": "cache", "path": "/cache", "backup": False}],
                }
            ],
        }
    )


class Here(Root):
    """The root agent of this machine (see test_entry_host)."""

    async def run(self, argv, input_data=None, check=True, timeout=None, **kw):
        done = await super().run(argv, input_data, check, timeout, **kw)
        if done.code and "--replace" in argv and "no secret data" in done.stderr:
            # Podman 4.9 (Ubuntu 24.04) cannot replace a secret that does not exist yet.
            again = [a for a in argv if a != "--replace"]
            done = await super().run(again, input_data, check, timeout, **kw)
        return done


def leftovers(workload_id: str) -> list[str]:
    out = []
    for kind in ("ps -a", "network ls", "volume ls", "secret ls"):
        seen = sudo("podman", *kind.split(), "--format", "{{.Names}}" if kind == "ps -a" else
                    "{{.Name}}", check_=False).stdout.split()  # fmt: skip
        out += [name for name in seen if workload_id in name]
    return out


@pytest.fixture(scope="module")
def here():
    if os.environ.get("ENTRY_HOST") != "1":
        pytest.skip("changes the machine it runs on; the CI job asks for it with ENTRY_HOST=1")
    for tool in ("podman", "nft", "ip", "curl", "sudo"):
        assert shutil.which(tool), f"{tool} is needed"
    address = own_address()
    namespace("opstend-rlan", "orlan0", LAN_GATE, LAN_CLIENT)
    # This machine's own firewall (Docker closes forwarding) is not what is tested.
    sudo("iptables", "-I", "FORWARD", "-i", "orlan0", "-j", "ACCEPT", check_=False)
    sudo("iptables", "-I", "FORWARD", "-o", "orlan0", "-j", "ACCEPT", check_=False)
    servers = [
        subprocess.Popen(
            [SUDO, "-n", IP, "netns", "exec", "opstend-rlan", sys.executable, "-m",
             "http.server", str(PORT), "--bind", LAN_CLIENT],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ),
        subprocess.Popen(
            [sys.executable, "-m", "http.server", str(PORT), "--bind", address],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ),
    ]  # fmt: skip
    lan = ["ip", "netns", "exec", "opstend-rlan", "curl", "-sS", "-o", "/dev/null"]
    for _ in range(60):  # until both servers listen
        up_lan = sudo(*lan, f"http://{LAN_CLIENT}:{PORT}/", check_=False).returncode == 0
        up_host = (
            subprocess.run(
                [CURL, "-sS", "-o", "/dev/null", f"http://{address}:{PORT}/"], capture_output=True
            ).returncode
            == 0
        )
        if up_lan and up_host:
            break
        time.sleep(0.5)
    try:
        yield address
    finally:
        for server in servers:
            server.terminate()
        sudo("pkill", "-f", f"http.server {PORT}", check_=False)
        sudo("ip", "netns", "del", "opstend-rlan", check_=False)
        sudo("iptables", "-D", "FORWARD", "-i", "orlan0", "-j", "ACCEPT", check_=False)
        sudo("iptables", "-D", "FORWARD", "-o", "orlan0", "-j", "ACCEPT", check_=False)


async def _try(production: Workload, sandbox_id: str):
    copy = production.model_copy(deep=True)
    copy.id = sandbox_id
    copy = trial.seal(copy, production.network)
    side = Side("linux:here", "node-here", "127.0.0.1", Here())
    vault = Vault(Store(":memory:"), DataKey.generate())

    async def no_copies(*_args):
        raise AssertionError("nothing is copied here")

    outcome = await backups.try_out(copy, side, vault, no_copies, settle=30)
    return outcome, outcome.logs.get("app", "")


async def test_the_copy_starts_with_its_allowed_host_and_reaches_nothing_else(here):
    # The servers answer: the local network and the host are there to be refused.
    assert sudo("ip", "netns", "exec", "opstend-rlan", "curl", "-sS", "-o", "/dev/null",
                f"http://{LAN_CLIENT}:{PORT}/", check_=False).returncode == 0  # fmt: skip
    production = application(
        "rehearse", {"egress": "allowlist", "egress_hosts": [ALLOWED], "lan": True}, here
    )
    outcome, log = await _try(production, "upd-rehearse")
    assert outcome.ok, trial.report(outcome)
    assert "reached the allowed host" in log and "finished" in log, log
    for refused in ("other proxy", "other direct", "lan proxy", "lan direct", "host proxy",
                    "host direct", "allowed direct"):  # fmt: skip
        assert f"refused {refused}" in log, (refused, log)
    assert "reached " not in log.replace("reached the allowed host", ""), log
    assert not leftovers("upd-rehearse"), "everything of the copy is removed"


async def test_a_copy_of_an_application_without_a_way_out_gets_none(here):
    production = application("closed", {"egress": "none"}, here)
    outcome, log = await _try(production, "upd-closed")
    assert not outcome.ok and "no way out" in log, trial.report(outcome)
    assert not leftovers("upd-closed")


async def test_an_adapter_update_tries_its_copy_with_the_way_out_of_the_new_definition(
    here, monkeypatch
):
    """An application without a way out, whose newer adapter allows the host it needs
    at its start: the copy of the new definition reaches that host and nothing else; with
    the application's own way out it would have none."""
    from opstend.core.models import Host, Platform
    from opstend.workloads.update_ops import UpdateOps

    current = application("redefined", {"egress": "none"}, here)
    target = application("redefined", {"egress": "allowlist", "egress_hosts": [ALLOWED]}, here)
    store = Store(":memory:")
    store.put("workload", current.id, current.model_dump(mode="json"))

    async def write(command):
        return store.apply(command)

    async def no_copies(*_args):
        raise AssertionError("nothing is copied here")

    side = Side("linux:here", "node-here", "127.0.0.1", Here())
    host = Host(id="linux:here", name="here", platform=Platform.LINUX, address=here)
    ops = UpdateOps(store=store, write=write, vault=Vault(store, DataKey.generate()),
                    pull=no_copies, side=lambda _h: (side, host),
                    restore_checks=lambda _w: None)  # fmt: skip
    # Time for the script to say what it reached, as in the tests above.
    monkeypatch.setattr(backups, "try_out", functools.partial(backups.try_out, settle=30))
    outcome = await ops._try_without_data(current, target, side, target.network)
    log = outcome.logs.get("app", "")
    assert outcome.ok, trial.report(outcome)
    assert "reached the allowed host" in log, log
    for refused in ("other proxy", "lan proxy", "host proxy", "allowed direct"):
        assert f"refused {refused}" in log, (refused, log)
    assert not leftovers("upd-redefined"), "everything of the copy is removed"
    assert not store.list(backups.SANDBOX)
