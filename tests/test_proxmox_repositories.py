"""Proxmox VE without a subscription: the enterprise repository refuses APT (401), and
OpsTend offers to switch to Proxmox's no-subscription repository as a job."""

import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from opstend.core.jobs import Job, JobState, Step
from opstend.workloads import hostprep, prep_diagnostics, proxmox_repos

# As the Proxmox VE 9 installer writes them (no subscription entered).
PVE = """Types: deb
URIs: https://enterprise.proxmox.com/debian/pve
Suites: trixie
Components: pve-enterprise
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
"""
CEPH = """Types: deb
URIs: https://enterprise.proxmox.com/debian/ceph-squid
Suites: trixie
Components: enterprise
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
"""
DEBIAN = """Types: deb
URIs: http://deb.debian.org/debian/
Suites: trixie trixie-updates
Components: main contrib non-free-firmware
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
"""
# As APT says it, in the C locale (seen live on a Proxmox VE 9 host).
REFUSED = (
    b"E: Failed to fetch https://enterprise.proxmox.com/debian/ceph-squid/dists/trixie/InRelease"
    b"  401  Unauthorized [IP: 192.0.2.10 443]\n"
    b"E: The repository 'https://enterprise.proxmox.com/debian/ceph-squid trixie InRelease' "
    b"is not signed.\n"
)


def test_an_apt_401_from_the_proxmox_enterprise_repository_is_recognised(monkeypatch):
    def apt(argv, **kwargs):
        if "update" in argv:
            raise subprocess.CalledProcessError(100, argv, stderr=REFUSED)

    monkeypatch.setattr(
        hostprep.shutil, "which", lambda t: f"/usr/bin/{t}" if t == "apt-get" else None
    )
    monkeypatch.setattr(hostprep.subprocess, "run", apt)
    with pytest.raises(hostprep.PackagePreparationError) as refused:
        hostprep.ensure_podman()
    assert refused.value.failure == hostprep.PackageFailure.PROXMOX_SUBSCRIPTION
    text = prep_diagnostics.message(refused.value.failure, "pve1")
    assert "pve1" in text and "no-subscription" in text and "subscription" in text
    # Another repository that refuses stays the general case.
    other = b"E: Failed to fetch https://repo.example/debian  401  Unauthorized"
    monkeypatch.setattr(
        hostprep.subprocess, "run",
        lambda argv, **kw: (_ for _ in ()).throw(subprocess.CalledProcessError(100, argv, stderr=other)),
    )  # fmt: skip
    with pytest.raises(hostprep.PackagePreparationError) as general:
        hostprep.ensure_podman()
    assert general.value.failure == hostprep.PackageFailure.REPOSITORY_ACCESS


def test_the_switch_turns_the_enterprise_sources_off_and_adds_the_no_subscription_ones():
    off, added = proxmox_repos.switch_sources(PVE + "\n" + CEPH)
    assert off.count("Enabled: no") == 2  # kept, off
    assert "URIs: https://enterprise.proxmox.com/debian/pve" in off.splitlines()
    assert [a["URIs"] for a in added] == [
        "http://download.proxmox.com/debian/pve",
        "http://download.proxmox.com/debian/ceph-squid",
    ]
    assert [a["Components"] for a in added] == ["pve-no-subscription", "no-subscription"]
    assert all(a["Suites"] == "trixie" for a in added)
    assert all(a["Signed-By"] == "/usr/share/keyrings/proxmox-archive-keyring.gpg" for a in added)
    # Debian's own sources stay as they are.
    assert proxmox_repos.switch_sources(DEBIAN) == (DEBIAN, [])
    # A one-line list, as older installations have it.
    line = "deb https://enterprise.proxmox.com/debian/pve trixie pve-enterprise\n"
    off, added = proxmox_repos.switch_list(line)
    assert off.startswith("# ") and added == [{
        "Types": "deb", "URIs": "http://download.proxmox.com/debian/pve", "Suites": "trixie",
        "Components": "pve-no-subscription",
    }]  # fmt: skip


@pytest.fixture
def apt(tmp_path):
    root = tmp_path / "apt" / "sources.list.d"
    root.mkdir(parents=True)
    (root / "pve-enterprise.sources").write_text(PVE)
    (root / "ceph.sources").write_text(CEPH)
    (root / "debian.sources").write_text(DEBIAN)
    return root, tmp_path / "saved"


def test_the_switch_on_the_host_keeps_the_old_files_and_its_way_back_restores_them(apt):
    root, saved = apt
    done = proxmox_repos.switch(root, saved)
    assert sorted(done["changed"]) == ["ceph.sources", "pve-enterprise.sources"]
    assert "Enabled: no" in (root / "pve-enterprise.sources").read_text()
    added = (root / proxmox_repos.ADDED).read_text()
    assert "pve-no-subscription" in added and "ceph-squid" in added
    assert (root / "debian.sources").read_text() == DEBIAN
    assert oct(saved.stat().st_mode & 0o777) == "0o700"
    # Run again (a new leader repeats the step): nothing changes, the saved files stay.
    assert proxmox_repos.switch(root, saved)["changed"] == []
    assert (saved / "pve-enterprise.sources").read_text() == PVE
    proxmox_repos.undo(root, saved)
    assert (root / "pve-enterprise.sources").read_text() == PVE
    assert (root / "ceph.sources").read_text() == CEPH
    assert not (root / proxmox_repos.ADDED).exists()


def test_each_source_file_keeps_its_own_mode_through_the_switch_and_back(apt):
    """APT reads the sources as each host has them: the switch sets no mode of its own."""
    root, saved = apt
    (root / "pve-enterprise.sources").chmod(0o640)
    (root / "ceph.sources").chmod(0o644)
    proxmox_repos.switch(root, saved)
    assert (root / "pve-enterprise.sources").stat().st_mode & 0o777 == 0o640
    assert (root / "ceph.sources").stat().st_mode & 0o777 == 0o644
    # The added file reads like the first one it stands in for; the kept copies, root only.
    assert (root / proxmox_repos.ADDED).stat().st_mode & 0o777 == 0o644
    assert (saved / "pve-enterprise.sources").stat().st_mode & 0o777 == 0o600
    proxmox_repos.undo(root, saved)
    assert (root / "pve-enterprise.sources").stat().st_mode & 0o777 == 0o640


def test_the_switch_follows_no_symlink(apt, tmp_path):
    root, saved = apt
    elsewhere = tmp_path / "elsewhere.sources"
    elsewhere.write_text(PVE)
    (root / "pve-enterprise.sources").unlink()
    (root / "pve-enterprise.sources").symlink_to(elsewhere)
    done = proxmox_repos.switch(root, saved)
    assert done["changed"] == ["ceph.sources"]
    assert elsewhere.read_text() == PVE


def test_the_agent_runs_only_the_fixed_command():
    from opstend.agent import check
    from opstend.agent_rules import OWN_COMMAND

    check([OWN_COMMAND, "proxmox-repositories"])
    for argv in (
        [OWN_COMMAND, "proxmox-repositories", "/etc/apt/sources.list.d/x"],
        ["/tmp/opstend", "proxmox-repositories"],
    ):
        with pytest.raises(PermissionError):
            check(argv)


def test_the_command_reads_only_its_operation(monkeypatch, capsys):
    monkeypatch.setattr(proxmox_repos.os, "geteuid", lambda: 0)
    for bad in ({"op": "write", "text": "deb http://evil/ x y"}, {"op": "switch", "path": "/x"}):
        monkeypatch.setattr("sys.stdin", _Stdin(json.dumps(bad)))
        assert proxmox_repos.cli() == 1


class _Stdin:
    def __init__(self, text):
        self.buffer = self
        self.text = text.encode()

    def read(self, n=-1):
        return self.text


# -- the job ---------------------------------------------------------------------------


def refused_job(host="linux:pve1", minutes_ago=5):
    at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    error = prep_diagnostics.message(hostprep.PackageFailure.PROXMOX_SUBSCRIPTION, "pve1")
    step = Step(action="workload.deploy", params={"workload": "openbao", "host": host},
                state="failed", error=error)  # fmt: skip
    return Job(title="Set up OpenBao for the secrets", category="deploy", target="secrets/openbao",
               state=JobState.FAILED, steps=[step], created_at=at, updated_at=at)  # fmt: skip


def test_a_refused_setup_makes_a_proposal_that_waits_for_a_person():
    [plan] = proxmox_repos.wanted([refused_job()], {"linux:pve1": "pve1"})
    assert plan["ask"] and plan["target"] == "linux:pve1"
    assert plan["key"] == "system:fix:proxmox-repositories:linux:pve1"
    assert [s.action for s in plan["steps"]] == [proxmox_repos.ACTION]
    assert plan["steps"][0].params == {"host": "linux:pve1"}
    assert "no-subscription" in plan["reason"]
    # Once the switch ran, it is not proposed again for the same failure.
    done = Job(title="x", category="system", target="linux:pve1", state=JobState.SUCCEEDED,
               idempotency_key=plan["key"], steps=plan["steps"])  # fmt: skip
    assert proxmox_repos.wanted([refused_job(minutes_ago=10), done], {"linux:pve1": "pve1"}) == []
    # A host OpsTend no longer knows: nothing.
    assert proxmox_repos.wanted([refused_job()], {}) == []


def test_failures_before_a_fix_do_not_count_against_the_service():
    from opstend.selfmanage import attempts

    failed = [refused_job(minutes_ago=m) for m in (30, 20, 10)]
    fix = Job(title="x", category="system", target="linux:pve1", state=JobState.SUCCEEDED,
              idempotency_key="system:fix:proxmox-repositories:linux:pve1")  # fmt: skip
    assert attempts.series(failed).exhausted
    assert attempts.series(failed, since=attempts.fixed_at([*failed, fix])).count == 0
