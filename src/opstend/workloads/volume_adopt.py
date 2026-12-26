"""A copy without protection whose original is gone gets a range of its own (#876).

``opstend volume-owner`` moves what such a copy and the gone original left in the volumes
into the range of the newly created container: files of host users (the copy wrote them;
root inside it was root of the host) to the same users of the new range, files of the
original's range to the same users of the new one. One list per volume says where each
inode goes and how it was, so that a run that was interrupted is finished, and nothing
that was not started yet keeps it from going back (`back`). Every name, range and owner
is read from Podman and the volume here: a request only names the containers.

The volume is closed (`volume_owner.close`) from the first change until `done`, after
which only going forward is left.
"""

from __future__ import annotations

import os
import re
import stat
from typing import Any

from opstend.agent_rules import HOST_IDS, SET_ASIDE
from opstend.workloads.transfer import IdMap, parse_idmap
from opstend.workloads.volume_owner import (
    ACL_ACCESS,
    ACL_DEFAULT,
    CAPABILITY,
    CONTAINER,
    Disk,
    Maps,
    Records,
    Refused,
    Volume,
    _host,
    _inside,
    _opened,
    _podman,
    _reopen,
    _root,
    _tree,
    apply,
    check_pool,
    close,
    in_pool,
    mount_point_owner,
    shift_acl,
    shift_capability,
    volume_facts,
)

SIZE = 65536
# What a host's users look like from inside a copy without a namespace of its own.
_AS_THEY_ARE = Maps([(0, 0, HOST_IDS)], [(0, 0, HOST_IDS)])


def _facts(container: str) -> dict[str, Any] | None:
    found = _podman("container", "inspect", "--format", "json", container)
    if not found:
        return None
    data = found[0]
    config, host = data.get("Config") or {}, data.get("HostConfig") or {}
    maps = host.get("IDMappings") or {}
    mounts = data.get("Mounts") or []
    return {
        "app": str((config.get("Labels") or {}).get("opstend.workload", "")),
        "running": bool((data.get("State") or {}).get("Running")),
        "maps": Maps(parse_idmap(maps.get("UidMap") or []), parse_idmap(maps.get("GidMap") or [])),
        "volumes": {str(m.get("Name", "")) for m in mounts if m.get("Type") == "volume"},
        "other": sorted(str(m.get("Destination", "")) for m in mounts if m.get("Type") == "bind"),
        "privileged": bool(host.get("Privileged")),
        "network": str(host.get("NetworkMode", "")),
        "command": [str(a) for a in config.get("CreateCommand") or []],
    }


def _users(volume: str) -> set[str]:
    """Every container, running or not, that mounts the volume."""
    found = _podman("ps", "-a", "--filter", f"volume={volume}", "--format", "json")
    if found is None:
        raise Refused("request", volume=volume)  # Podman could not say: nothing moves
    return {str(n) for item in found for n in item.get("Names") or []}


def base(name: str) -> str:
    return name.removesuffix(SET_ASIDE)


def members(container: str) -> tuple[str, dict[str, dict[str, Any]], list[str]]:
    """The application, the old containers (by the name they had first) and the volumes
    that have to move together with `container`. Refuses with the reason when one of
    them cannot be created anew, so that nothing is touched at all."""
    first = base(container)
    old = _facts(first + SET_ASIDE) or _facts(first)
    if old is None or not old["app"]:
        raise Refused("request")
    app = old["app"]
    volumes = sorted(old["volumes"])
    if not volumes:
        return app, {first: old}, []
    if any(not v.startswith(f"opstend-{app}-") for v in volumes):
        raise Refused("other_volume", name=first)
    names = {first}
    for volume in volumes:
        names |= {base(n) for n in _users(volume)}
    found: dict[str, dict[str, Any]] = {}
    for name in sorted(names):
        facts = _facts(name + SET_ASIDE) or _facts(name)
        if facts is None:
            raise Refused("request")
        if facts["app"] != app:
            raise Refused("stranger", name=name)
        if sorted(facts["volumes"]) != volumes:
            raise Refused("other_volume", name=name)
        if facts["other"] or facts["privileged"] or facts["network"] == "host":
            raise Refused("host_access", name=name)
        if facts["maps"].uid and not any("idmap=" in a for a in facts["command"]):
            raise Refused("stranger", name=name)  # a container with a range of its own
        found[name] = facts
    return app, found, volumes


# --- what each volume needs ------------------------------------------------------------


def _links(root: int) -> dict[int, int]:
    """How many names inside the volume each file has."""
    top = os.fstat(root)
    seen: dict[int, int] = {}
    stack = [os.dup(root)]
    while stack:
        fd = stack.pop()
        try:
            with os.scandir(fd) as found:
                for item in found:
                    info = item.stat(follow_symlinks=False)
                    if info.st_dev != top.st_dev:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        stack.append(os.open(item.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd))
                    else:
                        seen[info.st_ino] = seen.get(info.st_ino, 0) + 1
        finally:
            os.close(fd)
    return seen


def _folder(v: Volume, root: int, records: Records, disk: Disk) -> tuple[int, int]:
    closed = records.closed(v)
    return (closed["uid"], closed["gid"]) if closed else disk.owner(os.fstat(root))


def old_range(
    v: Volume, root: int, records: Records, disk: Disk, inside: tuple[int, int]
) -> Maps | None:
    """The range the files of the gone original lie in: the record of this volume, or
    what the volume's own folder says when every file fits it. None when no file lies in
    a container's range at all. Refuses when some do and nothing tells whose they were."""
    record = records.owner(v)
    pooled = None
    for entry in _tree(root):
        uid, gid = disk.owner(entry.info)
        if entry.parent is None:
            uid, gid = _folder(v, root, records, disk)
        for ident, which in ((uid, "uid"), (gid, "gid")):
            if not in_pool(ident):
                continue
            pooled = pooled or entry.path
            if record is not None and _inside(ident, getattr(record, which)) is None:
                raise Refused("unknown", path=entry.path)
    if pooled is None:
        return None
    if record is not None:
        return record
    uid, gid = _folder(v, root, records, disk)
    if not (in_pool(uid) and in_pool(gid)):
        raise Refused("unknown", path=pooled)
    found = Maps([(0, uid - inside[0], SIZE)], [(0, gid - inside[1], SIZE)])
    try:
        check_pool(found)
    except Refused:
        raise Refused("unknown", path=pooled) from None
    for entry in _tree(root):
        if entry.parent is None:
            continue
        uid, gid = disk.owner(entry.info)
        if (in_pool(uid) and _inside(uid, found.uid) is None) or (
            in_pool(gid) and _inside(gid, found.gid) is None
        ):
            raise Refused("unknown", path=entry.path)
    return found


def _to(ident: int, old: Any, new: Any, path: str) -> int:
    """Where an owner goes: a host user to the same user of the new range, a file of the
    old range to the same user of the new one; anything else stays."""
    if ident < HOST_IDS:
        inside = ident
    elif in_pool(ident):
        found = _inside(ident, old) if old else None
        if found is None:
            raise Refused("unknown", path=path)
        inside = found
    else:
        return ident
    moved = _host(inside, new)
    if moved is None:
        raise Refused("outside", path=path, inside=inside)
    return moved


def _acl(blob: bytes, old: Maps | None, new: Maps, path: str) -> bytes:
    """The named users and groups of an ACL: host users and the old range move."""
    if old is not None:
        blob = shift_acl(blob, old, new, path)
    return shift_acl(blob, _AS_THEY_ARE, new, path)


def survey(
    root: int, old: Maps | None, new: Maps, disk: Disk, folder: dict[str, Any]
) -> tuple[dict[str, list[Any]], dict[str, Any], list[dict[str, str]]]:
    """Each inode's way there and back, the volume's folder as it is to open afterwards,
    and what stays as it is. Raises `Refused` before anything changed."""
    links, mount = _links(root), disk.mount(root)
    plan: dict[str, list[Any]] = {}
    left: list[dict[str, str]] = []
    for entry in _tree(root):
        if entry.parent is None:
            continue
        uid, gid = disk.owner(entry.info)
        mode, kind = entry.info.st_mode, stat.S_IFMT(entry.info.st_mode)
        host = uid < HOST_IDS or gid < HOST_IDS
        if host and kind not in (stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK):
            left.append({"path": entry.path, "why": "special"})
            continue
        if host and kind != stat.S_IFDIR and entry.info.st_nlink > links.get(entry.info.st_ino, 1):
            left.append({"path": entry.path, "why": "linked"})
            continue
        to_uid = _to(uid, old.uid if old else None, new.uid, entry.path)
        to_gid = _to(gid, old.gid if old else None, new.gid, entry.path)
        after: dict[str, str] = {}
        before: dict[str, str] = {}
        with _opened(entry) as fd:
            if fd is not None:
                if disk.mount(fd) != mount:
                    raise Refused("mounted", path=entry.path)
                for name, value in disk.xattrs(fd).items():
                    before[name] = value.hex()
                    if name == CAPABILITY:
                        # A host user's file loses it; one of the old range keeps it.
                        if not host and old is not None:
                            after[name] = shift_capability(value, old, new, entry.path).hex()
                    elif name in (ACL_ACCESS, ACL_DEFAULT):
                        after[name] = _acl(value, old, new, entry.path).hex()
        changes = (to_uid, to_gid) != (uid, gid)
        if not changes and all(after.get(n) == v for n, v in before.items()):
            continue
        bits = mode & (stat.S_ISUID | stat.S_ISGID) if kind != stat.S_IFLNK else 0
        was = stat.S_IMODE(mode) if bits else -1
        now = was
        if bits and host and kind == stat.S_IFREG:
            now = was & ~(stat.S_ISUID | stat.S_ISGID)
        plan[str(entry.info.st_ino)] = [to_uid, to_gid, now, after, uid, gid, was, before]
    opened = {
        "uid": _to(folder["uid"], old.uid if old else None, new.uid, "."),
        "gid": _to(folder["gid"], old.gid if old else None, new.gid, "."),
        "mode": folder["mode"],
        "xattrs": {
            k: _acl(bytes.fromhex(x), old, new, ".").hex()
            for k, x in folder.get("xattrs", {}).items()
        },
        "by": folder.get("by", ""),
    }
    return plan, opened, left


def reverse(plan: dict[str, list[Any]]) -> dict[str, list[Any]]:
    return {
        ino: [u, g, was, before, to_u, to_g, now, after]
        for ino, (to_u, to_g, now, after, u, g, was, before) in plan.items()
    }


# --- the steps ---------------------------------------------------------------------------


def _volumes(app: str, names: list[str]) -> list[Volume]:
    out = []
    for name in names:
        found = volume_facts(name)
        if found is None or found[0] != app:
            raise Refused("request", volume=name)
        out.append(found[1])
    return out


def look(container: str, records: Records, disk: Disk) -> dict[str, Any]:
    """Changes nothing: who has to move together, and whether the owners of each
    volume's files can be told."""
    app, found, names = members(container)
    new = _facts(base(container)) if _facts(base(container) + SET_ASIDE) else None
    committed = False
    for v in _volumes(app, names):
        # A new container's range is recorded only by `done`: from then on the data is
        # its, and nothing goes back any more.
        committed = committed or bool(new and new["maps"].uid and records.owner(v) == new["maps"])
        if records.adopting(v) is not None:
            continue  # its list is written: nothing to guess any more
        with _root(v.folder) as root:
            old_range(v, root, records, disk, _inside_of(found, v.name))
    return {"members": sorted(found), "volumes": names, "committed": committed}


def _inside_of(found: dict[str, dict[str, Any]], volume: str) -> tuple[int, int]:
    name = sorted(found)[0]
    held = name + SET_ASIDE if _facts(name + SET_ASIDE) else name
    return mount_point_owner(held, volume, _AS_THEY_ARE)


def _made_anew(found: dict[str, dict[str, Any]], owner: str) -> Maps:
    """The range of the new owner container, after checking that every member has been
    created anew, is stopped, and sees the volumes through that range."""
    ranges: Maps | None = None
    for name in [owner, *sorted(n for n in found if n != owner)]:
        old, new = _facts(name + SET_ASIDE), _facts(name)
        if old is None or new is None or new["app"] != old["app"]:
            raise Refused("request")
        if old["running"] or new["running"]:
            raise Refused("in_use", containers=name + (SET_ASIDE if old["running"] else ""))
        if new["volumes"] != old["volumes"]:
            raise Refused("request")
        check_pool(new["maps"])
        if ranges is None:
            ranges = new["maps"]
            continue
        own = new["maps"].uid
        if not all(_sees(new["command"], v, ranges, own) for v in sorted(new["volumes"])):
            raise Refused("request")
    assert ranges is not None  # noqa: S101 - `found` holds the owner
    return ranges


def _sees(command: list[str], volume: str, ranges: Maps, own: IdMap) -> bool:
    """Whether the command mounts `volume` through the owner's range: relative to the
    container's own, or with that range (`own`) written out, as for Podman before 5."""
    from opstend.agent_rules import _idmap, _shifted

    maps = ranges.as_json()
    relative = _idmap({"UidMap": maps["uid"], "GidMap": maps["gid"]})
    wanted = [relative] + [_shifted(relative, start, to_fixed=True) for _, start, _ in own[:1]]
    return any(_volume_of(a) == volume and any(w in a for w in wanted) for a in command)


def _volume_of(arg: str) -> str:
    """The volume a mount argument of `podman create` names (`-v name:…`, `--mount
    …source=name`)."""
    if arg.startswith(("--volume=", "--mount=", "-v=")):
        arg = arg.split("=", 1)[1]
    fields = dict(f.partition("=")[::2] for f in arg.split(","))
    return fields.get("source") or fields.get("src") or arg.split(":", 1)[0]


def adopt(owner: str, records: Records, disk: Disk) -> dict[str, Any]:
    """Move every volume into the range of the new container `owner`; the volumes stay
    closed until `done`. Run again after an interruption, it finishes the same lists."""
    app, found, names = members(owner)
    new = _made_anew(found, owner)
    volumes = _volumes(app, names)
    old: dict[str, Maps | None] = {}
    for v in volumes:  # every volume is judged before the first one changes
        with records.locked(v.name), _root(v.folder) as root:
            if records.adopting(v) is None:
                old[v.name] = old_range(v, root, records, disk, _inside_of(found, v.name))
                folder = _folder_state(v, root, records, disk)
                survey(root, old[v.name], new, disk, folder)
    moved, left = 0, []
    for v in volumes:
        close(v, records, disk, by=owner)
        with records.locked(v.name), _root(v.folder) as root:
            disk.chown_fd(root, os.fstat(root), 0, 0)  # also after a `close` cut short
            disk.chmod_fd(root, 0)
            journal = records.adopting(v)
            if journal is None:
                folder = records.closed(v) or {}
                plan, opened, stays = survey(root, old[v.name], new, disk, folder)
                records.start_adopt(
                    v, {"by": owner, "to": new.as_json(), "plan": plan, "folder": opened,
                        "left": stays}
                )  # fmt: skip
                journal = records.adopting(v) or {}
            elif Maps.parse(journal["to"]) != new:
                raise Refused("moving")
            try:
                done, _skipped = apply(root, journal["plan"], disk)
            except OSError as exc:
                raise Refused("disk", why=str(exc.strerror)) from exc
            moved += done
            left += [{**x, "path": f"{v.name}/{x['path']}"} for x in journal["left"]]
    return {"moved": moved, "left": left[:200], "more": max(0, len(left) - 200)}


def _folder_state(v: Volume, root: int, records: Records, disk: Disk) -> dict[str, Any]:
    closed = records.closed(v)
    if closed is not None:
        return closed
    uid, gid = disk.owner(os.fstat(root))
    attrs = {k: x.hex() for k, x in disk.xattrs(root).items() if k != CAPABILITY}
    return {"uid": uid, "gid": gid, "mode": stat.S_IMODE(os.fstat(root).st_mode), "xattrs": attrs}


def back(container: str, records: Records, disk: Disk) -> dict[str, Any]:
    """Every file as it was before `adopt`, and the volumes open again. Only before
    `done`."""
    if look(container, records, disk)["committed"]:
        raise Refused("moving")
    app, found, names = members(container)
    for name in found:
        new = _facts(name)
        if _facts(name + SET_ASIDE) is not None and new is not None and new["running"]:
            raise Refused("in_use", containers=name)
    for v in _volumes(app, names):
        with records.locked(v.name), _root(v.folder) as root:
            journal = records.adopting(v)
            if journal is not None:
                try:
                    apply(root, reverse(journal["plan"]), disk, settled=True)
                except OSError as exc:
                    raise Refused("disk", why=str(exc.strerror)) from exc
                records.end_adopt(v)
            _reopen(v, root, records, disk)
    return {"volumes": names}


def done(container: str, records: Records, disk: Disk) -> dict[str, Any]:
    """The point of no return: record the new range and open the volumes."""
    app, _found, names = members(container)
    for v in _volumes(app, names):
        with records.locked(v.name), _root(v.folder) as root:
            journal = records.adopting(v)
            if journal is not None:
                records.keep_closed(v, journal["folder"])
                records.keep(v, Maps.parse(journal["to"]))
                records.end_adopt(v)
            _reopen(v, root, records, disk)
    return {"volumes": names}


ACTIONS = {"adopt_look": look, "adopt": adopt, "adopt_back": back, "adopt_done": done}


def handle(request: dict[str, Any], records: Records, disk: Disk) -> dict[str, Any]:
    container = str(request.get("container", ""))
    if not re.fullmatch(CONTAINER, container):
        raise Refused("request")
    return ACTIONS[str(request["action"])](container, records, disk)
