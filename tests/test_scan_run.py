from opstend.adapters.linux import Linux
from opstend.adapters.runner import Result
from opstend.agent import check
from opstend.security.run import scan_host

OUT = {
    ("cat", "/etc/os-release"): 'ID=debian\nVERSION_ID="13"\nPRETTY_NAME="Debian 13"\n',
    ("uname", "-n", "-m", "-r"): "pi 6.12 aarch64\n",
    ("nproc",): "4\n",
    ("cat", "/proc/meminfo"): "MemTotal: 8000000 kB\nMemAvailable: 4000000 kB\n",
    ("cat", "/proc/1/comm"): "systemd\n",
    (
        "dpkg-query",
        "-W",
        "-f",
        "${Package}\t${Version}\t${Architecture}\t${source:Package}\t${source:Version}\n",
    ): "openssl\t3.0.1\tarm64\n",
    ("sshd", "-T"): "passwordauthentication no\n",
    ("nft", "list", "ruleset"): "table inet f { chain input { policy drop; } }",
    ("ss", "-Htlnp"): "",
    ("podman", "ps", "-a", "--filter", "label=opstend.workload", "--format", "{{.Names}}"): "",
    ("systemctl", "is-enabled", "unattended-upgrades.service"): "enabled\n",
}


class Fake:
    async def run(self, argv, **kw):
        if argv[0] == "trivy":
            return Result(argv, 127, "", "not found")
        out = OUT.get(tuple(argv))
        return Result(argv, 0 if out is not None else 1, out or "", "")


async def test_without_a_service_only_the_hardening_is_checked():
    """OpsTend has no lookup of its own: without the vulnerability data service the
    packages are not looked at, and the hardening checks run all the same."""
    host = Linux("linux:pi", "10.0.0.9", Fake())  # type: ignore[arg-type]
    result = await scan_host(host, service=None)
    assert result.findings == [] and not result.complete


def test_agent_limits_firewall_and_sshd_to_reading():
    check(["nft", "list", "ruleset"])
    check(["sshd", "-T"])
    import pytest

    for bad in (["nft", "flush", "ruleset"], ["sshd", "-D"]):
        with pytest.raises(PermissionError):
            check(bad)


# --- Arch Linux ARM: the Arch Linux tracker for most packages, "no coverage" for the rest ---

ARM_OUT = {
    ("cat", "/etc/os-release"): 'ID=archarm\nID_LIKE=arch\nPRETTY_NAME="Arch Linux ARM"\n',
    ("uname", "-n", "-m", "-r"): "pi 6.12 aarch64\n",
    ("pacman", "-Q"): "openssl 3.4.0-1\nlinux-aarch64 6.12.1-1\nwiringpi 3.0-1\nmytool 1-1\n",
    ("pacman", "-Sl", "alarm"): "alarm wiringpi 3.0-1 [installed]\nalarm devmem 1-1\n",
    ("pacman", "-Sl", "aur"): "aur browsh 1-1\n",
    ("pacman", "-Qm"): "mytool 1-1\n",
}


class ArmFake(Fake):
    async def run(self, argv, **kw):
        out = ARM_OUT.get(tuple(argv))
        if out is not None:
            return Result(argv, 0, out, "")
        return await super().run(argv, **kw)


class Service:
    """What the vulnerability data service sees: only the packages the tracker speaks for."""

    def __init__(self):
        self.asked = []

    async def report(self, packages):
        from opstend.security import advisories

        self.asked = packages
        return advisories.Report([], [advisories.Coverage("Arch Linux", "mirror", None, 1)])

    async def vuln(self, _):
        return None


async def test_arch_linux_arm_asks_the_tracker_for_what_it_covers_and_says_the_rest():
    host = Linux("linux:pi", "10.0.0.9", ArmFake())  # type: ignore[arg-type]
    service = Service()
    result = await scan_host(host, service=service)  # type: ignore[arg-type]
    assert service.asked == [{"ecosystem": "Arch Linux", "name": "openssl", "version": "3.4.0-1"}]
    (note,) = [
        f for f in result.findings if f.title == "Packages that no vulnerability data covers"
    ]
    assert note.severity == "low"
    assert "3 packages" in note.detail
    for name in ("linux-aarch64", "mytool", "wiringpi"):
        assert name in note.detail
    assert "openssl" not in note.detail
    # What is covered is still decided: the host is not "incomplete" for the others.
    assert not [f for f in result.findings if f.title == "Security scan incomplete"]
    assert host.facts.security == "data"


async def test_other_systems_have_nothing_uncovered():
    host = Linux("linux:pi", "10.0.0.9", Fake())  # type: ignore[arg-type]
    await host.detect()
    assert await host.uncovered() == {}
