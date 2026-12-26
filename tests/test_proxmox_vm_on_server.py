"""OpsTend on the Proxmox VE server itself finds that server's API for virtual machines (#929)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from opstend.adapters.proxmox import Proxmox
from opstend.core.store import Store
from opstend.proxmox import on_node
from opstend.runtime import Runtime

HOST = "linux:pve1"


def store(*systems: str, facts=None, node_address="10.0.0.5"):
    s = Store(":memory:")
    s.put("host", HOST, {"id": HOST, "name": "server", "platform": "linux", "address": "10.0.0.5",
                         "facts": {"proxmox": "9.3"} if facts is None else facts})  # fmt: skip
    for cluster in systems:
        s.put("integration", cluster, {
            "id": cluster, "type": "proxmox", "cluster": cluster,
            "token_id": "opstend@pve!opstend", "urls": ["https://10.0.0.5:8006"],
        })  # fmt: skip
        node = f"pve:{cluster}:node:pve1"
        s.put("host", node, {"id": node, "name": "pve1", "platform": "proxmox",
                             "address": node_address, "facts": {}})  # fmt: skip
    return s


def adapter_for(s, *clusters, host_id=HOST):
    apis = {f"pve:{c}:": object.__new__(Proxmox) for c in clusters}
    rt = SimpleNamespace(
        store=s, integrations=SimpleNamespace(compute=apis), refresh_integrations=lambda: None
    )
    return Runtime.proxmox_adapter_for(rt, host_id), apis  # type: ignore[arg-type]


def test_the_server_opstend_runs_on_has_its_api():
    found, apis = adapter_for(store("lab"), "lab")
    assert found is apis["pve:lab:"]
    assert on_node.node_of(store("lab"), HOST) == ("lab", "pve1")


@pytest.mark.parametrize(
    "s",
    [
        store("lab", facts={}),  # not a Proxmox VE server
        store("one", "two"),  # which one would it be?
        store("lab", node_address="10.0.0.9"),  # the system only has other machines
        store(),  # no system added
    ],
    ids=["no proxmox", "two systems", "other nodes only", "no system"],
)
def test_and_no_other_host_gets_one(s):
    assert adapter_for(s, "lab", "one", "two")[0] is None
