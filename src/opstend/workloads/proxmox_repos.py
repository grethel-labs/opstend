"""Proxmox VE without a subscription: switch APT to Proxmox's no-subscription repository.

A Proxmox VE installed from its ISO uses Proxmox's enterprise repositories, which refuse
APT (HTTP 401) without a subscription. Then `apt-get update` fails, and OpsTend cannot
install Podman for its system services (`hostprep.PackageFailure.PROXMOX_SUBSCRIPTION`).

OpsTend never switches by itself: `wanted` turns such a failure into a proposal that
waits for a person, with a preview. Its job runs the fixed root command
`opstend proxmox-repositories` through the agent, which takes only an operation and
touches nothing but APT's source files:

- `switch`: turns off every source of enterprise.proxmox.com (deb822 `Enabled: no`, a
  commented line in a one-line list) and adds the matching no-subscription sources in
  one file of its own. The files it changes are kept first in a directory only root can
  read, then APT refreshes its index; when that still fails, everything goes back.
- `undo`: the way back. The kept files return and the added file goes.

Symlinked source files are left alone. The new sources keep the suite and the key
(`Signed-By`) of the ones they replace, so APT still checks Proxmox's signatures.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from opstend.core.host_names import name_of
from opstend.core.jobs import Context, FunctionAction, Job, JobState, Step
from opstend.i18n import tr
from opstend.selfmanage.attempts import FIX_PREFIX
from opstend.workloads.prep_diagnostics import refused_by_proxmox

if TYPE_CHECKING:
    from opstend.runtime import Runtime

COMMAND = ["/opt/opstend/current/bin/opstend", "proxmox-repositories"]
ACTION = "host.proxmox_no_subscription"
KEY = FIX_PREFIX + "proxmox-repositories:{host}"
SOURCES = Path("/etc/apt/sources.list.d")
SAVED = Path("/var/backups/opstend/apt-sources")  # root only
ADDED = "opstend-proxmox-no-subscription.sources"
MANIFEST = "manifest.json"

ENTERPRISE = "https://enterprise.proxmox.com/"
DOWNLOAD = "http://download.proxmox.com/"  # as Proxmox documents it; APT checks signatures
# The enterprise component and its no-subscription twin.
COMPONENTS = {
    "pve-enterprise": "pve-no-subscription",
    "pbs-enterprise": "pbs-no-subscription",
    "pmg-enterprise": "pmg-no-subscription",
    "enterprise": "no-subscription",  # Ceph
}
_FIELD = re.compile(r"^([A-Za-z][A-Za-z0-9-]*):\s*(.*)$")


# -- pure: what changes in a file ------------------------------------------------------


def _fields(stanza: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in stanza.splitlines():
        if (found := _FIELD.match(line)) is not None:
            out[found.group(1).lower()] = found.group(2).strip()
    return out


def _twin(uri: str, suites: str, components: str, signed_by: str = "") -> dict[str, str]:
    stanza = {
        "Types": "deb",
        "URIs": DOWNLOAD + uri.removeprefix(ENTERPRISE).rstrip("/"),
        "Suites": suites,
        "Components": " ".join(COMPONENTS.get(c, c) for c in components.split()),
    }
    if signed_by:
        stanza["Signed-By"] = signed_by
    return stanza


def switch_sources(text: str) -> tuple[str, list[dict[str, str]]]:
    """A deb822 `.sources` file with its enterprise stanzas turned off, and their
    no-subscription twins. Stanzas already off, and every other one, stay as they are."""
    blocks = re.split(r"(\n[ \t]*\n)", text)
    added: list[dict[str, str]] = []
    for i in range(0, len(blocks), 2):
        fields = _fields(blocks[i])
        uris = fields.get("uris", "").split()
        if not any(u.startswith(ENTERPRISE) for u in uris):
            continue
        if fields.get("enabled", "yes").lower() == "no":
            continue
        for uri in uris:
            if uri.startswith(ENTERPRISE):
                added.append(_twin(uri, fields.get("suites", ""), fields.get("components", ""),
                                   fields.get("signed-by", "")))  # fmt: skip
        lines = [ln for ln in blocks[i].splitlines() if not ln.lower().startswith("enabled:")]
        blocks[i] = "\n".join([*lines, "Enabled: no"])
    out = "".join(blocks)
    if added and text.endswith("\n") and not out.endswith("\n"):
        out += "\n"
    return out, added


def switch_list(text: str) -> tuple[str, list[dict[str, str]]]:
    """A one-line `.list` file with its enterprise lines commented out, and their twins."""
    lines, added = [], []
    for line in text.splitlines(keepends=True):
        words = line.split()
        if words[:1] == ["deb"] and len(words) >= 4 and words[1].startswith(ENTERPRISE):
            added.append(_twin(words[1], words[2], " ".join(words[3:])))
            line = "# " + line
        lines.append(line)
    return "".join(lines), added


def render(stanzas: Iterable[dict[str, str]]) -> str:
    seen: list[dict[str, str]] = []
    for stanza in stanzas:
        if stanza not in seen:
            seen.append(stanza)
    head = "# Written by OpsTend (opstend proxmox-repositories); its way back removes it.\n"
    return head + "\n".join("".join(f"{k}: {v}\n" for k, v in s.items()) for s in seen)


# -- on the host, as root --------------------------------------------------------------


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _write(path: Path, text: str, mode: int) -> None:
    """Replace `path` at once with `text`; `mode` is the host's own for APT's files."""
    temp = path.with_name(f".{path.name}.opstend")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    os.chmod(temp, mode)
    os.replace(temp, path)


def switch(
    root: Path = SOURCES, saved: Path = SAVED, refresh: Callable[[], None] | None = None
) -> dict[str, Any]:
    """Turn the enterprise sources off and add the no-subscription ones; see the module."""
    saved.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(saved, 0o700)
    manifest_path = saved / MANIFEST
    manifest: dict[str, Any] = (
        json.loads(manifest_path.read_text())
        if manifest_path.exists()
        else {"changed": [], "modes": {}, "added_existed": (root / ADDED).exists()}
    )
    changed, stanzas = [], []
    for path in sorted(root.iterdir()):
        if path.name == ADDED or path.is_symlink() or not path.is_file():
            continue
        if path.suffix == ".sources":
            convert = switch_sources
        elif path.suffix == ".list":
            convert = switch_list
        else:
            continue
        text = path.read_text()
        new, add = convert(text)
        if not add:
            continue
        mode = _mode(path)  # APT reads the sources as this host has them
        if path.name not in manifest["changed"]:
            _write(saved / path.name, text, 0o600)
            manifest["changed"].append(path.name)
            manifest["modes"][path.name] = mode
        _write(manifest_path, json.dumps(manifest), 0o600)
        _write(path, new, mode)
        changed.append(path.name)
        stanzas += add
    if stanzas:
        # Reads like the first file it stands in for.
        first = manifest["changed"][0]
        _write(root / ADDED, render(stanzas), manifest["modes"].get(first, _mode(root / first)))
    if refresh is not None and changed:
        try:
            refresh()
        except Exception:
            undo(root, saved)
            raise
    return {"changed": changed, "added": ADDED if stanzas else ""}


def undo(root: Path = SOURCES, saved: Path = SAVED) -> dict[str, Any]:
    """The way back of `switch`: the kept files return, the added one goes."""
    manifest_path = saved / MANIFEST
    if not manifest_path.exists():
        return {"restored": []}
    manifest = json.loads(manifest_path.read_text())
    restored = []
    for name in manifest["changed"]:
        kept, target = saved / Path(name).name, root / Path(name).name
        if kept.is_file() and not target.is_symlink():
            mode = manifest.get("modes", {}).get(target.name)
            _write(target, kept.read_text(), _mode(target) if mode is None else mode)
            kept.unlink()
            restored.append(target.name)
    if not manifest.get("added_existed") and (root / ADDED).is_file():
        (root / ADDED).unlink()
    manifest_path.unlink()
    return {"restored": restored}


def _apt_update() -> None:
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C"}
    done = subprocess.run(
        ["apt-get", "-o", "DPkg::Lock::Timeout=600", "update", "-q"],  # noqa: S607
        env=env, capture_output=True, timeout=900, check=False,
    )  # fmt: skip
    if done.returncode:
        # Only whether it failed: APT's output can carry repository credentials.
        refused = b"401" in done.stderr or b"403" in done.stderr
        raise RuntimeError(
            "APT still cannot refresh its package index"
            + (" (a repository refused access)" if refused else "")
        )


def cli() -> int:
    """`opstend proxmox-repositories`: {"op": "switch" | "undo"} on stdin (root)."""
    try:
        if os.geteuid() != 0:
            raise PermissionError("this command runs through the root agent")
        ask = json.loads(sys.stdin.buffer.read(4096))
        if not isinstance(ask, dict) or set(ask) != {"op"} or ask["op"] not in ("switch", "undo"):
            raise ValueError('expected {"op": "switch"} or {"op": "undo"}')
        if ask["op"] == "switch":
            print(json.dumps(switch(refresh=_apt_update)))
        else:
            print(json.dumps(undo()))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


# -- the proposal and its job ----------------------------------------------------------


def wanted(jobs: list[Job], hosts: dict[str, str]) -> list[dict[str, Any]]:
    """A proposal per host whose Proxmox enterprise repository refused a setup job, until
    the switch ran or a person declined it after that failure. `hosts`: id -> name."""
    refused: dict[str, datetime] = {}
    for job in jobs:
        if job.state in (JobState.FAILED, JobState.ROLLED_BACK):
            host = refused_by_proxmox(job)
            if host in hosts:
                refused[host] = max(refused.get(host, job.updated_at), job.updated_at)
    out = []
    for host, at in sorted(refused.items()):
        key = KEY.format(host=host)
        settled = any(
            j.idempotency_key == key
            and j.state in (JobState.SUCCEEDED, JobState.REJECTED)
            and j.updated_at >= at
            for j in jobs
        )
        if settled:
            continue
        out.append({
            "target": host,
            "title": tr("Use Proxmox's no-subscription repository on {host}", host=hosts[host]),
            "reason": tr(
                "Proxmox's enterprise repository refused APT on {host}: it needs a "
                "subscription. Without a working package index OpsTend cannot install "
                "Podman for its system services. Proxmox's no-subscription repository has "
                "the same packages, tested for a shorter time; Proxmox recommends it for "
                "testing and for use without a subscription. The way back restores the "
                "previous sources",
                host=hosts[host],
            ),
            "steps": [Step(action=ACTION, params={"host": host})],
            "key": key,
            "ask": True,  # never silently
        })  # fmt: skip
    return out


def register(rt: Runtime) -> None:
    """The job step that runs the switch on the host, with its way back."""

    def describe(p: dict[str, Any]) -> str:
        name = name_of(rt.store, p["host"])
        return tr(
            "On {host}: turn off Proxmox's enterprise repositories and use Proxmox's "
            "no-subscription repositories (download.proxmox.com) instead; the previous "
            "source files are kept, then APT refreshes its package index",
            host=name,
        )

    async def call(p: dict[str, Any], op: str) -> dict[str, Any]:
        runner = rt.host_runner(p["host"])
        if runner is None:
            raise RuntimeError(tr("OpsTend's agent does not answer there"))
        done = await runner.run(COMMAND, check=False, timeout=960,
                                input_data=json.dumps({"op": op}).encode())  # fmt: skip
        if done.code:
            raise RuntimeError(done.stderr.strip()[:300] or f"{COMMAND[-1]}: {done.code}")
        answer: dict[str, Any] = json.loads(done.stdout)
        return answer

    async def run(p: dict[str, Any], ctx: Context) -> dict[str, Any]:
        return await call(p, "switch")

    async def back(p: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        await call(p, "undo")

    rt.registry.register(
        FunctionAction(
            ACTION,
            "system",
            describe=describe,
            execute=run,
            undo=back,
            facts=lambda p, store: (store.get("host", p["host"]) or {}).get("address"),
        )
    )
