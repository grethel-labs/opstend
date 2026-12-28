"""Run commands on another cluster node's own machine.

Every node manages the machine it runs on through its local agent. When the
leader needs that machine (deploy a workload, patch, scan), it sends the command
to the node over the cluster's mutual TLS connection; the node hands it to its
agent, which applies the same allowlist and deny rules as for local commands.
No SSH keys are distributed between nodes.
"""

from __future__ import annotations

import asyncio
import base64
import ssl
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from functools import partial
from typing import Any

import httpx

from opstend import packages
from opstend.adapters.linux import Linux
from opstend.adapters.runner import CommandError, Result, Runner
from opstend.core import inflight
from opstend.core.inflight import counted
from opstend.hostpower import BOOT_ID
from opstend.i18n import tr

ASK = 5.0  # seconds to reach a node, or to hear what runs there


class ClusterRunner(Runner):
    def __init__(
        self,
        url: Callable[[], str | None],
        context: Callable[[], ssl.SSLContext],
        node_id: str = "",
        off: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        super().__init__()
        self._off = off  # whether its server says this machine is switched off
        self._node_id = node_id
        self._url = url
        self._context = context

    def available(self, program: str) -> bool:
        return True

    @property
    def machine(self) -> str | None:
        return self._node_id or None

    async def commands(self, key: str, stop: bool = False, seal: bool = False) -> list[bool] | None:
        url = self._url()
        if not url:
            raise ConnectionError("the node is not reachable")
        # A node that is off is noticed quickly; only stopping takes a while to answer.
        limit = httpx.Timeout(40 if stop else ASK, connect=ASK)
        async with httpx.AsyncClient(verify=self._context(), timeout=limit) as client:
            body = {"key": key, "stop": stop} | ({"seal": True} if seal else {})
            resp = await client.post(f"{url}/cluster/commands", json=body)
        if resp.status_code != 200:  # a node of an earlier version has no such path
            return None
        data = resp.json()
        found = data.get("commands")
        if seal and data.get("sealed") is not True:  # a node of an earlier version
            return None
        return [bool(x) for x in found] if isinstance(found, list) else None

    @counted
    async def run(
        self,
        argv: list[str],
        *,
        check: bool = True,
        input_data: bytes | None = None,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
    ) -> Result:
        url = self._url()
        if not url:
            raise ConnectionError("the node is not reachable")
        limit = timeout or self.timeout
        body = {
            "argv": argv,
            "env": env or {},
            "timeout": limit,
            "stdin": base64.b64encode(input_data).decode() if input_data is not None else None,
        }
        if key := inflight.key():
            body |= {"key": key, "stoppable": inflight.is_stoppable()}
        if inflight.is_anyway():
            body["anyway"] = True
        package = packages.changes_packages(argv) is not None
        try:
            resp = await self._post(url, body, limit)
        except httpx.TransportError as exc:
            if not package or isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
                raise  # never sent
            resp = await self._attach(argv, limit, exc)
        if package and resp.status_code == 503:  # its agent went while it was waited for
            lost = ConnectionError(resp.json().get("detail", "the node's agent did not answer"))
            resp = await self._attach(argv, limit, lost)
        if resp.status_code == 403:
            detail = resp.json().get("detail", "refused")
            if detail == str(inflight.copying_here()):  # in the reader's language
                detail = inflight.copying_here()
            raise PermissionError(detail)
        if resp.status_code == 503:  # its agent is restarting: like a node out of reach
            raise ConnectionError(resp.json().get("detail", "the node's agent did not answer"))
        resp.raise_for_status()
        data = resp.json()
        result = Result(
            argv, int(data["code"]), data["stdout"], data["stderr"], bool(data.get("stopped"))
        )
        packages.heard(data.get("about"))
        if check and result.code != 0 and not result.stopped:
            raise CommandError(argv, result.code, result.stderr)
        return result

    # Commands that may take longer than this are watched for a restart of their computer,
    # looked at this often.
    watched = 120.0
    look = 30.0

    async def _post(self, url: str, body: dict[str, Any], limit: float) -> httpx.Response:
        """Send a command and wait for its answer. A computer that lost power answers
        nothing and closes nothing: the wait would last as long as the command may take.
        Once it is back under another boot id, or its server says the virtual machine is
        switched off, the command is certainly over."""
        async with httpx.AsyncClient(verify=self._context(), timeout=limit + 15) as client:
            sent = asyncio.ensure_future(client.post(f"{url}/cluster/exec", json=body))
            if limit <= self.watched:
                return await sent
            restarted = asyncio.ensure_future(self._restarted())
            try:
                await asyncio.wait({sent, restarted}, return_when=asyncio.FIRST_COMPLETED)
                if sent.done():
                    return sent.result()
                if restarted.result():
                    raise ConnectionError(
                        tr(
                            "The computer was switched off while this command ran on it, which ended it."
                        )
                    )
                raise ConnectionError(
                    tr("The computer restarted while this command ran on it, which ended it.")
                )
            finally:
                for task in (sent, restarted):
                    task.cancel()

    async def _restarted(self) -> bool:
        """Returns once the computer runs under another boot id than at the first look
        (False), or is a virtual machine that is switched off (True)."""
        first = None
        while True:
            now = await self._boot()
            if first and now and now != first:
                return False
            if not now and self._off is not None and await self._off():
                return True
            first = first or now
            await asyncio.sleep(self.look)

    async def _boot(self) -> str | None:
        """The boot id of the node's computer; None while it does not say."""
        body = {"argv": ["cat", BOOT_ID], "env": {}, "timeout": 10, "stdin": None}
        try:
            async with httpx.AsyncClient(verify=self._context(), timeout=15) as client:
                resp = await client.post(f"{self._url()}/cluster/exec", json=body)
            data = resp.json() if resp.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            return None
        return str(data.get("stdout") or "").strip() or None

    # Seconds to get back to a node that restarts while a package run is waited for.
    rejoin = 300.0

    async def _attach(self, argv: list[str], limit: float, lost: Exception) -> httpx.Response:
        """The node's service or agent restarted: its package run goes on. Ask for the
        result of that one; an earlier version has no such path, and nothing runs twice."""
        loop = asyncio.get_running_loop()
        until = loop.time() + self.rejoin
        body = {"command": argv, "key": inflight.key()}
        while True:
            url = self._url()
            try:
                async with httpx.AsyncClient(verify=self._context(), timeout=limit + 15) as client:
                    resp = await client.post(f"{url}/cluster/exec/attach", json=body)
            except httpx.TransportError:  # still on its way back
                pass
            else:
                if resp.status_code == 200:
                    return resp
                if resp.status_code != 503:  # nothing to wait for there
                    raise lost
            if loop.time() >= until:
                raise lost
            await asyncio.sleep(2)

    # The node reads a secret from OpenBao itself (secretstore), so its value never
    # passes through the node that leads.
    reads_secrets = True

    @counted
    async def run_with_secret(
        self,
        argv: list[str],
        path: str,
        timeout: float = 900,
        input_data: bytes | None = None,
    ) -> Result:
        """`input_data` (never a secret) goes first on standard input, the value after."""
        url = self._url()
        if not url:
            raise ConnectionError("the node is not reachable")
        body: dict[str, Any] = {"argv": argv, "env": {}, "timeout": timeout, "stdin_openbao": path}
        if input_data is not None:
            body["stdin"] = base64.b64encode(input_data).decode()
        if job_key := inflight.key():
            body |= {"key": job_key, "stoppable": inflight.is_stoppable()}
        async with httpx.AsyncClient(verify=self._context(), timeout=timeout + 15) as client:
            resp = await client.post(f"{url}/cluster/exec", json=body)
        if resp.status_code == 503:
            detail = str(resp.json().get("detail", "OpenBao unreachable"))
            if detail.startswith("OpenBao"):
                # Only then does the leading node pass the value on itself.
                raise ConnectionRefusedError(detail)
            raise ConnectionError(detail)  # its agent is restarting: try again later
        if resp.status_code in (403, 409):
            raise RuntimeError(resp.json().get("detail", "refused"))
        resp.raise_for_status()
        data = resp.json()
        return Result(
            argv, int(data["code"]), data["stdout"], data["stderr"], bool(data.get("stopped"))
        )


class Machines(Mapping[str, Linux]):
    """Linux adapters by host id: configured ones plus each node's own machine."""

    def __init__(
        self,
        configured: dict[str, Linux],
        nodes: Callable[[], list[dict[str, Any]]],
        peers: Callable[[], dict[str, str]],
        context: Callable[[str], ssl.SSLContext] | None,
        off: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        self._off = off
        self.configured = configured
        self._nodes = nodes
        self._peers = peers
        self._context = context
        self._cache: dict[str, Linux] = {}

    def _url_of(self, node_id: str) -> Callable[[], str | None]:
        return lambda: self._peers().get(node_id)

    def _remote(self) -> dict[str, Linux]:
        if self._context is None:
            return {}
        out: dict[str, Linux] = {}
        for node in self._nodes():
            host_id = node.get("host_id")
            if not host_id or host_id in self.configured:
                continue
            adapter = self._cache.get(host_id)
            if adapter is None:
                adapter = Linux(
                    host_id,
                    node.get("address", ""),
                    ClusterRunner(
                        self._url_of(str(node["id"])),
                        partial(self._context, str(node["id"])),
                        str(node["id"]),
                        partial(self._off, str(node["id"])) if self._off else None,
                    ),
                    site=node.get("site", "default"),
                )
                self._cache[host_id] = adapter
            out[host_id] = adapter
        return out

    def _all(self) -> dict[str, Linux]:
        return {**self._remote(), **self.configured}

    def __getitem__(self, key: str) -> Linux:
        return self._all()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._all())

    def __len__(self) -> int:
        return len(self._all())


def scoped(doc_id: str, scopes: Sequence[str]) -> bool:
    """Whether an inventory id belongs to one of the host scopes (`linux:a`, `linux:a:…`, `linux:a/…`)."""
    return any(doc_id == s or doc_id.startswith((f"{s}:", f"{s}/")) for s in scopes)
