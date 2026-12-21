"""The watch after the first enabling: which drops cut off somebody who must keep reaching
the host, and where traffic really came from."""

from __future__ import annotations

from opstend.proxmox import firewall_watch as watch
from opstend.proxmox.firewall_safe import Needs
from opstend.proxmox.firewall_services import Service

NEEDS = Needs(
    people=["10.80.0.0/16", "10.94.0.0/24"],
    nodes=["10.10.1.3"],
    members=["10.10.1.3"],
    web_ports=[8443],
    cluster_port=47471,
    vpn_port=51820,
)
SERVED = [
    Service(proto="tcp", port=8096, program="jellyfin"),  # from anywhere
    Service(proto="udp", port=53, program="dnsmasq", networks=["10.95.0.0/24"]),
    Service(proto="tcp", port=9000, program="sign-in", closed=True),  # the owner closed it
]


def drop(src: str, dport: int, proto: str = "tcp") -> dict:
    return {"at": 1.0, "src": src, "dst": "10.10.1.3", "proto": proto, "dport": dport,
            "iface": "vmbr0"}  # fmt: skip


def test_only_drops_of_what_must_stay_reachable_count():
    drops = [
        drop("10.80.1.1", 22),  # a person on SSH: must stay
        drop("10.94.0.86", 8006),  # the lab on the web interface: must stay
        drop("203.0.113.9", 22),  # SSH from elsewhere: blocked on purpose
        drop("203.0.113.9", 8096),  # a service open to anywhere: must stay
        drop("10.95.0.7", 53, "udp"),  # DNS of a bridge, from that bridge: must stay
        drop("10.60.0.7", 53, "udp"),  # DNS of that bridge from elsewhere: was never open
        drop("203.0.113.9", 9000),  # closed by the owner in this job
        drop("198.51.100.1", 51820, "udp"),  # the VPN: open to everyone
        drop("10.94.0.86", 4048),  # nothing listens there
    ]
    bad = watch.unintended(drops, NEEDS, SERVED)
    assert [(d["src"], d["dport"]) for d in bad] == [
        ("10.80.1.1", 22), ("10.94.0.86", 8006), ("203.0.113.9", 8096), ("10.95.0.7", 53),
        ("198.51.100.1", 51820),
    ]  # fmt: skip
    assert watch.drops_text(bad).startswith("10.80.1.1 → tcp/22, 10.94.0.86 → tcp/8006")


def test_traffic_is_new_connections_to_a_kept_port_by_the_network_it_came_from():
    before = "ESTAB 0 0 10.10.1.3:22 10.80.1.1:5000\n"
    after = "\n".join(
        [
            "ESTAB 0 0 10.10.1.3:22 10.80.1.1:5000",  # was there before: proves nothing
            "ESTAB 0 0 10.10.1.3:22 10.80.1.1:5001",
            "ESTAB 0 0 10.10.1.3:8096 10.60.3.3:4000",  # a service, from elsewhere
            "ESTAB 0 0 10.10.1.3:44000 192.168.1.1:443",  # OpsTend calling out
        ]
    )
    seen = watch.came_from(before, after, NEEDS, SERVED)
    assert seen == {"10.80.0.0/16", "10.60.3.3/32"}
