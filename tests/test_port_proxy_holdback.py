"""A node of an earlier version reads a stored application strictly: it would refuse one
whose port says `proxy_protocol`. So the adapter version that says it waits for every node."""

from types import SimpleNamespace

import pytest

from opstend.core.models import Node
from opstend.runtime import FEATURES
from opstend.workloads import holdback, ingress, isolation, redefine
from opstend.workloads.catalog import Adapter, load_builtin


def new_openbao() -> Adapter:
    return load_builtin()["openbao"]


def old_openbao() -> Adapter:
    """Version 1.1.1: the same adapter without the PROXY line."""
    data = new_openbao().model_dump(mode="json")
    data["version"] = "1.1.1"
    for service in data["services"]:
        for port in service["ports"]:
            port.pop("proxy_protocol", None)
    return Adapter.model_validate(data)


def installed(adapter: Adapter):
    return adapter.instantiate("openbao", "OpenBao", {"tls_cert": "c"}, {"tls_key": "s"})


def nodes(*features: str) -> list[Node]:
    return [
        Node(id="a", name="node-a", address="10.0.0.1", features=list(FEATURES)),
        Node(id="b", name="node-b", address="10.0.0.2", features=list(features)),
    ]


def older() -> list[Node]:
    """A fleet with one node that knows everything of this version but the key."""
    return nodes(*(f for f in FEATURES if f != ingress.PROXY_FEATURE))


def rt(fleet: list[Node], stored=None):
    return SimpleNamespace(
        demo=False,
        fleet=lambda: SimpleNamespace(nodes=lambda: fleet),
        store=SimpleNamespace(get=lambda kind, key: stored, list=lambda kind: []),
    )


def test_this_version_says_that_it_knows_the_key():
    assert ingress.PROXY_FEATURE in FEATURES


def test_the_update_waits_while_a_node_does_not_know_the_key():
    offered = redefine.offer(installed(old_openbao()), new_openbao(), nodes=older())
    assert offered is not None
    assert "Update OpsTend on these nodes first: node-b" in offered.blocked


def test_the_update_is_offered_once_every_node_knows_the_key():
    offered = redefine.offer(installed(old_openbao()), new_openbao(), nodes=nodes(*FEATURES))
    assert offered is not None and offered.blocked == ""


@pytest.mark.parametrize("kind", ["adapter", "workload"])
def test_nothing_that_says_the_key_is_stored_beside_an_older_node(kind):
    data = (new_openbao() if kind == "adapter" else installed(new_openbao())).model_dump(
        mode="json"
    )
    command = {"op": "put", "kind": kind, "id": "openbao", "data": data}
    with pytest.raises(holdback.HeldBack, match="node-b"):
        holdback.hold_back(rt(older()), command)
    holdback.hold_back(rt(nodes(*FEATURES)), command)


def test_what_is_stored_already_and_what_does_not_say_it_go_on():
    old = installed(old_openbao()).model_dump(mode="json")
    new = installed(new_openbao()).model_dump(mode="json")
    put = {"op": "put", "kind": "workload", "id": "openbao"}
    holdback.hold_back(rt(older(), stored=old), {**put, "data": old})
    # Its state and checks are written again and again: those go on.
    holdback.hold_back(rt(older(), stored=new), {**put, "data": new})


def test_another_application_without_lan_access_cannot_reach_the_listener():
    # The listener believes a PROXY line from its own subnet (a private range): the host's
    # table drops whatever another closed network sends there, before it is masqueraded.
    openbao = isolation.Network("podman1", lan=False, name="opstend-wl-openbao")
    other = isolation.Network("podman2", lan=False, name="opstend-wl-other")
    table = isolation.rules([openbao, other])
    forward = table[table.index("chain forward") :]
    assert 'iifname { "podman1", "podman2" } ip daddr { ' + isolation.PRIVATE_4 in forward
    assert "10.0.0.0/8" in isolation.PRIVATE_4
    assert 'iifname "podman2" oifname "podman1" accept' not in forward
