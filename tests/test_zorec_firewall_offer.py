"""Zorec's firewall button: the Proxmox system is found by the name a person or a model
uses, and what the button would prepare is checked - with its preview - when it is
offered, not when it is pressed.

Seen live (2026-12-21): the model offered a change for the cluster "pve"; the system is
called "cn-0001". The offer was taken, the button would have failed, and the owner saw
Zorec "only talk"."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from opstend.ai_tools import bridge
from opstend.ai_tools.catalog import BY_NAME
from opstend.api.auth import Role, Session
from opstend.proxmox import firewall_job
from opstend.proxmox.firewall_write import ChangeError
from opstend.zorec.toolbox import Collected, Toolbox, offers


def rt(*clusters: str, nodes: dict[str, list[str]] | None = None) -> SimpleNamespace:
    hosts = [
        {"id": f"pve:{c}:node:{n}", "name": n} for c, names in (nodes or {}).items() for n in names
    ]
    return SimpleNamespace(
        integrations=SimpleNamespace(compute={f"pve:{c}:": object() for c in clusters}),
        refresh_integrations=lambda: None,
        store=SimpleNamespace(list=lambda kind: hosts if kind == "host" else []),
    )


def test_a_proxmox_system_is_found_by_its_name_a_node_or_the_only_one_there_is():
    one = rt("cn-0001", nodes={"cn-0001": ["cn-0001"]})
    assert firewall_job.cluster_of(one, "cn-0001") == "cn-0001"
    assert firewall_job.cluster_of(one, "pve") == "cn-0001"  # the only one
    assert firewall_job.cluster_of(one, "Proxmox") == "cn-0001"
    two = rt("home", "lab", nodes={"home": ["pve1", "pve2"], "lab": ["lab1"]})
    assert firewall_job.cluster_of(two, "pve2") == "home"  # a node names its cluster
    assert firewall_job.cluster_of(two, "pve:lab:node:lab1") == "lab"
    with pytest.raises(ChangeError, match="home, lab"):
        firewall_job.cluster_of(two, "pve")


def checker() -> Starlette:
    async def check(request: Request) -> JSONResponse:
        name = request.path_params["cluster"]
        body = await request.json()
        if name not in ("pve", "cn-0001"):
            return JSONResponse({"detail": "No Proxmox system is called nope: cn-0001."}, 404)
        if body.get("scope") == "node" and not body.get("name"):
            return JSONResponse({"detail": "A node needs its name."}, 422)
        return JSONResponse({"cluster": "cn-0001", "effect": "The firewall: + 1 rule"})

    return Starlette(
        routes=[Route("/api/proxmox/firewall/{cluster}/check", check, methods=["POST"])]
    )


def offer_tool(found: Collected):
    person = Session("t", "anna", "Anna", Role.ADMIN, "c", 0)
    box = Toolbox(checker(), person, lambda *a, **k: None)
    return next(t for t in offers(box, found) if t.spec.name == "prepare_proxmox_firewall_change")


async def test_the_button_is_checked_when_offered_and_carries_its_preview():
    found = Collected()
    said = await offer_tool(found).run(
        {"cluster": "pve", "scope": "cluster", "options": {"enable": 1}, "label": "Firewall an"}
    )
    assert "The firewall: + 1 rule" in said
    (offer,) = found.offers
    assert offer["arguments"]["cluster"] == "cn-0001"  # the real name, for the button
    assert offer["preview"] == "The firewall: + 1 rule"
    assert offer["title"] == "Firewall an"


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        ({"cluster": "nope", "scope": "cluster"}, "No Proxmox system is called nope"),
        ({"cluster": "pve", "scope": "node"}, "A node needs its name"),
    ],
)
async def test_a_button_that_would_fail_is_not_offered_and_the_model_hears_why(arguments, reason):
    found = Collected()
    with pytest.raises(bridge.ToolError, match=reason):
        await offer_tool(found).run(arguments)
    assert found.offers == []


def test_the_firewall_tool_names_its_check():
    tool = BY_NAME["prepare_proxmox_firewall_change"]
    assert tool.check == "/api/proxmox/firewall/{cluster}/check"
