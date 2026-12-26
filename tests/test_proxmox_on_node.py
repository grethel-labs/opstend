"""A Linux host OpsTend runs on that is a Proxmox VE server: noticed by its agent, added as
a Proxmox system through a fixed root command, without anybody's root password, and its
packages counted once."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from opstend.adapters import linux
from opstend.adapters import proxmox as pve_adapter
from opstend.adapters.base import Inventory
from opstend.adapters.runner import Result
from opstend.agent import check
from opstend.agent_rules import OWN_COMMAND
from opstend.cluster.consensus import Role
from opstend.config import Config
from opstend.core.jobs import JobState
from opstend.core.models import Health, Host, Platform, Update
from opstend.onboarding.proxmox import PRIVILEGES, ROLE, TOKEN_NAME, USER
from opstend.proxmox import hostside, on_node
from opstend.runtime import Runtime
from opstend.workloads.plan import OPSTEND
from test_host_facts import Machine


def certificate(name: str) -> str:
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(key.public_key()).serial_number(1)
        .not_valid_before(now).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )  # fmt: skip
    return cert.public_bytes(serialization.Encoding.PEM).decode()


CA, LEAF = certificate("Proxmox Virtual Environment"), certificate("cn-0001")


# --- noticing it ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "version"),
    [
        ("installed 9.2.2", "9.2.2"),
        ("installed 8.4.1\n", "8.4.1"),
        ("config-files 8.4.1", ""),  # removed, its configuration kept
        ("", ""),
    ],
)
def test_the_version_of_proxmox_ve_comes_from_its_package(text, version):
    assert linux.parse_pve_manager(text) == version


class ProxmoxMachine(Machine):
    def __init__(self, answer="installed 9.2.2", code=0, **kw):
        super().__init__(**kw)
        self.answer, self.code = answer, code

    async def run(self, argv, check=True, **kw):
        if argv == ["cat", "/etc/os-release"]:
            return Result(argv, 0, 'ID=debian\nPRETTY_NAME="Debian 13"\n', "")
        if argv == linux.PVE_QUERY:
            return Result(argv, self.code, self.answer, "")
        return await super().run(argv, check=check, **kw)


async def facts_of(machine) -> str | None:
    found = await linux.Linux("linux:box", "10.0.0.5", machine).inventory()  # type: ignore[arg-type]
    assert found.hosts[0].facts is not None
    return found.hosts[0].facts.proxmox


async def test_the_agent_says_whether_its_machine_is_a_proxmox_ve_server():
    assert await facts_of(ProxmoxMachine()) == "9.2.2"
    # dpkg-query exits 1 for a package it never heard of: read, and it is none.
    assert await facts_of(ProxmoxMachine(answer="", code=1)) == ""


def test_the_agent_asks_dpkg_for_the_one_package_and_runs_the_token_command_bare():
    check(linux.PVE_QUERY)
    check([OWN_COMMAND, "proxmox-token"])
    for argv in (
        [OWN_COMMAND, "proxmox-token", "--user", "root@pam"],
        ["pveum", "user", "token", "add", "root@pam", "x"],
        ["pvesh", "get", "/access/ticket"],
    ):
        with pytest.raises(PermissionError):
            check(argv)


# --- the root command -----------------------------------------------------------------


class Pve:
    """pveum, pvesh and pveversion as a Proxmox VE server answers them."""

    def __init__(self, role=False, user=False, token=False, cluster=None, tokens=None):
        self.role, self.user, self.cluster = role, user, cluster
        self.tokens: list[str] = list(tokens if tokens is not None else [TOKEN_NAME] * token)
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> str:
        self.calls.append(argv)
        args = [a for a in argv if a not in ("--output-format", "json")]
        if args == ["pveversion"]:
            return "pve-manager/9.2.2/b9984c6d90a4bd80 (running kernel: 7.0.2-6-pve)\n"
        if args == ["pvesh", "get", "/cluster/status"]:
            nodes = [{"type": "node", "name": "cn-0001", "ip": "10.10.1.3", "local": 1,
                      "online": 1}]  # fmt: skip
            if self.cluster:
                nodes += [{"type": "cluster", "name": self.cluster},
                          {"type": "node", "name": "cn-0002", "ip": "10.10.1.4", "online": 1}]  # fmt: skip
            return json.dumps(nodes)
        if args == ["pveum", "role", "list"]:
            return json.dumps([{"roleid": "PVEAdmin"}] + ([{"roleid": ROLE}] if self.role else []))
        if args == ["pveum", "user", "list"]:
            return json.dumps([{"userid": "root@pam"}] + ([{"userid": USER}] if self.user else []))
        if args == ["pveum", "user", "token", "list", USER]:
            return json.dumps([{"tokenid": t} for t in self.tokens])
        if args[:4] == ["pveum", "user", "token", "add"]:
            assert args[5] not in self.tokens, "pveum refuses a token that exists"
            self.tokens.append(args[5])
            return json.dumps({"full-tokenid": f"{args[4]}!{args[5]}", "value": "s3cret"})
        if args[:4] == ["pveum", "user", "token", "remove"]:
            self.tokens.remove(args[5])
        return ""


def files(found: dict[Path, str]):
    return lambda path: found.get(path)


def test_the_token_command_creates_what_an_adoption_with_the_root_login_creates():
    pve = Pve()
    found = hostside.collect(pve, files({hostside.SERVED[1]: LEAF}))
    assert ["pveum", "role", "add", ROLE, "--privs", PRIVILEGES] in pve.calls
    assert ["pveum", "user", "add", USER, "--comment", "OpsTend"] in pve.calls
    assert ["pveum", "acl", "modify", "/", "--users", USER, "--roles", ROLE,
            "--propagate", "1"] in pve.calls  # fmt: skip
    added = next(c for c in pve.calls if c[:4] == ["pveum", "user", "token", "add"])
    assert added[4:6] == [USER, TOKEN_NAME] and "--privsep" in added
    # Nothing for any other user, and never a root session.
    assert not any("root@pam" in c for c in pve.calls)
    assert found == {
        "token_id": "opstend@pve!opstend", "secret": "s3cret", "version": "9.2.2",
        "cluster": None, "node": "cn-0001",
        "members": [{"name": "cn-0001", "ip": "10.10.1.3", "online": True, "local": True}],
        "pem": LEAF,
    }  # fmt: skip


NOW = datetime(2026, 12, 14, 10, 30, 5, tzinfo=UTC)


def test_a_second_run_updates_the_role_and_keeps_the_working_token():
    # The earlier token is OpsTend's working one until the new one is stored: a new name,
    # nothing removed. Only the second fixed call, after the job stored and checked the
    # new token, removes the earlier ones.
    pve = Pve(role=True, user=True, tokens=[TOKEN_NAME, "ci"])
    found = hostside.collect(pve, files({hostside.SERVED[1]: LEAF}), now=lambda: NOW)
    assert ["pveum", "role", "modify", ROLE, "--privs", PRIVILEGES] in pve.calls
    assert not any(c[:3] == ["pveum", "user", "add"] for c in pve.calls)
    assert not any(c[:4] == ["pveum", "user", "token", "remove"] for c in pve.calls)
    assert found["token_id"] == f"{USER}!opstend-20261214103005"
    assert pve.tokens == [TOKEN_NAME, "ci", "opstend-20261214103005"]
    removed = hostside.prune(pve, "opstend-20261214103005")
    assert removed == [TOKEN_NAME] and pve.tokens == ["ci", "opstend-20261214103005"]


def test_pruning_keeps_the_named_token_and_touches_only_opstends_names():
    pve = Pve(user=True, tokens=["opstend-20261201000000", "opstend-backup", "opstend"])
    assert hostside.prune(pve, "opstend") == ["opstend-20261201000000"]
    assert pve.tokens == ["opstend-backup", "opstend"]
    for keep in ("opstend-20260101000000", "root", "opstend; rm -rf /", ""):
        with pytest.raises(ValueError):
            hostside.prune(pve, keep)  # not there, or not one of OpsTend's names
    assert pve.tokens == ["opstend-backup", "opstend"]
    assert all(c[4] == USER for c in pve.calls if c[:3] == ["pveum", "user", "token"])


def test_the_pinned_certificate_is_the_one_the_api_serves_or_the_clusters_authority():
    # An uploaded certificate is what the API serves.
    both = files({hostside.SERVED[0]: "UPLOADED", hostside.SERVED[1]: LEAF})
    assert hostside.collect(Pve(), both)["pem"] == "UPLOADED"
    found = hostside.collect(Pve(cluster="home"), files({hostside.CLUSTER_CA: CA}))
    assert found["cluster"] == "home" and found["pem"] == CA
    assert [m["name"] for m in found["members"]] == ["cn-0001", "cn-0002"]


def test_the_token_command_refuses_on_a_machine_without_proxmox_ve(capsys):
    assert hostside.cli(is_pve=lambda: False) == 2
    assert hostside.cli(is_pve=lambda: False, prune_keep="opstend") == 2
    assert "not a Proxmox VE server" in capsys.readouterr().err


# --- self-management adds it ----------------------------------------------------------


def linux_host(proxmox: str | None = "9.2.2") -> dict:
    from opstend.core.models import Facts

    return Host(
        id="linux:cn-0001", name="cn-0001", platform=Platform.LINUX, address="10.10.1.3",
        health=Health.OK, facts=Facts(proxmox=proxmox),
    ).model_dump(mode="json")  # fmt: skip


class Agent:
    def __init__(self, code=0, out=None, prune_code=0):
        self.calls: list[list[str]] = []
        self.code, self.prune_code = code, prune_code
        self.out = out or json.dumps({
            "token_id": "opstend@pve!opstend", "secret": "s3cret", "version": "9.2.2",
            "node": "cn-0001", "cluster": None,
            "members": [{"name": "cn-0001", "ip": "10.10.1.3", "online": True, "local": True}],
            "pem": LEAF,
        })  # fmt: skip

    async def run(self, argv, **_kw):
        self.calls.append(argv)
        if "--prune" in argv:
            if self.prune_code:
                return Result(argv, 1, "", "the token to keep is not there\n")
            return Result(argv, 0, json.dumps({"kept": argv[-1], "removed": []}), "")
        if self.code:
            return Result(argv, self.code, "", "400 Parameter verification failed.\n")
        return Result(argv, 0, self.out, "")


async def leader(tmp_path, monkeypatch, agent):
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    assert rt.raft.role == Role.LEADER
    monkeypatch.setattr(rt, "host_runner", lambda _h: agent)
    seen = {}

    made = pve_adapter.Proxmox.__init__

    def init(self, url, token_id, token_secret, **kw):
        seen["token"], seen["pem"], seen["url"] = token_secret, kw.get("cert_pem"), url
        made(self, url, token_id, token_secret, **kw)

    async def inventory(self):
        return Inventory(hosts=[Host(
            id=f"pve:{self.cluster}:node:cn-0001", name="cn-0001", platform=Platform.PROXMOX,
            address="10.10.1.3", health=Health.OK,
        )])  # fmt: skip

    monkeypatch.setattr(pve_adapter.Proxmox, "__init__", init)
    monkeypatch.setattr(pve_adapter.Proxmox, "inventory", inventory)
    return rt, seen


async def run_job(rt, job):
    job = await rt.engine.preview(job)
    await rt.engine.approve(job.id, "admin", job.fingerprint)
    await rt.dispatch()
    async with asyncio.timeout(5):
        while rt.engine.get(job.id).state not in (
            JobState.SUCCEEDED, JobState.FAILED, JobState.ROLLED_BACK,
        ):  # fmt: skip
            await asyncio.sleep(0.01)
    return rt.engine.get(job.id)


async def test_a_proxmox_ve_server_opstend_runs_on_is_added_without_a_password(
    tmp_path, monkeypatch
):
    agent = Agent()
    rt, seen = await leader(tmp_path, monkeypatch, agent)
    await rt.write({"op": "put", "kind": "host", "id": "linux:cn-0001", "data": linux_host()})
    wanted = on_node.wanted(rt)
    assert [w["target"] for w in wanted] == ["proxmox/linux:cn-0001"]
    assert not wanted[0]["ask"], "the automation settings decide, like other system services"
    done = await run_job(rt, on_node.job(rt, "linux:cn-0001", "admin"))
    assert done.state == JobState.SUCCEEDED, done.steps[0].error
    # Once stored, the earlier tokens a failed try may have left are removed.
    assert agent.calls == [
        [OPSTEND, "proxmox-token"],
        [OPSTEND, "proxmox-token", "--prune", "opstend"],
    ]
    # The token reached the Proxmox API pinned to the certificate from /etc/pve.
    assert seen == {"token": "s3cret", "pem": LEAF, "url": "https://10.10.1.3:8006"}
    (integration,) = rt.store.list("integration")
    assert integration["urls"] == ["https://10.10.1.3:8006"]
    assert integration["token_id"] == "opstend@pve!opstend"
    assert "s3cret" not in json.dumps(integration), "the token only in the vault"
    assert "s3cret" not in json.dumps(done.model_dump(mode="json"))
    assert on_node.wanted(rt) == [], "added once"
    await rt.stop()


async def test_a_failed_try_waits_for_a_person_and_a_declined_one_is_not_asked_again(
    tmp_path, monkeypatch
):
    rt, _ = await leader(tmp_path, monkeypatch, Agent(code=1))
    await rt.write({"op": "put", "kind": "host", "id": "linux:cn-0001", "data": linux_host()})
    done = await run_job(rt, on_node.job(rt, "linux:cn-0001", "admin"))
    assert done.state != JobState.SUCCEEDED
    assert "Parameter verification failed" in (done.steps[0].error or "")
    assert on_node.wanted(rt)[0]["ask"]
    job = await rt.engine.preview(on_node.job(rt, "linux:cn-0001", "admin"))
    await rt.engine.reject(job.id, "admin")
    assert on_node.wanted(rt) == []
    await rt.stop()


async def test_the_offer_names_the_server_as_opstend_does(tmp_path, monkeypatch):
    rt, _ = await leader(tmp_path, monkeypatch, Agent())
    await rt.write({"op": "put", "kind": "host", "id": "linux:cn-0001", "data": linux_host()})
    node = {"id": "node-attic", "name": "attic", "host_id": "linux:cn-0001", "address": "x"}
    await rt.write({"op": "put", "kind": "node", "id": "node-attic", "data": node})
    assert on_node.wanted(rt)[0]["title"] == "Add the Proxmox VE on attic"
    assert on_node.job(rt, "linux:cn-0001", "admin").title == "Add the Proxmox VE on attic"
    await rt.stop()


async def test_only_proxmox_ve_servers_that_no_proxmox_system_includes_are_proposed(
    tmp_path, monkeypatch
):
    rt, _ = await leader(tmp_path, monkeypatch, Agent())
    await rt.write({"op": "put", "kind": "host", "id": "linux:cn-0001", "data": linux_host("")})
    assert on_node.wanted(rt) == []
    await rt.write({"op": "put", "kind": "host", "id": "linux:cn-0001", "data": linux_host()})
    await rt.write({"op": "put", "kind": "integration", "id": "proxmox-home", "data": {
        "id": "proxmox-home", "type": "proxmox", "urls": ["https://10.10.1.3:8006"],
    }})  # fmt: skip
    assert on_node.wanted(rt) == []
    await rt.stop()


def test_the_packages_of_one_machine_count_once():
    from opstend.core.store import Store
    from opstend.state import Fleet

    store = Store()
    store.put("host", "linux:cn-0001", linux_host())
    pve = Host(id="pve:cn-0001:node:cn-0001", name="cn-0001", platform=Platform.PROXMOX,
               address="10.10.1.3").model_dump(mode="json")  # fmt: skip
    store.put("host", pve["id"], pve)
    for target in ("linux:cn-0001", pve["id"]):
        u = Update(id=f"{target}:openssl", target=target, kind="package", current="1",
                   available="2", security=True)  # fmt: skip
        store.put("update", u.id, u.model_dump(mode="json"))
    assert [u.target for u in Fleet(store).updates() if u.kind == "package"] == ["linux:cn-0001"]


# --- the role stays up to date --------------------------------------------------------

ROLE_KEY = "proxmox-role/cn-0001"
RENEWED = "opstend-20261214103005"


def renewed(node="cn-0001", cluster=None) -> str:
    """What `opstend proxmox-token` prints when OpsTend's token exists: a new name. The job
    needs only the token and where it was made (no version or certificate)."""
    return json.dumps({"token_id": f"{USER}!{RENEWED}", "secret": "s3cret", "node": node,
                       "cluster": cluster})  # fmt: skip


async def outdated(rt, token_id=f"{USER}!{TOKEN_NAME}", missing=("Pool.Allocate",)):
    """cn-0001 is a Proxmox system OpsTend added, and the last scan found its role short."""
    await rt.write({"op": "put", "kind": "host", "id": "linux:cn-0001", "data": linux_host()})
    sealed = rt.vault.seal("pve-token-cn-0001", "old", label="Proxmox cn-0001",
                           owner="integration/proxmox-cn-0001")  # fmt: skip
    await rt.write({"op": "put", "kind": "secret", "id": "pve-token-cn-0001", "data": sealed})
    await rt.write({"op": "put", "kind": "integration", "id": "proxmox-cn-0001", "data": {
        "id": "proxmox-cn-0001", "type": "proxmox", "name": "cn-0001", "cluster": "cn-0001",
        "corosync": None, "urls": ["https://10.10.1.3:8006"], "token_id": token_id,
        "secret_id": "pve-token-cn-0001", "cert_pem": LEAF, "site": "default",
    }})  # fmt: skip
    await rt.write({"op": "meta", "key": on_node.role_key("cn-0001"),
                    "value": json.dumps({"missing": list(missing)})})  # fmt: skip


def full_role(monkeypatch, asked, agent=None):
    async def get(self, path, **params):
        assert path == f"/access/roles/{ROLE}"
        assert self.token_id == f"{USER}!{RENEWED}", "read with the new token"
        if agent is not None:
            assert len(agent.calls) == 1, "the earlier token is removed only afterwards"
        asked.append(path)
        return dict.fromkeys(PRIVILEGES.split(","), 1)

    monkeypatch.setattr(pve_adapter.Proxmox, "get", get)


async def test_on_node_proposes_update_for_outdated_role(tmp_path, monkeypatch):
    agent = Agent(out=renewed())
    rt, seen = await leader(tmp_path, monkeypatch, agent)
    await outdated(rt)
    (wanted,) = on_node.wanted(rt)
    assert wanted["title"] == "Update OpsTend's privileges on cn-0001"
    assert wanted["key"] == ROLE_KEY and wanted["target"] == "proxmox/linux:cn-0001"
    assert "updates the role OpsTend to all privileges" in wanted["reason"]
    assert wanted["steps"][0].params["role"] is True
    assert wanted["ask"] is True, "more rights for OpsTend always wait for a person"

    asked: list[str] = []
    full_role(monkeypatch, asked, agent)
    done = await run_job(rt, on_node.job(rt, "linux:cn-0001", "admin"))
    assert done.state == JobState.SUCCEEDED, done.steps[0].error
    assert agent.calls == [
        [OPSTEND, "proxmox-token"],  # the same fixed root command
        [OPSTEND, "proxmox-token", "--prune", RENEWED],  # then the earlier token goes
    ]
    assert asked, "the role was read back with the new token"
    # The same Proxmox system, now with the new token under its own secret; no second one.
    (integration,) = rt.store.list("integration")
    assert integration["id"] == "proxmox-cn-0001" and integration["cert_pem"] == LEAF
    assert integration["token_id"] == f"{USER}!{RENEWED}"
    assert integration["secret_id"] == "pve-token-cn-0001-20261214103005"
    assert rt.vault.reveal(integration["secret_id"]) == "s3cret"
    assert rt.store.get("secret", "pve-token-cn-0001") is None, "the earlier secret is gone"
    assert seen["token"] == "s3cret" and seen["pem"] == LEAF
    assert "s3cret" not in json.dumps(integration)
    assert "s3cret" not in json.dumps(done.model_dump(mode="json"))
    assert json.loads(rt.store.meta(on_node.role_key("cn-0001")))["missing"] == []
    assert on_node.wanted(rt) == [], "done once"
    await rt.stop()


async def test_a_failure_after_the_new_token_was_made_says_so(tmp_path, monkeypatch):
    agent = Agent(out=renewed())
    rt, _ = await leader(tmp_path, monkeypatch, agent)
    await outdated(rt)

    async def get(self, path, **params):
        raise pve_adapter.ProxmoxError("permission denied", status=403)

    monkeypatch.setattr(pve_adapter.Proxmox, "get", get)
    done = await run_job(rt, on_node.job(rt, "linux:cn-0001", "admin"))
    assert done.state != JobState.SUCCEEDED
    error = done.steps[0].error or ""
    assert "OpsTend's Proxmox token was replaced" in error and "Run the job again" in error
    assert "permission denied" not in error, "OpsTend's words, not Proxmox's"
    # The new token was stored at once; the earlier one was not removed.
    (integration,) = rt.store.list("integration")
    assert rt.vault.reveal(integration["secret_id"]) == "s3cret"
    assert not [c for c in agent.calls if "--prune" in c]
    assert [w["key"] for w in on_node.wanted(rt)] == [ROLE_KEY], "offered again"
    await rt.stop()


async def test_a_failed_removal_of_the_earlier_token_asks_for_another_run(tmp_path, monkeypatch):
    agent = Agent(out=renewed(), prune_code=1)
    rt, _ = await leader(tmp_path, monkeypatch, agent)
    await outdated(rt)
    full_role(monkeypatch, [])
    done = await run_job(rt, on_node.job(rt, "linux:cn-0001", "admin"))
    assert done.state != JobState.SUCCEEDED
    assert "Run the job again" in (done.steps[0].error or "")
    assert [w["key"] for w in on_node.wanted(rt)] == [ROLE_KEY]
    await rt.stop()


@pytest.mark.parametrize(("node", "cluster"), [("cn-0009", None), ("cn-0001", "elsewhere")])
async def test_an_answer_for_another_proxmox_system_is_refused(
    tmp_path, monkeypatch, node, cluster
):
    agent = Agent(out=renewed(node=node, cluster=cluster))
    rt, _ = await leader(tmp_path, monkeypatch, agent)
    await outdated(rt)
    full_role(monkeypatch, [])
    done = await run_job(rt, on_node.job(rt, "linux:cn-0001", "admin"))
    assert done.state != JobState.SUCCEEDED
    assert "another Proxmox system" in (done.steps[0].error or "")
    (integration,) = rt.store.list("integration")
    assert integration["token_id"] == f"{USER}!{TOKEN_NAME}"
    assert rt.vault.reveal("pve-token-cn-0001") == "old", "nothing stored"
    await rt.stop()


async def test_one_proposal_per_proxmox_cluster(tmp_path, monkeypatch):
    rt, _ = await leader(tmp_path, monkeypatch, Agent())
    await outdated(rt)
    doc = rt.store.get("integration", "proxmox-cn-0001")
    doc = {**doc, "corosync": "home",
           "urls": [f"https://10.10.1.{i}:8006" for i in (3, 4, 5)]}  # fmt: skip
    await rt.write({"op": "put", "kind": "integration", "id": doc["id"], "data": doc})
    for i in (4, 5):
        host = {**linux_host(), "id": f"linux:cn-000{i - 2}", "name": f"cn-000{i - 2}",
                "address": f"10.10.1.{i}"}  # fmt: skip
        await rt.write({"op": "put", "kind": "host", "id": host["id"], "data": host})
    assert [w["key"] for w in on_node.wanted(rt)] == [ROLE_KEY]
    # Under way from one node: still the one proposal (the reconciler keeps that job),
    # none from the other nodes.
    await rt.engine.preview(on_node.job(rt, "linux:cn-0002", "admin"))
    assert [w["key"] for w in on_node.wanted(rt)] == [ROLE_KEY]
    await rt.stop()


async def rounds(rt, n=2):
    """What the leader does each round: proposals from `wanted`, then the reconciler."""
    from opstend.selfmanage import system_services

    for _ in range(n):
        await rt.reconciler.act(system_services.propose(on_node.wanted(rt)))


async def test_a_waiting_update_is_not_withdrawn_by_the_next_round(tmp_path, monkeypatch):
    # Seen live on cn-0001: the next round did not propose the waiting job again, so the
    # reconciler withdrew it ("No longer needed."), and the withdrawal then counted as
    # declined, so OpsTend never asked again.
    rt, _ = await leader(tmp_path, monkeypatch, Agent())
    await outdated(rt)
    await rounds(rt, 3)
    (job,) = [j for j in rt.engine.list() if j.idempotency_key == ROLE_KEY]
    assert job.state == JobState.AWAITING_APPROVAL, job.message
    await rt.stop()


async def test_an_update_opstend_withdrew_is_proposed_again(tmp_path, monkeypatch):
    rt, _ = await leader(tmp_path, monkeypatch, Agent())
    await outdated(rt)
    job = await rt.engine.preview(on_node.job(rt, "linux:cn-0001", "admin"))
    await rt.engine.withdraw(job.id, "No longer needed.")
    assert [w["key"] for w in on_node.wanted(rt)] == [ROLE_KEY], "nobody said no"
    await rt.stop()


async def test_a_waiting_adoption_is_not_withdrawn_by_the_next_round(tmp_path, monkeypatch):
    from opstend.core.policy import preset

    rt, _ = await leader(tmp_path, monkeypatch, Agent())
    await rt.save_policy(preset("careful", rt.policy))
    await rt.write({"op": "put", "kind": "host", "id": "linux:cn-0001", "data": linux_host()})
    await rounds(rt, 3)
    jobs = [j for j in rt.engine.list() if j.idempotency_key == "proxmox/linux:cn-0001"]
    assert [j.state for j in jobs] == [JobState.AWAITING_APPROVAL], [j.message for j in jobs]
    await rt.stop()


async def test_a_wider_role_waits_for_a_person_even_under_full_automation(tmp_path, monkeypatch):
    from opstend.core.policy import preset
    from opstend.selfmanage import system_services

    rt, _ = await leader(tmp_path, monkeypatch, Agent())
    await rt.save_policy(preset("full", rt.policy))
    await outdated(rt)
    (proposal,) = system_services.propose(on_node.wanted(rt))
    assert "always waits for your approval" in proposal.reason
    (incident,) = await rt.reconciler.act([proposal])
    job = rt.engine.get(incident.job_id)
    assert job.idempotency_key == ROLE_KEY
    assert job.state == JobState.AWAITING_APPROVAL, "never started by itself"
    # The preview names the privileges OpsTend gains, by name.
    assert "Pool.Allocate" in (job.steps[0].effect or "")
    await rt.stop()


async def test_declined_update_not_asked_again(tmp_path, monkeypatch):
    rt, _ = await leader(tmp_path, monkeypatch, Agent())
    await outdated(rt)
    job = await rt.engine.preview(on_node.job(rt, "linux:cn-0001", "admin"))
    assert job.idempotency_key == ROLE_KEY
    await rt.engine.reject(job.id, "admin")
    assert on_node.wanted(rt) == []
    await rt.stop()


async def test_a_declined_adoption_does_not_hide_the_update(tmp_path, monkeypatch):
    rt, _ = await leader(tmp_path, monkeypatch, Agent())
    await rt.write({"op": "put", "kind": "host", "id": "linux:cn-0001", "data": linux_host()})
    job = await rt.engine.preview(on_node.job(rt, "linux:cn-0001", "admin"))
    await rt.engine.reject(job.id, "admin")
    await outdated(rt)
    assert [w["key"] for w in on_node.wanted(rt)] == [ROLE_KEY]
    await rt.stop()


async def test_no_update_for_a_token_opstend_did_not_make(tmp_path, monkeypatch):
    # A Proxmox system set up with a person's own token: the root command would replace
    # OpsTend's token, not theirs, so nothing is proposed.
    rt, _ = await leader(tmp_path, monkeypatch, Agent())
    await outdated(rt, token_id="ops@pve!mine")
    assert on_node.wanted(rt) == []
    await outdated(rt, missing=())
    assert on_node.wanted(rt) == []
    await rt.stop()


async def test_an_adoption_with_the_root_login_replaces_every_earlier_token_of_opstend():
    from opstend.onboarding.proxmox import Admin

    removed: list[str] = []

    def handler(request):
        path = request.url.path.removeprefix("/api2/json")
        if request.method == "GET" and path == "/access/roles":
            return httpx.Response(200, json={"data": [{"roleid": ROLE}]})
        if request.method == "GET" and path == "/access/users":
            return httpx.Response(200, json={"data": [{"userid": USER}]})
        if request.method == "GET" and path == f"/access/users/{USER}/token":
            names = ["opstend", "opstend-20261214103005", "ci"]
            return httpx.Response(200, json={"data": [{"tokenid": n} for n in names]})
        if request.method == "DELETE":
            removed.append(path.rsplit("/", 1)[1])
        if request.method == "POST" and path == f"/access/users/{USER}/token/{TOKEN_NAME}":
            return httpx.Response(200, json={"data": {"full-tokenid": f"{USER}!{TOKEN_NAME}",
                                                      "value": "s3cret"}})  # fmt: skip
        return httpx.Response(200, json={"data": None})

    admin = Admin("https://10.10.1.3:8006", None, transport=httpx.MockTransport(handler))
    assert await admin.ensure_token() == (f"{USER}!{TOKEN_NAME}", "s3cret")
    await admin.close()
    # A token a person made for OpsTend's user stays; OpsTend's own earlier ones go.
    assert removed == ["opstend", "opstend-20261214103005"]
