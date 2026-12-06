"""Telling security updates apart on Alpine, openSUSE and Arch Linux.

Fixtures in tests/data/updates: `arch-tracker.json` is recorded from the Arch Linux
security tracker. The others are written after the programs' own sources, since no
machine of these kinds runs in CI: `apk-upgradable.txt` after apk-tools' app_list.c
("name-version arch {origin} (license) [upgradable from: name-version]", the same in
apk-tools 2 and 3), `zypper-patch-dry-run.txt` after zypper's Summary.cc ("The following
%d packages are going to be upgraded:", "%d packages to upgrade"), `checkupdates.txt`
after pacman-contrib ("name old -> new"). The openSUSE Tumbleweed fixed version is that of
the real OSV record openSUSE-SU-2024:12940-1.

The files named after a release (`apk-upgradable-alpine-3.22.txt`,
`zypper-patch-dry-run-leap-15.6.txt`, `zypper-list-updates-leap-15.6.txt`,
`checkupdates-arch.txt`) were recorded on such machines on 6 December 2026. They confirm
the written formats; the real ones add only what the parsers already pass over (zypper's
"Continue?" line and file conflict notes, a warning about expired repository metadata).
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from opstend.adapters.linux import (
    Linux,
    parse_apk_upgradable,
    parse_checkupdates,
    parse_zypper_lu,
    parse_zypper_summary,
)
from opstend.adapters.runner import Result
from opstend.core.models import Finding, Host, Update
from opstend.core.store import Store
from opstend.security import scanner
from opstend.state import Fleet
from opstend.updates import host_mode, host_security, versions

DATA = Path(__file__).parent / "data" / "updates"
TRACKER = json.loads((DATA / "arch-tracker.json").read_text())["groups"]
NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)


# --- versions -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [("8.3.0-1", "8.4.0-1", -1), ("2.37-2", "2.37-1", 1), ("1.9.4.p2-2", "1.9.5.p1-1", -1),
     ("1:1.0-1", "2.0-1", 1), ("1.0a", "1.0", -1), ("1.0", "1.0.", -1), ("6.12-1", "6.12-1", 0)],
)  # fmt: skip
def test_pacman_versions_compare_like_libalpm(a, b, expected):
    assert versions.alpm(a, b) == expected


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [("8.0.1-1.1", "8.1.0-1.1", -1), ("1.0~rc1-1", "1.0-1", -1), ("1.0^git1-1", "1.0-1", 1),
     ("3.1.4-150600.5.15.1", "3.1.4-150600.5.3.1", 1), ("1.0a", "1.0", 1)],
)  # fmt: skip
def test_rpm_versions_compare_like_rpm(a, b, expected):
    assert versions.rpm(a, b) == expected


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [("3.3.2-r0", "3.3.1-r3", 1), ("1.2_rc1-r0", "1.2-r0", -1), ("1.2_p1-r0", "1.2-r0", 1),
     ("2.39.2-r0", "2.39.10-r0", -1), ("1.36.1-r30", "1.36.1-r29", 1)],
)  # fmt: skip
def test_alpine_versions_compare_like_apk(a, b, expected):
    assert versions.apk(a, b) == expected


# --- which distribution knows what ----------------------------------------------------


@pytest.mark.parametrize(
    ("manager", "os_id", "source"),
    [("apt", "debian", "marked"), ("dnf", "fedora", "marked"),
     ("zypper", "opensuse-leap", "marked"), ("zypper", "sles", "marked"),
     ("zypper", "opensuse-tumbleweed", "data"), ("apk", "alpine", "data"),
     ("pacman", "arch", "data"), ("pacman", "archarm", ""), ("zypper", "opensuse-slowroll", "")],
)  # fmt: skip
def test_each_distribution_has_its_source(manager, os_id, source):
    assert host_security.source_for(manager, os_id) == source


# --- classification per manager -------------------------------------------------------


def finding(target, package, installed, fixed, cve="CVE-2024-0001"):
    return Finding(id=f"{target}:{cve}:{package}", target=target, kind="vulnerability",
                   severity="high", title=f"{cve} in {package}", cve=cve, package=package,
                   installed=installed, fixed=fixed)  # fmt: skip


def updates(target, found):
    return [
        Update(id=f"{target}:{u['name']}", target=target, kind="package", current=u["current"],
               available=u["available"], source=u.get("source", ""))
        for u in found
    ]  # fmt: skip


def test_alpine_an_update_is_for_security_when_its_origin_has_a_fixed_flaw():
    found = parse_apk_upgradable((DATA / "apk-upgradable.txt").read_text())
    assert [(u["name"], u["source"]) for u in found] == [
        ("libcrypto3", "openssl"), ("libssl3", "openssl"), ("busybox", "busybox")
    ]  # fmt: skip
    flaws = [finding("linux:a", "openssl", "3.3.1-r3", "3.3.2-r0", "CVE-2024-6119")]
    marked = {u.id: host_security.fixes("apk", u, flaws) for u in updates("linux:a", found)}
    assert marked == {"linux:a:libcrypto3": True, "linux:a:libssl3": True,
                      "linux:a:busybox": False}  # fmt: skip


def test_tumbleweed_an_update_reaching_the_fixed_version_is_for_security():
    found = parse_zypper_lu(
        "S | Repository | Name | Current Version | Available Version | Arch\n"
        "v | repo-oss    | curl | 8.0.1-1.1       | 8.1.0-1.1         | x86_64\n"
        "v | repo-oss    | vim  | 9.0.1-1.1       | 9.0.2-1.1         | x86_64\n"
    )
    flaws = [finding("linux:t", "curl", "8.0.1-1.1", "8.1.0-1.1"),
             finding("linux:t", "vim", "9.0.1-1.1", "9.1.0-1.1")]  # fmt: skip
    marked = {u.id: host_security.fixes("zypper", u, flaws) for u in updates("linux:t", found)}
    # vim's update does not reach the fix: it is no security update.
    assert marked == {"linux:t:curl": True, "linux:t:vim": False}


def test_tumbleweed_is_asked_about_with_its_own_records():
    assert scanner.osv_ecosystem("SUSE", {"ID": "opensuse-tumbleweed"}) == "openSUSE:Tumbleweed"
    assert (
        scanner.osv_ecosystem("SUSE", {"ID": "opensuse-leap", "VERSION_ID": "15.6"})
        == "openSUSE:Leap 15.6"
    )


def test_arch_the_tracker_decides_with_its_affected_and_fixed_versions():
    installed = [("curl", "8.3.0-1"), ("glibc", "2.37-2"), ("sudo", "1.9.4.p2-2"),
                 ("pam", "1.7.0-2"), ("openssl", "3.5.0-1"), ("bash", "5.2-1")]  # fmt: skip
    found = scanner.parse_arch_tracker(TRACKER, installed, "linux:arch")
    by_package = {f.package: f for f in found}
    # curl is older than the fix; glibc has it already; sudo's group is "Not affected".
    assert by_package["curl"].fixed == "8.4.0-1" and by_package["curl"].cve.startswith("CVE-")
    assert "glibc" not in by_package and "sudo" not in by_package
    # pam and openssl are vulnerable without a fix: findings, but no update fixes them.
    assert by_package["pam"].fixed is None and by_package["openssl"].fixed is None
    pending = updates("linux:arch", parse_checkupdates((DATA / "checkupdates.txt").read_text()))
    marked = {u.id.split(":")[-1]: host_security.fixes("pacman", u, found) for u in pending}
    assert marked == {"curl": True, "glibc": False, "sudo": False, "pam": False}


async def test_arch_the_tracker_is_asked_once_an_hour(monkeypatch):
    asked = []

    def answer(request):
        asked.append(str(request.url))
        return httpx.Response(200, json=TRACKER)

    monkeypatch.setattr(scanner, "_tracker", {})
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        await scanner.arch_scan(client, [("curl", "8.3.0-1")], "linux:a")
        found = await scanner.arch_scan(client, [("curl", "8.3.0-1")], "linux:b")
    assert asked == [scanner.ARCH_TRACKER] and found[0].target == "linux:b"


def test_leap_the_security_patches_name_their_packages():
    assert parse_zypper_summary((DATA / "zypper-patch-dry-run.txt").read_text()) == {
        "libopenssl3", "libopenssl-3-fips-provider", "openssl-3"
    }  # fmt: skip
    assert parse_zypper_summary("Loading repository data...\nNothing to do.\n") == set()
    assert parse_zypper_summary("Something else entirely\n") is None


class Machine:
    ssh = None

    def __init__(self, answers=None):
        self.answers, self.ran = answers or {}, []

    async def run(self, argv, *, check=True, **_):
        self.ran.append(argv)
        code, out = self.answers.get(" ".join(argv), (0, ""))
        return Result(argv, code, out, "")


def adapter(manager, os_id, answers=None):
    machine = Machine(answers)
    linux = Linux("linux:a", "127.0.0.1", machine)
    linux.facts.manager, linux.facts.os = manager, {"ID": os_id}
    linux._refreshed_at = 0.0
    return linux, machine


async def test_leap_marks_the_packages_its_security_patches_upgrade():
    linux, _ = adapter("zypper", "opensuse-leap", {
        "zypper -q list-updates": (0, "S | Repository | Name | Current Version | Available Version | Arch\n"
                                      "v | update | openssl-3 | 3.1.4-150600.5.3.1 | 3.1.4-150600.5.15.1 | x86_64\n"
                                      "v | update | vim | 9.1.0-150600.1.1 | 9.1.1-150600.1.1 | x86_64\n"),
        " ".join(["zypper", "-n", "patch", "--dry-run", "--category", "security"]):
            (0, (DATA / "zypper-patch-dry-run.txt").read_text()),
    })  # fmt: skip
    found = await linux._list_updates()
    assert {u["name"]: u["security"] for u in found} == {"openssl-3": True, "vim": False}


# --- when the data is missing ---------------------------------------------------------


def alpine(name="a"):
    return Host(id=f"linux:{name}", name=name, platform="linux", address="10.0.0.1",
                tags=["pkg=apk", "security=data"])  # fmt: skip


def scanned(store, host_id, complete=True, at=NOW, **more):
    store.set_meta(
        host_security.SCAN,
        json.dumps({"used": "builtin", **more,
                    host_security.CHECKED: {host_id: {"at": at.isoformat(), "complete": complete}}}),
    )  # fmt: skip


def test_without_data_nothing_is_called_a_security_update_and_the_reason_is_said():
    store, host = Store(), alpine()
    assert "not yet compared" in host_security.problem(store, host, NOW)
    scanned(store, host.id, complete=False)
    store.put("finding", "gap-1", {"id": "gap-1", "target": host.id, "kind": "configuration",
                                   "severity": "medium", "title": "Security scan incomplete",
                                   "detail": "OSV not reachable: timeout"})  # fmt: skip
    assert "did not complete (OSV not reachable: timeout)" in host_security.problem(
        store, host, NOW
    )
    scanned(store, host.id, at=NOW - timedelta(days=2))
    assert "more than a day ago" in host_security.problem(store, host, NOW)
    scanned(store, host.id, used="none", problem="The service at https://x cannot be used: no.")
    assert "could not be reached" in host_security.problem(store, host, NOW)
    scanned(store, host.id)
    assert host_security.problem(store, host, NOW) == ""


def test_the_fleet_marks_updates_from_the_data_only_when_it_is_known():
    store, host = Store(), alpine()
    store.put("host", host.id, host.model_dump(mode="json"))
    for u in updates(host.id, parse_apk_upgradable((DATA / "apk-upgradable.txt").read_text())):
        store.put("update", u.id, u.model_dump(mode="json"))
    flaw = finding(host.id, "openssl", "3.3.1-r3", "3.3.2-r0")
    store.put("finding", flaw.id, flaw.model_dump(mode="json"))
    assert not any(u.security for u in Fleet(store).updates())  # never compared: unknown
    scanned(store, host.id, at=datetime.now(UTC))
    marked = {u.id for u in Fleet(store).updates() if u.security}
    assert marked == {"linux:a:libssl3", "linux:a:libcrypto3"}


def test_modes_automatic_is_security_where_known_and_all_while_the_data_is_missing():
    store, host = Store(), alpine()
    assert host_mode.effective(store, host) == "all"
    scanned(store, host.id, at=datetime.now(UTC))
    assert host_mode.effective(store, host) == "security"
    shown = host_mode.describe(store, host)
    assert shown["knows_security"] and shown["problem"] == "" and "No way back" in shown["way_back"]
    # Chosen on purpose, security stays security without data: nothing is installed then.
    store.put(host_mode.KIND, host.id, {"id": host.id, "updates": "security"})
    store.set_meta(host_security.SCAN, "{}")
    assert host_mode.effective(store, host) == "security"
    assert host_mode.describe(store, host)["problem"]


def test_modes_arch_waits_unless_security_is_chosen():
    store = Store()
    arch = Host(id="linux:arch", name="arch", platform="linux", address="10.0.0.2",
                tags=["pkg=pacman", "security=data"])  # fmt: skip
    assert host_mode.effective(store, arch) == "manual"
    store.put(host_mode.KIND, arch.id, {"id": arch.id, "updates": "security"})
    assert host_mode.effective(store, arch) == "security"
    assert "complete upgrades" in host_mode.describe(store, arch)["why"]
    arm = Host(id="linux:arm", name="arm", platform="linux", address="10.0.0.3",
               tags=["pkg=pacman"])  # fmt: skip
    store.put(host_mode.KIND, arm.id, {"id": arm.id, "updates": "security"})
    assert host_mode.effective(store, arm) == "manual"  # Arch Linux ARM: no source


# --- installing only those ------------------------------------------------------------


def test_installing_alpine_upgrades_exactly_the_packages_that_fix_flaws():
    linux, machine = adapter("apk", "alpine", {
        "apk -u list": (0, (DATA / "apk-upgradable.txt").read_text())})  # fmt: skip
    store, host = Store(), alpine()
    scanned(store, host.id, at=datetime.now(UTC))
    flaw = finding(host.id, "openssl", "3.3.1-r3", "3.3.2-r0")
    store.put("finding", flaw.id, flaw.model_dump(mode="json"))
    chosen = asyncio.run(
        linux.upgrade(security_only=True, pick=host_security.picker(store, host.model_dump()))
    )
    assert chosen == ["libcrypto3", "libssl3"]
    assert machine.ran[-1] == ["apk", "upgrade", "-q", "libcrypto3", "libssl3"]
    assert ["apk", "upgrade", "-q"] not in machine.ran


def test_installing_tumbleweed_updates_exactly_the_packages_that_fix_flaws():
    linux, machine = adapter("zypper", "opensuse-tumbleweed", {
        "zypper -q list-updates": (0, "v | oss | curl | 8.0.1-1.1 | 8.1.0-1.1 | x86_64\n"
                                      "v | oss | vim | 9.0.1-1.1 | 9.0.2-1.1 | x86_64\n")})  # fmt: skip
    chosen = asyncio.run(linux.upgrade(security_only=True, pick=lambda found: ["curl"]))
    assert chosen == ["curl"] and machine.ran[-1] == ["zypper", "-n", "-q", "update", "curl"]


def test_installing_arch_upgrades_everything_but_only_with_a_security_update():
    answers = {"checkupdates --nosync": (0, (DATA / "checkupdates.txt").read_text())}
    linux, machine = adapter("pacman", "arch", answers)
    assert asyncio.run(linux.upgrade(security_only=True, pick=lambda found: [])) == []
    assert ["pacman", "-Syu", "--noconfirm"] not in machine.ran
    asyncio.run(linux.upgrade(security_only=True, pick=lambda found: ["curl"]))
    assert machine.ran[-1] == ["pacman", "-Syu", "--noconfirm"]


def test_without_data_security_only_installs_nothing():
    linux, machine = adapter("apk", "alpine")
    with pytest.raises(host_security.Unknown, match="not yet compared"):
        asyncio.run(linux.upgrade(security_only=True, pick=host_security.picker(Store(), alpine())))
    assert not any(argv[:2] == ["apk", "upgrade"] for argv in machine.ran)
    with pytest.raises(Exception, match="without data"):
        asyncio.run(linux.upgrade(security_only=True))  # nobody to tell: refused


# Recorded on lab machines (2026-12-06): what the programs really print.


def test_the_recorded_outputs_read_as_the_tools_meant_them():
    leap = parse_zypper_lu((DATA / "zypper-list-updates-leap-15.6.txt").read_text())
    patches = parse_zypper_summary((DATA / "zypper-patch-dry-run-leap-15.6.txt").read_text())
    assert len(leap) == 103 and patches is not None and len(patches) == 63
    assert patches <= {u["name"] for u in leap}, "every patched package is an update"
    alpine = parse_apk_upgradable((DATA / "apk-upgradable-alpine-3.22.txt").read_text())
    assert len(alpine) == 52
    origin = {u["name"]: u["source"] for u in alpine}
    assert origin["libssl3"] == "openssl" and origin["linux-virt"] == "linux-lts"
    arch = parse_checkupdates((DATA / "checkupdates-arch.txt").read_text())
    assert len(arch) == 109
    assert {"name": "acl", "current": "2.3.2-2", "available": "2.4.0-1"}.items() <= arch[0].items()
