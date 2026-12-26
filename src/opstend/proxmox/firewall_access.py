"""Who keeps management access to the Proxmox hosts, as a person decides it.

OpsTend finds the networks people reach the hosts from (`firewall_reach`) and proves that
they stay open (`firewall_safe`). It cannot find a network nobody came from lately: a
second trusted network, or the one a router hands out to phones that dial in. So a person
names those (`Change.management`), before the first enabling and at any time after it, and
takes networks out again (`Change.management_remove`). They are kept in the datacenter's IP
set `opstend-management`.

Once the firewall is on, only what a person names comes into the set. A network somebody
came from that has no access is offered (`offers`), never added by itself: a network a
person took out would else come back with the next change. What gets through today is not
cut off by a change, except what the change takes out.

This module is pure: what the preview says about it, and what the page shows.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from typing import Any

from opstend.i18n import joined, tr
from opstend.proxmox import firewall_reach
from opstend.proxmox.firewall import Level
from opstend.proxmox.firewall_safe import IPSET, Needs
from opstend.proxmox.firewall_services import Service, open_ones
from opstend.proxmox.firewall_write import ChangeError, bare, network


def inside(net: str, others: Iterable[str]) -> str | None:
    """The first of `others` that holds the whole of `net`."""
    small = ipaddress.ip_network(net, strict=False)
    for other in others:
        big = ipaddress.ip_network(other, strict=False)
        if small.version == big.version and small.subnet_of(big):  # type: ignore[arg-type]
            return other
    return None


def members(level: Level) -> list[str]:
    """The networks of the management set of a datacenter, as networks."""
    return [network(m["cidr"]) for m in level.ipsets.get(IPSET, []) if _plain(m)]


def _plain(member: dict[str, Any]) -> bool:
    """Whether it is an address or network (not an alias, a range or an exception)."""
    try:
        return not member["nomatch"] and bool(network(member["cidr"]))
    except ChangeError:
        return False


def without(level: Level, removed: list[str]) -> list[str]:
    """The set's entries as they are written, without the networks taken out."""
    gone = {bare(net) for net in removed}
    return [
        ("!" if m["nomatch"] else "") + m["cidr"]
        for m in level.ipsets.get(IPSET, [])
        if m["nomatch"] or not _plain(m) or bare(network(m["cidr"])) not in gone
    ]


# -- what the preview says ----------------------------------------------------------------


def _line(net: str, why: str) -> str:
    return f"  {net}: {why}" if why else f"  {net}"


def _public(nets: list[str]) -> list[str]:
    found = [n for n in nets if firewall_reach.public(n)]
    if not found:
        return []
    return [
        tr(
            "On the internet: {networks}. Whoever has such an address gets as far as the "
            "sign-in of the hosts.",
            networks=", ".join(found),
        )
    ]


def left_out(needs: Needs, kept: list[str]) -> list[str]:
    """The public addresses people came from that get no access: not those the list
    (`kept`) holds, because a person named them earlier."""
    return [net for net in needs.left_out if not inside(net, kept)]


def where_to_add() -> str:
    return tr(
        "From any other network, management is closed. To keep one open, add it under Systems → "
        "Proxmox clusters, “Who keeps access”, and create a new preview."
    )


def _reasons(needs: Needs, kept: list[str], told: dict[str, str]) -> dict[str, str]:
    """Why each network keeps management access: those of people and of the hosts.
    `told`: the reasons of the list's networks, with what was kept about them."""
    why = {net: told.get(net) or needs.why.get(net, "") for net in needs.people}
    why |= {net: told.get(net, "") for net in kept if net not in why}
    why = {net: w for net, w in why.items() if not ipaddress.ip_network(net).is_loopback}
    own = {bare(n) for n in [*needs.nodes, *needs.members]}
    return {net: w for net, w in why.items() if bare(net) not in own or net in needs.people}


def people_networks(needs: Needs, kept: list[str]) -> list[str]:
    """The networks the preview names as those people reach the hosts from."""
    # A network nothing is known about now still is one people may come from.
    found = _reasons(needs, kept, {}).items()
    return [net for net, w in found if not firewall_reach.only_attached(w)]


def describe_enabling(needs: Needs, kept: list[str], told: dict[str, str]) -> list[str]:
    """Whose networks keep management access when the firewall comes on, and how to add
    one. `kept`: what the management set holds already."""
    why = _reasons(needs, kept, told)
    attached = {n for n in why if firewall_reach.only_attached(needs.why.get(n, ""))}
    people = [_line(net, w) for net, w in why.items() if net not in attached]
    hosts = [_line(net, w) for net, w in why.items() if net in attached]
    lines = (
        [tr("People keep management access (SSH, web interface) from:"), *people]
        if people
        else [tr("OpsTend knows no network that people reach the hosts from.")]
    )
    lines += _public(list(why))
    if needs.unheard:
        lines.append(
            tr(
                "No answer about who signed in to OpsTend on {nodes}. Whoever only used it there "
                "may be missing here.",
                nodes=", ".join(needs.unheard),
            )
        )
    lines.append(where_to_add())
    if hosts:
        lines += [tr("The hosts' own networks keep it as well:"), *hosts]
    return lines


def describe_node(kept: list[str]) -> list[str]:
    """Where a node's management access comes from: a node has no IP sets of its own."""
    if not kept:
        return [tr("This node takes its management access from the rules of the datacenter.")]
    return [
        tr(
            "This node takes its management access from the datacenter's set {name}: {networks}.",
            name=IPSET,
            networks=", ".join(kept),
        )
    ]


def describe_change(
    needs: Needs,
    gained: list[str],
    lost: list[str],
    still: dict[str, str],
    told: dict[str, str],
) -> list[str]:
    """What a change of the list means, the firewall being on."""
    lines: list[str] = []
    if gained:
        lines.append(tr("These networks get management access (SSH, web interface):"))
        lines += [_line(net, told.get(net) or needs.why.get(net, "")) for net in gained]
        lines += _public(gained)
    gone = [net for net in lost if net not in still]
    if gone:
        lines.append(tr("These networks lose management access (SSH, web interface):"))
        lines += [_line(net, told.get(net) or needs.why.get(net, "")) for net in gone]
    for net, through in still.items():
        lines.append(
            tr(
                "{network} is taken out of the list, but still gets in: {other} is in it too.",
                network=net,
                other=through,
            )
            if through
            else tr(
                "{network} is taken out of the list, but still gets in: another rule lets it.",
                network=net,
            )
        )
    return lines


# -- what the page shows ------------------------------------------------------------------


def shown(
    needs: Needs,
    kept: list[str],
    closed: set[str],
    documents: dict[str, list[dict[str, Any]]],
    names: dict[str, str],
    seen: dict[str, str],
    told: dict[str, str],
    jobs: dict[str, str],
) -> dict[str, list[dict[str, Any]]]:
    """`networks`: who keeps access, each with the reason. `offers`: what a person may
    want to add: networks somebody came from that have no access, and what the network
    sources know. `kept`: the management set; `closed`: networks of `needs` that do not get
    through; `documents`: what network sources report (`network`, `tunnel`); `names`: what
    each source is called; `seen`: when somebody last came from a network."""
    known = [*_networks(documents.get("network", [])), *_tunnels(documents.get("tunnel", []))]
    called = {net: name for net, name, _isolated, _source in known if name}
    own = {bare(n) for n in [*needs.nodes, *needs.members]}
    here = set(needs.asking)
    named = {bare(n) for n in needs.named}

    def entry(net: str) -> dict[str, Any]:
        now = needs.why.get(net) or called.get(net, "")
        kind = (
            "opstend"
            if bare(net) in own
            else "host"
            if firewall_reach.only_attached(now)
            else "person"
        )
        # OpsTend's own addresses need no reason: the page says what they are.
        why = now if kind == "opstend" else told.get(net) or now
        return {
            "network": net,
            "why": why,
            "job": jobs.get(bare(net), "") if net in kept else "",
            "kind": kind,
            "listed": net in kept,
            "named": bare(net) in named,
            "yours": any(inside(a, [net]) for a in here),
            "public": firewall_reach.public(net),
        }

    has = [n for n in dict.fromkeys([*kept, *needs.people]) if n not in closed]
    has = [n for n in has if not ipaddress.ip_network(n).is_loopback]
    networks = sorted((entry(n) for n in has), key=lambda e: _order(e["network"]))

    offers: list[dict[str, Any]] = []
    for net in sorted(closed & set(needs.people), key=_order):
        offers.append(
            {"network": net, "name": called.get(net, ""), "why": needs.why.get(net, ""),
             "seen": seen.get(net), "source": "", "isolated": False}
        )  # fmt: skip
    there = {*has, *(o["network"] for o in offers)}
    for net, name, isolated, source in known:
        if net in there or inside(net, has):
            continue
        there.add(net)
        offers.append(
            {"network": net, "name": name, "why": "", "seen": None,
             "source": names.get(source, source), "isolated": isolated}
        )  # fmt: skip
    return {"networks": networks, "offers": offers}


def _order(net: str) -> tuple[int, Any]:
    found = ipaddress.ip_network(net)
    return found.version, found


def _networks(docs: list[dict[str, Any]]) -> list[tuple[str, str, bool, str]]:
    out = []
    for doc in docs:
        net = _of(doc.get("subnet"))
        if net:
            name = str(doc.get("name") or "")
            source = str(doc.get("source_id") or doc.get("source") or "")
            out.append((net, name, bool(doc.get("isolated")), source))
    return out


def _tunnels(docs: list[dict[str, Any]]) -> list[tuple[str, str, bool, str]]:
    """The networks behind the other ends of the tunnels the sources report."""
    out = []
    for doc in docs:
        for item in doc.get("networks") or []:
            net = _of(item)
            if net:
                source = str(doc.get("source_id") or doc.get("source") or "")
                out.append((net, str(doc.get("name") or ""), False, source))
    return out


def _of(value: Any) -> str:
    try:
        return network(str(value or ""))
    except ChangeError:
        return ""


def served(services: list[Service]) -> list[dict[str, Any]]:
    """What the hosts serve besides OpsTend and stays open, and from where."""
    return [{"port": s.key, "what": s.program, "networks": s.networks} for s in open_ones(services)]


def cannot_leave(address: str, taken: list[str], opstend: bool) -> str:
    """Why a network cannot be taken out: somebody needs it."""
    from_ = inside(address, taken) or joined(taken)
    if opstend:
        return tr(
            "OpsTend reaches the hosts from {address}. Without {network} it would be cut off, "
            "so it stays.",
            address=bare(address),
            network=from_,
        )
    return tr(
        "You work from {address} now. Without {network} you would cut yourself off. Take it "
        "out from another network that keeps access.",
        address=bare(address),
        network=from_,
    )
