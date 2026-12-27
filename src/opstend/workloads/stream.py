"""The unprivileged side of a volume copy: stream between host agents.

``export_stream`` reads the tar stream from the local agent, ``import_stream``
writes one into it. Between hosts the stream travels over the cluster's mutual TLS
connection, directly from the source node to the target node.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from opstend.core import inflight
from opstend.workloads import copying

CHUNK = 256 * 1024


async def _open(
    direction: str, volume: str, options: dict[str, Any], path: Path | None
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    from opstend.agent import MAX_ANSWER, SOCKET

    reader, writer = await asyncio.open_unix_connection(str(path or SOCKET), limit=MAX_ANSWER)
    blob = json.dumps(options).encode() + b"\n"
    request = {"op": "volume", "direction": direction, "volume": volume, "options": len(blob)}
    if key := inflight.key():
        request["key"] = key
    writer.write(json.dumps(request).encode() + b"\n" + blob)
    await writer.drain()
    return reader, writer


async def export_stream(
    volume: str, options: dict[str, Any], path: Path | None = None
) -> AsyncIterator[bytes]:
    reader, writer = await _open("export", volume, options, path)
    try:
        while chunk := await reader.read(CHUNK):
            yield chunk
    finally:
        writer.close()


async def import_stream(
    volume: str,
    options: dict[str, Any],
    chunks: AsyncIterator[bytes],
    path: Path | None = None,
) -> dict[str, Any]:
    reader, writer = await _open("import", volume, options, path)
    # Read while sending: an import that stops early (no room left, a bad stream) answers
    # before the agent closes, and that answer says why. Without it, all the sender sees
    # is the connection that was reset.
    answer = asyncio.ensure_future(reader.readline())
    try:
        try:
            async for chunk in chunks:
                if answer.done():
                    break
                writer.write(chunk)
                await writer.drain()
            else:
                writer.write_eof()
        except (ConnectionResetError, BrokenPipeError):
            if not answer.done():
                raise
        line = await answer
    finally:
        if not answer.done():
            answer.cancel()
        writer.close()
        # Stopped early: the source stops too, instead of exporting into nothing.
        stop = getattr(chunks, "aclose", None)
        if stop is not None:
            await stop()
    if not line:
        raise ConnectionError("the agent closed the connection without an answer")
    data: dict[str, Any] = json.loads(line)
    if data.get("busy"):  # another copy writes there: asked again later
        raise copying.BrokenOff(inflight.copying_here())
    if "error" in data:
        raise RuntimeError(data["error"])
    return data
