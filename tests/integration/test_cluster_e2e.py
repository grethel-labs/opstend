"""Three real OpsTend processes form a cluster, survive the loss of the leader.

Runs the actual `opstend serve` command with TLS, join tokens and mutual TLS
between the nodes. Takes about a minute; run with `pytest -m cluster`.
"""

import datetime
import ipaddress
import itertools
import json
import os
import shutil
import signal
import socket
import sqlite3
import ssl
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from opstend import i18n, second_factor

pytestmark = pytest.mark.cluster


# Each test worker has ports of its own, below the range the system hands to outgoing
# connections: a port found free here cannot be taken by another test before the node
# binds it (that failed a release run with "address already in use").
_WORKER = int(os.environ.get("PYTEST_XDIST_WORKER", "gw0").removeprefix("gw"))
_PORTS = itertools.count(20000 + 500 * _WORKER)


def free_port() -> int:
    for port in _PORTS:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue  # something else on this machine uses it
        return port
    raise AssertionError("no free port")


def carry_out(client: httpx.Client, answer: httpx.Response) -> str:
    """Approve the job a change of settings prepared, if it did, and wait for its end."""
    if answer.status_code != 202:
        return ""
    job = answer.json()["job"]
    client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    state = ""
    for _ in range(100):
        state = client.get(f"/api/jobs/{job['id']}").json()["job"]["state"]
        if state in ("succeeded", "failed", "rolled_back"):
            break
        time.sleep(0.1)
    return state


def switch_off(client: httpx.Client, policy: dict) -> bool:
    """Take the kill switch off: a job, which a person approves. True once it is off."""
    carry_out(client, client.put("/api/policy", json={**policy, "kill_switch": False}))
    return client.get("/api/policy").json()["kill_switch"] is False


def tls(dir: Path) -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
        .add_extension(
            x509.KeyUsage(True, False, True, False, False, True, False, False, False), True
        )
        .sign(key, hashes.SHA256())
    )
    (dir / "k.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (dir / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(dir / "c.pem"), str(dir / "k.pem")


class Node:
    def __init__(
        self,
        root: Path,
        name: str,
        token: str | None = None,
        labels: dict | None = None,
        env: dict | None = None,
    ):
        self.env = env or {}
        self.dir = root / name
        self.dir.mkdir()
        self.web, self.cluster_port = free_port(), free_port()
        cert, key = tls(self.dir)
        token_file = self.dir / "join-token"
        if token:
            token_file.write_text(token)
        self.cert, self.key = cert, key
        (self.dir / "opstend.yaml").write_text(
            json.dumps(
                {
                    "node": {
                        "id": f"node-{name}",
                        "name": name,
                        "address": "127.0.0.1",
                        "labels": labels or {},
                    },
                    "data_dir": str(self.dir / "data"),
                    "listen": {
                        "web": f"127.0.0.1:{self.web}",
                        "cluster": f"127.0.0.1:{self.cluster_port}",
                    },
                    "cluster": {"join_token_file": str(token_file)},
                }
            )
        )
        self.start()
        self.client = httpx.Client(
            base_url=f"https://127.0.0.1:{self.web}",
            verify=ssl.create_default_context(cafile=cert),  # exactly this node's certificate
            timeout=10,
        )

    def start(self):
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-X",
                "faulthandler",
                "-m",
                "opstend",
                "serve",
                "--config",
                str(self.dir / "opstend.yaml"),
                "--tls-cert",
                self.cert,
                "--tls-key",
                self.key,
            ],
            stdout=open(self.dir / "log", "a"),
            stderr=subprocess.STDOUT,
            env={**os.environ, **self.env},
        )

    def restart_like_systemd(self, timeout=30):
        """The node asks for a restart by exiting with a failure code."""
        code = self.proc.wait(timeout)
        assert code == 75, (code, (self.dir / "log").read_text()[-3000:])
        self.start()
        self.client.cookies.clear()
        self.client.headers.pop("x-csrf-token", None)

    def setup_code(self):
        return (self.dir / "data" / "setup-code").read_text().strip()

    def wait(self, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            try:
                return self.client.get("/api/session").json()
            except httpx.HTTPError:
                time.sleep(0.3)
        raise AssertionError((self.dir / "log").read_text()[-3000:])

    def login(self, **setup_options):
        s = None
        if self.client.get("/api/session").json().get("setup"):
            s = self.client.post(
                "/api/setup",
                json={
                    "username": "admin",
                    "password": "correct horse battery",
                    "code": self.setup_code(),
                    **setup_options,
                },
                # The account speaks the setup page's language; the checks below read German.
                headers={"accept-language": "de-DE"},
            )
        if s is None or s.status_code == 409:
            s = self.client.post(
                "/api/session", json={"username": "admin", "password": "correct horse battery"}
            )
        self.client.headers["x-csrf-token"] = s.json()["csrf"]

    def cluster(self):
        return self.client.get("/api/cluster").json()

    def stop(self):
        self.proc.send_signal(signal.SIGTERM)
        try:
            self.proc.wait(15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            raise AssertionError(f"{self.dir.name} did not stop on SIGTERM") from None


def until(fn, timeout=90, step=1.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = fn()
            if last:
                return last
        except Exception as exc:
            last = exc
        time.sleep(step)
    raise AssertionError(f"condition not met: {last}")


def leader_of(nodes: list[Node], asked: Node) -> Node:
    """The node that leads right now, as `asked` (signed in) knows it. Which one that is
    may change whenever a node stands still for some seconds, so no test takes it for
    granted that the first node still leads.
    """

    def found():
        leads = asked.cluster()["raft"]["leader"]
        return next((n for n in nodes if f"node-{n.dir.name}" == leads), None)

    return until(found, 30, 0.5)


def test_three_nodes_join_and_survive_leader_loss(tmp_path):
    a = Node(tmp_path, "a")
    nodes = [a]
    try:
        a.wait()
        a.login(directory="disabled", secrets="own")
        until(lambda: a.cluster()["raft"]["role"] == "leader", 20)
        original_services = a.client.get("/api/system-services").json()
        token = a.client.post("/api/cluster/tokens").json()["token"]
        b = Node(tmp_path, "b", token)
        nodes.append(b)
        token = a.client.post("/api/cluster/tokens").json()["token"]
        c = Node(tmp_path, "c", token)
        nodes.append(c)
        b.wait()
        c.wait()
        voters = until(
            lambda: len(a.cluster()["raft"]["voters"]) == 3 and a.cluster()["raft"]["voters"]
        )
        assert sorted(voters) == ["node-a", "node-b", "node-c"]
        # Writes on the leader reach the followers.
        policy = a.client.get("/api/policy").json()
        policy["kill_switch"] = True
        assert a.client.put("/api/policy", json=policy).status_code == 200
        b.login()
        c.login()
        until(lambda: b.client.get("/api/policy").json()["kill_switch"] is True, 20)
        # The leader fails; the other two elect a new one and keep accepting writes.
        lost = leader_of(nodes, a)
        lost.stop()
        nodes.remove(lost)
        leader = until(
            lambda: next((n for n in nodes if n.cluster()["raft"]["role"] == "leader"), None), 30
        )
        leader.login()
        assert leader.client.get("/api/directory").json()["mode"] == "disabled"
        assert leader.client.get("/api/secrets").json()["provider"] == "external"
        slots = {s["slot"]: s for s in leader.client.get("/api/system-services").json()}
        for original in original_services:
            if original["slot"] in {"directory", "secrets", "vulnerability-data"}:
                assert slots[original["slot"]]["provider"] == original["provider"]
                assert slots[original["slot"]]["applications"] == original["applications"]
        # Right after an election the first write may wait for the new term to commit.
        until(lambda: switch_off(leader.client, policy), 30)
    finally:
        for n in nodes:
            n.stop()


def test_two_nodes_the_older_works_alone_the_newer_waits_for_a_person(tmp_path):
    """Two nodes: the newer one votes with half a vote. Without it the older one keeps
    working; without the older one the newer one decides nothing until a person
    confirms (`opstend recovery quorum`) that it may carry on alone.
    """
    a = Node(tmp_path, "a")
    nodes = [a]
    try:
        a.wait()
        a.login()
        until(lambda: a.cluster()["raft"]["role"] == "leader", 20)
        answer = a.client.post("/api/cluster/tokens").json()

        # The account speaks German (see Node.login).
        def german(text, **params):
            return i18n.render({"t": text, "p": params}, "de")

        assert answer["warnings"] == [
            german(
                "The new node becomes the second controller, with half a vote. If it fails, "
                "{name} keeps working. If {name} fails, the cluster stops until it is back, or "
                "until you confirm that the new node may continue without it.",
                name="a",
            )
        ]
        b = Node(tmp_path, "b", answer["token"])
        nodes.append(b)
        b.wait()
        raft = until(lambda: (r := a.cluster()["raft"])["weak"] == "node-b" and r, 120)
        assert sorted(raft["voters"]) == ["node-a", "node-b"]
        assert raft["votes"] == {"node-a": 1.0, "node-b": 0.5}
        texts = {o["node"]: o["text"] for o in a.cluster()["if_fails"]}
        assert texts["node-b"] == german("If {name} fails, {others} keeps working.", name="b",
                                         others="a")  # fmt: skip
        assert texts["node-a"] == german(
            "If {name} fails, the cluster stops until it is back, or until you confirm that "
            "{others} may continue without it.",
            name="a",
            others="b",
        )
        # A second connection code changes nothing about a tie: no warning.
        assert a.client.post("/api/cluster/tokens").json()["warnings"] == []

        # The newer one goes away: the older one keeps deciding.
        b.stop()
        policy = a.client.get("/api/policy").json()
        policy["kill_switch"] = True
        assert a.client.put("/api/policy", json=policy).status_code == 200
        time.sleep(15)  # longer than a voter may be silent (RaftConfig.silent_after)
        assert a.cluster()["raft"]["quorum"] is True
        assert switch_off(a.client, policy)
        b.start()
        b.wait()
        b.login()
        until(lambda: b.client.get("/api/policy").json()["kill_switch"] is False, 60)

        # The older one goes away: the newer one decides nothing alone ...
        a.stop()
        nodes.remove(a)
        until(lambda: b.cluster()["raft"]["quorum"] is False, 60)
        time.sleep(10)  # well past any election timeout
        assert b.cluster()["raft"]["role"] != "leader"
        policy["kill_switch"] = True
        # A write waits up to ten seconds for a leader, then is refused.
        assert b.client.put("/api/policy", json=policy, timeout=30).status_code == 503
        # ... until a person confirms that it may carry on alone.
        b.stop()
        done = subprocess.run(
            [sys.executable, "-m", "opstend", "recovery", "quorum",
             "--config", str(b.dir / "opstend.yaml"), "--yes"],
            capture_output=True, text=True, timeout=60,
        )  # fmt: skip
        assert done.returncode == 0, done.stdout + done.stderr
        assert "Given up for now: node-a" in done.stdout
        b.start()
        b.client.cookies.clear()
        b.client.headers.pop("x-csrf-token", None)
        b.wait()
        b.login()
        raft = until(lambda: (r := b.cluster()["raft"])["role"] == "leader" and r, 60)
        assert raft["voters"] == ["node-b"] and raft["quorum"] is True
        until(lambda: b.client.put("/api/policy", json=policy).status_code == 200, 30)
    finally:
        for n in nodes:
            n.stop()


def test_fresh_nodes_connect_from_their_own_web_app_and_from_the_cluster(tmp_path):
    """The two ways without a terminal, plus the API token and `opstend apply` paths."""
    a = Node(tmp_path, "a")
    nodes = [a]
    try:
        a.wait()
        assert (
            a.client.post(
                "/api/setup",
                json={"username": "eve", "password": "x" * 20, "code": "AAAA-AAAA-AAAA"},
            ).status_code
            == 403
        ), "without the setup code nobody can claim a fresh node"
        a.login()
        until(lambda: a.cluster()["raft"]["role"] == "leader", 20)

        # 1. The new node's web app: its setup code plus a connection code from the cluster.
        b = Node(tmp_path, "b")
        nodes.append(b)
        assert b.wait()["setup"] is True
        token = a.client.post("/api/cluster/tokens").json()["token"]
        wrong = b.client.post(
            "/api/setup/join", json={"code": "ZZZZ-ZZZZ-ZZZZ", "connection_code": token}
        )
        assert wrong.status_code == 403
        garbage = b.client.post(
            "/api/setup/join", json={"code": b.setup_code(), "connection_code": "nonsense"}
        )
        assert garbage.status_code == 409 and "malformed" in garbage.json()["detail"]
        assert b.wait()["setup"] is True, "a failed attempt changes nothing"
        done = b.client.post(
            "/api/setup/join", json={"code": b.setup_code(), "connection_code": token}
        )
        assert done.status_code == 200, done.text
        b.restart_like_systemd()
        b.wait()
        until(lambda: b.client.get("/api/session").json().get("joining") is not True, 60)
        session = b.client.get("/api/session").json()
        assert session["setup"] is False, "a member can never be claimed again"
        b.login()  # with the account of the first node
        until(
            lambda: any(
                n["id"] == "node-b" and n["state"] == "healthy" for n in a.cluster()["nodes"]
            )
        )

        # 2. From the cluster: an API token and `opstend apply` connect a third node.
        c = Node(tmp_path, "c")
        nodes.append(c)
        c.wait()
        made = a.client.post("/api/tokens", json={"name": "ci", "role": "admin", "days": 1})
        assert made.status_code == 201, made.text
        fingerprint = subprocess.run(
            [
                sys.executable,
                "-m",
                "opstend",
                "fingerprint",
                "https",
                "127.0.0.1",
                "--port",
                str(c.web),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        a_fingerprint = subprocess.run(
            [
                sys.executable,
                "-m",
                "opstend",
                "fingerprint",
                "https",
                "127.0.0.1",
                "--port",
                str(a.web),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        (tmp_path / "c.code").write_text(c.setup_code())
        (tmp_path / "cluster.yaml").write_text(
            "opstend: opstend/v1\n"
            "nodes:\n"
            f'  - address: 127.0.0.1\n    port: {c.web}\n    fingerprint: "{fingerprint}"\n'
            "    name: c\n    setup_code: {file: c.code}\n"
        )
        command = [
            sys.executable,
            "-m",
            "opstend",
            "apply",
            "-f",
            str(tmp_path / "cluster.yaml"),
            "--url",
            f"https://127.0.0.1:{a.web}",
            "--fingerprint",
            a_fingerprint,
            "--yes",
        ]
        env = {**os.environ, "OPSTEND_TOKEN": made.json()["token"]}
        running = subprocess.Popen(
            command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        try:
            c.restart_like_systemd(60)
        except subprocess.TimeoutExpired:
            running.kill()
            raise AssertionError(running.communicate()[0]) from None
        output, _ = running.communicate(timeout=120)
        assert running.returncode == 0, output
        assert "✓ nodes/c" in output, output
        again = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
        assert "0 change(s)" in again.stdout, again.stdout + again.stderr
        until(lambda: len(a.cluster()["raft"]["voters"]) == 3)
    finally:
        for n in nodes:
            n.stop()


def certificate(node: Node) -> x509.Certificate:
    return x509.load_pem_x509_certificate((node.dir / "data" / "cluster" / "node.crt").read_bytes())


def as_node(identity_dir: Path, url: str, path: str, body: dict) -> httpx.Response:
    """Talk to a cluster port with a node's certificate, as that machine could."""
    context = ssl.create_default_context(cafile=str(identity_dir / "ca.crt"))
    context.load_cert_chain(str(identity_dir / "node.crt"), str(identity_dir / "node.key"))
    context.check_hostname = False
    with httpx.Client(verify=context, timeout=10) as client:
        return client.post(f"{url}{path}", json=body)


def test_certificates_renew_the_ca_spreads_and_a_removed_node_is_locked_out(tmp_path):
    a = Node(tmp_path, "a")
    nodes = [a]
    try:
        a.wait()
        a.login()
        until(lambda: a.cluster()["raft"]["role"] == "leader", 20)
        others = []
        for name in ("b", "c"):
            token = a.client.post("/api/cluster/tokens").json()["token"]
            node = Node(tmp_path, name, token)
            nodes.append(node)
            node.wait()
            others.append(node)
        b, c = others
        until(lambda: len(a.cluster()["raft"]["voters"]) == 3, 90)

        # The CA key reaches the other voters, so that the founder is not irreplaceable.
        for node in (b, c):
            until(lambda n=node: (n.dir / "data" / "cluster" / "ca.key").exists(), 150, 3)
        founder_key = (a.dir / "data" / "cluster" / "ca.key").read_bytes()
        assert (b.dir / "data" / "cluster" / "ca.key").read_bytes() == founder_key
        assert (b.dir / "data" / "cluster" / "ca.key").stat().st_mode & 0o777 == 0o600

        # A node renews its certificate while running, and keeps taking part.
        old = certificate(b)
        b.stop()
        config = json.loads((b.dir / "opstend.yaml").read_text())
        config["cluster"]["renew_within_days"] = 90
        (b.dir / "opstend.yaml").write_text(json.dumps(config))
        b.start()
        until(lambda: certificate(b).serial_number != old.serial_number, 90)
        assert certificate(b).public_key().public_numbers() == old.public_key().public_numbers()
        b.wait()
        b.client.cookies.clear()
        b.client.headers.pop("x-csrf-token", None)
        b.login()
        policy = a.client.get("/api/policy").json()
        policy["kill_switch"] = True
        assert b.client.put("/api/policy", json=policy).status_code == 200, "writes forward"
        until(
            lambda: any(
                n["id"] == "node-b" and n["state"] == "healthy" for n in a.cluster()["nodes"]
            )
        )

        # One that does not lead is removed (the leader cannot be). It keeps a
        # certificate that is still valid, and is refused.
        leader = leader_of(nodes, a)
        removed, kept = (c, b) if leader is not c else (b, c)
        gone, stays = f"node-{removed.dir.name}", f"node-{kept.dir.name}"
        leads_now = f"node-{leader.dir.name}"
        stolen = tmp_path / "stolen"
        stolen.mkdir()
        for name in ("ca.crt", "node.crt", "node.key"):
            (stolen / name).write_bytes((removed.dir / "data" / "cluster" / name).read_bytes())
        leader_url = f"https://127.0.0.1:{leader.cluster_port}"
        heartbeat = {"id": gone, "version": "x"}
        assert as_node(stolen, leader_url, "/cluster/heartbeat", heartbeat).status_code == 200
        other = {"id": stays, "version": "x"}
        assert as_node(stolen, leader_url, "/cluster/heartbeat", other).status_code == 403
        found = a.client.get(f"/api/cluster/nodes/{gone}/removal").json()
        assert not found["blockers"], found
        leading = a.client.get(f"/api/cluster/nodes/{leads_now}/removal").json()
        leads = i18n.translate(
            "{name} leads the cluster right now. Stop OpsTend on it; another node takes over "
            "within a minute. Then remove it.",
            "de",
        ).split("{name}")[1][:20]
        assert any(leads in x for x in leading["blockers"]), leading
        job = a.client.post(f"/api/cluster/nodes/{gone}/remove").json()
        assert (
            a.client.post(
                f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]}
            ).status_code
            == 200
        )
        # It loses its vote. With two members left the planner may go on to one voter:
        # two votes would stop everything when either machine is gone.
        until(lambda: {leads_now} <= set(a.cluster()["raft"]["voters"]) <= {"node-a", stays}, 60)
        until(lambda: [n["id"] for n in a.cluster()["nodes"]].count(gone) == 0, 60)
        for url in (f"https://127.0.0.1:{n.cluster_port}" for n in (a, kept)):
            for path, body in (
                ("/cluster/heartbeat", heartbeat),
                ("/cluster/propose", {"op": "noop"}),
                ("/cluster/exec", {"argv": ["uname"]}),
                ("/cluster/certificate/ca-key", {}),
                ("/cluster/raft/vote", {}),
            ):
                response = as_node(stolen, url, path, body)
                assert response.status_code == 403, (url, path, response.text)
                assert "removed" in response.json()["detail"]
        # The removed machine learns it, and the rest carries on without it.
        until(lambda: removed.client.get("/api/session").json().get("removed") is True, 60)
        assert switch_off(a.client, policy)
    finally:
        for n in nodes:
            n.stop()


def test_a_node_at_another_site_keeps_no_copy_of_the_cluster(tmp_path):
    """It carries out; it holds no accounts, no tokens, no secrets and no key to them."""
    a = Node(tmp_path, "a")
    nodes = [a]
    try:
        a.wait()
        a.login()
        until(lambda: a.cluster()["raft"]["role"] == "leader", 20)
        made = a.client.post("/api/tokens", json={"name": "ci", "role": "admin", "days": 1})
        assert made.status_code == 201, made.text
        token = a.client.post("/api/cluster/tokens").json()["token"]
        far = Node(tmp_path, "far", token, labels={"external": "yes"})
        nodes.append(far)
        far.wait()

        def listed():
            found = {n["id"]: n for n in a.cluster()["nodes"]}.get("node-far", {})
            return found.get("state") == "healthy" and found

        until(listed)
        assert "node-far" not in a.cluster()["raft"]["voters"]
        data = far.dir / "data"

        def held():
            with sqlite3.connect(f"file:{data / 'state.db'}?mode=ro", uri=True) as db:
                kinds = {k for (k,) in db.execute("SELECT DISTINCT kind FROM docs")}
                meta = {k for (k,) in db.execute("SELECT key FROM meta")}
            return kinds and (kinds, meta)

        kinds, meta = until(held, 30)
        assert kinds <= {"node", "host", "workload", "adapter", "service"}, kinds
        # The automation policy goes along (see selfmanage.island); nothing in it is secret.
        # And where the secrets are kept, so that it reads its own applications' secrets.
        allowed = {"peers", "revoked_nodes", "site.name", "disaster.latest", "policy"}
        assert meta <= allowed | {"secrets.provider"}, meta
        with sqlite3.connect(f"file:{data / 'state.db'}?mode=ro", uri=True) as db:
            where = db.execute("SELECT value FROM meta WHERE key='secrets.provider'").fetchone()
        if where:  # nothing in it signs anybody in
            assert set(json.loads(where[0])) <= {"provider", "address", "ca_pem", "active"}
        assert not (data / "cluster" / "data.key").exists()
        assert not (data / "cluster" / "ca.key").exists()
        with sqlite3.connect(f"file:{a.dir / 'data' / 'state.db'}?mode=ro", uri=True) as db:
            rows = db.execute("SELECT data FROM docs WHERE kind IN ('user','token')").fetchall()
        private = [
            v
            for (text,) in rows
            for v in json.loads(text).values()
            if isinstance(v, str) and len(v) > 30
        ]
        assert private, "the leader has password hashes and token keys to look for"
        for file in data.glob("*.db*"):
            raw = file.read_bytes()
            for value in private:
                assert value.encode() not in raw, (file.name, value[:12])
        session = far.client.get("/api/session").json()
        assert session["managed_by"], "its web app points to the controller"
        assert far.client.get("/api/users").status_code in (401, 403)
        # It hears of changes, and still works after a restart.
        again = a.client.post("/api/cluster/tokens").json()["token"]
        b = Node(tmp_path, "b", again)
        nodes.append(b)
        b.wait()

        def knows_b():
            with sqlite3.connect(f"file:{data / 'state.db'}?mode=ro", uri=True) as db:
                return db.execute("SELECT 1 FROM docs WHERE kind='node' AND id='node-b'").fetchone()

        until(knows_b, 40)
        before = listed()["last_seen"]
        far.stop()
        far.start()
        far.client.cookies.clear()
        far.wait()
        until(lambda: (n := listed()) and n["last_seen"] > before, 60)
        assert not (data / "cluster" / "data.key").exists()
    finally:
        for n in nodes:
            n.stop()


def test_the_data_key_is_replaced_while_a_controller_is_away(tmp_path):
    """The stored second factor stays readable everywhere: on the controllers that were
    there and on the one that was away; the node at another site never gets a key.
    """
    password = "correct horse battery"
    a = Node(tmp_path, "a")
    nodes = [a]
    try:
        a.wait()
        a.login()
        until(lambda: a.cluster()["raft"]["role"] == "leader", 20)
        others = {}
        for name, labels in (("b", {}), ("c", {}), ("far", {"external": "yes"})):
            token = a.client.post("/api/cluster/tokens").json()["token"]
            others[name] = Node(tmp_path, name, token, labels=labels)
            nodes.append(others[name])
        b, c, far = others["b"], others["c"], others["far"]
        for n in (b, c, far):
            n.wait()
        until(lambda: len(a.cluster()["raft"]["voters"]) == 3)
        started = a.client.post("/api/account/second-factor", json={"password": password})
        key = started.json()["key"]
        confirmed = a.client.post(
            "/api/account/second-factor/confirm",
            json={"code": second_factor.code_at(key, int(time.time() // 30) - 1)},
        )
        assert confirmed.status_code == 200, confirmed.text

        def main_key(node):
            return (node.dir / "data" / "cluster" / "data.key").read_bytes()

        old = main_key(a)
        until(lambda: main_key(c) == old, 20)
        c.stop()
        nodes.remove(c)
        signed_in = a.client.post(
            "/api/session",
            json={
                "username": "admin",
                "password": password,
                "code": second_factor.code_at(key, int(time.time() // 30)),
            },
        )
        assert signed_in.status_code == 200, signed_in.text
        a.client.headers["x-csrf-token"] = signed_in.json()["csrf"]
        asked = a.client.post("/api/data-key/replace", json={"your_password": password})
        assert asked.status_code == 200, asked.text

        def replaced():
            found = a.client.get("/api/data-key").json()
            return not found["rotating"] and found["rotated_at"] and found

        until(replaced, 90)
        until(lambda: main_key(a) != old and main_key(b) == main_key(a), 30)
        new = main_key(a)

        c.start()
        nodes.append(c)
        c.client.cookies.clear()
        c.client.headers.pop("x-csrf-token", None)
        c.wait()
        until(lambda: main_key(c) == new, 60)
        # Every controller drops the old key once nothing needs it.
        for n in (a, b, c):
            until(lambda n=n: not list((n.dir / "data" / "cluster" / "keys").glob("*")), 30)
        assert not (far.dir / "data" / "cluster" / "data.key").exists()
        assert not (far.dir / "data" / "cluster" / "keys").exists()
        # The node that was away reads the stored secret with the new key. A code works
        # once, so wait for one that was not used yet.
        step = int(time.time() // 30)
        until(lambda: int(time.time() // 30) > step, 31, 0.5)
        answer = c.client.post(
            "/api/session",
            json={
                "username": "admin",
                "password": password,
                "code": second_factor.code_at(key, int(time.time() // 30)),
            },
        )
        assert answer.status_code == 200, answer.text
    finally:
        for n in nodes:
            n.stop()


def test_a_controller_without_its_vote_comes_back_from_a_snapshot_and_catches_up(tmp_path):
    """What going back to a Proxmox snapshot does to a node that gave its vote away first
    (`cluster.lent_votes`): its data is as old as the snapshot, the cluster decided more
    meanwhile. It must catch up, not vote, and leave the cluster healthy.
    """
    a = Node(tmp_path, "a")
    nodes = [a]
    try:
        a.wait()
        a.login()
        until(lambda: a.cluster()["raft"]["role"] == "leader", 20)
        for name in ("b", "c", "d"):
            token = a.client.post("/api/cluster/tokens").json()["token"]
            nodes.append(Node(tmp_path, name, token))
        for n in nodes[1:]:
            n.wait()
        until(lambda: len(a.cluster()["raft"]["voters"]) == 3, 120)
        voters = a.cluster()["raft"]["voters"]
        target = next(n for n in nodes[1:] if f"node-{n.dir.name}" in voters)
        node_id = f"node-{target.dir.name}"
        # Its vote goes away the same way a loan takes it: the cluster changes who votes.
        put = a.client.put(f"/api/cluster/nodes/{node_id}/controller", json={"may": False})
        assert carry_out(a.client, put) == "succeeded", put.text
        until(lambda: node_id not in a.cluster()["raft"]["voters"], 60)
        until(lambda: len(a.cluster()["raft"]["voters"]) == 3, 60)  # another one stands in
        target.login()
        # The snapshot is taken only once the node's own copy says that it does not vote.
        until(lambda: node_id not in target.cluster()["raft"]["voters"], 30)
        target.proc.send_signal(signal.SIGSTOP)
        snapshot = tmp_path / "snapshot"
        try:
            shutil.copytree(target.dir / "data", snapshot)
        finally:
            target.proc.send_signal(signal.SIGCONT)
        # The update runs; the cluster decides more meanwhile.
        policy = a.client.get("/api/policy").json()
        policy["kill_switch"] = True
        assert a.client.put("/api/policy", json=policy).status_code == 200
        before = a.cluster()["raft"]
        index = before["commit_index"]
        # The update failed: the machine goes back to its snapshot and starts again.
        target.proc.kill()
        target.proc.wait(10)
        shutil.rmtree(target.dir / "data")
        shutil.copytree(snapshot, target.dir / "data")
        log_start = (target.dir / "log").stat().st_size
        target.start()
        target.client.cookies.clear()
        target.client.headers.pop("x-csrf-token", None)
        target.wait()
        target.login()
        until(lambda: target.client.get("/api/policy").json()["kill_switch"] is True, 60)
        raft = target.cluster()["raft"]
        assert raft["commit_index"] >= index and node_id not in raft["voters"]
        now = a.cluster()["raft"]
        # Its return started no election: same term, same leader, and it follows.
        assert (now["term"], now["leader"]) == (before["term"], before["leader"]), (before, now)
        assert now["quorum"] and node_id not in now["voters"] and now["leader"] != node_id
        assert raft["role"] == "follower" and raft["leader"] == now["leader"]
        # Decisions made after its return reach it too.
        assert switch_off(a.client, policy)
        until(lambda: target.client.get("/api/policy").json()["kill_switch"] is False, 30)
        after = (target.dir / "log").read_text()[log_start:]
        assert "Traceback" not in after, after[-3000:]
    finally:
        for n in nodes:
            n.stop()


def test_a_node_cut_off_looks_after_its_own_machine_and_reports_back(tmp_path):
    """Island mode with three real processes: a node at another site loses every
    controller, repairs its own application within the automation policy, and hands
    its journal to the cluster's history once the controllers are back.
    """
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    socket_path, app_port = tmp_path / "agent.sock", free_port()
    agent = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).with_name("fake_agent.py")),
            str(socket_path),
            str(app_port),
            str(agent_dir),
        ],
        stdout=open(tmp_path / "agent.log", "a"),
        stderr=subprocess.STDOUT,
    )
    until(socket_path.exists, 20, 0.2)
    a = Node(tmp_path, "a")
    nodes = [a]
    try:
        a.wait()
        a.login()
        until(lambda: a.cluster()["raft"]["role"] == "leader", 20)
        token = a.client.post("/api/cluster/tokens").json()["token"]
        b = Node(tmp_path, "b", token)
        nodes.append(b)
        b.wait()
        token = a.client.post("/api/cluster/tokens").json()["token"]
        far = Node(
            tmp_path,
            "far",
            token,
            labels={"external": "yes"},
            env={"OPSTEND_AGENT_SOCKET": str(socket_path)},
        )
        nodes.append(far)
        far.wait()

        def far_machine():
            node = {n["id"]: n for n in a.cluster()["nodes"]}.get("node-far", {})
            return node.get("state") == "healthy" and node.get("host_id") == "linux:far"

        until(far_machine, 90)
        # An application of the far machine, as an installation would have stored it.
        shop = {
            "id": "shop",
            "name": "Shop",
            "state": "running",
            "host_id": "linux:far",
            "services": [{"name": "app", "image": "example.org/shop:1"}],
            "tests": [{"service": "app", "port": app_port, "path": "/"}],
        }
        identity = a.dir / "data" / "cluster"
        put = {"op": "put", "kind": "workload", "id": "shop", "data": shop}

        def stored():
            url = f"https://127.0.0.1:{leader_of(nodes, a).cluster_port}"
            return as_node(identity, url, "/cluster/propose", put).status_code == 200

        until(stored, 30)

        def healthy():
            services = {s["id"]: s for s in a.client.get("/api/services").json()}
            return services.get("wl-shop", {}).get("health") == "ok"

        until(healthy, 120, 2)

        # Every controller goes away: the far node is cut off.
        for n in (a, b):
            n.stop()
            nodes.remove(n)
        cut_off = until(lambda: far.client.get("/api/session").json().get("island"), 150, 2)
        assert cut_off["since"] and cut_off["state_from"]
        # The application hangs: it still runs but fails its check.
        (agent_dir / "broken").touch()
        until(lambda: (agent_dir / "restarts").exists(), 150, 2)

        def restart_recorded():
            # The agent writes its file while the repair is still under way; the record
            # names the restart only once the repair has returned.
            record = json.loads((far.dir / "data" / "island.json").read_text())
            found = [e["kind"] for e in record["entries"]]
            return "restart" in found and found

        kinds = until(restart_recorded, 150, 2)
        # Once, and with the time to end that every stop gives.
        assert (agent_dir / "restarts").read_text().splitlines() == ["--time 30 shop-app"]
        assert kinds[0] == "entered" and "check_failed" in kinds and "restart" in kinds, kinds
        assert stat_mode(far.dir / "data" / "island.json") == 0o600

        # The far node restarts while still cut off: the same island goes on, with the
        # same time and no word of having reached the cluster.
        far.stop()
        far.start()
        far.wait(60)
        for _ in range(10):
            banner = far.client.get("/api/session").json().get("island")
            assert banner and banner["since"] == cut_off["since"], banner
            time.sleep(1)
        journal = json.loads((far.dir / "data" / "island.json").read_text())
        assert journal["since"] == cut_off["since"] and not journal["until"], journal
        assert "left" not in [e["kind"] for e in journal["entries"]], journal["entries"]

        # The controllers come back: the island ends and hands its journal back.
        for n in (a, b):
            n.start()
            n.client.cookies.clear()
            n.client.headers.pop("x-csrf-token", None)
            nodes.append(n)
        a.wait(60)
        until(lambda: far.client.get("/api/session").json().get("island") is None, 120, 2)
        a.login()

        def recorded():
            history = a.client.get("/api/island").json()["history"]
            return [e for e in history if e["node"] == "node-far" and e["kind"] == "restart"]

        restart = until(recorded, 120, 2)[0]
        assert restart["workload"] == "shop" and restart["text"]
        until(lambda: not json.loads((far.dir / "data" / "island.json").read_text())["entries"])
        # The leader that took the journal wrote it into its log, once.
        b.wait(60)
        b.login()
        events = [e for n in (a, b) for e in n.client.get("/api/events?limit=500").json()]
        restarts = [e for e in events if e["action"] == "island.restart"]
        assert len(restarts) == 1 and restarts[0]["target"] == "workload/shop", restarts
        assert "far" in restarts[0]["detail"]["title"]
        # Health reports are written again.
        until(healthy, 120, 2)
    finally:
        for n in nodes:
            n.stop()
        agent.terminate()
        agent.wait(10)


def stat_mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def test_no_second_machine_is_restored_as_a_controller_that_still_runs(tmp_path):
    """The guard on the real path: `opstend recovery restore` on a fresh machine, with a
    real copy, against real controllers. While the cluster works nothing is restored;
    without a leader, a controller that answers, or that another one heard from just
    now, is not restored a second time; with nobody left it goes on and says so.
    """
    a = Node(tmp_path, "a")
    nodes = [a]
    try:
        a.wait()
        a.login()
        until(lambda: a.cluster()["raft"]["role"] == "leader", 20)
        for name in ("b", "c"):
            token = a.client.post("/api/cluster/tokens").json()["token"]
            nodes.append(Node(tmp_path, name, token))
        until(lambda: len(a.cluster()["raft"]["voters"]) == 3)
        kit = a.client.post("/api/disaster/kit", json={"your_password": "correct horse battery"})
        assert kit.status_code == 200, kit.text
        (tmp_path / "code").write_text(kit.json()["code"])
        copy = until(lambda: (r := a.client.get("/api/disaster/copy")).status_code == 200 and r)
        (tmp_path / "copy.opr").write_bytes(copy.content)
        fresh = tmp_path / "fresh"
        (fresh / "data").mkdir(parents=True)
        (fresh / "opstend.yaml").write_text(
            json.dumps(
                {
                    "node": {"id": "node-fresh", "name": "fresh", "address": "127.0.0.1"},
                    "data_dir": str(fresh / "data"),
                    "listen": {
                        "web": f"127.0.0.1:{free_port()}",
                        "cluster": f"127.0.0.1:{free_port()}",
                    },
                }
            )
        )

        # Whoever leads is the one left over below; `other` is the one that is restored.
        leader = leader_of(nodes, a)
        leader.login()
        other, third = [n for n in nodes if n is not leader]

        def restore():
            return subprocess.run(
                [sys.executable, "-m", "opstend", "recovery", "restore", str(tmp_path / "copy.opr"),
                 "--as", other.dir.name, "--code-file", str(tmp_path / "code"),
                 "--config", str(fresh / "opstend.yaml"), "--yes"],
                capture_output=True, text=True, timeout=60,
            )  # fmt: skip

        def refused(words):
            done = restore()
            assert done.returncode == 1 and words in done.stderr, done.stdout + done.stderr
            assert not (fresh / "data" / "cluster").exists(), "nothing was written"

        refused(f"The cluster still works: {leader.dir.name} leads it with 3 of 3 controllers.")
        # Two of three gone: the leader is left without a majority, and heard from the
        # other one just now.
        third.stop()
        other.stop()
        nodes.remove(other)
        nodes.remove(third)
        until(lambda: leader.cluster()["raft"]["quorum"] is False, 60)
        refused(f" heard from {other.dir.name} at 127.0.0.1 ")
        # It is back, alone, and the leader is gone: it answers as itself.
        other.start()
        nodes.append(other)
        leader.stop()
        nodes.remove(leader)
        other.wait()
        refused(f"{other.dir.name} still answers at 127.0.0.1 as this controller")
        # Nobody is left: it goes on, and says that it could not check.
        other.stop()
        nodes.remove(other)
        done = restore()
        assert done.returncode == 0, done.stdout + done.stderr
        assert f"Could not check whether another machine already is {other.dir.name}" in done.stdout
        assert f"This machine is now the controller '{other.dir.name}'" in done.stdout
    finally:
        for n in nodes:
            n.stop()


def test_a_lost_controller_is_replaced_in_the_working_cluster(tmp_path):
    """What the refusal above tells a person to do: remove the lost controller under
    Cluster and roles, connect a new machine, and it gets the vote by itself.
    """
    a = Node(tmp_path, "a")
    nodes = [a]
    try:
        a.wait()
        a.login()
        until(lambda: a.cluster()["raft"]["role"] == "leader", 20)
        for name in ("b", "c"):
            token = a.client.post("/api/cluster/tokens").json()["token"]
            nodes.append(Node(tmp_path, name, token))
        b, c = nodes[1:]
        until(lambda: len(a.cluster()["raft"]["voters"]) == 3)
        # One that does not lead is lost: the leader cannot be removed right away.
        lost, kept = (b, c) if leader_of(nodes, a) is not b else (c, b)
        gone = f"node-{lost.dir.name}"
        lost.stop()
        nodes.remove(lost)
        found = a.client.get(f"/api/cluster/nodes/{gone}/removal").json()
        assert not found["blockers"], found
        job = a.client.post(f"/api/cluster/nodes/{gone}/remove").json()
        approved = a.client.post(
            f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]}
        )
        assert approved.status_code == 200, approved.text
        until(lambda: gone not in [n["id"] for n in a.cluster()["nodes"]], 60)
        token = a.client.post("/api/cluster/tokens").json()["token"]
        nodes.append(Node(tmp_path, "d", token))
        until(
            lambda: (
                sorted(a.cluster()["raft"]["voters"])
                == sorted(["node-a", f"node-{kept.dir.name}", "node-d"])
            ),
            150,
        )
    finally:
        for n in nodes:
            n.stop()
