"""The agent's socket while the agent starts or restarts, as during an update."""

import asyncio
import contextlib
import getpass
import os
import stat
from pathlib import Path

import pytest

from opstend import agent as agent_module
from opstend.agent import Agent, AgentRunner


async def test_the_socket_is_the_services_from_the_first_moment(tmp_path, monkeypatch):
    path = tmp_path / "agent.sock"
    seen: list[int] = []
    real = os.replace

    def watch(source, target):
        seen.append(stat.S_IMODE(os.stat(source).st_mode))
        assert not os.path.exists(target)  # nobody could have found it earlier
        real(source, target)

    monkeypatch.setattr(os, "replace", watch)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    agent = Agent(path=path, user=getpass.getuser())
    serving = asyncio.create_task(agent.serve())
    try:
        for _ in range(100):
            if path.exists():
                break
            await asyncio.sleep(0.01)
        assert seen == [0o600]
        reader, writer = await asyncio.open_unix_connection(str(path))  # it answers
        writer.write(b"{}\n")
        await reader.read()
        writer.close()
        await writer.wait_closed()
    finally:
        serving.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await serving


async def test_the_web_app_waits_for_an_agent_that_is_restarting(tmp_path):
    path = tmp_path / "agent.sock"
    runner = AgentRunner(path)

    async def answer(reader, writer):
        writer.close()

    async def start_late():
        await asyncio.sleep(0.4)
        return await asyncio.start_unix_server(answer, path=str(path))

    late = asyncio.create_task(start_late())
    _, writer = await runner._connect()
    writer.close()
    await writer.wait_closed()
    server = await late
    server.close()
    await server.wait_closed()

    runner = AgentRunner(tmp_path / "nothing.sock")
    runner.patience = 0.3
    with pytest.raises(FileNotFoundError):
        await runner._connect()


def test_needrestart_is_told_to_leave_opstend_running(tmp_path):
    from opstend.agent import KEEP_RUNNING, keep_running_through_updates

    target = tmp_path / "conf.d" / "opstend.conf"
    keep_running_through_updates(target)
    assert target.read_text() == KEEP_RUNNING
    assert r"qr(^opstend(-agent)?\.service$)} = 0;" in KEEP_RUNNING
    before = target.stat().st_mtime_ns
    keep_running_through_updates(target)  # nothing to do the second time
    assert target.stat().st_mtime_ns == before


def test_a_failure_to_complete_profiles_never_stops_the_agent(monkeypatch, caplog):
    from opstend import agent

    def broken() -> list[str]:
        raise RuntimeError("boom")

    monkeypatch.setattr(agent.distro_profiles, "complete_profiles", broken)
    agent.complete_distro_profiles()
    assert "could not complete the distribution's AppArmor profiles: boom" in caplog.text


def test_what_the_agent_noted_outlasts_its_restart():
    """systemd removes a service's folder under /run when it stops, unless told not to: the
    commands under way and the sealed jobs are noted there (OpenRC leaves it anyway)."""
    service = Path(agent_module.__file__).parent / "service" / "systemd" / "opstend-agent.service"
    assert "\nRuntimeDirectoryPreserve=yes\n" in service.read_text()
