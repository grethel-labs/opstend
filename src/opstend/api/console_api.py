"""Console WebSockets: browser ↔ web node ↔ (cluster mTLS) ↔ the target node's agent.

Browser and node-to-node messages share one format: binary messages carry terminal
bytes, text messages carry JSON control (``{"type": "resize", "cols", "rows"}`` in,
``{"type": "exit", "code"}`` out).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlparse

from fastapi import Depends, FastAPI, HTTPException, WebSocket, WebSocketDisconnect

from opstend.console import DATA, EXIT, RESIZE, frame, open_agent_pty, read_frame
from opstend.i18n import said, tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.console")
TARGET = re.compile(
    r"^(host:(?P<host>[\w.:-]+)|container:(?P<chost>linux:[\w.-]+):(?P<name>[\w.-]+))$"
)

Send = Callable[[bytes | str], Awaitable[None]]
Receive = Callable[[], Awaitable[bytes | str | None]]


def parse_target(target: str) -> tuple[str, str]:
    """`host:<host id>` or `container:<host id>:<name>` -> (host id, agent target)."""
    m = TARGET.fullmatch(target)
    if not m:
        raise ValueError("unknown console target")
    if m.group("host"):
        return m.group("host"), "host"
    return m.group("chost"), f"container:{m.group('name')}"


async def relay_agent(
    agent_target: str, cols: int, rows: int, send: Send, receive: Receive
) -> int | None:
    """Connect to the local agent and pump until either side ends. Returns the exit code."""
    reader, writer = await open_agent_pty(agent_target, cols, rows)
    code: int | None = None

    async def from_agent() -> None:
        nonlocal code
        while (msg := await read_frame(reader)) is not None:
            kind, payload = msg
            if kind == DATA:
                await send(payload)
            elif kind == EXIT:
                code = int(json.loads(payload).get("code", 0))
                await send(json.dumps({"type": "exit", "code": code}))
                return

    async def to_agent() -> None:
        while (msg := await receive()) is not None:
            if isinstance(msg, bytes):
                writer.write(frame(DATA, msg))
            else:
                ctl = json.loads(msg)
                if ctl.get("type") == "resize":
                    writer.write(frame(RESIZE, json.dumps(ctl).encode()))
            await writer.drain()

    tasks = [asyncio.create_task(from_agent()), asyncio.create_task(to_agent())]
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for t in tasks:
        t.cancel()
    writer.close()
    return code


async def relay_remote(url: str, ctx: Any, send: Send, receive: Receive) -> None:
    """Relay to another node's /cluster/pty over mutual TLS."""
    from websockets.asyncio.client import connect

    async with connect(url, ssl=ctx, max_size=2**20, open_timeout=10) as remote:

        async def down() -> None:
            async for msg in remote:
                await send(msg)

        async def up() -> None:
            while (msg := await receive()) is not None:
                await remote.send(msg)

        tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in tasks:
            t.cancel()


def ws_io(ws: WebSocket) -> tuple[Send, Receive]:
    async def send(msg: bytes | str) -> None:
        if isinstance(msg, bytes):
            await ws.send_bytes(msg)
        else:
            await ws.send_text(msg)

    async def receive() -> bytes | str | None:
        try:
            msg = await ws.receive()
        except WebSocketDisconnect:
            return None
        if msg.get("type") == "websocket.disconnect":
            return None
        if msg.get("bytes") is not None:
            return bytes(msg["bytes"])
        return str(msg.get("text") or "{}")

    return send, receive


def routes(app: FastAPI, rt: Runtime, session_of: Callable[[WebSocket], Any]) -> None:
    @app.websocket("/api/console")
    async def console(ws: WebSocket, target: str, cols: int = 100, rows: int = 30) -> None:
        # Browsers send cookies with cross-site WebSocket requests; the origin check stops
        # other sites from opening a console with the administrator's session.
        """WebSocket: a terminal on a host or container (administrators, same origin only; not
        usable with API tokens).
        """
        origin = ws.headers.get("origin") or ""
        if urlparse(origin).netloc != ws.headers.get("host"):
            await ws.close(code=4403)
            return
        s = session_of(ws)
        if s is None or s.role != "admin":
            await ws.close(code=4401)
            return
        try:
            host_id, agent_target = parse_target(target)
        except ValueError:
            await ws.close(code=4404)
            return
        await ws.accept()
        send, receive = ws_io(ws)
        rt.audit.record(s.user, "console.open", target)
        try:
            if rt.demo:
                await demo_console(target, send, receive)
            elif host_id in rt.own_hosts():
                await relay_agent(agent_target, cols, rows, send, receive)
            else:
                node = next((n for n in rt.store.list("node") if n.get("host_id") == host_id), None)
                peers = json.loads(rt.store.meta("peers") or "{}")
                if node is None or node["id"] not in peers or rt.identity is None:
                    await send(
                        json.dumps({"type": "error", "message": "no node manages this host"})
                    )
                else:
                    url = peers[node["id"]].replace("https://", "wss://", 1)
                    await relay_remote(
                        f"{url}/cluster/pty?target={quote(agent_target)}&cols={cols}&rows={rows}",
                        rt.identity.client_context(node["id"]),
                        send,
                        receive,
                    )
        except Exception as exc:
            # The target comes from the request: no line breaks into the log.
            log.warning("console %s failed: %s", target.replace("\r", " ").replace("\n", " "), exc)
            with contextlib.suppress(Exception):
                await send(json.dumps({"type": "error", "message": said(exc, 200)}))
        finally:
            rt.audit.record(s.user, "console.close", target)
            with contextlib.suppress(Exception):
                await ws.close()


def cluster_routes(app: FastAPI, rt: Runtime) -> None:
    @app.websocket("/cluster/pty")
    async def pty(ws: WebSocket, target: str, cols: int = 100, rows: int = 30) -> None:
        # The cluster port already required a certificate from the cluster CA.
        if not rt.own_hosts():
            await ws.close(code=4403)
            return
        await ws.accept()
        send, receive = ws_io(ws)
        try:
            await relay_agent(target, cols, rows, send, receive)
        except (ValueError, PermissionError, OSError) as exc:
            with contextlib.suppress(Exception):
                await send(json.dumps({"type": "error", "message": said(exc, 200)}))
        finally:
            with contextlib.suppress(Exception):
                await ws.close()


async def demo_console(target: str, send: Send, receive: Receive) -> None:
    """A tiny pretend shell for the demo: a few commands with canned output."""
    name = target.split(":")[-1]
    prompt = f"\x1b[1;32mroot@{name}\x1b[0m:\x1b[1;34m~\x1b[0m# "
    canned = {
        "uptime": " 14:02:11 up 12 days,  3:41,  1 user,  load average: 0.21, 0.18, 0.15",
        "df -h": "Filesystem      Size  Used Avail Use% Mounted on\r\n/dev/sda2        64G   19G   42G  31% /",
        "free -m": "               total        used        free\r\nMem:            7872        2210        4011",
        "podman ps -a --filter name=sensors": "CONTAINER ID  IMAGE                              STATUS                    NAMES\n8c1d22f0a913  ghcr.io/workshop/sensors:2.4.1   Exited (1) 4 minutes ago  sensors",
        "podman logs --tail 30 sensors": "2026-11-28T13:58:02 sensors 2.4.1 starting\n2026-11-28T13:58:02 opening serial port /dev/ttyUSB0\n2026-11-28T13:58:02 error: /dev/ttyUSB0: no such device (was the USB adapter unplugged or not passed to the container?)\n2026-11-28T13:58:02 exiting with status 1",
        "podman ps": "CONTAINER ID  IMAGE                               STATUS        NAMES\r\n3f2a9c1d0b77  docker.io/louislam/uptime-kuma:2   Up 3 days     kuma-app",
        "systemctl --failed": "  UNIT              LOAD   ACTIVE SUB    DESCRIPTION\r\n● sensors.service loaded failed failed Sensor bridge",
    }
    await send(f"Demo console on {name}. Try: {', '.join(canned)}\r\n{prompt}".encode())
    line = ""
    while (msg := await receive()) is not None:
        if not isinstance(msg, bytes):
            continue
        for ch in msg.decode(errors="ignore"):
            if ch in "\r\n":
                cmd = line.strip()
                out = canned.get(cmd, f"{cmd.split()[0]}: not available in the demo" if cmd else "")
                await send(("\r\n" + (out + "\r\n" if out else "") + prompt).encode())
                line = ""
            elif ch == "\x7f":
                if line:
                    line = line[:-1]
                    await send(b"\b \b")
            elif ch == "\x03":
                line = ""
                await send(("^C\r\n" + prompt).encode())
            elif ch.isprintable():
                line += ch
                await send(ch.encode())


# --- graphical screens (Proxmox VNC) ---------------------------------------------------

SCREEN_TTL = 60.0


class Screens:
    """One-time screen sessions on this node: id -> VNC proxy details (or a remote node)."""

    def __init__(self) -> None:
        self.sessions: dict[str, tuple[float, dict[str, Any]]] = {}

    def add(self, info: dict[str, Any]) -> str:
        import secrets
        import time

        now = time.monotonic()
        self.sessions = {k: v for k, v in self.sessions.items() if now - v[0] < SCREEN_TTL}
        sid = secrets.token_urlsafe(24)
        self.sessions[sid] = (now, info)
        return sid

    def take(self, sid: str) -> dict[str, Any] | None:
        import time

        item = self.sessions.pop(sid, None)
        if item is None or time.monotonic() - item[0] > SCREEN_TTL:
            return None
        return item[1]


def _proxmox_for(rt: Runtime, guest_id: str) -> tuple[Any, Any] | None:
    from opstend.adapters.proxmox import Proxmox
    from opstend.core.models import Guest

    doc = rt.store.get("guest", guest_id)
    if doc is None:
        return None
    guest = Guest.model_validate(doc)
    for prefix, adapter in rt.integrations.compute.items():
        if guest.host_id.startswith(prefix) and isinstance(adapter, Proxmox):
            return guest, adapter
    return None


async def open_screen(rt: Runtime, guest_id: str) -> dict[str, Any]:
    """Create a VNC proxy here, or on the leader when only it reads Proxmox."""
    found = _proxmox_for(rt, guest_id)
    if found is not None:
        guest, adapter = found
        info = await adapter.vnc(guest)
        sid = rt.screens.add(info)
        return {"session": sid, "password": info["ticket"], "node": rt.config.node.id}
    if rt.raft.leader_id and rt.raft.leader_id != rt.config.node.id:
        remote = await rt._forward("/cluster/screen-open", {"guest": guest_id})
        if remote and remote.get("session"):
            sid = rt.screens.add({"remote": remote["node"], "session": remote["session"]})
            return {"session": sid, "password": remote["password"], "node": remote["node"]}
    raise LookupError("no node here can open this screen")


async def relay_vnc(info: dict[str, Any], send: Send, receive: Receive) -> None:
    from websockets.asyncio.client import connect

    async with connect(
        info["url"],
        ssl=info["ssl"],
        additional_headers=info["headers"],
        subprotocols=["binary"],  # type: ignore[list-item]
        max_size=2**22,
        open_timeout=10,
    ) as vnc:

        async def down() -> None:
            async for msg in vnc:
                await send(msg if isinstance(msg, bytes) else msg.encode())

        async def up() -> None:
            while (msg := await receive()) is not None:
                if isinstance(msg, bytes):
                    await vnc.send(msg)

        tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in tasks:
            t.cancel()


def screen_routes(
    app: FastAPI,
    rt: Runtime,
    session_of: Callable[[Any], Any],
    interactive: Callable[..., Any],
) -> None:
    @app.post("/api/guests/{guest_id}/screen")
    async def screen_open(guest_id: str, s: Any = Depends(interactive)) -> dict[str, Any]:
        """Open a one-time screen session for a Proxmox VM (administrators, in the web
        app).
        """
        if rt.demo:
            raise HTTPException(
                409, tr("Screens need a connected Proxmox host. The demo has none.")
            )
        try:
            data = await open_screen(rt, guest_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        rt.audit.record(s.user, "screen.open", f"guest/{guest_id}")
        return data

    @app.websocket("/api/screen/{sid}")
    async def screen(ws: WebSocket, sid: str) -> None:
        """WebSocket: the VNC stream of a screen session (same origin only)."""
        origin = ws.headers.get("origin") or ""
        s = session_of(ws)
        if urlparse(origin).netloc != ws.headers.get("host") or s is None or s.role != "admin":
            await ws.close(code=4403)
            return
        info = rt.screens.take(sid)
        if info is None:
            await ws.close(code=4404)
            return
        await ws.accept(
            subprotocol="binary" if "binary" in ws.scope.get("subprotocols", []) else None
        )
        send, receive = ws_io(ws)
        try:
            if "remote" in info:
                peers = json.loads(rt.store.meta("peers") or "{}")
                url = peers[info["remote"]].replace("https://", "wss://", 1)
                if rt.identity is None:
                    raise RuntimeError("this node has no cluster identity")
                await relay_remote(
                    f"{url}/cluster/screen/{info['session']}",
                    rt.identity.client_context(info["remote"]),
                    send,
                    receive,
                )
            else:
                await relay_vnc(info, send, receive)
        except Exception as exc:
            log.warning("screen failed: %s", exc)
        finally:
            with contextlib.suppress(Exception):
                await ws.close()


def cluster_screen_routes(app: FastAPI, rt: Runtime) -> None:
    @app.post("/cluster/screen-open")
    async def screen_open(body: dict[str, Any]) -> dict[str, Any]:
        found = _proxmox_for(rt, str(body.get("guest", "")))
        if found is None:
            raise HTTPException(404, "no Proxmox access for this VM or container here")
        guest, adapter = found
        info = await adapter.vnc(guest)
        return {
            "result": {
                "session": rt.screens.add(info),
                "password": info["ticket"],
                "node": rt.config.node.id,
            }
        }

    @app.websocket("/cluster/screen/{sid}")
    async def screen(ws: WebSocket, sid: str) -> None:
        info = rt.screens.take(sid)
        if info is None or "remote" in info:
            await ws.close(code=4404)
            return
        await ws.accept()
        send, receive = ws_io(ws)
        try:
            await relay_vnc(info, send, receive)
        finally:
            with contextlib.suppress(Exception):
                await ws.close()


# --- one command for Zorec in the chat --------------------------------------------------

DEMO_OUTPUT = {
    "podman ps -a --filter name=sensors": "CONTAINER ID  IMAGE                              STATUS                    NAMES\n8c1d22f0a913  ghcr.io/workshop/sensors:2.4.1   Exited (1) 4 minutes ago  sensors",
    "podman logs --tail 30 sensors": "2026-11-28T13:58:02 sensors 2.4.1 starting\n2026-11-28T13:58:02 opening serial port /dev/ttyUSB0\n2026-11-28T13:58:02 error: /dev/ttyUSB0: no such device (was the USB adapter unplugged or not passed to the container?)\n2026-11-28T13:58:02 exiting with status 1",
    "uptime": " 14:02:11 up 12 days,  3:41,  1 user,  load average: 0.21, 0.18, 0.15",
    "df -h": "Filesystem      Size  Used Avail Use% Mounted on\n/dev/sda2        64G   19G   42G  31% /",
    "free -m": "               total        used        free\nMem:            7872        2210        4011",
    "systemctl --failed": "  UNIT              LOAD   ACTIVE SUB    DESCRIPTION\n● sensors.service loaded failed failed Sensor bridge",
    "systemctl status sensors": "× sensors.service - Sensor bridge\n     Active: failed (Result: exit-code)\n    Process: 4211 ExecStart=/usr/local/bin/sensors (code=exited, status=1/FAILURE)",
    "journalctl -u sensors -n 20 --no-pager": "sensors[4211]: error: cannot open /dev/ttyUSB0: No such file or directory\nsystemd[1]: sensors.service: Failed with result 'exit-code'.",
    "podman ps": "CONTAINER ID  IMAGE                               STATUS        NAMES\n3f2a9c1d0b77  docker.io/louislam/uptime-kuma:2   Up 3 days     kuma-app",
}


async def shell_on(rt: Runtime, target: str, command: str, timeout: float = 60) -> dict[str, Any]:
    """Run one command on a host or in a container: locally, or on the node that owns it."""
    host_id, agent_target = parse_target(target)
    if rt.demo:
        out = DEMO_OUTPUT.get(command.strip())
        if out is None:
            prog = command.split()[0] if command.split() else command
            return {"code": 0, "stdout": f"(demo) {prog}: ran on {host_id}", "stderr": ""}
        return {"code": 0, "stdout": out, "stderr": ""}
    if host_id in rt.own_hosts():
        from opstend.console import agent_shell

        return await agent_shell(agent_target, command, timeout)
    node = next((n for n in rt.store.list("node") if n.get("host_id") == host_id), None)
    peers = json.loads(rt.store.meta("peers") or "{}")
    if node is None or node["id"] not in peers or rt.identity is None:
        raise LookupError("no node manages this host")
    import httpx

    async with httpx.AsyncClient(
        verify=rt.identity.client_context(node["id"]), timeout=timeout + 15
    ) as c:
        resp = await c.post(
            f"{peers[node['id']]}/cluster/shell",
            json={"target": agent_target, "command": command, "timeout": timeout},
        )
    if resp.status_code != 200:
        raise PermissionError(resp.json().get("detail", "refused"))
    data: dict[str, Any] = resp.json()
    return data


def cluster_shell_routes(app: FastAPI, rt: Runtime) -> None:
    @app.post("/cluster/shell")
    async def shell(body: dict[str, Any]) -> dict[str, Any]:
        if not rt.own_hosts():
            raise HTTPException(403, "this node does not manage its machine")
        from opstend.console import agent_shell

        try:
            return await agent_shell(
                str(body.get("target", "")),
                str(body.get("command", "")),
                float(body.get("timeout") or 60),
            )
        except (PermissionError, ValueError) as exc:
            raise HTTPException(403, str(exc)) from exc
