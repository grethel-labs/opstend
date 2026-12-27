"""Names of the fleet in the Directory's DNS.

Every node, host and application with a port in the local network gets an A record in
the Directory's zone (the domain of its host name: `ipa01.ipa.home.arpa` serves
`ipa.home.arpa`): `cn-0001.ipa.home.arpa`, `jellyfin.ipa.home.arpa`. A job of the policy
category `system` adds, changes and removes them through OpsTend's own account, reads
each one back, and puts back what it changed when that fails.

OpsTend touches only records it made itself. They are kept in the replicated store
(`directory/records`). A name that already has a record OpsTend did not make (the
Directory's own names, a record a person added) is left alone and listed as taken; so
is a name two things of the fleet want (a host and an application of the same name).
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import unicodedata
from collections.abc import Awaitable, Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from opstend import directory, i18n
from opstend.adapters import freeipa
from opstend.core.jobs import TERMINAL, Context, Job, JobError, Step
from opstend.core.store import Store
from opstend.deploy.spec import Exposure
from opstend.entry import preflight
from opstend.i18n import tr, trn
from opstend.workloads.models import Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger(__name__)

ACTION = "directory.dns"
TARGET = "system/directory-dns"
RECORDS = "records"  # directory/records: what OpsTend made
# The networks a name in the Directory may point to: RFC 1918 and shared address space.
PRIVATE = [ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                              "100.64.0.0/10")]  # fmt: skip
LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
# An application keeps its name while it is updated, moved or stopped.
NAMELESS = {WorkloadState.DRAFT, WorkloadState.EXPIRED, WorkloadState.REMOVED}


# Letters spelled out as people write them without the letter itself (German umlauts and
# sharp s, Nordic and other letters that are no base letter with a mark); every other
# letter with a mark keeps its base letter (e with acute: e).
SPELLED = str.maketrans({
    "\N{LATIN SMALL LETTER A WITH DIAERESIS}": "ae",
    "\N{LATIN SMALL LETTER O WITH DIAERESIS}": "oe",
    "\N{LATIN SMALL LETTER U WITH DIAERESIS}": "ue",
    "\N{LATIN SMALL LETTER SHARP S}": "ss",
    "\N{LATIN SMALL LETTER AE}": "ae",
    "\N{LATIN SMALL LETTER O WITH STROKE}": "oe",
    "\N{LATIN SMALL LIGATURE OE}": "oe",
    "\N{LATIN SMALL LETTER THORN}": "th",
    "\N{LATIN SMALL LETTER ETH}": "d",
    "\N{LATIN SMALL LETTER D WITH STROKE}": "d",
    "\N{LATIN SMALL LETTER L WITH STROKE}": "l",
})  # fmt: skip


def label(name: str) -> str | None:
    """A name as a DNS label: lowercase, letters with marks spelled in ASCII (O with
    diaeresis: oe, e with acute: e), other characters as dashes; None if empty."""
    plain = unicodedata.normalize("NFKD", name.strip().lower().translate(SPELLED))
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    text = re.sub(r"[^a-z0-9-]+", "-", plain).strip("-")[:63].strip("-")
    return text if LABEL.fullmatch(text) else None


def zone(rt: Runtime) -> str | None:
    """The Directory's DNS zone: the domain of its host name."""
    connection = (rt.store.get(directory.KIND, directory.SETTINGS) or {}).get("connection")
    if not connection or directory.selected(rt) == "disabled":
        return None
    parts = str(connection["hostname"]).lower().rstrip(".").split(".", 1)
    return parts[1] if len(parts) == 2 and "." in parts[1] else None


def _private(address: str) -> str | None:
    try:
        ip = ipaddress.IPv4Address(address.split("/")[0])
    except ValueError:
        return None
    return str(ip) if any(ip in net for net in PRIVATE) else None


def made(rt: Runtime) -> dict[str, Any]:
    return rt.store.get(directory.KIND, RECORDS) or {"zone": None, "records": {}, "taken": []}


def name_in(zone_name: str, hostname: str) -> str | None:
    """The record name of a host name inside the zone ("media" of "media.fleet.test"), or
    None when it is the zone itself or lies outside."""
    name = hostname.lower().rstrip(".")
    if not name.endswith(f".{zone_name}"):
        return None
    name = name[: -len(zone_name) - 1]
    return name if all(LABEL.fullmatch(part) for part in name.split(".")) else None


def _own_label(rt: Runtime) -> str | None:
    """The label of the Directory's own name."""
    settings = rt.store.get(directory.KIND, directory.SETTINGS) or {}
    hostname = str((settings.get("connection") or {}).get("hostname", ""))
    return label(hostname.split(".")[0])


def _reserved(rt: Runtime) -> set[str]:
    """Names no publication takes: the Directory's own and the nodes'."""
    nodes = (label(str(n.get("name") or "")) for n in rt.store.list("node")
             if n.get("state") != "left")  # fmt: skip
    return {n for n in (_own_label(rt), *nodes) if n}


def _published(rt: Runtime, zone_name: str) -> set[str]:
    """Names a publication job entered: for these the publication counts, not the fleet."""
    current = made(rt)
    return set(current.get("published") or []) if current.get("zone") == zone_name else set()


def _publication_names(rt: Runtime, zone_name: str, without: str = "") -> dict[str, str]:
    """The names of live publications in the zone, each with where it is to lead. `without`:
    the id of one that is about to go."""
    from opstend.entry import service as entry_service

    where = entry_service.record_address(rt.store, dict(rt.adapters()))
    if where is None:
        return {}
    reserved = _reserved(rt)
    out = {}
    for pub in entry_service.publications(rt.store):
        name = name_in(zone_name, pub.hostname)
        if (
            pub.id != without
            and pub.state == entry_service.PublicationState.LIVE
            and name
            and name not in reserved
        ):
            out[name] = where[0]
    return out


def wanted_names(rt: Runtime, without: str = "") -> tuple[dict[str, str], list[str]]:
    """The records the fleet wants (name: address), and the names two things want. A live
    publication entered by its job wins over a fleet name; an older one only gets a name
    nothing of the fleet wants."""
    candidates: dict[str, set[str]] = {}

    def want(name: str, address: str | None) -> None:
        key = label(name)
        if key and address:
            candidates.setdefault(key, set()).add(address)

    hosts: dict[str, dict[str, Any]] = {d["id"]: d for d in rt.store.list("host")}
    for node in rt.store.list("node"):
        if node.get("state") != "left":
            want(str(node.get("name") or ""), _private(str(node.get("address") or "")))
    for host in hosts.values():
        want(str(host.get("name") or ""), _private(str(host.get("address") or "")))
    for doc in rt.store.list("workload"):
        w = Workload.model_validate(doc)
        if w.environment != "production" or w.state in NAMELESS or not w.host_id:
            continue
        if not any(p.exposure != Exposure.INTERNAL for s in w.services for p in s.ports):
            continue
        found = hosts.get(w.reached_on() or "")
        if found is None:
            continue
        host = found
        bind = w.bind(str(host.get("address") or ""))
        want(w.name, _private(bind) or _private(str(host.get("address") or "")))
    if z := zone(rt):
        entered = _published(rt, z)
        for name, address in _publication_names(rt, z, without).items():
            if name in entered or name not in candidates:
                candidates[name] = {address}
    out = {name: next(iter(a)) for name, a in candidates.items() if len(a) == 1}
    return out, sorted(name for name, a in candidates.items() if len(a) > 1)


def step(rt: Runtime) -> Step | None:
    z = zone(rt)
    if z is None:
        return None
    want, _ = wanted_names(rt)
    current = made(rt)
    taken = set(current.get("taken") or []) if current.get("zone") == z else set()
    # The Directory's own name is its own.
    own = _own_label(rt)
    want = {n: a for n, a in sorted(want.items()) if n not in taken and n != own}
    return Step(action=ACTION, params={"zone": z, "records": want})


def changes(rt: Runtime, params: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """What the job adds or changes (name: address) and removes (name: address)."""
    current = made(rt)
    have: dict[str, str] = dict(current["records"]) if current.get("zone") == params["zone"] else {}
    put = {n: a for n, a in params["records"].items() if have.get(n) != a}
    drop = {n: a for n, a in have.items() if n not in params["records"]}
    return put, drop


def _last(rt: Runtime) -> Job | None:
    done = [j for j in rt.engine.list() if j.target == TARGET and j.state in TERMINAL]
    return max(done, key=lambda j: j.created_at, default=None)


def wanted(rt: Runtime) -> list[dict[str, Any]]:
    """A proposal when the Directory's names differ from the fleet. Waits for a person
    after a failed job; a declined one is not proposed again for the same names."""
    if rt.demo or directory.account(rt) is None:
        return []
    s = step(rt)
    if s is None:
        return []
    put, drop = changes(rt, s.params)
    stale_zone = made(rt).get("zone") not in (None, s.params["zone"])
    if not put and not drop and not stale_zone:
        return []
    last = _last(rt)
    if last is not None and last.state == "rejected" and last.steps[0].params == s.params:
        return []
    failed = last is not None and last.state in ("failed", "rolled_back")
    return [{
        "target": TARGET, "key": TARGET, "ask": failed,
        "title": tr("Update the names in the Directory's DNS"),
        "reason": tr(
            "Nodes, hosts and applications of the fleet get names in the Directory's zone "
            "{zone}", zone=s.params["zone"],
        ),
        "steps": [s],
    }]  # fmt: skip


def describe(put: dict[str, str], drop: dict[str, str], zone_name: str) -> str:
    parts = []
    if put:
        names = ", ".join(f"{n} → {a}" for n, a in sorted(put.items()))
        parts.append(
            trn(
                "Set {count} name in {zone}: {names}.",
                "Set {count} names in {zone}: {names}.",
                count=len(put),
                by="count",
                zone=zone_name,
                names=names,
            )
        )
    if drop:
        parts.append(
            trn(
                "Remove {count} name: {names}.",
                "Remove {count} names: {names}.",
                count=len(drop),
                by="count",
                names=", ".join(sorted(drop)),
            )
        )
    return i18n.joined(parts, " ") or tr("Nothing to change in {zone}.", zone=zone_name)


def _ipa(rt: Runtime) -> freeipa.FreeIPA:
    connection = directory._connection(rt)
    login = directory.account_login(rt)
    if connection is None or login is None:
        raise JobError(tr("OpsTend has no account in the Directory yet."))
    return freeipa.FreeIPA(connection.config(), ca_pem=connection.ca_pem, login=login)


async def _arecords(call: freeipa.Call, zone_name: str, name: str) -> list[str] | None:
    """The A records of a name, or None when the name has no records at all."""
    try:
        result = await call("dnsrecord_show", [zone_name, name], {})
    except freeipa.Unavailable as exc:
        if freeipa.not_found(exc):
            return None
        raise
    return [str(a) for a in (result.get("result") or {}).get("arecord") or []]


async def _held(call: freeipa.Call, zone_name: str, name: str) -> list[str] | None:
    """What a name leads to: its own A records (empty: records of another kind), else
    those of a wildcard above it; None when nothing answers for it."""
    present = await _arecords(call, zone_name, name)
    parts = name.split(".")
    for up in range(1, len(parts) + 1):
        if present is not None:
            break
        present = await _arecords(call, zone_name, ".".join(["*", *parts[up:]]))
    return present


async def _set(call: freeipa.Call, zone_name: str, name: str, address: str | None) -> None:
    """Make the name's A records exactly `address` (None: remove them). The new record
    is added before the old one goes: a connection that breaks leaves the name leading
    somewhere."""
    present = await _arecords(call, zone_name, name)
    if address and address not in (present or []):
        await call("dnsrecord_add", [zone_name, name], {"arecord": [address]})
    for old in present or []:
        if old != address:
            await call("dnsrecord_del", [zone_name, name], {"arecord": [old]})


class Names:
    name = ACTION
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(directory.KIND, RECORDS),
                store.version(directory.KIND, directory.SETTINGS)]  # fmt: skip

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        current = step(self.rt)
        if current is None or current.params != params:
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        put, drop = changes(self.rt, params)
        return describe(put, drop, params["zone"])

    async def _save(
        self, zone_name: str, records: dict[str, str], taken: list[str], published: set[str]
    ) -> None:
        await _write(self.rt, zone_name, records, taken, published)

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        rt, zone_name = self.rt, params["zone"]
        before = made(rt)
        mine: dict[str, str] = dict(before["records"]) if before.get("zone") == zone_name else {}
        taken = [n for n in before.get("taken") or [] if before.get("zone") == zone_name]
        put, drop = changes(rt, params)
        # The job was looked at earlier and may have waited: a publication can have entered
        # or taken back a name since. What no longer holds is left to the next round.
        if (now := step(rt)) is not None and now.params["zone"] == zone_name:
            current = now.params["records"]
            put = {n: a for n, a in put.items() if current.get(n) == a}
            drop = {n: a for n, a in drop.items() if n not in current}
        published = _published(rt, zone_name)
        # Names only an older publication wants: a wildcard that answers for one counts too.
        older = set(_publication_names(rt, zone_name)) - published
        done: dict[str, Any] = {"put": {}, "dropped": {}, "taken": [], "before": before}
        try:
            with directory.explained(120):
                async with asyncio.timeout(120), _ipa(rt).signed_in() as call:
                    # A zone this Directory does not serve is a mistake to stop at.
                    await call("dnszone_show", [zone_name], {})
                    # Records in a zone used before are removed first.
                    if before.get("zone") not in (None, zone_name):
                        for name, address in before["records"].items():
                            try:
                                await _set(call, before["zone"], name, None)
                            except freeipa.Unavailable:
                                continue  # that zone is gone with its Directory
                            done["dropped"][name] = address
                    for name, address in drop.items():
                        await _set(call, zone_name, name, None)
                        mine.pop(name, None)
                        done["dropped"][name] = address
                    for name, address in put.items():
                        look = _held if name in older else _arecords
                        present = await look(call, zone_name, name)
                        if present is not None and name not in mine:
                            taken.append(name)  # somebody else's name
                            done["taken"].append(name)
                            continue
                        await _set(call, zone_name, name, address)
                        done["put"][name] = mine.get(name)
                        mine[name] = address
        except JobError:
            await self._save(zone_name, mine, taken, published)
            raise
        await self._save(zone_name, mine, taken, published)
        return done

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        zone_name = params["zone"]
        mine = made(self.rt)["records"]
        with directory.explained(60):
            async with asyncio.timeout(60), _ipa(self.rt).signed_in() as call:
                for name, address in mine.items():
                    if await _arecords(call, zone_name, name) != [address]:
                        return False
                for name in result.get("dropped", {}):
                    if name not in mine and await _arecords(call, zone_name, name):
                        return False
        return True

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        before = result.get("before")
        if not before:
            return
        zone_name = params["zone"]
        with directory.explained(120):
            async with asyncio.timeout(120), _ipa(self.rt).signed_in() as call:
                for name, old in result.get("put", {}).items():
                    if old != UNSURE:  # half written before: the next round sets it
                        await _set(call, zone_name, name, old)
                for name, address in result.get("dropped", {}).items():
                    if before.get("zone") == zone_name:
                        await _set(call, zone_name, name, address)
        await self.rt.write({"op": "put", "kind": directory.KIND, "id": RECORDS, "data": before})


async def _write(
    rt: Runtime, zone_name: str, records: dict[str, str], taken: list[str], published: set[str]
) -> None:
    await rt.write({"op": "put", "kind": directory.KIND, "id": RECORDS, "data": {
        "zone": zone_name, "records": dict(sorted(records.items())), "taken": sorted(taken),
        "published": sorted(published & set(records)),
    }})  # fmt: skip


# In the stored list: OpsTend's record, written in part. The next round sets it again.
UNSURE = ""


def _is_mine(mine: dict[str, str], name: str, present: list[str] | None) -> bool:
    return name in mine and (mine[name] == UNSURE or present == [mine[name]])


class Published:
    """The names of the public entry in the Directory's zone: looked up before a
    publication, entered by its job and taken back with it. The same list as the round's,
    so that one place keeps each record."""

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def _concerns(self, hostname: str) -> tuple[str, str, str, list[str]] | None:
        """Zone, record name, address and the addresses that count, when this is a name
        OpsTend can enter."""
        from opstend.entry import service as entry_service

        rt = self.rt
        z = zone(rt)
        if z is None or rt.demo or directory.account(rt) is None:
            return None
        name = name_in(z, hostname)
        where = entry_service.record_address(rt.store, dict(rt.adapters()))
        return (z, name, where[0], where[1]) if name and where else None

    def _mine(self, zone_name: str) -> dict[str, str]:
        current = made(self.rt)
        return dict(current["records"]) if current.get("zone") == zone_name else {}

    def _taken(self, zone_name: str) -> list[str]:
        current = made(self.rt)
        return list(current.get("taken") or []) if current.get("zone") == zone_name else []

    async def look(self, hostname: str) -> preflight.Kept | None:
        found = self._concerns(hostname)
        if found is None:
            return None
        z, name, address, _ = found
        reserved = name in _reserved(self.rt)
        try:
            with directory.explained(20):
                async with asyncio.timeout(20), _ipa(self.rt).signed_in() as call:
                    present = await _held(call, z, name)
        except JobError as exc:
            return preflight.Kept(address, error=str(exc), reserved=reserved)
        mine = self._mine(z)
        own = _is_mine(mine, name, present) and not reserved
        return preflight.Kept(address, present, own=own, reserved=reserved)

    def _applications(self, name: str) -> list[tuple[Workload, dict[str, Any], list[int]]]:
        """The applications the fleet names `name`, each with its host and the ports it
        offers in the local network."""
        hosts = {d["id"]: d for d in self.rt.store.list("host")}
        out = []
        for doc in self.rt.store.list("workload"):
            w = Workload.model_validate(doc)
            host = hosts.get(w.reached_on() or "")
            shared = [p.container for s in w.services for p in s.ports
                      if p.exposure != Exposure.INTERNAL]  # fmt: skip
            if label(w.name) != name or w.environment != "production" or w.state in NAMELESS:
                continue
            if host and shared:
                out.append((w, host, shared))
        return out

    async def free(self, hostname: str) -> None:
        """A name noted as somebody else's that nothing answers for any more: the next
        round may enter it."""
        z = zone(self.rt)
        name = name_in(z, hostname) if z else None
        if z is None or name is None or name not in self._taken(z):
            return
        kept = await self.look(hostname)
        if kept is not None and not kept.error and kept.records is None:
            taken = [n for n in self._taken(z) if n != name]
            await _write(self.rt, z, self._mine(z), taken, _published(self.rt, z))

    async def planned(self, hostname: str) -> dict[str, Any] | None:
        """What a publication job will enter, and what the name stops leading to, for its
        preview."""
        found = self._concerns(hostname)
        kept = await self.look(hostname)
        if found is None or kept is None or kept.error:
            return None
        z, name, address, accepted = found
        if kept.reserved or (kept.records is not None and not kept.own):
            if kept.records is None:
                return None
            # Somebody's record: it stays, and the preview says so.
            return {
                "name": f"{name}.{z}",
                "address": address,
                "stays": kept.records,
                "new": False,
                "points": True,
            }
        hosts = {d["id"]: d for d in self.rt.store.list("host")}
        before, ports = None, []
        for w, host, shared in self._applications(name):
            leads = _private(w.bind(str(host.get("address") or ""))) or str(host.get("address"))
            if leads not in accepted:
                # On 80 and 443 the entry answers itself (80 is sent on to https).
                before, ports = str(host.get("name")), sorted(set(shared) - set(preflight.PORTS))
        if before is None:
            for host in hosts.values():
                if (
                    label(str(host.get("name") or "")) == name
                    and host.get("address") not in accepted
                ):
                    before = str(host.get("name"))
        return {
            "name": f"{name}.{z}",
            "address": address,
            "before": before,
            "ports": ports,
            "new": kept.records is None,
            # Whether it already leads to the entry, which the job's reason says.
            "points": bool(kept.records) and set(kept.records or []) <= set(accepted),
        }

    async def leaving(self, hostname: str, publication: str) -> dict[str, str] | None:
        """What becomes of the record when the entry stops serving this publication, for
        the preview of that job: `removed`, `back` (to `host`), `shared` with another
        publication or `left` as it is."""
        from opstend.entry import service as entry_service

        z = zone(self.rt)
        if z is None or directory.account(self.rt) is None:
            return None
        name = name_in(z, hostname)
        if name is None:
            return None
        said = {"name": f"{name}.{z}", "after": "left", "host": ""}
        kept = await self.look(hostname)
        if kept is not None and not kept.error and not kept.own:
            # No record: nothing happens to one.
            return None if kept.records is None else said
        if name not in self._mine(z):
            return None
        if any(
            p.id != publication
            and p.hostname == hostname
            and p.state == entry_service.PublicationState.LIVE
            for p in entry_service.publications(self.rt.store)
        ):
            return {**said, "after": "shared"}
        target = wanted_names(self.rt, without=publication)[0].get(name)
        if target is None:
            return {**said, "after": "removed"}
        # An application may have an address of its own: it is named by the host it is on.
        on = [host for _, host, _ in self._applications(name)]
        on += [h for h in self.rt.store.list("host") if h.get("address") == target]
        found = next((str(h.get("name")) for h in on), target)
        return {**said, "after": "back", "host": found}

    async def hold(self, hostname: str) -> Callable[[], Awaitable[None]] | None:
        """Make the name lead to the entry, asking the Directory again right before.
        Returns what takes this back, for a job that fails afterwards."""
        found = self._concerns(hostname)
        if found is None:
            return None
        z, name, address, accepted = found
        if name in _reserved(self.rt):
            raise JobError(tr("{name} is the name of a node or of the Directory itself.",
                              name=hostname))  # fmt: skip
        mine = self._mine(z)
        was = mine.get(name), name in _published(self.rt, z)
        writing = False
        present: list[str] | None = None
        try:
            with directory.explained(60):
                async with asyncio.timeout(60), _ipa(self.rt).signed_in() as call:
                    present = await _held(call, z, name)
                    if present is not None and not _is_mine(mine, name, present):
                        if present and set(present) <= set(accepted):
                            await self._keep(z, name, None, False)  # theirs now
                            return None  # right as it is, and not OpsTend's to keep
                        # Noted as taken: no round then says it would set this name.
                        await _write(self.rt, z, mine, sorted({*self._taken(z), name}),
                                     _published(self.rt, z))  # fmt: skip
                        raise JobError(tr(
                            "{name} has a record in the Directory that OpsTend did not make "
                            "({addresses}). OpsTend does not change it.",
                            name=hostname, addresses=", ".join(present) or tr("not an address"),
                        ))  # fmt: skip
                    # Noted first: whatever cuts this off, the next round puts it right.
                    await self._keep(z, name, UNSURE, was[1])
                    writing = True
                    await _set(call, z, name, address)
                    if await _arecords(call, z, name) != [address]:
                        raise JobError(tr("The Directory did not keep the record for {name}.",
                                          name=hostname))  # fmt: skip
        except JobError:
            if writing:
                await self._restore(z, name, present, was)
            try:
                v4, _ = await asyncio.wait_for(
                    preflight.resolve(hostname), preflight.RESOLVE_SECONDS
                )
            except TimeoutError:
                v4 = []
            if v4 and set(v4) <= set(accepted):
                return None  # it leads to the entry already
            raise
        await self._keep(z, name, address, True)
        return partial(self._restore, z, name, present, was)

    async def _keep(self, zone_name: str, name: str, address: str | None, published: bool) -> None:
        """What is stored about one name: OpsTend's record of it (None: not OpsTend's)."""
        mine, entered = self._mine(zone_name), _published(self.rt, zone_name)
        if address is None:
            if name not in mine:
                return
            mine.pop(name)
        else:
            mine[name] = address
        entered = entered | {name} if published else entered - {name}
        taken = [n for n in self._taken(zone_name) if n != name]
        await _write(self.rt, zone_name, mine, taken, entered)

    async def _restore(
        self,
        zone_name: str,
        name: str,
        present: list[str] | None,
        was: tuple[str | None, bool],
    ) -> None:
        """The record as it was before `hold`. If the Directory does not answer, the name
        stays noted as half written and the next round sets what the fleet wants."""
        before = present[0] if present else None
        try:
            with directory.explained(60):
                async with asyncio.timeout(60), _ipa(self.rt).signed_in() as call:
                    await _set(call, zone_name, name, before)
        except JobError as exc:
            log.warning("the record of %s is put right later: %s", name, exc)
            await self._keep(zone_name, name, UNSURE, was[1])
            return
        await self._keep(zone_name, name, before if was[0] is not None else None, was[1])

    async def let_go(self, hostname: str) -> None:
        """A name the entry no longer serves: back to what the fleet wants of it, else gone.
        Only OpsTend's own record. If the Directory does not answer, the round does it."""
        z = zone(self.rt)
        if z is None or directory.account(self.rt) is None:
            return
        name = name_in(z, hostname)
        mine = self._mine(z)
        if name is None or name not in mine:
            return
        target = wanted_names(self.rt)[0].get(name)
        try:
            with directory.explained(60):
                async with asyncio.timeout(60), _ipa(self.rt).signed_in() as call:
                    present = await _arecords(call, z, name)
                    if present is not None and not _is_mine(mine, name, present):
                        target = None  # changed by a person: theirs now
                    else:
                        await _set(call, z, name, target)
        except JobError as exc:
            log.warning("the record of %s stays for now: %s", hostname, exc)
            return
        if target is None:
            mine.pop(name)
        else:
            mine[name] = target
        published = _published(self.rt, z)
        if name not in _publication_names(self.rt, z):
            published.discard(name)
        await _write(self.rt, z, mine, self._taken(z), published)
