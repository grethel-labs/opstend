"""Write the Proxmox VE firewall: what a person (or Zorec) wants, compared with what a
level holds, as a list of API calls and a preview of the difference.

A `Change` names one level (the datacenter, a node or a guest, also a guest OpsTend did
not create) and says what it should hold: options to set or remove, the rules (all of
them, or some to add), aliases, IP sets and, for the datacenter, security groups. Nothing
is written while it is planned:

    current = await firewall.read_level(pve, place)      # the single place that parses
    target  = target_of(current, change)                  # pure
    plan    = make_plan(place, current, target)           # calls + preview lines

Everything is idempotent: the calls come from the difference between what is there and
what is wanted, so a change that holds already has no calls, and a rollback is the same
function with the earlier state as the target. Rules are compared as they are read
(`firewall.normal_rule`); a rule that exists is changed in place, not deleted and made
again, so the firewall never stands without it for a moment.

The first enabling of a firewall is the one dangerous step: `plan.enabling` is set for
it, and its calls (`plan.enable`) are kept apart from the rest, so that the caller can
arm a way back (`firewall_guard`) between the two. `firewall_safe` proves that the
management access stays open before.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

from opstend.adapters.proxmox import Proxmox
from opstend.i18n import joined, tr
from opstend.proxmox import firewall
from opstend.proxmox.firewall import Level, Place
from opstend.proxmox.firewall_services import ServiceChoice

Scope = Literal["cluster", "node", "guest"]

POLICIES = ("ACCEPT", "DROP", "REJECT")
LOG_LEVELS = ("emerg", "alert", "crit", "err", "warning", "notice", "info", "debug", "nolog")
_FLAG, _POLICY, _LOG = "flag", "policy", "log"
_TEXT, _NUMBER = "text", "number"
# The options a level may be given (`GET /…/firewall/options` of Proxmox VE 9), with the
# kind of value each takes. Anything else is refused: a typo must not become a call.
OPTIONS: dict[str, dict[str, str]] = {
    "cluster": {
        "enable": _FLAG, "policy_in": _POLICY, "policy_out": _POLICY, "policy_forward": _POLICY,
        "ebtables": _FLAG, "log_ratelimit": _TEXT,
    },
    "node": {
        "enable": _FLAG, "nftables": _FLAG, "nosmurfs": _FLAG, "tcpflags": _FLAG, "ndp": _FLAG,
        "log_level_in": _LOG, "log_level_out": _LOG, "log_level_forward": _LOG,
        "smurf_log_level": _LOG, "tcp_flags_log_level": _LOG, "nf_conntrack_allow_invalid": _FLAG,
        "nf_conntrack_helpers": _TEXT, "nf_conntrack_max": _NUMBER,
        "nf_conntrack_tcp_timeout_established": _NUMBER, "protection_synflood": _FLAG,
        "protection_synflood_burst": _NUMBER, "protection_synflood_rate": _NUMBER,
        "log_nf_conntrack": _FLAG, "nftables_flush": _FLAG,
    },
    "guest": {
        "enable": _FLAG, "policy_in": _POLICY, "policy_out": _POLICY, "dhcp": _FLAG,
        "ipfilter": _FLAG, "macfilter": _FLAG, "ndp": _FLAG, "radv": _FLAG,
        "log_level_in": _LOG, "log_level_out": _LOG,
    },
}  # fmt: skip
# What a level has when `enable` is not set (see `firewall.scope`).
ENABLE_DEFAULT = {"cluster": "0", "node": "1", "guest": "0"}

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_ADDRESS = re.compile(r"!?[0-9A-Fa-f:.]+(/[0-9]{1,3})?(-[0-9A-Fa-f:.]+)?")
# A source or destination: addresses, ranges, an alias, `+ipset`, comma separated. `dc/`
# names an object of the datacenter, `guest/` one of the guest.
_SIDE = re.compile(r"[A-Za-z0-9_.:/+,!-]{1,200}")
_PORTS = re.compile(r"[A-Za-z0-9_:,-]{1,120}")
_WORD = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_FREE = re.compile(r"[^\x00-\x1f\x7f-\x9f\u2028\u2029]{0,200}")


class ChangeError(ValueError):
    """The request is not a valid change (said in OpsTend's words)."""


def network(value: str) -> str:
    """An address or network a person typed, as a network. What is none is refused: left
    out in silence it would cut off whoever counted on it."""
    try:
        found = ipaddress.ip_network(value.strip(), strict=False)
    except ValueError:
        raise ChangeError(
            tr("{address} is not an address or network.", address=value.strip()[:60])
        ) from None
    if found.prefixlen == 0:  # Proxmox takes no such entry in an IP set
        raise ChangeError(
            tr("{address} is every address there is. Name the networks you mean.", address=found)
        )
    return str(found)


def elsewhere() -> ChangeError:
    """Networks named where no list of them is kept: said, not passed over in silence."""
    return ChangeError(
        tr(
            "Which networks keep access is decided for the datacenter, not here: Systems → "
            "Proxmox clusters, “Who keeps access”."
        )
    )


def clean_rule(rule: dict[str, Any]) -> dict[str, Any]:
    """A rule as asked for, checked and normalised; raises `ChangeError` for anything
    that is not a rule Proxmox understands."""
    unknown = sorted(set(rule) - set(firewall.RULE_KEYS) - {"first"})
    if unknown:
        raise ChangeError(tr("A firewall rule has no field {name}.", name=unknown[0]))
    kind = str(rule.get("type") or "").lower()
    if kind not in firewall.RULE_TYPES:
        raise ChangeError(tr("A firewall rule needs a type: in, out or group."))
    action = str(rule.get("action") or "")
    if not _WORD.fullmatch(action):
        raise ChangeError(tr("A firewall rule needs an action: ACCEPT, DROP or REJECT."))
    if kind != "group" and action not in POLICIES:
        raise ChangeError(tr("A firewall rule needs an action: ACCEPT, DROP or REJECT."))
    checks = {
        "source": _SIDE, "dest": _SIDE, "proto": _WORD, "dport": _PORTS, "sport": _PORTS,
        "macro": _WORD, "iface": _WORD, "log": _WORD, "icmp-type": _WORD, "comment": _FREE,
    }  # fmt: skip
    for key, pattern in checks.items():
        value = rule.get(key)
        if value not in (None, "") and not pattern.fullmatch(str(value)):
            raise ChangeError(tr("The firewall rule field {name} is not valid.", name=key))
    if (rule.get("dport") or rule.get("sport")) and not (rule.get("proto") or rule.get("macro")):
        raise ChangeError(tr("A firewall rule with a port needs a protocol."))
    given = {k: v for k, v in rule.items() if k != "first"}
    given["type"] = kind
    return firewall.normal_rule(given)


def clean_options(scope: Scope, options: dict[str, Any]) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for key, value in options.items():
        kind = OPTIONS[scope].get(key)
        if kind is None:
            raise ChangeError(tr("The option {name} does not exist at this level.", name=key))
        if value is None:
            out[key] = None
            continue
        given = firewall.text(value)
        ok = {
            _FLAG: given in ("0", "1"),
            _POLICY: given in POLICIES,
            _LOG: given in LOG_LEVELS,
            _NUMBER: given.isdigit(),
            _TEXT: bool(_FREE.fullmatch(given)),
        }[kind]
        if not ok:
            raise ChangeError(tr("The value of the option {name} is not valid.", name=key))
        out[key] = given
    return out


class Change(BaseModel):
    """What one level of the firewall should hold. Left out means unchanged."""

    model_config = ConfigDict(extra="forbid")

    scope: Scope
    # A node: its name. A guest: its id in OpsTend (`pve:<cluster>:<vmid>`). The datacenter: "".
    name: str = Field(default="", max_length=120)
    # Option -> value; null removes it (back to Proxmox's default).
    options: dict[str, str | int | bool | None] = Field(default_factory=dict, max_length=40)
    # All rules of the level, in order (replaces what is there) ...
    rules: list[dict[str, Any]] | None = Field(default=None, max_length=300)
    # ... or rules to have in addition (a rule that is there already is not added again).
    # With `first` a rule goes to the top.
    add_rules: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    aliases: dict[str, str | None] = Field(default_factory=dict, max_length=100)
    ipsets: dict[str, list[str] | None] = Field(default_factory=dict, max_length=50)
    groups: dict[str, list[dict[str, Any]] | None] = Field(default_factory=dict, max_length=50)
    # The first enabling: seconds OpsTend has to confirm before the host takes it back.
    deadline: int | None = Field(default=None, ge=0, le=3600)
    # Who confirms it: OpsTend by itself after its checks, or a person who tried to get in
    # (`firewall_confirm`). Left out: the person when one asks in the web app, else OpsTend.
    confirm: Literal["person", "opstend"] | None = None
    # More addresses or networks that must keep reaching the hosts (SSH, web interface):
    # kept in the datacenter's list, at the first enabling and while the firewall is on.
    management: list[str] = Field(default_factory=list, max_length=50)
    # Networks that no longer need to reach the hosts: taken out of that list.
    management_remove: list[str] = Field(default_factory=list, max_length=50)
    # The first enabling: what the host serves besides OpsTend stays open from where it is
    # reachable today; a choice narrows one to some networks or closes it.
    services: list[ServiceChoice] = Field(default_factory=list, max_length=200)

    def checked(self) -> Change:
        """Validate what pydantic cannot (the shapes inside), once."""
        clean_options(self.scope, self.options)
        for item in [*self.management, *self.management_remove]:
            network(item)
        if self.management_remove and self.scope != "cluster":
            raise elsewhere()
        if self.management and self.scope == "guest":
            raise elsewhere()
        if (self.scope == "cluster") != (self.name == ""):
            raise ChangeError(tr("A node or guest needs a name; the datacenter has none."))
        if (self.scope == "node" and (self.aliases or self.ipsets or self.groups)) or (
            self.scope == "guest" and self.groups
        ):
            raise ChangeError(tr("Aliases, IP sets and groups do not exist at this level."))
        for rule in [*(self.rules or []), *self.add_rules]:
            clean_rule(rule)
        for name, cidr in self.aliases.items():
            if not _NAME.fullmatch(name) or (cidr is not None and not _ADDRESS.fullmatch(cidr)):
                raise ChangeError(tr("The alias {name} is not valid.", name=name))
        for name, members in self.ipsets.items():
            if not _NAME.fullmatch(name) or any(not _ADDRESS.fullmatch(m) for m in members or []):
                raise ChangeError(tr("The IP set {name} is not valid.", name=name))
        for name, group in self.groups.items():
            if not _NAME.fullmatch(name):
                raise ChangeError(tr("The group {name} is not valid.", name=name))
            for rule in group or []:
                clean_rule(rule)
        return self


def bare(cidr: str) -> str:
    """An IP set member as Proxmox keeps it: a single address without its `/32` (`/128`).
    Written with it, it reads back without, and the readback must still match."""
    address, _, prefix = cidr.partition("/")
    return address if prefix == ("128" if ":" in address else "32") else cidr


def target_of(current: Level, change: Change) -> Level:
    """What the level holds once `change` is done. Pure."""
    options = dict(current.options)
    for key, value in clean_options(change.scope, change.options).items():
        if value is None:
            options.pop(key, None)
        else:
            options[key] = value
    rules = [dict(r) for r in current.rules]
    if change.rules is not None:
        rules = [clean_rule(r) for r in change.rules]
    for rule in change.add_rules:
        wanted = clean_rule(rule)
        if wanted in rules:
            continue
        if rule.get("first"):
            rules.insert(0, wanted)
        else:
            rules.append(wanted)
    aliases = {k: dict(v) for k, v in current.aliases.items()}
    for name, cidr in change.aliases.items():
        if cidr is None:
            aliases.pop(name, None)
        else:
            aliases[name] = {"cidr": cidr, "comment": aliases.get(name, {}).get("comment", "")}
    ipsets = {k: [dict(m) for m in v] for k, v in current.ipsets.items()}
    for name, members in change.ipsets.items():
        if members is None:
            ipsets.pop(name, None)
            continue
        have = {(bare(m["cidr"]), m["nomatch"]): m for m in ipsets.get(name, [])}
        ipsets[name] = [
            have.get(
                (bare(m.lstrip("!")), m.startswith("!")),
                {"cidr": bare(m.lstrip("!")), "nomatch": m.startswith("!"), "comment": ""},
            )
            for m in members
        ]
    groups = {k: [dict(r) for r in v] for k, v in current.groups.items()}
    for name, group in change.groups.items():
        if group is None:
            groups.pop(name, None)
        else:
            groups[name] = [clean_rule(r) for r in group]
    return Level(options, rules, aliases, ipsets, groups)


# -- the calls ------------------------------------------------------------------------


@dataclass(frozen=True)
class Op:
    method: Literal["post", "put", "delete"]
    path: str
    data: dict[str, str] = field(default_factory=dict)


@dataclass
class Plan:
    place: Place
    ops: list[Op] = field(default_factory=list)
    # The calls that turn the firewall on: separate, so that a way back is armed first.
    enable: list[Op] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    # The options that change, as (before, after); None is "not set".
    options: dict[str, tuple[str | None, str | None]] = field(default_factory=dict)
    enabling: bool = False

    @property
    def empty(self) -> bool:
        return not self.ops and not self.enable


def effective(scope: Scope, options: dict[str, str]) -> bool:
    return options.get("enable", ENABLE_DEFAULT[scope]) == "1"


def rule_text(rule: dict[str, Any]) -> str:
    """One rule in a line, in the words of the Proxmox web interface."""
    parts = [str(rule.get("type", "")), str(rule.get("action", ""))]
    if rule.get("macro"):
        parts.append(f"macro {rule['macro']}")
    if rule.get("proto"):
        parts.append(str(rule["proto"]))
    for key, label in (
        ("source", "from"),
        ("sport", "from port"),
        ("dest", "to"),
        ("dport", "port"),
    ):
        if rule.get(key):
            parts.append(f"{label} {rule[key]}")
    if rule.get("iface"):
        parts.append(f"on {rule['iface']}")
    line = " ".join(parts)
    if not rule.get("enable", 1):
        line = joined([line, tr("(off)")], " ")
    if rule.get("comment"):
        line += f"  # {rule['comment']}"
    return line


def _rule_ops(
    root: str, current: list[dict[str, Any]], target: list[dict[str, Any]]
) -> tuple[list[Op], list[str]]:
    """The calls that turn the rules `current` into `target`, and a line for each: rules
    that differ at a position are changed in place, extra ones deleted from the end,
    missing ones added."""
    ops: list[Op] = []
    lines: list[str] = []
    shared = min(len(current), len(target))
    for pos in range(shared):
        if current[pos] == target[pos]:
            continue
        gone = sorted(set(current[pos]) - set(target[pos]) - {"type", "action", "enable"})
        data = {k: firewall.text(v) for k, v in target[pos].items()}
        if gone:
            data["delete"] = ",".join(gone)
        ops.append(Op("put", f"{root}/{pos}", data))
        lines.append(f"~ {pos + 1}: {rule_text(current[pos])}  =>  {rule_text(target[pos])}")
    for pos in reversed(range(shared, len(current))):
        ops.append(Op("delete", f"{root}/{pos}"))
        lines.append(f"- {pos + 1}: {rule_text(current[pos])}")
    for pos in range(shared, len(target)):
        # Proxmox puts a new rule at the top, whatever the list holds (observed on
        # Proxmox VE 9.3). `moveto` N puts a rule before the rule that stands at N now, so
        # the rule that belongs at index `pos` goes before the one at `pos + 1`.
        ops.append(Op("post", root, {k: firewall.text(v) for k, v in target[pos].items()}))
        if pos > 0:
            ops.append(Op("put", f"{root}/0", {"moveto": str(pos + 1)}))
        lines.append(f"+ {pos + 1}: {rule_text(target[pos])}")
    return ops, lines


def make_plan(place: Place, current: Level, target: Level) -> Plan:
    """The calls, in the order they must be made (sets and groups before the rules that
    use them, options last), and the preview."""
    plan = Plan(place)
    base = place.base
    late: list[Op] = []  # what is removed goes after the rules that may still use it
    # -- aliases
    heading: list[str] = []
    for name in sorted(set(current.aliases) | set(target.aliases)):
        have, want = current.aliases.get(name), target.aliases.get(name)
        if have == want:
            continue
        if want is None:
            late.append(Op("delete", f"{base}/aliases/{name}"))
            heading.append(f"- {name} = {have['cidr'] if have else ''}")
        elif have is None:
            data = {"name": name, "cidr": want["cidr"]}
            if want.get("comment"):
                data["comment"] = want["comment"]
            plan.ops.append(Op("post", f"{base}/aliases", data))
            heading.append(f"+ {name} = {want['cidr']}")
        else:
            plan.ops.append(Op("put", f"{base}/aliases/{name}", {"cidr": want["cidr"]}))
            heading.append(f"~ {name}: {have['cidr']}  =>  {want['cidr']}")
    if heading:
        plan.lines += [tr("Aliases:"), *[f"  {line}" for line in heading]]
    # -- IP sets
    heading = []
    for name in sorted(set(current.ipsets) | set(target.ipsets)):
        have_members = current.ipsets.get(name)
        want_members = target.ipsets.get(name)
        have_keys = {(m["cidr"], m["nomatch"]) for m in have_members or []}
        want_keys = {(m["cidr"], m["nomatch"]) for m in want_members or []}
        if have_members is not None and want_members is not None and have_keys == want_keys:
            continue
        if have_members is None:
            plan.ops.append(Op("post", f"{base}/ipset", {"name": name}))
            heading.append(f"+ {name}")
        for cidr, nomatch in sorted(want_keys - have_keys):
            data = {"cidr": cidr}
            if nomatch:
                data["nomatch"] = "1"
            plan.ops.append(Op("post", f"{base}/ipset/{name}", data))
            heading.append(f"  + {name}: {'!' if nomatch else ''}{cidr}")
        for cidr, nomatch in sorted(have_keys - want_keys):
            if want_members is not None:
                plan.ops.append(Op("delete", f"{base}/ipset/{name}/{quote(cidr, safe='')}"))
                heading.append(f"  - {name}: {'!' if nomatch else ''}{cidr}")
        if want_members is None:
            late.append(Op("delete", f"{base}/ipset/{name}", {"force": "1"}))
            heading.append(f"- {name}")
    if heading:
        plan.lines += [tr("IP sets:"), *[f"  {line}" for line in heading]]
    # -- security groups (the datacenter)
    heading = []
    for name in sorted(set(current.groups) | set(target.groups)):
        have_rules, want_rules = current.groups.get(name), target.groups.get(name)
        if have_rules == want_rules:
            continue
        if have_rules is None:
            plan.ops.append(Op("post", f"{base}/groups", {"group": name}))
            heading.append(f"+ {name}")
        if want_rules is None:
            late.append(Op("delete", f"{base}/groups/{name}"))
            heading.append(f"- {name}")
            continue
        ops, lines = _rule_ops(f"{base}/groups/{name}", have_rules or [], want_rules)
        plan.ops += ops
        heading += [f"  {name} {line}" for line in lines]
    if heading:
        plan.lines += [tr("Security groups:"), *[f"  {line}" for line in heading]]
    # -- rules
    ops, lines = _rule_ops(f"{base}/rules", current.rules, target.rules)
    if lines:
        plan.ops += ops
        plan.lines += [tr("Rules, in the order they apply:"), *[f"  {line}" for line in lines]]
    plan.ops += late
    # -- options
    heading = []
    changed: dict[str, str] = {}
    removed: list[str] = []
    for key in sorted(set(current.options) | set(target.options)):
        before, after = current.options.get(key), target.options.get(key)
        if before == after:
            continue
        plan.options[key] = (before, after)
        if after is None:
            removed.append(key)
        else:
            changed[key] = after
        heading.append(
            f"{key}: {_shown(place.kind, key, before)}  =>  {_shown(place.kind, key, after)}"
        )
    if changed or removed:
        if removed:
            changed["delete"] = ",".join(removed)
        op = Op("put", f"{base}/options", changed)
        was = effective(place.kind, current.options)
        now = effective(place.kind, target.options)
        plan.enabling = now and not was
        (plan.enable if plan.enabling else plan.ops).append(op)
        plan.lines += [tr("Options:"), *[f"  {line}" for line in heading]]
    return plan


def _shown(kind: Scope, key: str, value: str | None) -> str:
    if value is None:
        default = ENABLE_DEFAULT[kind] if key == "enable" else None
        if default is None:
            return tr("not set")
        return tr("{value} (not set)", value=tr("on") if default == "1" else tr("off"))
    if key == "enable":
        return tr("on") if value == "1" else tr("off")
    return value


async def plan_of(pve: Proxmox, place: Place, change: Change) -> tuple[Plan, Level]:
    """Read the level and plan the change. Returns the plan and what the level holds now."""
    current = await firewall.read_level(pve, place)
    return make_plan(place, current, target_of(current, change)), current


async def apply(pve: Proxmox, ops: list[Op]) -> None:
    """Make the calls, one after the other. A failure stops there and says which call."""
    for op in ops:
        if op.method == "post":
            await pve.post(op.path, **op.data)
        elif op.method == "put":
            await pve.put(op.path, **op.data)
        else:
            await pve.delete(op.path, **op.data)
