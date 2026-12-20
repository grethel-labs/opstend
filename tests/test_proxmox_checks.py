"""The security of Proxmox VE itself as findings: its firewall, second factors, API
tokens and backups. What could not be read is a gap, never "fine"."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from opstend.adapters.proxmox import Proxmox
from opstend.cluster.consensus import Role
from opstend.config import Config
from opstend.core.models import FindingKind, Severity
from opstend.onboarding.proxmox import FULL_PRIVILEGES
from opstend.proxmox.firewall import FirewallView, Scope
from opstend.runtime import Runtime
from opstend.security import fleet, proxmox_checks, scanner
from opstend.security.proxmox_checks import Facts
from test_proxmox_firewall import served, written

GROUPS = "/access/permissions?path=%2Faccess%2Fgroups"
RECORDED = Path(__file__).parent / "data" / "proxmox" / "recorded-9.2.2.json"


def fw(cluster_on: bool = False, guests: dict[str, bool] | None = None) -> FirewallView:
    scopes = [Scope("cluster", "", cluster_on, "DROP", "ACCEPT", [])]
    scopes += [Scope("guest", g, on, "DROP", "ACCEPT", []) for g, on in (guests or {}).items()]
    return FirewallView("home", scopes, {}, {}, {}, [])


def user(userid: str, enable: int = 1, tokens: list[dict[str, Any]] | None = None):
    return {"userid": userid, "enable": enable, "tokens": tokens}


def tfa_of(*users: str) -> list[dict[str, Any]]:
    return [{"userid": u, "entries": [{"id": "totp1", "type": "totp", "enable": 1}]}
            for u in users]  # fmt: skip


def facts(**kw: Any) -> Facts:
    base: dict[str, Any] = {
        "cluster": "home", "nodes": ["pve1"], "guests": {"pve:home:101": "web"},
        "firewall": fw(cluster_on=True, guests={"pve:home:101": True}),
        "users": [user("root@pam")], "tfa": tfa_of("root@pam"),
        "backup_jobs": [{"id": "daily", "enabled": 1}], "backed_up": {"pve:home:101"},
        "role": dict.fromkeys(FULL_PRIVILEGES, 1),
    }  # fmt: skip
    return Facts(**{**base, **kw})


def fid(code: str, key: str) -> str:
    return f"pve-{code}-{hashlib.sha256(key.encode()).hexdigest()[:8]}"


def codes(found) -> list[str]:
    return sorted(f.id.rsplit("-", 1)[0] for f in found if not f.id.startswith("gap-"))


NODE = "pve:home:node:pve1"


def test_nothing_to_report():
    assert proxmox_checks.findings(facts()) == []


def test_firewall_off():
    (found,) = proxmox_checks.findings(facts(firewall=fw(cluster_on=False)))
    assert found.id == fid("firewall", NODE) and found.target == NODE
    assert found.severity == Severity.HIGH and found.kind == FindingKind.HARDENING
    assert found.title == "The Proxmox firewall is off"
    assert "cluster home" in found.detail and "8006" in found.detail
    assert "Proxmox clusters → Firewall" in (found.recommendation or "")


def test_firewall_off_while_opstends_guests_rely_on_it_offers_the_safe_enabling():
    found = proxmox_checks.findings(facts(firewall=fw(cluster_on=False), managed={"pve:home:101"}))
    assert codes(found) == ["pve-firewall", "pve-firewall-managed"]
    own = next(f for f in found if f.id == fid("firewall-managed", NODE))
    assert own.severity == Severity.HIGH and "1 guest that OpsTend manages" in own.detail
    assert "Turn on safely" in (own.recommendation or "")
    # Nothing of the kind when the firewall is on, or when OpsTend manages no guest.
    assert proxmox_checks.findings(facts(managed={"pve:home:101"})) == []
    assert codes(proxmox_checks.findings(facts(firewall=fw(cluster_on=False)))) == ["pve-firewall"]


def test_guest_without_firewall_only_when_cluster_on():
    off = fw(cluster_on=True, guests={"pve:home:101": False})
    (found,) = proxmox_checks.findings(facts(firewall=off))
    assert found.id == fid("guest-firewall", "pve:home:101") and found.target == "pve:home:101"
    assert found.severity == Severity.LOW and found.title == "The firewall of web is off"
    both_off = fw(cluster_on=False, guests={"pve:home:101": False})
    assert codes(proxmox_checks.findings(facts(firewall=both_off))) == ["pve-firewall"]


def test_guest_firewall_on_but_no_network_card_uses_it():
    view = fw(cluster_on=True)
    view.scopes.append(Scope("guest", "pve:home:101", True, "DROP", "ACCEPT", [], nic=False))
    (found,) = proxmox_checks.findings(facts(firewall=view))
    assert found.id == fid("guest-firewall", "pve:home:101")
    assert found.detail == (
        "Its firewall is on, but none of its network cards uses it, so its rules are not applied."
    )


def test_root_without_second_factor():
    (found,) = proxmox_checks.findings(facts(tfa=[]))
    assert found.id == fid("root-tfa", f"{NODE}|root@pam") and found.severity == Severity.HIGH
    assert found.title == "root can sign in to Proxmox without a second factor"
    # Recovery keys alone are no second factor, nor is a disabled one.
    only = [{"userid": "root@pam", "entries": [{"id": "r", "type": "recovery"},
                                                {"id": "t", "type": "totp", "enable": 0}]}]  # fmt: skip
    assert codes(proxmox_checks.findings(facts(tfa=only))) == ["pve-root-tfa"]


def test_user_without_second_factor():
    # Proxmox does not tell whether a user of its own realms has a password (seen live on
    # cn-0001: users that only hold API tokens have none), so the finding says so.
    users = [user("root@pam"), user("alice@pve"), user("opstend@pve"), user("old@pve", 0)]
    (found,) = proxmox_checks.findings(facts(users=users))
    assert found.id == fid("user-tfa", f"{NODE}|alice@pve") and found.severity == Severity.LOW
    assert found.title == "alice@pve has no second factor in Proxmox"
    assert "does not show whether it has a password" in found.detail
    assert found.recommendation == (
        "Add a second factor for alice@pve. A user that only holds API tokens and has no "
        "password cannot sign in; then nothing needs to be done."
    )


def test_a_directory_user_without_second_factor_signs_in_with_its_password():
    users = [user("root@pam"), {**user("carol@corp"), "realm-type": "ldap"}]
    (found,) = proxmox_checks.findings(facts(users=users))
    assert found.id == fid("user-tfa", f"{NODE}|carol@corp") and found.severity == Severity.MEDIUM
    assert found.title == "carol@corp can sign in to Proxmox without a second factor"
    assert found.detail == "A guessed or leaked password is enough."


def test_an_openid_user_gets_its_second_factor_from_the_identity_provider():
    users = [user("root@pam"), {**user("dave@sso"), "realm-type": "openid"}]
    assert proxmox_checks.findings(facts(users=users)) == []


def test_tfa_unreadable_is_gap():
    found = proxmox_checks.findings(facts(tfa=None, users=[user("root@pam"), user("bob@pve")]))
    assert codes(found) == []
    (gap,) = found
    assert gap.id == scanner.gap_id(NODE, "proxmox-tfa") and gap.target == NODE
    assert (NODE, fleet.HARDENING) in proxmox_checks.unknown(facts(tfa=None))


async def test_filtered_lists_are_gaps():
    data = {
        GROUPS: {"/access/groups": {"VM.Audit": 1}},
        "/access/users?full=1": [user("root@pam")],
        "/access/tfa": [],
        "/cluster/backup": [],
        "/cluster/backup-info/not-backed-up": [],
        **written(),
    }
    found = await proxmox_checks.gather(pve(data))
    assert found.users is None and found.tfa is None, "Proxmox would have filtered them"
    gaps = {f.id for f in proxmox_checks.findings(found) if f.id.startswith("gap-")}
    first = "pve:home:node:pve1"
    assert {scanner.gap_id(first, "proxmox-users"), scanner.gap_id(first, "proxmox-tfa")} <= gaps
    # With Sys.Audit there, both are read.
    data[GROUPS] = {"/access/groups": {"Sys.Audit": 1}}
    found = await proxmox_checks.gather(pve(data))
    assert found.users == [user("root@pam")] and found.tfa == []


async def test_the_firewall_uses_the_guests_gather_read():
    # One read of /cluster/resources: a second one that fails would leave the guests'
    # firewall unread while their findings were resolved.
    asked = []

    def count(request: httpx.Request) -> None:
        if request.url.path.endswith("/cluster/resources"):
            asked.append(request.url.path)
            if len(asked) > 1:
                raise httpx.ConnectError("down")

    data = {GROUPS: {"/access/groups": {}}, "/cluster/backup": [], **written()}
    found = await proxmox_checks.gather(pve(data, fail=count))
    assert len(asked) == 1 and "resources" not in found.firewall.gaps
    assert [s.name for s in found.firewall.scopes if s.kind == "guest"] == ["pve:home:101"]


def test_firewall_without_its_guests_leaves_every_guest_unknown():
    view = fw(cluster_on=True)
    view.gaps = ["resources"]
    unknown = proxmox_checks.unknown(facts(firewall=view))
    assert ("pve:home:101", fleet.HARDENING) in unknown


def test_token_without_privilege_separation():
    users = [
        user("root@pam", tokens=[{"tokenid": "ci", "privsep": 0}]),
        user("bob@pve", tokens=[{"tokenid": "x", "privsep": 0}, {"tokenid": "y", "privsep": 1}]),
        user("opstend@pve", tokens=[{"tokenid": "opstend", "privsep": 0}]),
    ]
    found = proxmox_checks.findings(facts(users=users, tfa=tfa_of("root@pam", "bob@pve")))
    by = {f.id: f for f in found}
    root = by[fid("token-root", f"{NODE}|root@pam!ci")]
    assert (
        root.severity == Severity.HIGH
        and root.title == "API token root@pam!ci has all of root's rights"
    )
    bob = by[fid("token-privsep", f"{NODE}|bob@pve!x")]
    assert bob.severity == Severity.MEDIUM
    assert bob.title == "API token bob@pve!x has all of its user's rights"
    assert len(found) == 2


def test_no_backup_job():
    nothing = facts(backup_jobs=[], backed_up=set())
    (found,) = proxmox_checks.findings(nothing)
    assert found.id == fid("no-backup", NODE) and found.severity == Severity.MEDIUM
    assert found.title == "Proxmox backs up nothing" and "home" in found.detail
    # A job that is turned off backs up nothing either.
    off = facts(backup_jobs=[{"id": "p0", "enabled": 0}], backed_up=set())
    assert codes(proxmox_checks.findings(off)) == ["pve-no-backup"]


def test_guest_not_backed_up():
    some = facts(backed_up=set())
    (found,) = proxmox_checks.findings(some)
    assert found.id == fid("guest-backup", "pve:home:101") and found.target == "pve:home:101"
    assert found.severity == Severity.LOW and found.title == "web is in no Proxmox backup job"


def volumes(*vmids: int) -> dict[str, Any]:
    """GET /cluster/backup/{id}/included_volumes, written by hand from the Proxmox VE 9.2
    API documentation: the guests a job selects, each with its volumes."""
    return {"children": [
        {"id": v, "name": f"g{v}", "type": "qemu",
         "children": [{"id": "scsi0", "name": f"local-lvm:vm-{v}-disk-0", "included": 1,
                       "reason": "default"}]}
        for v in vmids
    ]}  # fmt: skip


def two_guests() -> dict[str, Any]:
    data = written()
    data["/cluster/resources"] = [*data["/cluster/resources"],
                                  {"id": "qemu/102", "type": "qemu", "vmid": 102,
                                   "node": "pve1", "name": "db"}]  # fmt: skip
    return {GROUPS: {"/access/groups": {}}, **data}


async def test_a_guest_only_a_disabled_job_covers_is_not_backed_up():
    # Proxmox's own not-backed-up list counts turned-off jobs as coverage: OpsTend reads
    # what each job that is turned on selects.
    data = {**two_guests(), "/cluster/backup": [
        {"id": "daily", "enabled": 1, "vmid": "101"}, {"id": "old", "enabled": 0, "vmid": "102"},
    ], "/cluster/backup/daily/included_volumes": volumes(101),
       "/cluster/backup-info/not-backed-up": []}  # fmt: skip
    found = await proxmox_checks.gather(pve(data))
    assert found.backed_up == {"pve:home:101"}
    backups = [f for f in proxmox_checks.findings(found) if "backup" in f.id]
    assert [(f.id, f.title) for f in backups] == [
        (fid("guest-backup", "pve:home:102"), "db is in no Proxmox backup job"),
    ]


async def test_a_backup_job_that_cannot_be_read_is_a_gap():
    data = {**two_guests(), "/cluster/backup": [
        {"id": "daily", "enabled": 1, "all": 1}, {"id": "more", "enabled": 1, "vmid": "102"},
    ], "/cluster/backup/daily/included_volumes": volumes(101, 102)}  # fmt: skip
    found = await proxmox_checks.gather(
        pve(data, status={"/cluster/backup/more/included_volumes": 403})
    )
    assert found.backed_up is None
    result = proxmox_checks.findings(found)
    assert not [f for f in result if f.id.startswith("pve-guest-backup")]
    assert scanner.gap_id(NODE, "proxmox-backup") in {f.id for f in result}
    assert {("pve:home:101", fleet.HARDENING), ("pve:home:102", fleet.HARDENING)} <= (
        proxmox_checks.unknown(found)
    )


def test_cluster_findings_once():
    three = facts(nodes=["pve3", "pve1", "pve2"], firewall=fw(cluster_on=False))
    found = proxmox_checks.findings(three)
    assert codes(found) == ["pve-firewall"]
    assert proxmox_checks.cluster_target(three) == "pve:home:node:pve1"
    assert proxmox_checks.targets(three) == {
        "pve:home:node:pve1", "pve:home:node:pve2", "pve:home:node:pve3", "pve:home:101",
    }  # fmt: skip


def pve(data: dict[str, Any], cluster: str = "home", **kw: Any) -> Proxmox:
    return Proxmox("https://192.0.2.2:8006", "opstend@pve!opstend", "s", cluster=cluster,
                   transport=served(data, **kw))  # fmt: skip


def recorded() -> dict[str, Any]:
    found = json.loads(RECORDED.read_text())
    assert found.pop("_note").startswith("RECORDED from")
    return dict(found)


async def test_recorded_9_2_2():
    rec = recorded()
    data = {
        GROUPS: {"/access/groups": {"Sys.Audit": 1}},
        "/access/users?full=1": rec["users"],
        "/access/tfa": rec["tfa"],
        "/cluster/backup": rec["backup-jobs"],
        "/cluster/backup-info/not-backed-up": rec["not-backed-up"],
        "/cluster/firewall/options": rec["cluster-fw-options"],
        "/cluster/resources": [{"id": "node/pve1", "type": "node", "node": "pve1",
                                "status": "online"}],
    }  # fmt: skip
    found = proxmox_checks.findings(await proxmox_checks.gather(pve(data)))
    # As P0 found it on the lab server: firewall off, root without a second factor, two
    # other users' tokens without privilege separation (not OpsTend's own), no backup job
    # that runs (the only one is turned off). The firewall parts the recording has no
    # answer for are a gap.
    assert codes(found) == [
        "pve-firewall", "pve-no-backup", "pve-root-tfa",
        "pve-token-privsep", "pve-token-privsep",
        "pve-user-tfa", "pve-user-tfa",
    ]  # fmt: skip
    tokens = sorted(f.title for f in found if f.id.startswith("pve-token-"))
    assert tokens == [
        "API token alice@pve!opstend has all of its user's rights",
        "API token bob@pve!service has all of its user's rights",
    ]


async def leader(tmp_path) -> Runtime:
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    assert rt.raft.role == Role.LEADER
    rt.machines = {}  # only Proxmox here
    return rt


async def test_the_scan_checks_every_proxmox_system(tmp_path):
    rt = await leader(tmp_path)
    data = {GROUPS: {"/access/groups": {"Sys.Audit": 1}}, "/access/users?full=1": [],
            "/access/tfa": [], "/cluster/backup": [],
            "/cluster/backup-info/not-backed-up": [], **written()}  # fmt: skip
    rt.integrations.proxmox.append(pve(data))
    done = await fleet.collect(rt, None)
    assert {"pve:home:node:pve1", "pve:home:101"} <= done.scanned
    assert {"pve-firewall", "pve-no-backup"} <= set(codes(done.findings))
    # A scan of one host after its updates leaves Proxmox alone.
    assert not [f for f in (await fleet.collect(rt, None, {"linux:x"})).findings]
    await rt.stop()


async def test_only_a_proxmox_system_added_in_the_app_has_its_role_checked(tmp_path):
    from opstend.proxmox import on_node

    rt = await leader(tmp_path)
    short = {p: 1 for p in FULL_PRIVILEGES - {"Pool.Allocate"}}
    data = {GROUPS: {"/access/groups": {}}, "/cluster/backup": [],
            "/access/roles/OpsTend": short, **written()}  # fmt: skip
    # From the configuration file, even with a token named like OpsTend's own: the role
    # is the person's, so no role check, no gap and nothing for self-management.
    configured = pve(data)
    rt.integrations.proxmox.append(configured)
    done = await fleet.collect(rt, None)
    assert not [f for f in done.findings if f.id.startswith(("pve-role-", "gap-"))
                and ("role" in f.id or f.id == scanner.gap_id(NODE, "proxmox-role"))]  # fmt: skip
    assert rt.store.meta(on_node.role_key("home")) is None
    # Added in the web app with OpsTend's own token: checked, and the update offered.
    rt.integrations.stored["proxmox-home"] = ("digest", "pve:home:", configured)
    done = await fleet.collect(rt, None)
    assert "pve-role" in codes(done.findings)
    assert json.loads(rt.store.meta(on_node.role_key("home")) or "{}") == {
        "missing": ["Pool.Allocate"]
    }
    await rt.stop()


async def test_unreachable_keeps_findings(tmp_path):
    rt = await leader(tmp_path)

    def down(_request: httpx.Request) -> None:
        raise httpx.ConnectError("no route to host 192.0.2.2")

    rt.integrations.proxmox.append(pve({}, fail=down))
    rt.store.put("host", NODE, {"id": NODE, "platform": "proxmox", "cluster": "home"})
    rt.store.put("guest", "pve:home:101", {"id": "pve:home:101", "host_id": NODE})
    rt.store.put("host", "pve:lab:node:x", {"id": "pve:lab:node:x", "cluster": "lab"})
    done = await fleet.collect(rt, None)
    assert {(NODE, fleet.HARDENING), ("pve:home:101", fleet.HARDENING)} <= done.unknown
    assert NODE not in done.scanned and "pve:home:101" not in done.scanned
    assert ("pve:lab:node:x", fleet.HARDENING) not in done.unknown
    (gap,) = [f for f in done.findings if f.target == NODE]
    assert gap.id == scanner.gap_id(NODE, "proxmox") and "192.0.2.2" not in gap.detail
    # The finding of the last scan stays open.
    before = proxmox_checks.findings(facts(firewall=fw(cluster_on=False)))[0]
    kept = fleet.merge([before.model_dump(mode="json")], done.findings, datetime.now(UTC),
                       scanned=done.scanned, unknown=done.unknown)  # fmt: skip
    assert kept[before.id].get("resolved_at") is None
    await rt.stop()
