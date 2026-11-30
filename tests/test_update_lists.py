"""Looking for host updates: the package lists are fetched, and when nobody can tell
which updates there are, that is said instead of "none". Seen in the lab: 46 updates
waiting on Alpine, none reported, and always none on Arch.
"""

import asyncio

from opstend.adapters.linux import (
    REFRESH_EVERY,
    RETRY_AFTER,
    STALE_AFTER,
    Linux,
    parse_dnf_security,
)
from opstend.adapters.runner import CommandError, Result


class Machine:
    ssh = None

    def __init__(self, answers):
        self.answers, self.ran = answers, []

    async def run(self, argv, *, check=True, **_):
        self.ran.append(" ".join(argv))
        code, out = self.answers.get(" ".join(argv), (0, ""))
        if check and code != 0:
            raise CommandError(argv, code, "no")
        return Result(argv, code, out, "")


def linux(manager, answers=None):
    machine = Machine(answers or {})
    adapter = Linux("linux:a", "127.0.0.1", machine)
    adapter.facts.manager = manager
    adapter.now = 1000.0
    adapter.clock = lambda: adapter.now
    return adapter, machine


async def settle(adapter):
    if adapter._refreshing is not None:
        await adapter._refreshing


async def test_the_package_lists_are_fetched_now_and_then_and_not_each_time():
    adapter, machine = linux("apk")
    for _ in range(3):
        await adapter.updates()
        await settle(adapter)
    assert machine.ran.count("apk update -q") == 1
    adapter.now += REFRESH_EVERY + 1
    await adapter.updates()
    await settle(adapter)
    assert machine.ran.count("apk update -q") == 2


async def test_a_machine_reached_over_ssh_is_left_alone():
    adapter, machine = linux("apt")
    machine.ssh = ["ssh", "x"]
    await adapter.updates()
    await settle(adapter)
    assert not any(c.startswith("apt-get -q -o") for c in machine.ran)


async def test_lists_that_cannot_be_fetched_are_reported_once_they_are_old():
    command = "apt-get -q -o APT::Update::Error-Mode=any update"
    adapter, machine = linux("apt")
    await adapter.updates()
    await settle(adapter)
    assert adapter._lists_problem() == ""
    machine.answers[command] = (100, "")
    adapter.now += REFRESH_EVERY + 1
    await adapter.updates()
    await settle(adapter)
    assert adapter._lists_problem() == ""  # one failure, such as a busy apt, is no news
    adapter.now += STALE_AFTER
    await adapter.updates()
    await settle(adapter)
    assert adapter._lists_problem() == "refresh"
    machine.answers[command] = (0, "")
    adapter.now += RETRY_AFTER + 1
    await adapter.updates()
    await settle(adapter)
    assert adapter._lists_problem() == ""

    never, _ = linux("apk", {"apk update -q": (1, "")})
    await never.updates()
    await settle(never)
    assert never._lists_problem() == "refresh"  # never fetched at all: say so at once


async def test_package_manager_calls_do_not_run_into_each_other():
    adapter, machine = linux(
        "zypper", {"zypper -q list-updates": (0, "v | repo | a | 1 | 2 | x\n")}
    )
    release = asyncio.Event()
    quick = machine.run

    async def slow(argv, **options):
        if argv[-1] == "refresh":
            await release.wait()
        return await quick(argv, **options)

    machine.run = slow
    first = await adapter.updates()  # looked first, then started to fetch
    assert [u["name"] for u in first] == ["a"]
    machine.ran.clear()
    assert await adapter.updates() == first and machine.ran == []  # the last answer stands
    release.set()
    await settle(adapter)
    machine.answers["zypper -q list-updates"] = (7, "")  # someone else is using zypper
    assert await adapter.updates() == first


async def report(adapter):
    """The host as the inventory reports it, with what a report needs answered."""
    adapter.runner.answers.update(
        {
            "cat /etc/os-release": (0, f"ID={adapter.distro}\nPRETTY_NAME=Test"),
            "uname -n -m -r": (0, "a 6.1 x86_64"),
            "nproc": (0, "2"),
            "cat /proc/meminfo": (0, "MemTotal: 1000000 kB\nMemAvailable: 500000 kB"),
            "cat /proc/loadavg": (0, "0.1 0.1 0.1 1/1 1"),
            "podman --version": (127, ""),
            "virsh --version": (127, ""),
        }
    )
    inventory = await adapter.inventory()
    await settle(adapter)
    return inventory


async def test_a_missing_tool_or_a_failing_package_manager_is_said_not_shown_as_none():
    adapter, _ = linux("pacman", {"checkupdates --nosync": (127, ""), "checkupdates": (127, "")})
    adapter.distro = "arch"
    found = await report(adapter)
    assert found.hosts[0].update_problem == "tools" and found.updates == []

    adapter, _ = linux("apk", {"apk -u list": (1, "")})
    adapter.distro = "alpine"
    found = await report(adapter)
    assert found.hosts[0].update_problem == "list"  # and the host is still reported


async def test_arch_lists_from_the_copy_of_the_lists():
    adapter, machine = linux(
        "pacman",
        {"checkupdates --nosync": (0, "linux 6.1-1 -> 6.2-1\n"), "checkupdates": (2, "")},
    )
    assert [u["name"] for u in await adapter.updates()] == ["linux"]
    await settle(adapter)
    assert adapter._lists_problem() == ""
    assert "checkupdates" in machine.ran
    machine.answers["checkupdates --nosync"] = (2, "")  # nothing waits
    assert await adapter.updates() == []
    await asyncio.sleep(0)


def test_security_updates_are_recognised_with_dnf_4_and_dnf_5():
    """Recorded from AlmaLinux 10.3 and Fedora 43; with dnf 5 none was recognised."""
    dnf4 = "ALSA-2026:100685 Important/Sec. curl-8.12.1-9.el10_3.x86_64\n"
    dnf5 = (
        "Name                   Type     Severity                         Package              Issued\n"
        "FEDORA-2026-063caa9112 security None       libssh-0.11.5-1.fc43.x86_64 2026-07-23 01:01:59\n"
        "FEDORA-2026-1028a81d8a security Moderate   kernel-modules-core-7.3.3-100.fc43.x86_64 2026-11-10 01:52:44\n"
    )
    assert parse_dnf_security(dnf4) == {"curl"}
    assert parse_dnf_security(dnf5) == {"libssh", "kernel-modules-core"}
