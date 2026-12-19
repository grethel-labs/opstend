"""A stand-in for the host agent, for the cluster tests: it answers like Podman for one
application, `shop`, whose single container serves HTTP on a port of this machine.

Run: python fake_agent.py <socket> <http port> <folder>. In <folder>, a file `broken`
makes the application answer 503 (as if it hung) until it is restarted; every
`podman restart` is appended to `restarts`, every other command to `commands`.
"""

import asyncio
import json
import sys
from pathlib import Path

SOCKET, PORT, FOLDER = Path(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3])
CONTAINER = "shop-app"


def broken() -> bool:
    return (FOLDER / "broken").exists()


def answer(argv: list[str]) -> tuple[int, str, str]:
    with (FOLDER / "commands").open("a") as log:
        log.write(json.dumps(argv) + "\n")
    if argv[:2] == ["podman", "inspect"] and "--format" in argv:
        networks = json.dumps({"opstend-wl-shop": {"IPAddress": "127.0.0.1"}})
        names = [a for a in argv[4:] if not a.startswith("-")]
        lines = [f"{n}\ttrue\trunning\t0\t{networks}\t" for n in names if n == CONTAINER]
        return (0 if lines else 125), "\n".join(lines) + "\n", ""
    if argv[:2] == ["podman", "restart"]:
        with (FOLDER / "restarts").open("a") as log:
            log.write(" ".join(argv[2:]) + "\n")
        (FOLDER / "broken").unlink(missing_ok=True)
        return 0, "\n".join(argv[2:]) + "\n", ""
    if argv[:2] == ["podman", "run"]:
        # The application's checks from inside its network (manager.smoke_tests).
        return 0, "ok\n" + ("503" if broken() else "200"), ""
    if argv[-1:] == ["isolate"]:
        return 0, "firewall rebuilt", ""
    return 1, "", "not available in this test"


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    line = await reader.readline()
    try:
        request = json.loads(line)
        code, out, err = answer([str(a) for a in request.get("argv", [])])
        reply = {"code": code, "stdout": out, "stderr": err}
    except (ValueError, AttributeError):
        reply = {"error": "not a request"}
    writer.write(json.dumps(reply).encode() + b"\n")
    await writer.drain()
    writer.close()


async def http(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    await reader.readline()
    while (await reader.readline()) not in (b"\r\n", b"\n", b""):
        pass
    status = "503 Service Unavailable" if broken() else "200 OK"
    writer.write(f"HTTP/1.1 {status}\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok".encode())
    await writer.drain()
    writer.close()


async def main() -> None:
    SOCKET.unlink(missing_ok=True)
    agent = await asyncio.start_unix_server(handle, path=str(SOCKET))
    app = await asyncio.start_server(http, "127.0.0.1", PORT)
    async with agent, app:
        await asyncio.gather(agent.serve_forever(), app.serve_forever())


if __name__ == "__main__":
    asyncio.run(main())
