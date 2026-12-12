"""Preshared keys between the VPN hub and OpsTend's nodes elsewhere: in every generated
configuration, handed out by the leader, switched on both ends together, replaced every
day and after a node was removed, and never in logs or the replicated VPN document.
"""

import base64
import json
import time
from datetime import UTC, datetime, timedelta

import pytest

from opstend.adapters.runner import Result, Runner
from opstend.core.models import Node, NodeState
from opstend.core.store import Store
from opstend.secrets import DataKey, Vault
from opstend.vpn import manager, system
from wired import followed


class Tunnel:
    """Both ends of one tunnel: what each end was given, and whether they shake hands."""

    def __init__(self) -> None:
        self.applied: list[tuple[str, dict]] = []
        self.hub_psk: str | None = None
        self.peer_psk: str | None = None
        self.peer_down = False
        self.handshake = 1000

    def runner(self, node_id: str) -> Runner:
        tunnel = self

        class Agent(Runner):
            async def run(self, argv, **kw):
                if argv[-1] == "vpn-apply":
                    cfg = json.loads(kw["input_data"])
                    if node_id == "node-e":
                        if tunnel.peer_down:
                            raise ConnectionError("the node is not reachable")
                        tunnel.peer_psk = cfg["peers"][0]["preshared_key"]
                    else:
                        tunnel.hub_psk = next(
                            (p["preshared_key"] for p in cfg["peers"]), "no peers"
                        )
                    tunnel.applied.append((node_id, cfg))
                    return Result(argv, 0, "applied", "")
                if tunnel.hub_psk == tunnel.peer_psk:
                    tunnel.handshake = int(time.time()) + 1
                peers = [
                    {
                        "public_key": PEER_KEY,
                        "endpoint": "198.51.100.7:51820",
                        "latest_handshake": tunnel.handshake,
                    }
                ]
                return Result(argv, 0, json.dumps({"role": "hub", "peers": peers}), "")

        return Agent()


PEER_KEY = system.public_key(system.new_private_key())


def site(features=(manager.PSK_FEATURE,)):
    store = Store()
    vault = Vault(store, DataKey.generate())
    hub_key = system.new_private_key()
    store.put("secret", manager.KEY_SECRET, vault.inside(manager.KEY_SECRET, hub_key, "", ""))
    vpn = manager.Vpn(
        subnet="10.213.0.0/24",
        hub_node="a",
        vip="10.0.0.250/24",
        endpoint="10.0.0.250:51820",
        public_key=system.public_key(hub_key),
        networks=["10.0.0.0/24"],
    )
    store.put("vpn", manager.DOC, vpn.model_dump(mode="json"))
    tunnel = Tunnel()

    # Every change goes through the cluster's real transport, as it reaches the other nodes.
    async def write(command):
        return store.apply(followed(command))

    async def save(doc):
        store.apply(
            followed(
                {"op": "put", "kind": "vpn", "id": doc.id, "data": doc.model_dump(mode="json")}
            )
        )

    nodes = [
        Node(id=i, name=i, address=a, state=NodeState.HEALTHY, features=list(features))
        for i, a in (("a", "10.0.0.2"), ("node-e", "10.213.0.2"))
    ]
    found = manager.SiteVpn(
        lambda: manager.Vpn.model_validate(store.get("vpn", manager.DOC)),
        save,
        vault,
        write,
        tunnel.runner,
        lambda: nodes,
        psk_verify_seconds=0.5,
        psk_pause=0.01,
    )
    return found, store, tunnel


async def an_existing_peer(found, store):
    """A node elsewhere from before preshared keys: none on either end."""
    vpn = found.load()
    vpn.peers.append(
        manager.Peer(
            name="e",
            public_key=PEER_KEY,
            address="10.213.0.2",
            direction="peer_dials",
            node_id="node-e",
        )
    )
    await found.save(vpn)


def test_preshared_keys_are_in_every_generated_configuration():
    key = system.new_private_key()
    psk = system.new_preshared_key()
    vpn = manager.Vpn(
        subnet="10.213.0.0/24",
        hub_node="a",
        vip="10.0.0.250/24",
        endpoint="10.0.0.250:51820",
        public_key=system.public_key(key),
        peers=[
            manager.Peer(
                name="e", public_key=PEER_KEY, address="10.213.0.2", direction="peer_dials"
            )
        ],
    )
    hub = manager.hub_config(vpn, key, psks={PEER_KEY: psk})
    assert hub.peers[0].preshared_key == psk
    assert f"PresharedKey = {psk}" in system.wg_setconf(hub, key)
    peer = manager.peer_config(vpn, vpn.peers[0], psk)
    assert f"PresharedKey = {psk}" in system.wg_setconf(peer, key)
    # Without one, nothing changes for existing configurations.
    assert "PresharedKey" not in system.wg_setconf(manager.hub_config(vpn, key), key)
    # `wg show dump` carries the key in its second field; status never does.
    line = f"{PEER_KEY}\t{psk}\t198.51.100.7:51820\t10.213.0.2/32\t1000\t1\t2\t25"
    assert psk not in json.dumps(system.parse_dump(f"interface line\n{line}\n"))


async def test_a_new_node_elsewhere_gets_its_own_key_on_both_ends():
    found, store, tunnel = site()
    vpn, peer = await found.add_peer("e", PEER_KEY, manager.Direction.PEER_DIALS, None)
    assert peer.psk_at is not None
    psk = tunnel.hub_psk
    assert psk and len(base64.b64decode(psk)) == 32
    # Its configuration (sent over SSH at onboarding) carries the same key.
    assert found.peer_config(vpn, peer).peers[0].preshared_key == psk
    # Kept sealed in the vault, never in the VPN document others read.
    assert psk not in json.dumps(store.get("vpn", manager.DOC))
    assert psk not in json.dumps(store.list("secret"))
    assert found.vault.reveal(manager.psk_id(PEER_KEY)) == psk
    # Removing it removes its key.
    await found.remove_peer("e")
    assert store.get("secret", manager.psk_id(PEER_KEY)) is None


async def test_no_keys_while_a_node_would_leave_them_out():
    """During a rolling update an older leader would apply a hub without the keys."""
    found, _, tunnel = site(features=())
    _, peer = await found.add_peer("e", PEER_KEY, manager.Direction.PEER_DIALS, None)
    assert peer.psk_at is None and tunnel.hub_psk is None
    assert await found.keep_keys() is None


async def test_an_existing_tunnel_gets_a_key_hub_first_and_comes_back(caplog):
    found, store, tunnel = site()
    await an_existing_peer(found, store)
    done = await found.keep_keys()
    assert done == {"peer": "e", "handshake": True}
    # The hub first (reachable over the local network), then the node through the tunnel.
    assert [node for node, _ in tunnel.applied] == ["a", "node-e"]
    hub_cfg, peer_cfg = tunnel.applied[0][1], tunnel.applied[1][1]
    psk = hub_cfg["peers"][0]["preshared_key"]
    assert psk and peer_cfg["peers"][0]["preshared_key"] == psk
    # The hub keeps the live endpoint, so the session is not interrupted.
    assert hub_cfg["peers"][0]["endpoint"] == "198.51.100.7:51820"
    assert found.vault.reveal(manager.psk_id(PEER_KEY)) == psk
    assert store.get("secret", manager.psk_id(PEER_KEY, pending=True)) is None
    vpn = found.load()
    assert vpn.peers[0].psk_at and vpn.moving_until == 0
    # Not due again before a day has passed.
    assert await found.keep_keys() is None
    assert psk not in caplog.text


async def test_an_unreachable_node_keeps_its_tunnel_and_gets_the_same_key_later(caplog):
    found, store, tunnel = site()
    await an_existing_peer(found, store)
    tunnel.peer_down = True
    with pytest.raises(ConnectionError):
        await found.keep_keys()
    # The hub went back to what the node still has: no key.
    assert [node for node, _ in tunnel.applied] == ["a", "a"]
    assert tunnel.hub_psk is None
    pending = found.vault.reveal(manager.psk_id(PEER_KEY, pending=True))
    vpn = found.load()
    assert vpn.peers[0].psk_at is None and vpn.peers[0].psk_tried_at and vpn.moving_until == 0
    assert await found.keep_keys() is None  # waits before the next try
    tunnel.peer_down = False
    tunnel.applied.clear()
    later = time.time() + manager.PSK_RETRY + 1
    assert (await found.keep_keys(now=later))["handshake"] is True
    # The same key: had the node taken it before its answer was lost, it still fits.
    assert tunnel.hub_psk == tunnel.peer_psk == pending
    assert found.vault.reveal(manager.psk_id(PEER_KEY)) == pending
    assert pending not in caplog.text


async def test_keys_are_replaced_daily_and_after_a_node_was_removed():
    found, store, tunnel = site()
    await an_existing_peer(found, store)
    await found.keep_keys()
    first = tunnel.peer_psk
    now = time.time()
    vpn = found.load()
    assert not found.psk_due(vpn, vpn.peers[0], now)
    assert found.psk_due(vpn, vpn.peers[0], now + manager.PSK_EVERY + 1)
    await found.renew_psks()
    vpn = found.load()
    later = (datetime.now(UTC) + timedelta(seconds=1)).timestamp()
    assert found.psk_due(vpn, vpn.peers[0], later)
    await found.keep_keys(now=later)
    assert tunnel.peer_psk != first and tunnel.hub_psk == tunnel.peer_psk


async def test_a_move_carries_the_keys_to_the_new_hub():
    found, _, tunnel = site()
    await found.add_peer("e", PEER_KEY, manager.Direction.PEER_DIALS, None)
    psk = tunnel.hub_psk
    vpn = found.load()
    standby = found.hub(vpn, found.private_key(), vip=False, standby=True)
    assert standby.peers[0].preshared_key == psk


async def test_a_peer_that_lost_its_node_is_linked_to_it_again_and_gets_its_keys():
    # Found live on an owner's cluster: the peer of the node outside had no node_id, so
    # its preshared key was never renewed and its public entry got no passage.
    found, store, tunnel = site()
    await an_existing_peer(found, store)
    vpn = found.load()
    vpn.peers[0].node_id = None
    await found.save(vpn)
    assert await found.link_nodes() == ["node-e"]
    assert found.load().peers[0].node_id == "node-e"
    assert await found.link_nodes() == [], "nothing to do the second time"
    done = await found.keep_keys()
    assert done is not None and tunnel.hub_psk == tunnel.peer_psk


async def test_a_peer_is_never_linked_to_a_node_it_cannot_be():
    found, store, _ = site()
    await an_existing_peer(found, store)
    vpn = found.load()
    # Another address than any node's, and a node that already has its peer.
    vpn.peers[0].node_id = None
    vpn.peers[0].address = "10.213.0.9"
    await found.save(vpn)
    assert await found.link_nodes() == []
    assert found.load().peers[0].node_id is None
