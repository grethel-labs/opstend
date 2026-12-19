"""OpsTend's role in Proxmox has every privilege, as the owner decided (#306), and a role
made before that is noticed and brought up to date."""

from __future__ import annotations

from pathlib import Path

from opstend.core.models import FindingKind, Severity
from opstend.onboarding.proxmox import FULL_PRIVILEGES, PRIVILEGES
from opstend.proxmox.role import missing
from opstend.security import proxmox_checks, scanner
from test_proxmox_checks import NODE, facts

ADMINISTRATOR = Path(__file__).parent / "data" / "proxmox" / "administrator-9.2.2.txt"
# What `PRIVILEGES` granted before; the role of every Proxmox system added until now.
BEFORE = (
    "Datastore.AllocateSpace,Datastore.Audit,Mapping.Audit,Mapping.Use,Pool.Audit,SDN.Use,"
    "Sys.Audit,Sys.Console,Sys.Modify,Sys.Syslog,VM.Allocate,VM.Audit,VM.Backup,VM.Clone,"
    "VM.Config.CDROM,VM.Config.CPU,VM.Config.Cloudinit,VM.Config.Disk,VM.Config.HWType,"
    "VM.Config.Memory,VM.Config.Network,VM.Config.Options,VM.Console,VM.GuestAgent.Audit,"
    "VM.Migrate,VM.PowerMgmt,VM.Replicate,VM.Snapshot,VM.Snapshot.Rollback"
)


def administrator() -> set[str]:
    """The privileges of the built-in role Administrator on Proxmox VE 9.2.2 (recorded)."""
    count, listed, *_ = ADMINISTRATOR.read_text().splitlines()
    found = set(listed.split(","))
    assert len(found) == int(count) == 47
    return found


def test_full_privileges_cover_what_the_design_lacked():
    lacked = {"Datastore.AllocateTemplate", "Sys.AccessNetwork", "Pool.Allocate",
              "SDN.Allocate", "SDN.Audit"}  # fmt: skip
    assert lacked <= FULL_PRIVILEGES


def test_full_privileges_equal_administrator_9_2_2():
    assert administrator() == FULL_PRIVILEGES
    assert ",".join(sorted(FULL_PRIVILEGES)) == PRIVILEGES


def test_missing_accepts_api_shapes():
    assert missing({"VM.Audit": 1, "Sys.Audit": 1}) == FULL_PRIVILEGES - {"VM.Audit", "Sys.Audit"}
    assert missing("VM.Audit,Sys.Audit") == missing({"VM.Audit": 1, "Sys.Audit": 1})
    assert missing(["VM.Audit", "Sys.Audit"]) == missing("VM.Audit, Sys.Audit")
    # A privilege the API lists as 0 is not there.
    assert "VM.Audit" in missing({"VM.Audit": 0})
    assert missing(PRIVILEGES) == set()
    # The 18 the role had too few before (P0, section 6).
    assert len(missing(BEFORE)) == 18


def test_outdated_role_finding():
    role = {p: 1 for p in FULL_PRIVILEGES - {"Pool.Allocate", "SDN.Audit"}}
    (found,) = proxmox_checks.findings(facts(role=role))
    assert found.id.startswith("pve-role-") and found.target == NODE
    assert found.kind == FindingKind.CONFIGURATION and found.severity == Severity.MEDIUM
    assert found.title == "OpsTend's role in Proxmox lacks privileges"
    assert found.detail == (
        "Missing: Pool.Allocate, SDN.Audit. OpsTend cannot manage everything the owner allowed."
    )
    assert found.recommendation == (
        "Approve the job that updates the role, or add the Proxmox system again with the "
        "root login."
    )
    assert proxmox_checks.findings(facts(role={p: 1 for p in FULL_PRIVILEGES})) == []


def test_unreadable_role_is_a_gap_and_a_foreign_token_is_not_checked():
    (gap,) = proxmox_checks.findings(facts(role=None))
    assert gap.id == scanner.gap_id(NODE, "proxmox-role")
    assert (NODE, FindingKind.CONFIGURATION.value) in proxmox_checks.unknown(facts(role=None))
    # A token a person made for the configuration file: its role is theirs, not OpsTend's.
    assert proxmox_checks.findings(facts(role=None, own_role=False)) == []
