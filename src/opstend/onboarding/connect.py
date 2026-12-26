"""Connect a freshly installed OpsTend node to this cluster, from this cluster.

The person confirms the new node's certificate fingerprint and gives its setup
code. This cluster then creates a one-time connection code and hands it to the new
node over the pinned connection; the node enrolls and restarts as a member.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Protocol

import httpx

from opstend.client import ApiError, Client, pinned_certificate
from opstend.i18n import said, tr
from opstend.onboarding.tasks import Progress

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class Request(Protocol):
    address: str
    port: int
    fingerprint: str
    setup_code: Any  # SecretStr
    name: str


def web_url(address: str, port: int) -> str:
    host = f"[{address}]" if ":" in address else address
    return f"https://{host}:{port}"


async def connect_fresh_node(rt: Runtime, req: Request, progress: Progress) -> dict[str, Any]:
    url = web_url(req.address, req.port)
    progress.plan(
        tr("Check the new OpsTend"),
        tr("Hand over a one-time connection code"),
        tr("Wait until the node is part of the cluster"),
    )
    state: dict[str, Any] = {}

    async def check() -> str:
        state["pem"] = await pinned_certificate(url, req.fingerprint)
        async with Client(url, cert_pem=state["pem"]) as client:
            session = await client.session()
        if not session.get("setup"):
            raise RuntimeError(tr("This OpsTend is already set up; it cannot be connected."))
        name = req.name or session.get("node", {}).get("name", "")
        if rt.node_by_name(name):
            raise RuntimeError(
                tr("A node named {name} already exists. Choose another name.", name=name)
            )
        state["name"] = name
        return tr("{name}, version {version}", name=name, version=session["version"])

    await progress.step(0, check)

    async def hand_over() -> str:
        token = await rt.join_token()
        async with Client(url, cert_pem=state["pem"]) as client:
            try:
                await client.post(
                    "/api/setup/join",
                    {
                        "code": req.setup_code.get_secret_value(),
                        "connection_code": token,
                        "name": req.name,
                    },
                )
            except ApiError as exc:
                raise RuntimeError(exc.detail) from exc
        return tr("The node accepted it and restarts")

    await progress.step(1, hand_over)

    async def wait() -> str:
        for _ in range(180):
            node = rt.node_by_name(state["name"])
            if node and node.get("state") == "healthy":
                return tr("{name} is healthy", name=state["name"])
            await asyncio.sleep(1)
        raise RuntimeError(
            tr(
                "The node did not report back. Check that it can reach the cluster port 47471 of the other nodes."
            )
        )

    try:
        await progress.step(2, wait)
    except httpx.HTTPError as exc:
        raise RuntimeError(said(exc)) from exc
    return {"node_id": f"node-{state['name']}", "name": state["name"]}
