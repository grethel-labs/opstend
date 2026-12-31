import asyncio
import json
import time

import asyncssh
import pytest
from fastapi.testclient import TestClient

from opstend import i18n
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.models import Node, NodeState, Resources, Usage
from opstend.onboarding import linux, scan
from opstend.onboarding.ssh import Session, SSHError, host_key
from opstend.runtime import Runtime
from opstend.vpn import manager, system


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.01)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt
        yield c


def wait_task(client, task_id):
    for _ in range(300):
        task = client.get(f"/api/onboarding/tasks/{task_id}").json()
        if task["state"] != "running":
            return task
        time.sleep(0.02)
    raise AssertionError("task did not finish")


def approve_and_wait(client, job):
    client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    for _ in range(300):
        state = client.get(f"/api/jobs/{job['id']}").json()["job"]["state"]
        if state in ("succeeded", "failed", "rolled_back"):
            return state
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_search_then_add_a_local_host(client):
    task = wait_task(client, client.post("/api/onboarding/scan", json={}).json()["id"])
    found = {c["name"]: c for c in task["result"]["candidates"]}
    assert found["minipc"]["kind"] == "linux" and found["nuc-c"]["managed"]
    fp = client.post(
        "/api/onboarding/fingerprint", json={"kind": "ssh", "address": "10.20.10.44"}
    ).json()
    task = client.post(
        "/api/onboarding/linux",
        json={"address": "10.20.10.44", "host_key": fp["key"], "password": "hunter22-secret"},
    ).json()
    assert "hunter22" not in str(task)
    task = wait_task(client, task["id"])
    assert task["state"] == "done", task
    assert [s["state"] for s in task["steps"]] == ["done"] * len(task["steps"])
    assert task["result"]["host_id"] == "linux:minipc"
    assert any(h["id"] == "linux:minipc" for h in client.get("/api/hosts").json())
    # The password is nowhere in the replicated state.
    assert "hunter22" not in str(client.rt.store.dump())


def test_external_host_gets_a_vpn_and_the_hub_can_move(client):
    task = client.post(
        "/api/onboarding/linux",
        json={
            "address": "1.0.0.40",
            "host_key": "ssh-ed25519 " + "A" * 60,
            "password": "x" * 12,
            "external": True,
        },
    ).json()
    task = wait_task(client, task["id"])
    assert task["state"] == "done", task
    state = client.get("/api/vpn").json()
    vpn = state["vpn"]
    assert vpn["peers"][0]["direction"] == "hub_dials", (
        "a public address is dialled; no port forward"
    )
    assert vpn["peers"][0]["address"].startswith("10.213.0.")
    assert vpn["peers"][0]["live"]["latest_handshake"]
    node = next(n for n in client.rt.fleet().nodes() if n.name == "edge-new")
    assert (
        node.labels == {"external": "yes", "voter": "no"}
        and node.address == vpn["peers"][0]["address"]
    )
    # A second external host reuses the same VPN service.
    task = wait_task(
        client,
        client.post(
            "/api/onboarding/linux",
            json={
                "address": "10.20.10.57",
                "host_key": "ssh-ed25519 " + "B" * 60,
                "password": "x" * 12,
                "external": True,
            },
        ).json()["id"],
    )
    assert task["state"] == "done", task
    assert "Using the VPN service" in task["steps"][2]["detail"]
    assert len(client.get("/api/vpn").json()["vpn"]["peers"]) == 2
    plan = client.get("/api/onboarding/vpn-plan").json()
    other = next(c for c in plan["candidates"] if c["usable"] and c["node_id"] != vpn["hub_node"])
    job = client.post("/api/vpn/move", json={"target": other["node_id"]}).json()
    assert "VPN" in job["title"]
    assert approve_and_wait(client, job) == "succeeded"
    assert client.get("/api/vpn").json()["vpn"]["hub_node"] == other["node_id"]


def test_add_proxmox_with_one_login(client):
    fp = client.post(
        "/api/onboarding/fingerprint", json={"kind": "proxmox", "address": "10.20.10.31"}
    ).json()
    task = wait_task(
        client,
        client.post(
            "/api/onboarding/proxmox",
            json={
                "address": "10.20.10.31",
                "password": "root-secret-pw",
                "fingerprint": fp["fingerprint"],
            },
        ).json()["id"],
    )
    assert task["state"] == "done", task
    assert any(
        i["name"] == "pve-new" and "token_id" not in i
        for i in client.get("/api/integrations").json()
    )
    assert "root-secret-pw" not in str(client.rt.store.dump())


def test_facts_requirements_and_direction():
    f = linux.parse_facts(
        'arch=aarch64\nos="Raspberry Pi OS"\nhostname=pi_1\ninit=systemd\nfree_mb=5000\nnet=yes\nmember=no\n'
    )
    assert f.hostname == "pi-1" and f.internet and not f.member
    linux.check_requirements(f)
    f.member = True
    with pytest.raises(RuntimeError, match="already belongs"):
        linux.check_requirements(f)
    assert linux.unique_name("nuc", {"nuc", "nuc-2"}) == "nuc-3"
    assert (
        linux.choose_direction("203.0.113.5", "auto") == manager.Direction.PEER_DIALS
    )  # documentation range is not global
    assert linux.choose_direction("1.1.1.1", "auto") == manager.Direction.HUB_DIALS
    assert linux.choose_direction("192.168.4.2", "auto") == manager.Direction.PEER_DIALS


def test_vpn_configuration_cannot_carry_commands():
    key = system.public_key(system.new_private_key())
    for endpoint in ("host:51820\nPostUp = rm -rf /", "a b:1", "host:99999", "$(id):1"):
        with pytest.raises(ValueError):
            system.WgPeer(public_key=key, allowed_ips=["10.0.0.0/24"], endpoint=endpoint)
    with pytest.raises(ValueError):
        system.WgPeer(public_key=key, allowed_ips=["0.0.0.0/0"])
    with pytest.raises(ValueError):
        system.WgPeer(public_key="x", allowed_ips=["10.0.0.0/24"])
    with pytest.raises(ValueError):
        system.SystemConfig(role="hub", address="8.8.8.8/24")
    with pytest.raises(ValueError):
        system.SystemConfig.model_validate({"role": "off", "post_up": "id"})
    cfg = system.SystemConfig(
        role="hub",
        address="10.213.0.1/24",
        private_key=system.new_private_key(),
        listen_port=51820,
        peers=[system.WgPeer(public_key=key, allowed_ips=["10.213.0.2/32"])],
        forward=True,
    )
    text = system.wg_setconf(cfg, cfg.private_key)
    assert "PostUp" not in text and "AllowedIPs = 10.213.0.2/32" in text
    assert "masquerade" in system.nft_rules(cfg)
    dump = (
        "priv\tpub\t51820\toff\n"
        + f"{key}\t(none)\t1.2.3.4:5\t10.213.0.2/32\t1700000000\t10\t20\toff\n"
    )
    assert system.parse_dump(dump)[0]["latest_handshake"] == 1700000000 and "priv" not in str(
        system.parse_dump(dump)
    )


def test_vpn_configs_for_hub_peer_and_routes():
    key = system.new_private_key()
    vpn = manager.Vpn(
        subnet="10.213.0.0/24",
        hub_node="n1",
        vip="10.0.0.250/24",
        endpoint="10.0.0.250:51820",
        public_key=system.public_key(key),
        networks=["10.0.0.0/24"],
    )
    pk = system.public_key(system.new_private_key())
    vpn.peers.append(
        manager.Peer(name="e", public_key=pk, address=vpn.next_address(), direction="peer_dials")
    )
    hub = manager.hub_config(vpn, key, endpoints={pk: "198.51.100.1:4000"})
    assert hub.vip == "10.0.0.250/24" and hub.peers[0].endpoint == "198.51.100.1:4000"
    assert manager.hub_config(vpn, key, vip=False).vip is None
    peer = manager.peer_config(vpn, vpn.peers[0])
    assert (
        peer.peers[0].endpoint == "10.0.0.250:51820" and "10.0.0.0/24" in peer.peers[0].allowed_ips
    )
    assert manager.route_config(vpn).routes[0].via == "10.0.0.250"
    assert manager.free_subnet(["10.213.0.0/16"]) == "10.214.0.0/24"


def test_hub_ranking_explains_itself():
    def node(i, free, wifi=False, state=NodeState.HEALTHY, labels=None):
        return Node(
            id=i,
            name=i,
            address="10.0.0.1",
            state=state,
            labels=labels or {},
            capacity=Resources(cpu_cores=4, memory_mb=free),
            usage=Usage(cpu_pct=0, memory_mb=0),
        )

    ranked = manager.rank_hubs(
        [
            node("wifi", 16000),
            node("wired", 8000),
            node("dead", 64000, state=NodeState.DOWN),
            node("ext", 64000, labels={"external": "yes"}),
        ],
        {"wifi": {"wireless": True}, "wired": {"wireless": False, "speed": 2500}},
        ["wired"],
    )
    assert [c["node_id"] for c in ranked] == ["wired", "wifi", "dead"]
    assert any("2500" in r for r in ranked[0]["reasons"])


def test_scan_suggestions_and_os_hints():
    assert scan.suggested_networks(["192.168.1.20", "8.8.8.8", "x"], ["10.1.0.0/24"]) == [
        "10.1.0.0/24",
        "192.168.1.0/24",
    ]
    assert scan.os_hint("SSH-2.0-OpenSSH_9.2p1 Debian-2+deb12u3") == "Debian 12"


class _Server(asyncssh.SSHServer):
    def password_auth_supported(self):
        return True

    def validate_password(self, username, password):
        return password == "right"


async def _handle(process):
    process.stdout.write(f"ran:{process.command}\n")
    process.exit(0)


# A `sudo` on the far side that behaves as the real one does with standard input: it reads
# a line only when it has to ask for the password.
_SUDO = """#!/bin/sh
ask=1; stdin=
while :; do
  case "$1" in
    -n) ask=; shift ;;
    -S) stdin=1; shift ;;
    -k) shift ;;
    -p) shift 2 ;;
    *) break ;;
  esac
done
if [ "$SUDO_NEEDS_PASSWORD" = 1 ]; then
  if [ -z "$stdin" ]; then echo 'sudo: a password is required' >&2; exit 1; fi
  read -r given
  [ "$given" = right ] || { echo 'sudo: 1 incorrect password attempt' >&2; exit 1; }
fi
exec "$@"
"""


async def _sudo_server(tmp_path, needs_password: bool):
    """An SSH server whose user has a sudo rule, with or without a password."""
    sudo = tmp_path / "sudo"
    sudo.write_text(_SUDO)
    sudo.chmod(0o755)
    received: list[str] = []

    async def handle(process):
        received.append(process.command)
        env = {
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "SUDO_NEEDS_PASSWORD": "1" if needs_password else "0",
        }
        child = await asyncio.create_subprocess_shell(
            process.command,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        async def give():
            # What the client sends reaches the command; a client with nothing to send
            # never ends its input, so this is not waited for.
            child.stdin.write((await process.stdin.read()).encode())
            child.stdin.close()

        giving = asyncio.create_task(give())
        out, err = await asyncio.gather(child.stdout.read(), child.stderr.read())
        await child.wait()
        giving.cancel()
        process.stdout.write(out.decode())
        process.stderr.write(err.decode())
        process.exit(child.returncode)

    key = asyncssh.generate_private_key("ssh-ed25519")
    server = await asyncssh.create_server(
        _Server, "127.0.0.1", 0, server_host_keys=[key], process_factory=handle
    )
    port = server.sockets[0].getsockname()[1]
    public = key.export_public_key().decode().strip()
    session = await Session.connect("127.0.0.1", public, "boss", "right", port=port)
    return server, session, received


@pytest.mark.parametrize("needs_password", [False, True])
async def test_sudo_gets_the_password_only_when_it_asks_for_it(tmp_path, needs_password):
    server, session, received = await _sudo_server(tmp_path, needs_password)
    try:
        await session.run("true", root=True)
        # What a command reads is what was given to it, never the password before it.
        out = await session.run("cat", root=True, stdin="join-token\n")
        assert out.stdout == "join-token\n"
        assert (await session.run("echo ok", root=True)).stdout == "ok\n"
        assert not any("right" in command for command in received)
    finally:
        await session.close()
        server.close()
        await asyncio.wait_for(server.wait_closed(), 5)


async def test_a_wrong_sudo_password_is_still_said_plainly(tmp_path):
    server, session, _ = await _sudo_server(tmp_path, True)
    session.password = "wrong"
    try:
        with pytest.raises(SSHError, match="incorrect password"):
            await session.run("true", root=True)
    finally:
        await session.close()
        server.close()
        await asyncio.wait_for(server.wait_closed(), 5)


async def test_ssh_sends_credentials_only_to_the_confirmed_host_key():
    server_key = asyncssh.generate_private_key("ssh-ed25519")
    server = await asyncssh.create_server(
        _Server, "127.0.0.1", 0, server_host_keys=[server_key], process_factory=_handle
    )
    port = server.sockets[0].getsockname()[1]
    try:
        seen = await host_key("127.0.0.1", port)
        assert seen["fingerprint"].startswith("SHA256:")
        session = await Session.connect("127.0.0.1", seen["key"], "root", "right", port=port)
        out = await session.run("uname -a")
        assert out.stdout.startswith("ran:sh -c")
        await session.close()
        other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode().strip()
        with pytest.raises(SSHError, match="host key changed"):
            await Session.connect("127.0.0.1", other, "root", "right", port=port)
        with pytest.raises(SSHError, match="not accepted"):
            await Session.connect("127.0.0.1", seen["key"], "root", "wrong", port=port)
    finally:
        server.close()
        await asyncio.wait_for(server.wait_closed(), 5)


async def test_the_host_key_shown_is_ed25519_where_the_server_has_one():
    """Seen in the lab: the RSA key was shown, while people compare the Ed25519 one."""
    keys = [asyncssh.generate_private_key("ssh-rsa"), asyncssh.generate_private_key("ssh-ed25519")]
    server = await asyncssh.create_server(
        _Server, "127.0.0.1", 0, server_host_keys=keys, process_factory=_handle
    )
    port = server.sockets[0].getsockname()[1]
    try:
        seen = await host_key("127.0.0.1", port)
        assert seen["algorithm"] == "ssh-ed25519"
        assert seen["fingerprint"] == keys[1].get_fingerprint("sha256")
        session = await Session.connect("127.0.0.1", seen["key"], "root", "right", port=port)
        await session.close()
    finally:
        server.close()
        await asyncio.wait_for(server.wait_closed(), 5)
    rsa_only = await asyncssh.create_server(
        _Server, "127.0.0.1", 0, server_host_keys=[keys[0]], process_factory=_handle
    )
    try:
        seen = await host_key("127.0.0.1", rsa_only.sockets[0].getsockname()[1])
        assert seen["algorithm"].startswith("rsa-sha2") or seen["algorithm"] == "ssh-rsa"
    finally:
        rsa_only.close()
        await asyncio.wait_for(rsa_only.wait_closed(), 5)


async def test_the_drift_check_leaves_a_running_move_alone():
    """Regression (found in the lab): enforce() removed the new hub in the middle of a move."""
    import time as _time

    from opstend.adapters.runner import Result, Runner

    calls = []

    class R(Runner):
        async def run(self, argv, **kw):
            calls.append(argv[-1])
            return Result(argv, 0, '{"role": "hub", "peers": []}', "")

    key = system.new_private_key()
    doc = manager.Vpn(
        subnet="10.213.0.0/24",
        hub_node="a",
        vip="10.0.0.250/24",
        endpoint="10.0.0.250:51820",
        public_key=system.public_key(key),
        moving_until=_time.time() + 60,
    )

    async def save(_):
        return None

    node = Node(id="b", name="b", address="10.0.0.2", state=NodeState.HEALTHY)
    site = manager.SiteVpn(lambda: doc, save, None, None, lambda _n: R(), lambda: [node])
    assert await site.enforce() == [] and calls == []


def test_moving_an_application_reports_in_the_readers_language(client):
    plan = client.get("/api/workloads/mqtt-broker/move-targets").json()
    target = next(t for t in plan["targets"] if t["fits"])
    bad = client.post(
        "/api/workloads/mqtt-broker/actions",
        json={"action": "move", "host": target["host_id"], "address": "8.8.8.8/24"},
    )
    assert bad.status_code == 422
    job = client.post(
        "/api/workloads/mqtt-broker/actions",
        json={"action": "move", "host": target["host_id"], "address": "10.20.10.60/24"},
    ).json()
    assert approve_and_wait(client, job) == "succeeded"
    stored = client.rt.store.get("workload", "mqtt-broker")
    assert stored["host_id"] == target["host_id"]
    template = stored["i18n"]["message"]
    assert i18n.render(template, "de").startswith(
        i18n.translate(
            "Moved. Stopping took {stop} s; {restart} s later it passed its checks on the new host.",
            "de",
        ).split(" ")[0]
    )
    # Managed addresses are not offered as new hosts.
    task = wait_task(client, client.post("/api/onboarding/scan", json={}).json()["id"])
    assert all(c["address"] != "10.20.10.60" or c["managed"] for c in task["result"]["candidates"])


def test_external_hosts_reach_only_opstend_unless_allowed():
    """Learned from the gateway design: a taken-over external host must not open the LAN."""
    key = system.new_private_key()
    pk = system.public_key(system.new_private_key())
    vpn = manager.Vpn(
        subnet="10.213.0.0/24",
        hub_node="a",
        vip="10.0.0.250/24",
        endpoint="10.0.0.250:51820",
        public_key=system.public_key(key),
        networks=["10.0.0.0/24"],
        peers=[
            manager.Peer(name="vps", public_key=pk, address="10.213.0.2", direction="hub_dials")
        ],
    )
    rules = system.nft_rules(manager.hub_config(vpn, key, targets=["10.0.0.11"]))
    to_hub, through = rules.split("chain forward")
    for chain in (to_hub, through):
        assert chain.index("tcp dport { 8443, 47471 } accept") < chain.index(
            "ip saddr { 10.213.0.2 } drop"
        )
    assert "ip daddr { 10.0.0.11, 10.213.0.1 }" in through
    assert through.index("10.213.0.2 } drop") < through.index('iifname "opstend0" accept\n')
    vpn.peers[0].access = manager.Access.NETWORK
    assert "drop" not in system.nft_rules(manager.hub_config(vpn, key, targets=["10.0.0.11"]))
    with pytest.raises(ValueError):
        system.SystemConfig(role="hub", restricted=["10.0.0.1 } accept; drop"])


async def test_the_hub_is_updated_when_nodes_or_access_change():
    from opstend.adapters.runner import Result, Runner

    applied = []

    class Hub(Runner):
        async def run(self, argv, **kw):
            if argv[-1] == "vpn-apply":
                applied.append(json.loads(kw["input_data"]))
                return Result(argv, 0, "", "")
            state = {
                "role": "hub",
                "peers": [],
                "access": {"restricted": [], "cluster_targets": []},
            }
            return Result(argv, 0, json.dumps(state), "")

    key = system.new_private_key()
    doc = manager.Vpn(
        subnet="10.213.0.0/24",
        hub_node="a",
        vip="10.0.0.250/24",
        endpoint="x:51820",
        public_key=system.public_key(key),
    )

    class Vault:
        def reveal(self, _):
            return key

    node = Node(id="a", name="a", address="10.0.0.2", state=NodeState.HEALTHY)
    site = manager.SiteVpn(lambda: doc, None, Vault(), None, lambda _n: Hub(), lambda: [node])
    assert await site.enforce() == ["a"]
    assert applied[0]["cluster_targets"] == ["10.0.0.2", "10.213.0.1"]


def test_changing_vpn_access_is_a_previewed_job(client):
    task = client.post(
        "/api/onboarding/linux",
        json={
            "address": "1.0.0.40",
            "host_key": "ssh-ed25519 " + "A" * 60,
            "password": "x" * 12,
            "external": True,
        },
    ).json()
    assert wait_task(client, task["id"])["state"] == "done"
    peer = client.get("/api/vpn").json()["vpn"]["peers"][0]
    assert peer["access"] == "cluster"
    job = client.post("/api/vpn/access", json={"peer": peer["name"], "access": "network"}).json()
    assert "whole network" in job["title"]
    assert approve_and_wait(client, job) == "succeeded"
    assert client.get("/api/vpn").json()["vpn"]["peers"][0]["access"] == "network"
    assert (
        client.post("/api/vpn/access", json={"peer": "nobody", "access": "network"}).status_code
        == 404
    )


def test_bootstrap_credentials_are_bound_to_the_verified_host_and_token(client):
    address = "10.20.10.44"
    endpoint = "/api/cluster/host-changes"
    grant = {"operation": "add", "target": address}

    def token(name):
        made = client.post("/api/tokens", json={"name": name, "host_grants": [grant]})
        assert made.status_code == 201, made.text
        return made.json()

    owner, other = token("owner"), token("other")
    identity = client.post(
        "/api/onboarding/fingerprint", json={"kind": "ssh", "address": address}
    ).json()
    secret = "disposable-onboarding-password"
    body = {
        "address": address,
        "token_id": owner["id"],
        "password": secret,
        "fingerprint": identity["fingerprint"],
        "name": "test-stage",
    }
    wrong = client.post(
        "/api/onboarding/bootstrap",
        json={**body, "fingerprint": identity["fingerprint"].swapcase().replace("sha", "SHA")},
    )
    assert wrong.status_code == 409, wrong.text
    stage = client.post("/api/onboarding/bootstrap", json=body)
    assert stage.status_code == 201, stage.text
    request = {**grant, **stage.json()}
    assert (
        client.post(
            endpoint, json=request, headers={"Authorization": f"Bearer {other['token']}"}
        ).status_code
        == 409
    )
    job = client.post(
        endpoint, json=request, headers={"Authorization": f"Bearer {owner['token']}"}
    ).json()
    assert job["state"] == "awaiting_approval"
    assert secret not in str(job)
    assert approve_and_wait(client, job) == "succeeded"
    assert client.rt.store.get("node", "node-test-stage")["address"] == address
    assert (
        client.post(
            endpoint, json=request, headers={"Authorization": f"Bearer {owner['token']}"}
        ).status_code
        == 409
    )


async def test_a_new_nodes_installer_is_told_where_its_web_app_listens(monkeypatch):
    ran: list[tuple[str, ...]] = []

    async def upload(ssh, package):
        return "/tmp/work", "opstend.whl"

    async def install(ssh, work, wheel, *args, join=None):
        ran.append(args)

    async def waited(cluster, name, seconds=180):
        return {"id": f"node-{name}", "host_id": f"linux:{name}"}

    monkeypatch.setattr(linux, "_upload_package", upload)
    monkeypatch.setattr(linux, "_install", install)
    monkeypatch.setattr(linux, "_wait_for_node", waited)
    cluster = FakeCluster([], [])
    for web in ("", "127.0.0.1:18443"):
        req = linux.LinuxRequest(address="10.0.0.9", host_key="k", name="n", web=web)
        await linux.add_linux_host(req, cluster, FakeProgress(), connect=connected)
    assert "--web" not in ran[0]
    assert ran[1][ran[1].index("--web") + 1] == "127.0.0.1:18443"


async def test_an_external_host_must_reach_the_web_app_of_every_node_that_has_one(monkeypatch):
    """The Directory's VM keeps its web app to itself; every other node is still checked."""
    asked: list[str] = []

    async def upload(ssh, package):
        return "/tmp/work", "opstend.whl"

    async def install(ssh, work, wheel, *args, join=None):
        pass

    class Own(FakeSsh):
        async def run(self, command, **kw):
            if command.startswith(linux.REACH):
                asked.append(":".join(command.rsplit(" ", 2)[1:]))
            return await super().run(command, **kw)

    async def probe(address, port):
        return True

    monkeypatch.setattr(linux, "_upload_package", upload)
    monkeypatch.setattr(linux, "_install", install)
    req = linux.LinuxRequest(
        address="10.0.0.9", host_key="k", external=True, vpn="connected", vpn_address="10.9.0.2"
    )
    cluster = FakeCluster(["10.0.0.1", "10.0.0.48"], ["10.0.0.1"])
    await linux._own_vpn(req, cluster, FakeProgress(), Own(), "n", None, probe)
    assert asked == ["10.0.0.1:47471", "10.0.0.1:8443", "10.0.0.48:47471"]


class FakeProgress:
    def plan(self, *titles):
        self.task = type("T", (), {"steps": titles})()

    async def step(self, index, work):
        await work()


class FakeCluster:
    def __init__(self, local, web):
        self.local, self.web = local, web

    def local_addresses(self):
        return self.local

    def web_addresses(self):
        return self.web

    def node_names(self, *, exclude=""):
        return set()

    async def join_token(self, **kw):
        return "token"


class FakeSsh:
    async def run(self, command, **kw):
        out = "1: wg0 inet 10.9.0.2/24" if command.startswith("ip -4") else ""
        return type("R", (), {"code": 0, "stdout": out, "stderr": ""})()

    async def close(self):
        pass


async def connected(*args):
    class Fresh(FakeSsh):
        async def run(self, command, **kw):
            if "arch=" in command:
                out = "arch=x86_64\nos=Debian\nhostname=n\ninit=systemd\nfree_mb=20480\nnet=yes\n"
                return type("R", (), {"code": 0, "stdout": out + "member=no\n", "stderr": ""})()
            return await super().run(command, **kw)

    return Fresh()
