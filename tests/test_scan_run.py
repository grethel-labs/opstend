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
