import asyncio
import os
import pwd

import pytest

from opstend.adapters.runner import ALLOWED, Result
from opstend.agent import Agent, AgentRunner, check


def test_check_allows_listed_and_refuses_shells():
    check(["apt-get", "-s", "upgrade"])
    check(["cat", "/etc/os-release"])
    for bad in (
        ["bash", "-c", "id"],
        ["podman", "exec", "x", "sh"],
        ["cat", "/etc/shadow"],
        ["env", "bash"],
        ["apt-get", "purge", "openssh-server"],
    ):
        with pytest.raises(PermissionError):
            check(bad)


def test_agent_only_accepts_the_fixed_host_zfs_boot_command():
    owned = "/opt/opstend/current/bin/opstend"
    check([owned, "host-zfs-boot"])
    for bad in (
        [owned, "host-zfs-boot", "remove", "pool/ROOT/system"],
        ["/tmp/opstend", "host-zfs-boot"],
        ["zfs", "destroy", "pool/ROOT/system"],
        ["zpool", "set", "bootfs=pool/ROOT/other", "pool"],
    ):
        with pytest.raises(PermissionError):
            check(bad)


def test_the_agent_only_accepts_the_bare_forward_command_with_json_on_stdin():
    # The forwards of the entry's host arrive as JSON on stdin and are checked there
    # (test_entry_forward); nothing on the command line can name a file or a rule.
    owned = "/opt/opstend/current/bin/opstend"
    check([owned, "entry-forward-apply"])
    check(["opstend", "entry-forward-apply"])
    for bad in (
        [owned, "entry-forward-apply", "--file", "/etc/shadow"],
        [owned, "entry-forward-apply", '{"forwards": []}'],
        ["/tmp/opstend", "entry-forward-apply"],
        ["nft", "-f", "/tmp/rules"],
        ["nft", "flush", "ruleset"],
    ):
        with pytest.raises(PermissionError):
            check(bad)


def test_agent_only_accepts_the_fixed_proxmox_token_command():
    # It creates OpsTend's own role, user and token and takes no input at all: nothing a
    # caller says can choose another user, realm or privilege.
    owned = "/opt/opstend/current/bin/opstend"
    check([owned, "proxmox-token"])
    for bad in (
        [owned, "proxmox-token", "--user", "root@pam"],
        ["/tmp/opstend", "proxmox-token"],
        ["pveum", "user", "token", "add", "root@pam", "x", "--privsep", "0"],
        ["pveum", "passwd", "root@pam"],
        ["pvesh", "create", "/access/users"],
        # Bringing the role up to date runs the same bare command: no caller can name
        # privileges, and no Proxmox tool that changes users or roles is allowed.
        [owned, "proxmox-token", "--privs", "Sys.Modify"],
        ["pveum", "role", "modify", "OpsTend", "--privs", "Permissions.Modify"],
        ["pvesh", "set", "/access/roles/OpsTend", "--privs", "Sys.Modify"],
    ):
        with pytest.raises(PermissionError):
            check(bad)
    assert "pveum" not in ALLOWED


def test_agent_lets_the_proxmox_token_command_remove_only_opstends_earlier_tokens():
    # The second fixed call keeps one of OpsTend's own token names and removes its other
    # ones; the name is the only input, and nothing else can be said.
    owned = "/opt/opstend/current/bin/opstend"
    check([owned, "proxmox-token", "--prune", "opstend"])
    check([owned, "proxmox-token", "--prune", "opstend-20261214103005"])
    for bad in (
        [owned, "proxmox-token", "--prune"],
        [owned, "proxmox-token", "--prune", "root"],
        [owned, "proxmox-token", "--prune", "opstend-1"],
        [owned, "proxmox-token", "--prune", "opstend-20261214103005\n"],
        [owned, "proxmox-token", "--prune", "opstend;rm -rf /"],
        [owned, "proxmox-token", "--prune", "../opstend"],
        [owned, "proxmox-token", "--prune", "opstend", "--user", "root@pam"],
        [owned, "proxmox-token", "--prune=opstend"],
        [owned, "proxmox-token", "--keep", "opstend"],
        ["/tmp/opstend", "proxmox-token", "--prune", "opstend"],
        ["pveum", "user", "token", "remove", "opstend@pve", "opstend"],
    ):
        with pytest.raises(PermissionError):
            check(bad)
    assert "pveum" not in ALLOWED
    # The agent's own copy of the names is the onboarding's.
    from opstend.agent import PROXMOX_TOKEN_NAME
    from opstend.onboarding.proxmox import TOKEN_NAMES

    assert PROXMOX_TOKEN_NAME.pattern == TOKEN_NAMES.pattern


class Fake:
    async def run(self, argv, **kw):
        return Result(argv, 0, "ok\n", "")


async def test_agent_roundtrip_over_unix_socket(tmp_path):
    me = pwd.getpwuid(os.getuid()).pw_name
    path = tmp_path / "agent.sock"
    agent = Agent(user=me, path=path, runner=Fake())  # type: ignore[arg-type]
    server = await asyncio.start_unix_server(agent.handle, path=str(path))
    async with server:
        runner = AgentRunner(path)
        out = await runner.run(["uname", "-a"])
        assert out.stdout == "ok\n"
        with pytest.raises(PermissionError):
            await runner.run(["bash", "-c", "id"])


async def test_agent_answers_when_a_program_is_missing(tmp_path):
    import asyncio
    import getpass

    from opstend.agent import Agent, AgentRunner

    class Missing:
        async def run(self, argv, **kw):
            raise FileNotFoundError(2, "No such file", argv[0])

    agent = Agent(path=tmp_path / "a.sock", user=getpass.getuser(), runner=Missing())
    server = asyncio.create_task(agent.serve())
    for _ in range(50):
        if (tmp_path / "a.sock").exists():
            break
        await asyncio.sleep(0.02)
    try:
        res = await AgentRunner(path=tmp_path / "a.sock").run(["virsh", "list"], check=False)
        assert res.code == 127 and "not installed" in res.stderr
    finally:
        server.cancel()


async def test_the_agent_says_what_it_runs_and_what_it_started_again(tmp_path):
    """The watcher of crashed containers hears of each command before it runs, and fills
    the state query's last column (`backends.podman_restart`)."""
    heard: list[list[str]] = []

    class Heard:
        async def saw(self, argv):
            heard.append(argv)

        def answer(self, argv, stdout):
            return stdout.replace("?", "1,137,0,0")

    class Fake:
        async def run(self, argv, **kw):
            assert heard == [argv]
            return Result(argv, 0, "shop\t?\n", "")

    path = tmp_path / "a.sock"
    me = pwd.getpwuid(os.getuid()).pw_name
    agent = Agent(user=me, path=path, runner=Fake(), restarts=Heard())  # type: ignore[arg-type]
    async with await asyncio.start_unix_server(agent.handle, path=str(path)):
        done = await AgentRunner(path).run(["podman", "inspect", "--format", "x", "shop"])
    assert done.stdout == "shop\t1,137,0,0\n"
