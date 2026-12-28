"""Interactive consoles: a terminal on a host or in a container.

The privileged agent starts the process in a pseudo terminal; the service relays
it to the browser over a WebSocket (and between nodes over the cluster's mutual
TLS). Only administrators open consoles, every session is in the audit trail,
and the targets are fixed: the host's login shell or a shell in a container.

Frames on the agent socket after the opening JSON line: one type byte, a 4-byte
big-endian length, the payload. Types: DATA (terminal bytes), RESIZE (JSON
``{"cols", "rows"}``), EXIT (JSON ``{"code"}``).
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import pty
import re
import signal
import struct
import termios
from typing import Any

DATA, RESIZE, EXIT = 0, 1, 2
MAX_FRAME = 1024 * 1024
CONTAINER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def frame(kind: int, payload: bytes) -> bytes:
    return struct.pack(">BI", kind, len(payload)) + payload


async def read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes] | None:
    try:
        head = await reader.readexactly(5)
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    kind, size = struct.unpack(">BI", head)
    if size > MAX_FRAME:
        return None
    try:
        return kind, await reader.readexactly(size)
    except (asyncio.IncompleteReadError, ConnectionError):
        return None


def _in_container(name: str, command: str | None) -> list[str]:
    """In the Proxmox container of that name where this server has one, else in Podman's."""
    from opstend.proxmox import lxc_console  # the root agent imports this module
    from opstend.workloads.backends import backend_for

    return lxc_console.argv(name, command) or backend_for().console_argv(name, command)


def command_for(target: str) -> list[str]:
    """The only programs a console may start."""
    if target == "host":
        return ["/bin/login", "-f", "root"]
    if target.startswith("container:"):
        name = target.removeprefix("container:")
        if not CONTAINER.fullmatch(name):
            raise ValueError("invalid container name")
        return _in_container(name, None)
    raise ValueError("unknown console target")


def _resize(fd: int, cols: int, rows: int) -> None:
    cols = max(10, min(int(cols), 500))
    rows = max(5, min(int(rows), 200))
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


async def serve_pty(
    req: dict[str, Any], reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """Agent side: run the target in a PTY and pump bytes both ways until it exits."""
    argv = command_for(str(req.get("target", "")))
    pid, fd = pty.fork()
    if pid == 0:  # child
        os.environ.update(TERM="xterm-256color", LANG="C.UTF-8")
        try:
            os.execvp(argv[0], argv)  # noqa: S606 - fixed program list, see command_for
        finally:
            os._exit(127)
    _resize(fd, req.get("cols", 100), req.get("rows", 30))
    loop = asyncio.get_running_loop()
    out: asyncio.Queue[bytes | None] = asyncio.Queue()

    def readable() -> None:
        try:
            data = os.read(fd, 65536)
        except OSError:
            data = b""
        if not data:
            loop.remove_reader(fd)
            out.put_nowait(None)
        else:
            out.put_nowait(data)

    loop.add_reader(fd, readable)

    async def pump_out() -> None:
        while (data := await out.get()) is not None:
            writer.write(frame(DATA, data))
            await writer.drain()

    async def pump_in() -> None:
        while (msg := await read_frame(reader)) is not None:
            kind, payload = msg
            if kind == DATA:
                os.write(fd, payload)
            elif kind == RESIZE:
                size = json.loads(payload)
                _resize(fd, size.get("cols", 100), size.get("rows", 30))

    tasks = [asyncio.create_task(pump_out()), asyncio.create_task(pump_in())]
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for t in tasks:
        t.cancel()
    with contextlib.suppress(OSError):
        loop.remove_reader(fd)
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGHUP)
    code = 0
    with contextlib.suppress(ChildProcessError):
        for _ in range(20):
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                code = os.waitstatus_to_exitcode(status)
                break
            await asyncio.sleep(0.05)
        else:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
    os.close(fd)
    with contextlib.suppress(ConnectionError):
        writer.write(frame(EXIT, json.dumps({"code": code}).encode()))
        await writer.drain()


async def open_agent_pty(
    target: str, cols: int, rows: int, path: Any = None
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Service side: ask the local agent for a console."""
    from opstend.agent import SOCKET

    reader, writer = await asyncio.open_unix_connection(str(path or SOCKET))
    writer.write(
        json.dumps({"op": "pty", "target": target, "cols": cols, "rows": rows}).encode() + b"\n"
    )
    await writer.drain()
    return reader, writer


# --- one command without a terminal (Zorec in the chat) -------------------------------

MAX_OUTPUT = 64 * 1024


def shell_argv(target: str, command: str) -> list[str]:
    """`sh -c` on the host or inside a container; the same targets as consoles."""
    if target == "host":
        return ["/bin/sh", "-lc", command]
    if target.startswith("container:"):
        name = target.removeprefix("container:")
        if not CONTAINER.fullmatch(name):
            raise ValueError("invalid container name")
        return _in_container(name, command)
    raise ValueError("unknown command target")


async def run_shell(target: str, command: str, timeout: float = 60) -> dict[str, Any]:
    """Agent side: run one command and return its exit code and (bounded) output."""
    argv = shell_argv(target, command)
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,  # so that all of it can be ended, also inside a container
        env={
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "LANG": "C.UTF-8",
            "TERM": "dumb",
        },
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), min(timeout, 600))
    except TimeoutError:
        # The whole group: `lxc-attach` alone would leave the command running inside.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()
        return {"code": 124, "stdout": "", "stderr": "timed out"}
    return {
        "code": proc.returncode or 0,
        "stdout": out[-MAX_OUTPUT:].decode(errors="replace"),
        "stderr": err[-MAX_OUTPUT:].decode(errors="replace"),
    }


async def agent_shell(
    target: str, command: str, timeout: float = 60, path: Any = None
) -> dict[str, Any]:
    """Service side: ask the local agent to run one command."""
    from opstend.agent import MAX_ANSWER, SOCKET

    reader, writer = await asyncio.open_unix_connection(str(path or SOCKET), limit=MAX_ANSWER)
    writer.write(
        json.dumps(
            {"op": "shell", "target": target, "command": command, "timeout": timeout}
        ).encode()
        + b"\n"
    )
    await writer.drain()
    line = await reader.readline()
    writer.close()
    if not line:
        raise ConnectionError("the agent closed the connection without an answer")
    data: dict[str, Any] = json.loads(line)
    if "error" in data:
        raise PermissionError(data["error"])
    return data
