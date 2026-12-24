"""Distribution packages carry fixes their upstream version does not show.

SUSE and Red Hat fix flaws in the builds of each release without raising the upstream
version, so a record about another release says nothing about a host's package. The
answers of osv.dev below were recorded once (tests/data/vulns/osv-backports.json, by
hand on 2026-12-06), for the packages of an openSUSE Leap 15.6 host that reported
CVE-2014-2524 (bash, in the KEV list) as open although bash was up to date: OpsTend
asked by the plain name "openSUSE", and osv.dev answered with the Tumbleweed record
openSUSE-SU-2024:10106-1, whose fixed version 7.0-92.1 no Leap build ever reaches.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from opstend.adapters.linux import Linux
from opstend.adapters.runner import Result
from opstend.core.models import FindingKind
from opstend.security import advisories, scanner
from opstend.security.run import own_release_only, scan_host

DATA = json.loads((Path(__file__).parent / "data/vulns/osv-backports.json").read_text())

LEAP = 'NAME="openSUSE Leap"\nVERSION_ID="15.6"\nID="opensuse-leap"\nID_LIKE="suse opensuse"\n'
SLES = 'NAME="SLES"\nVERSION_ID="15.6"\nID="sles"\nID_LIKE="suse"\nPRETTY_NAME="SUSE Linux Enterprise Server 15 SP6"\n'
RHEL = 'NAME="Red Hat Enterprise Linux"\nVERSION_ID="9.4"\nID="rhel"\nID_LIKE="fedora"\nPRETTY_NAME="Red Hat Enterprise Linux 9.4 (Plow)"\n'
RPM = ("rpm", "-qa", "--qf", "%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{ARCH}\n")


def recorded(ecosystem: str, name: str, version: str) -> list[dict[str, str]]:
    for q in DATA["queries"]:
        if (q["ecosystem"], q["name"], q["version"]) == (ecosystem, name, version):
            return q["vulns"]
    raise AssertionError(f"not recorded: {ecosystem} {name} {version}")


class Recorded:
    """The vulnerability data service answering as osv.dev did: a report of the records
    osv.dev matched for each package, and the records themselves."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def report(self, packages: list[dict[str, str]]) -> advisories.Report:
        items = []
        for p in packages:
            for ref in recorded(p["ecosystem"], p["name"], p["version"]):
                record = DATA["vulns"].get(ref["id"])
                if record is None:
                    continue
                names = [record["id"], *record.get("aliases", []), *record.get("upstream", [])]
                fixed = scanner.fixed_in(record, p["name"], p["ecosystem"])
                items.append(
                    {
                        "id": record["id"],
                        "cve": next((n for n in names if n.startswith("CVE-")), None),
                        "summary": record.get("summary", ""),
                        "package": dict(p),
                        "fixed": [fixed] if fixed else [],
                        "severity": {"level": "high"},
                    }
                )
        ecosystems = {p["ecosystem"] for p in packages}
        return advisories.parse_report(
            {
                "findings": items,
                "coverage": [
                    {"ecosystem": e, "source": "mirror", "packages": len(packages),
                     "updated": datetime.now(UTC).isoformat()}
                    for e in ecosystems
                ],
            }
        )  # fmt: skip

    async def vuln(self, vuln_id: str):
        self.asked.append(vuln_id)
        return DATA["vulns"].get(vuln_id)


class Host:
    """A machine with these packages."""

    def __init__(self, os_release: str, packages: dict[str, str]) -> None:
        self.out = {
            ("cat", "/etc/os-release"): os_release,
            ("uname", "-n", "-m", "-r"): "h 6.4 x86_64\n",
            (
                "podman",
                "ps",
                "-a",
                "--filter",
                "label=opstend.workload",
                "--format",
                "{{.Names}}",
            ): "",
            RPM: "".join(f"{n}\t0:{v}\tx86_64\n" for n, v in packages.items()),
        }

    async def run(self, argv, **kw):
        out = self.out.get(tuple(argv))
        return Result(argv, 0 if out is not None else 1, out or "", "")


async def scan(os_release: str, packages: dict[str, str]):
    host = Linux("linux:h", "10.0.0.9", Host(os_release, packages))  # type: ignore[arg-type]
    result = await scan_host(host, service=Recorded())  # type: ignore[arg-type]
    flaws = [f for f in result.findings if f.kind == FindingKind.VULNERABILITY]
    notes = [f for f in result.findings if f.id.startswith("note-")]
    return result, flaws, notes


async def test_an_up_to_date_leap_host_has_no_open_flaws():
    """Fails before the fix: CVE-2014-2524 and CVE-2025-32462 (both KEV) were open."""
    result, flaws, notes = await scan(
        LEAP, {"bash": "4.4-150400.27.6.1", "sudo": "1.9.15p5-150600.3.12.1"}
    )
    assert result.complete
    assert [f.cve for f in flaws] == []
    assert notes == []  # asked for its own release: nothing to leave open


async def test_leap_still_finds_its_own_advisories():
    """An older sudo of Leap 15.6 is affected by SUSE-SU-2025:02177-1, which names Leap
    15.6 and fixes it in a Leap build with the same upstream version."""
    _, flaws, _ = await scan(LEAP, {"sudo": "1.9.15p5-150600.3.3.1"})
    assert [(f.cve, f.fixed) for f in flaws] == [("CVE-2025-32462", "1.9.15p5-150600.3.9.1")]


def test_ecosystems_name_the_release_where_osv_has_one():
    assert scanner.osv_ecosystem("SUSE", {"ID": "opensuse-leap", "VERSION_ID": "15.6"}) == (
        "openSUSE:Leap 15.6"
    )
    assert scanner.osv_ecosystem("SUSE", {"ID": "sle-micro", "VERSION_ID": "5.5"}) == (
        "SUSE:Linux Enterprise Micro 5.5"
    )
    # Each of these is asked by its own release, so no other release's record applies.
    for manager, release, wanted in [
        ("Debian", {"ID": "debian", "VERSION_ID": "12"}, "Debian:12"),
        ("Debian", {"ID": "ubuntu", "VERSION_ID": "22.04"}, "Ubuntu:22.04:LTS"),
        ("Alpine", {"ID": "alpine", "VERSION_ID": "3.21.2"}, "Alpine:v3.21"),
        ("SUSE", {"ID": "opensuse-tumbleweed"}, "openSUSE:Tumbleweed"),
        ("SUSE", {"ID": "opensuse-leap", "VERSION_ID": "15.6"}, "openSUSE:Leap 15.6"),
    ]:
        assert scanner.osv_ecosystem(manager, release) == wanted
        assert scanner.own_release(release) is None
    # Arch Linux is rolling (no backports): asked under the name the vulnerability data
    # service mirrors its tracker as. Fedora has no data in OSV, which a scan says as a gap.
    assert scanner.osv_ecosystem("Arch", {"ID": "arch"}) == "Arch Linux"
    assert scanner.own_release({"ID": "arch"}) is None
    assert scanner.osv_ecosystem("Red Hat", {"ID": "fedora", "VERSION_ID": "43"}) is None


@pytest.mark.parametrize(
    ("release", "yes", "no"),
    [
        (
            {"ID": "sles", "VERSION_ID": "15.6"},
            [
                "SUSE:Linux Enterprise Module for Basesystem 15 SP6",
                "SUSE:Linux Enterprise Server 15 SP6-LTSS",
                "SUSE:Linux Enterprise Server for SAP Applications 15 SP6",
            ],
            [
                "SUSE:Linux Enterprise Module for Basesystem 15 SP7",
                "SUSE:Linux Micro 6.2",
                "openSUSE:Leap 15.6",
                "openSUSE:Tumbleweed",
            ],
        ),
        (
            {"ID": "rhel", "VERSION_ID": "9.4"},
            [
                "Red Hat:enterprise_linux:9::baseos",
                "Red Hat:rhel_eus:9.4::baseos",
                "Red Hat:rhel_e4s:9.4::baseos",
            ],
            [
                "Red Hat:enterprise_linux:10.2",
                "Red Hat:rhel_eus:9.6::baseos",
                "Red Hat:enterprise_linux_eus:10.0",
                "Red Hat:hummingbird:1",
            ],
        ),
        (
            {"ID": "opensuse-leap-micro", "NAME": "openSUSE Leap Micro", "VERSION_ID": "6.1"},
            ["openSUSE:Leap Micro 6.1"],
            ["openSUSE:Leap 15.6", "openSUSE:Tumbleweed", "openSUSE:Leap Micro 5.5"],
        ),
        (
            {"ID": "sl-micro", "VERSION_ID": "6.2"},
            ["SUSE:Linux Micro 6.2"],
            ["SUSE:Linux Micro 6.1"],
        ),
    ],
)
def test_own_release_of_names_the_base_name_cannot_tell(release, yes, no):
    own = scanner.own_release(release)
    assert own is not None
    assert [e for e in yes if own(e)] == yes
    assert [e for e in no if own(e)] == []


async def test_sles_counts_only_records_of_its_service_pack():
    _, flaws, notes = await scan(SLES, {"sudo": "1.9.15p5-150600.3.12.1"})
    # SUSE-SU-2026:1359-1 names 15 SP6 (LTSS) and fixes it in 1.9.15p5-150600.3.15.1.
    assert [(f.cve, f.fixed) for f in flaws] == [("CVE-2026-35535", "1.9.15p5-150600.3.15.1")]
    # SUSE-SU-2026:21273-1 is about SUSE Linux Micro 6.2 only: unknown, said once.
    assert len(notes) == 1 and notes[0].detail.startswith("1 advisory matched")


async def test_rhel_counts_only_records_of_its_release():
    _, flaws, notes = await scan(RHEL, {"openssl": "1:3.0.7-24.el9"})
    asked = recorded("Red Hat", "openssl", "1:3.0.7-24.el9")
    assert len(asked) == 44
    # 14 records of the main stream 9, 3 of EUS 9.4 and 2 of E4S 9.4; the other 25 are
    # about RHEL 10, other minor releases or other products. Two of the 19 are about the
    # same CVE (CVE-2025-9230): one finding.
    assert len(flaws) == 18
    assert all(".el9" in (f.fixed or "") for f in flaws), [f.fixed for f in flaws]
    assert len(notes) == 1 and "advisories matched" in notes[0].detail


async def test_the_service_path_checks_the_release_of_each_record():
    """With a vulnerability data service the report comes from the service; its records
    decide in the same way."""
    service = Recorded()
    items = [
        {"id": vuln_id, "cve": "CVE-x", "fixed": ["9"], "package": {"name": "sudo", "version": v}}
        for vuln_id, v in [
            ("SUSE-SU-2026:1359-1", "1.9.15p5-150600.3.12.1"),
            ("SUSE-SU-2026:21273-1", "1.9.15p5-150600.3.12.1"),
            ("SUSE-SU-2025:02177-1", "1.9.15p5-150600.3.12.1"),  # fixed in 3.9.1 already
            ("GONE-1", "1.9.15p5-150600.3.12.1"),  # a record the service no longer holds
        ]
    ]
    own = scanner.own_release({"ID": "sles", "VERSION_ID": "15.6"})
    assert own is not None
    kept, unknown = await own_release_only(service, items, own)  # type: ignore[arg-type]
    assert [(k["id"], k["fixed"]) for k in kept] == [
        ("SUSE-SU-2026:1359-1", ["1.9.15p5-150600.3.15.1"])
    ]
    assert unknown == 2
    assert sorted(service.asked) == sorted({i["id"] for i in items})
    assert advisories.findings(advisories.Report(findings=kept), "h")[0].fixed == (
        "1.9.15p5-150600.3.15.1"
    )


def test_rpm_ranges():
    events = [{"introduced": "0"}, {"fixed": "1.9.15p5-150600.3.9.1"}]
    assert scanner.rpm_affected("1.9.15p5-150600.3.3.1", events)
    assert not scanner.rpm_affected("1.9.15p5-150600.3.12.1", events)
    assert not scanner.rpm_affected("1.9.15p5-150600.3.9.1", events)
    assert scanner.rpm_affected("2.0-1", [{"introduced": "1.0-1"}, {"last_affected": "2.0-1"}])
    assert not scanner.rpm_affected("2.0-2", [{"introduced": "1.0-1"}, {"last_affected": "2.0-1"}])
    assert not scanner.rpm_affected("0.9-1", [{"introduced": "1.0-1"}])
