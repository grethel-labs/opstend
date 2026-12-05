"""Any managed switch or router as a network source, read over SNMP.

Interface: **SNMP** v2c (RFC 1901, 3416) or v3 with the User-based Security Model
(RFC 3414; SHA-2 authentication RFC 7860, AES privacy RFC 3826), reading only these
standard MIBs:

- SNMPv2-MIB (RFC 3418): `sysDescr`, `sysName`
- IF-MIB (RFC 2863): ports with their names, state, speed, MAC address and errors
- ENTITY-MIB (RFC 6933): model, firmware and serial number of the chassis
- BRIDGE-MIB (RFC 4188): the bridge's MAC address, bridge ports, learned MAC addresses
- Q-BRIDGE-MIB (RFC 4363): VLANs with their names, tagged and untagged ports, the
  native VLAN of each port, learned MAC addresses per VLAN
- LLDP-MIB (IEEE 802.1AB): the device's chassis id and the neighbours on its ports
- IP-MIB (RFC 4293): the device's own subnets and its ARP table
- IP-FORWARD-MIB (RFC 2096, `ipCidrRouteIfIndex`): on a router, which interface its
  default route leaves through, so that the upstream network is not shown as a network
  of its own and its neighbours are not shown as clients

Read only: OpsTend never sends a SET. A device that lacks one of the MIBs simply
reports less. Built on pysnmp (BSD-2-Clause).
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from opstend.core.models import (
    Client,
    Device,
    DeviceKind,
    Health,
    Lldp,
    Network,
    Observed,
    Port,
)
from opstend.network.sources import Read, ReadOnly, SourceSnapshot, norm_mac

Value = int | bytes | str

SYSTEM = "1.3.6.1.2.1.1"
IF_TABLE = "1.3.6.1.2.1.2.2.1"
IFX_TABLE = "1.3.6.1.2.1.31.1.1.1"
ENTITY = "1.3.6.1.2.1.47.1.1.1.1"
IP_FORWARDING = "1.3.6.1.2.1.4.1"
IP_ADDR = "1.3.6.1.2.1.4.20.1"
ARP = "1.3.6.1.2.1.4.22.1"
ROUTES = "1.3.6.1.2.1.4.24.4.1"  # ipCidrRouteTable; only the ifIndex column is walked
ROUTE_IF = f"{ROUTES}.5"
BRIDGE_BASE = "1.3.6.1.2.1.17.1"
FDB = "1.3.6.1.2.1.17.4.3.1"
Q_FDB = "1.3.6.1.2.1.17.7.1.2.2.1"
Q_VLAN_FDB_ID = "1.3.6.1.2.1.17.7.1.4.2.1.3"
Q_VLAN_STATIC = "1.3.6.1.2.1.17.7.1.4.3.1"
Q_PVID = "1.3.6.1.2.1.17.7.1.4.5.1"
LLDP_LOCAL = "1.0.8802.1.1.2.1.3"
LLDP_REMOTE = "1.0.8802.1.1.2.1.4.1.1"

# What one snapshot walks, in this order.
TREES = (
    SYSTEM, IF_TABLE, IFX_TABLE, ENTITY, IP_FORWARDING, IP_ADDR, ARP, BRIDGE_BASE, FDB,
    Q_FDB, Q_VLAN_FDB_ID, Q_VLAN_STATIC, Q_PVID, LLDP_LOCAL, LLDP_REMOTE, ROUTE_IF,
)  # fmt: skip

ETHERNET = {6, 62, 69, 117}  # IANAifType: ethernetCsmacd, fastEther, fastEtherFX, gigabitEthernet
LEARNED = {1, 3}  # dot1dTpFdbStatus / dot1qTpFdbStatus: other, learned (not self or mgmt)


class Walker(Protocol):
    async def walk(self, oid: str) -> list[tuple[str, Value]]: ...
    async def close(self) -> None: ...


class SnmpError(RuntimeError):
    pass


def _text(value: Value | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").strip("\x00").strip()
    return str(value).strip()


def _column(rows: list[tuple[str, Value]], table: str, column: int) -> dict[str, Value]:
    """`{index: value}` of one column of a table walk; the index is the OID's rest."""
    prefix = f"{table}.{column}."
    return {oid[len(prefix) :]: v for oid, v in rows if oid.startswith(prefix)}


def _scalar(rows: list[tuple[str, Value]], oid: str) -> Value | None:
    return next((v for o, v in rows if o in (oid, f"{oid}.0")), None)


def _int(value: Value | None) -> int | None:
    return value if isinstance(value, int) else None


def _port_list(value: Value | None) -> set[int]:
    """Q-BRIDGE-MIB PortList: bit 1 is the highest bit of the first octet."""
    if not isinstance(value, bytes):
        return set()
    return {
        i * 8 + bit + 1
        for i, octet in enumerate(value)
        for bit in range(8)
        if octet & (0x80 >> bit)
    }


def _mac_index(index: str) -> str | None:
    parts = index.split(".")
    if len(parts) != 6:
        return None
    try:
        return norm_mac(bytes(int(p) for p in parts))
    except ValueError:
        return None


def _lldp_id(subtype: int | None, value: Value | None) -> str:
    """Chassis or port id as text: a MAC address for subtype macAddress, else the text."""
    if subtype in (4, 3) and isinstance(value, bytes):
        # chassis subtype 4 and port subtype 3 are macAddress: six octets, or the address
        # as text (RouterOS sends "BC:24:11:00:00:01")
        mac = norm_mac(value) if len(value) == 6 else norm_mac(_text(value))
        if mac:
            return mac
    if subtype == 5 and isinstance(value, bytes) and len(value) in (5, 17):
        # chassis networkAddress: an IANA family octet and the address
        if value[0] == 1 and len(value) == 5:
            return str(ipaddress.IPv4Address(value[1:]))
    return _text(value)


def _way_out(
    rows: list[tuple[str, Value]], own: list[tuple[str, ipaddress.IPv4Interface]]
) -> set[str]:
    """The interfaces (ifIndex) a router's default routes leave through.

    The index of `ipCidrRouteIfIndex` is destination.mask.tos.next hop. Some routers
    (RouterOS) leave the interface of a route through a gateway at 0; then it is the
    interface whose own subnet holds the next hop."""
    out: set[str] = set()
    for index, if_index in _column(rows, ROUTES, 5).items():
        parts = index.split(".")
        if len(parts) != 13 or parts[:8] != ["0"] * 8:
            continue
        if isinstance(if_index, int) and if_index > 0:
            out.add(str(if_index))
            continue
        try:
            hop = ipaddress.IPv4Address(".".join(parts[9:13]))
        except ValueError:
            continue
        out.update(i for i, iface in own if hop in iface.network)
    return out


@dataclass
class Walks:
    rows: dict[str, list[tuple[str, Value]]]

    def __getitem__(self, tree: str) -> list[tuple[str, Value]]:
        return self.rows.get(tree, [])


def parse(walks: Walks, source_id: str, address: str, site: str = "default") -> SourceSnapshot:
    """Everything the walks tell, as OpsTend's models. Pure, for tests."""
    system = walks[SYSTEM]
    name = _text(_scalar(system, f"{SYSTEM}.5")) or address
    descr = _text(_scalar(system, f"{SYSTEM}.1"))

    ifs = walks[IF_TABLE]
    ifx = walks[IFX_TABLE]
    if_descr = _column(ifs, IF_TABLE, 2)
    if_type = _column(ifs, IF_TABLE, 3)
    if_speed = _column(ifs, IF_TABLE, 5)
    if_mac = _column(ifs, IF_TABLE, 6)
    if_oper = _column(ifs, IF_TABLE, 8)
    if_in_err = _column(ifs, IF_TABLE, 14)
    if_out_err = _column(ifs, IF_TABLE, 20)
    if_name = _column(ifx, IFX_TABLE, 1)
    if_high = _column(ifx, IFX_TABLE, 15)
    if_alias = _column(ifx, IFX_TABLE, 18)

    def port_name(idx: str) -> str:
        return _text(if_name.get(idx)) or _text(if_descr.get(idx)) or f"Port {idx}"

    # BRIDGE-MIB: bridge port -> ifIndex
    base = walks[BRIDGE_BASE]
    bridge_mac = norm_mac(_scalar(base, f"{BRIDGE_BASE}.1"))  # type: ignore[arg-type]
    bport_if = {k: str(v) for k, v in _column(base, f"{BRIDGE_BASE}.4.1", 2).items()}
    if_bport = {v: int(k) for k, v in bport_if.items()}

    # Q-BRIDGE-MIB: VLANs and the native VLAN of each bridge port
    static = walks[Q_VLAN_STATIC]
    vlan_name = _column(static, Q_VLAN_STATIC, 1)
    vlan_egress = {int(k): _port_list(v) for k, v in _column(static, Q_VLAN_STATIC, 2).items()}
    vlan_untagged = {int(k): _port_list(v) for k, v in _column(static, Q_VLAN_STATIC, 4).items()}
    pvid = {int(k): _int(v) for k, v in _column(walks[Q_PVID], Q_PVID, 1).items()}
    fdb_vlan: dict[int, int] = {}
    for index, fdb_id in _column(walks[Q_VLAN_FDB_ID], Q_VLAN_FDB_ID, 3).items():
        # index: dot1qVlanTimeMark.dot1qVlanIndex
        if isinstance(fdb_id, int):
            fdb_vlan[fdb_id] = int(index.split(".")[-1])

    # LLDP-MIB
    local = walks[LLDP_LOCAL]
    chassis_subtype = _int(_scalar(local, f"{LLDP_LOCAL}.1"))
    chassis = _lldp_id(chassis_subtype, _scalar(local, f"{LLDP_LOCAL}.2"))
    loc_port_id = _column(local, f"{LLDP_LOCAL}.7.1", 3)
    loc_port_desc = _column(local, f"{LLDP_LOCAL}.7.1", 4)
    by_name = {port_name(i): i for i in if_type}

    def lldp_port_if(num: str) -> str | None:
        """lldpLocPortNum -> ifIndex: by the port's name, then as a bridge port
        (what LLDP-MIB asks for), then as ifIndex itself."""
        for text in (_text(loc_port_id.get(num)), _text(loc_port_desc.get(num))):
            if text in by_name:
                return by_name[text]
        if num in bport_if:
            return bport_if[num]
        return num if num in if_type else None

    remote = walks[LLDP_REMOTE]
    neighbours: dict[str, Lldp] = {}
    rem_csub = _column(remote, LLDP_REMOTE, 4)
    rem_chassis = _column(remote, LLDP_REMOTE, 5)
    rem_psub = _column(remote, LLDP_REMOTE, 6)
    rem_port = _column(remote, LLDP_REMOTE, 7)
    rem_pdesc = _column(remote, LLDP_REMOTE, 8)
    rem_name = _column(remote, LLDP_REMOTE, 9)
    for index, value in rem_chassis.items():
        # index: lldpRemTimeMark.lldpRemLocalPortNum.lldpRemIndex
        parts = index.split(".")
        if len(parts) != 3:
            continue
        ifindex = lldp_port_if(parts[1])
        if ifindex is None or ifindex in neighbours:
            continue  # the first neighbour learned on a port (the walk is in time order)
        neighbours[ifindex] = Lldp(
            chassis=_lldp_id(_int(rem_csub.get(index)), value),
            port=_lldp_id(_int(rem_psub.get(index)), rem_port.get(index))
            or _text(rem_pdesc.get(index)),
            name=_text(rem_name.get(index)) or None,
        )

    ports: list[Port] = []
    macs: list[str] = []
    for idx in sorted(if_type, key=lambda x: int(x) if x.isdigit() else 0):
        if if_type[idx] not in ETHERNET or not idx.isdigit():
            continue
        mac = norm_mac(if_mac.get(idx))  # type: ignore[arg-type]
        if mac and mac not in macs:
            macs.append(mac)
        speed = _int(if_high.get(idx)) or ((_int(if_speed.get(idx)) or 0) // 1_000_000)
        bport = if_bport.get(idx)
        native = pvid.get(bport) if bport is not None else None
        tagged = sorted(
            v
            for v, members in vlan_egress.items()
            if bport is not None and bport in members and bport not in vlan_untagged.get(v, set())
        )
        alias = _text(if_alias.get(idx))
        ports.append(
            Port(
                index=int(idx),
                name=port_name(idx),
                up=if_oper.get(idx) == 1,
                speed_mbps=speed if if_oper.get(idx) == 1 and speed else None,
                native_vlan=native,
                tagged_vlans=tagged,
                profile=alias or None,
                rx_errors=_int(if_in_err.get(idx)) or 0,
                tx_errors=_int(if_out_err.get(idx)) or 0,
                lldp=neighbours.get(idx),
            )
        )

    entity = walks[ENTITY]
    classes = _column(entity, ENTITY, 5)
    chassis_entry = next((k for k, v in sorted(classes.items()) if v == 3), None)

    def ent(column: int) -> str:
        return (
            _text(_column(entity, ENTITY, column).get(chassis_entry or "")) if chassis_entry else ""
        )

    # Without ENTITY-MIB the first part of sysDescr often names the model ("HPE 1920S
    # 24G 2SFP Switch, …"). Net-SNMP on Linux and BSD describes the system instead
    # ("Linux <host name> <kernel> …", as uname prints it): no model then.
    words = descr.split()
    uname = (
        len(words) > 1
        and words[1] == name
        and words[0] in ("Linux", "FreeBSD", "NetBSD", "OpenBSD", "Darwin", "SunOS")
    )
    model = ent(13) or ent(2) or ("" if uname else descr.split(",")[0][:80])
    firmware = ent(10) or ent(9)

    forwarding = _int(_scalar(walks[IP_FORWARDING], IP_FORWARDING)) == 1  # ipForwarding.0
    own_mac = bridge_mac or (chassis if chassis_subtype == 4 else None) or (macs[0] if macs else "")
    kind = DeviceKind.SWITCH if bport_if else DeviceKind.GATEWAY if forwarding else DeviceKind.OTHER
    device = Device(
        id=f"snmp:{own_mac or address}",
        name=name,
        kind=kind,
        mac=own_mac or "",
        model=model,
        address=address,
        firmware=firmware,
        health=Health.OK,
        ports=ports,
        site=site,
        observed=Observed(source="snmp"),
        macs=[m for m in macs if m != own_mac],
        chassis_id=chassis if chassis and chassis_subtype != 4 else None,
    )

    # Networks: the device's own subnets (IP-MIB) and the VLANs it knows (Q-BRIDGE-MIB)
    networks: list[Network] = []
    addrs = walks[IP_ADDR]
    masks = _column(addrs, IP_ADDR, 3)
    own: list[tuple[str, ipaddress.IPv4Interface]] = []
    for ip, if_index in _column(addrs, IP_ADDR, 2).items():
        mask = masks.get(ip)
        try:
            netmask = str(ipaddress.IPv4Address(mask)) if isinstance(mask, bytes) else ""
            iface = ipaddress.IPv4Interface(f"{ip}/{netmask}")
        except ValueError:
            continue
        if not iface.ip.is_loopback:
            own.append((str(if_index), iface))
    way_out = _way_out(walks[ROUTE_IF], own) if forwarding else set()
    for if_index, iface in own:
        if if_index in way_out or any(n.subnet == str(iface.network) for n in networks):
            continue  # the upstream network, or a subnet on a second interface
        networks.append(
            Network(
                id=f"{source_id}:{iface.network}",
                name=port_name(str(if_index)),
                subnet=str(iface.network),
                gateway=str(iface.ip) if forwarding else None,
                source="snmp",
                source_id=source_id,
            )
        )
    for vid in sorted(int(v) for v in vlan_name):
        networks.append(
            Network(
                id=f"{source_id}:vlan{vid}",
                name=_text(vlan_name.get(str(vid))) or f"VLAN {vid}",
                vlan=None if vid == 1 else vid,
                source="snmp",
                source_id=source_id,
            )
        )

    # Clients: MAC addresses learned on ports without a neighbour (BRIDGE / Q-BRIDGE)
    with_neighbour = {p.index for p in ports if p.lldp}
    seen: dict[str, Client] = {}

    def learned(mac: str | None, bport: Value | None, vlan: int | None) -> None:
        if mac is None or not isinstance(bport, int) or mac == own_mac or mac in macs:
            return
        ifindex = bport_if.get(str(bport))
        if ifindex is None or not ifindex.isdigit() or int(ifindex) in with_neighbour:
            return
        seen.setdefault(
            mac,
            Client(mac=mac, device_mac=own_mac or None, port=int(ifindex), wired=True,
                   vlan=None if vlan in (None, 1) else vlan),
        )  # fmt: skip

    q_port = _column(walks[Q_FDB], Q_FDB, 2)
    q_status = _column(walks[Q_FDB], Q_FDB, 3)
    for index, on_port in q_port.items():
        parts = index.split(".", 1)  # dot1qFdbId.mac
        if len(parts) != 2 or q_status.get(index, 3) not in LEARNED:
            continue
        fdb = int(parts[0])
        learned(_mac_index(parts[1]), on_port, fdb_vlan.get(fdb, fdb))
    fdb_port = _column(walks[FDB], FDB, 2)
    fdb_status = _column(walks[FDB], FDB, 3)
    for index, on_port in fdb_port.items():
        if fdb_status.get(index, 3) in LEARNED:
            learned(_mac_index(index), on_port, None)

    # IP-MIB ipNetToMediaTable: addresses of what the device talks to
    arp: dict[str, str] = {}
    for index, phys in _column(walks[ARP], ARP, 2).items():
        parts = index.split(".", 1)  # ifIndex.address
        mac = norm_mac(phys)  # type: ignore[arg-type]
        if mac and len(parts) == 2 and parts[0] not in way_out:
            arp[mac] = parts[1]
    for mac, ip in arp.items():
        if mac == own_mac or mac in macs:
            continue
        client = seen.setdefault(mac, Client(mac=mac))
        client.ip = client.ip or ip

    return SourceSnapshot(devices=[device], networks=networks, clients=list(seen.values()))


# --- talking SNMP ---------------------------------------------------------------------

AUTH = ("sha", "sha224", "sha256", "sha384", "sha512", "md5")
PRIV = ("aes128", "aes192", "aes256", "des", "none")


@dataclass
class Credentials:
    version: str = "3"  # "2c" or "3"
    community: str = ""
    user: str = ""
    auth_protocol: str = "sha256"
    auth_password: str = ""
    priv_protocol: str = "aes128"
    priv_password: str = ""
    context: str = ""  # SNMPv3 context name (RFC 3411); devices use the default ""


def _value(val: Any) -> Value | None:
    from pysnmp.proto import rfc1902, rfc1905

    if isinstance(val, (rfc1905.NoSuchObject, rfc1905.NoSuchInstance, rfc1905.EndOfMibView)):
        return None
    if isinstance(val, rfc1902.ObjectIdentifier):
        return str(val)
    if isinstance(val, rfc1902.OctetString):  # IpAddress and Opaque too
        return bytes(val.asOctets())
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


class PysnmpWalker:
    """GETBULK walks (GETNEXT for v1-only agents is not offered) with pysnmp."""

    def __init__(
        self, address: str, port: int, creds: Credentials, timeout: float = 5, retries: int = 1
    ) -> None:
        from pysnmp.hlapi.v3arch import asyncio as hl

        self._hl = hl
        self.address, self.port, self.timeout, self.retries = address, port, timeout, retries
        self.engine = hl.SnmpEngine()
        self.context = creds.context
        if creds.version == "2c":
            self.auth: Any = hl.CommunityData(creds.community, mpModel=1)  # noqa: S508 - chosen; v3 is the default
        else:
            auth = {
                "md5": hl.USM_AUTH_HMAC96_MD5,
                "sha": hl.USM_AUTH_HMAC96_SHA,
                "sha224": hl.USM_AUTH_HMAC128_SHA224,
                "sha256": hl.USM_AUTH_HMAC192_SHA256,
                "sha384": hl.USM_AUTH_HMAC256_SHA384,
                "sha512": hl.USM_AUTH_HMAC384_SHA512,
            }[creds.auth_protocol]
            priv = {
                "none": hl.USM_PRIV_NONE,
                "des": hl.USM_PRIV_CBC56_DES,
                "aes128": hl.USM_PRIV_CFB128_AES,
                "aes192": hl.USM_PRIV_CFB192_AES,
                "aes256": hl.USM_PRIV_CFB256_AES,
            }[creds.priv_protocol]
            self.auth = hl.UsmUserData(
                creds.user,
                authKey=creds.auth_password,
                privKey=creds.priv_password if creds.priv_protocol != "none" else None,
                authProtocol=auth,
                privProtocol=priv,
            )

    async def walk(self, oid: str) -> list[tuple[str, Value]]:
        hl = self._hl
        target_class = hl.Udp6TransportTarget if ":" in self.address else hl.UdpTransportTarget
        target = await target_class.create(
            (self.address, self.port), timeout=self.timeout, retries=self.retries
        )
        out: list[tuple[str, Value]] = []
        async for err, status, _index, binds in hl.bulk_walk_cmd(
            self.engine,
            self.auth,
            target,
            hl.ContextData(contextName=self.context),
            0,
            25,
            hl.ObjectType(hl.ObjectIdentity(oid)),
            lexicographicMode=False,
            lookupMib=False,
        ):
            if err:
                raise SnmpError(str(err))
            if status:
                raise SnmpError(str(status))
            for name, val in binds:
                value = _value(val)
                if value is not None:
                    out.append((str(name), value))
        return out

    async def close(self) -> None:
        self.engine.close_dispatcher()


class SnmpSource(ReadOnly):
    """A switch or router over SNMP (see the module docstring for the MIBs)."""

    type = "snmp"
    reads = frozenset({Read.DEVICES, Read.PORTS, Read.LINKS, Read.CLIENTS, Read.NETWORKS})

    def __init__(
        self,
        source_id: str,
        name: str,
        address: str,
        creds: Credentials,
        *,
        port: int = 161,
        site: str = "default",
        walker: Walker | None = None,
    ) -> None:
        self.id, self.name, self.address, self.site = source_id, name, address, site
        self._walker = walker or PysnmpWalker(address, port, creds)

    async def snapshot(self) -> SourceSnapshot:
        rows: dict[str, list[tuple[str, Value]]] = {}
        for tree in TREES:
            rows[tree] = await self._walker.walk(tree)
        if not rows[SYSTEM]:
            raise SnmpError("the device sent no system data")
        return parse(Walks(rows), self.id, self.address, self.site)

    async def close(self) -> None:
        await self._walker.close()


def read_snmprec(lines: Iterable[str]) -> list[tuple[str, Value]]:
    """Records in snmpsim's `.snmprec` format (`OID|TYPE|VALUE`), sorted as an agent
    walks them. Used for recorded walks in tests and the demo."""
    out: list[tuple[str, Value]] = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        oid, tag, value = line.split("|", 2)
        if tag == "4x":
            out.append((oid, bytes.fromhex(value)))
        elif tag == "4":
            out.append((oid, value.encode()))
        elif tag == "64":
            out.append((oid, ipaddress.IPv4Address(value).packed))
        elif tag == "6":
            out.append((oid, value))
        else:
            out.append((oid, int(value)))
    return sorted(out, key=lambda r: tuple(int(x) for x in r[0].split(".")))


class RecordedWalker:
    """A walker that answers from recorded rows."""

    def __init__(self, rows: list[tuple[str, Value]]) -> None:
        self.rows = rows

    async def walk(self, oid: str) -> list[tuple[str, Value]]:
        return [(o, v) for o, v in self.rows if o == oid or o.startswith(oid + ".")]

    async def close(self) -> None:
        return None
