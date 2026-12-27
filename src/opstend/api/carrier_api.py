"""The door through which the server that carries OpsTend's guest is joined (`opstend.carrier`).

Only from this machine itself and only with the key in the data folder, which root and
OpsTend alone can read."""

from __future__ import annotations

import hmac
import json
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from opstend import carrier
from opstend.core.models import NodeState
from opstend.i18n import tr
from opstend.runtime import Runtime

PATH = "/api/local/carrier"


class Carrier(BaseModel):
    node: str = Field(pattern=r"^node-[A-Za-z0-9._-]{1,64}$")
    address: str = Field(pattern=r"^[0-9a-fA-F.:]{3,45}$")
    vmid: str = Field(default="", pattern=r"^[0-9]{0,9}$")  # of OpsTend's guest
    guest: str = Field(default="", pattern=r"^[A-Za-z0-9._-]{0,64}$")  # and its name


def routes(app: FastAPI, rt: Runtime) -> None:
    def at_the_door(request: Request) -> None:
        address = request.client.host if request.client else ""
        said = request.headers.get(carrier.HEADER, "")
        key = carrier.key(rt.data_dir)
        if (
            address not in ("127.0.0.1", "::1")
            or not key  # never "nothing matches nothing"
            or not hmac.compare_digest(said.encode(), key.encode())
        ):
            raise HTTPException(403, tr("Only the server itself may ask this."))

    door = [Depends(at_the_door)]  # before the body is read

    @app.post(PATH, include_in_schema=False, dependencies=door)
    async def join_code(body: Carrier) -> dict[str, str]:
        try:
            token = await rt.issue_join_token(trust="managed", ttl_minutes=carrier.CODE_MINUTES)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        await rt.write({"op": "meta", "key": carrier.META, "value": json.dumps(body.model_dump())})
        rt.audit.record("opstend", "carrier.join_code", f"node/{body.node}")
        return {"token": token}

    @app.get(PATH, include_in_schema=False, dependencies=door)
    async def joined() -> dict[str, Any]:
        found = carrier.recorded(rt.store)
        here = any(
            n.id == found.get("node")
            and n.state == NodeState.HEALTHY
            and carrier.is_carrier(rt.store, n, rt.seen_from.get(n.id))
            for n in rt.fleet().nodes()
        )
        return {"node": found.get("node", ""), "joined": here}
