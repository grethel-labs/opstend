"""An image of your own for the public entry.

The official Caddy image named in OpsTend's adapter is only the default. Any image may
run the entry that keeps what OpsTend relies on (the slot contract in
`docs/reference/interfaces.md`):

* it is named by its digest, so that what was checked is what runs;
* it contains Caddy of the same major version as the default and runs the command it is
  given (`caddy version`, `caddy validate`, `caddy run`, `caddy reload`);
* Caddy in it accepts the configuration OpsTend writes;
* it runs sealed in exactly like the default: read-only root file system, the same
  capabilities, the admin socket at the path OpsTend uses.

Everything here is checked before anything changes; each refusal says what is wrong.
OpsTend offers no updates for such an image: a newer one is the owner's choice.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from opstend.adapters.runner import CommandError, Result, Runner
from opstend.entry import caddy
from opstend.i18n import tr
from opstend.workloads.models import Workload
from opstend.workloads.plan import service_args

# registry[:port]/path[:tag]@sha256:<64 hex digits>, taken apart piece by piece: each
# pattern looks at one piece and cannot be made slow by a long name.
DIGEST = re.compile(r"[0-9a-f]{64}")
REGISTRY = re.compile(r"[a-z0-9][a-z0-9.-]{0,252}(:[0-9]{1,5})?")
PART = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}")
TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
# Options of a service's container that make it a service, not what seals it in. They
# are left out of a check; each takes a value.
NOT_FOR_A_CHECK = ("--name", "--label", "--network", "--volume", "--secret", "--publish",
                   "--log-opt", "--env")  # fmt: skip


PATIENCE = 60  # seconds a check may run inside the image


class Refused(ValueError):
    """The image does not keep the contract; the text says what is wrong, for a person."""


def problem(reference: str) -> str | None:
    """Why this is not a name OpsTend takes for an image of your own, or None."""
    if "@sha256:" not in reference:
        return str(
            tr(
                "Name the image by its digest (name@sha256:…), so that what was checked "
                "is what runs. A tag alone can point to another image tomorrow."
            )
        )
    if not full_name(reference):
        return str(
            tr(
                "This is not a full image name. Give the registry, the name and the "
                "digest, for example registry.example.org/caddy@sha256:… with all 64 "
                "digits."
            )
        )
    return None


def full_name(reference: str) -> bool:
    """Registry, name and digest, each well formed; a tag before the digest is allowed."""
    if len(reference) > 400:
        return False
    name, _, digest = reference.partition("@sha256:")
    if not DIGEST.fullmatch(digest):
        return False
    registry, _, path = name.partition("/")
    last = path.rsplit("/", 1)[-1]
    if ":" in last:
        path, _, tag = path.rpartition(":")
        if not TAG.fullmatch(tag):
            return False
    parts = path.split("/")
    return bool(
        REGISTRY.fullmatch(registry)
        and ("." in registry or ":" in registry)
        and all(PART.fullmatch(part) and part[-1].isalnum() for part in parts)
    )


def version_of(output: str) -> tuple[int, int, int] | None:
    """The version `caddy version` prints first (`v2.11.9 h1:…`), or None."""
    words = output.split()
    found = VERSION.match(words[0]) if words else None
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def default(adapter: Any) -> str:
    """The image OpsTend runs the entry from unless another is chosen."""
    return str(adapter.services[0].image)


def default_version(adapter: Any) -> str:
    """Caddy's version in the default image, from its tag (`2.11.9-alpine`)."""
    tag = default(adapter).partition("@")[0].rsplit(":", 1)[-1]
    found = VERSION.match(tag)
    return ".".join(found.groups()) if found else ""


def own(entry: Workload, adapter: Any) -> bool:
    return bool(entry.services) and entry.services[0].image != default(adapter)


def sealed_argv(entry: Workload, image: str, command: list[str], stdin: bool = False) -> list[str]:
    """One command in a container of `image` that is sealed in exactly like the entry's
    own - the options are taken from the plan that deploys it -, without a network, and
    with empty folders where the entry has its volumes. It is removed afterwards.
    """
    service = entry.services[0]
    full = service_args(entry, service, "", [], False, publish=False)
    options = iter(full[2 : len(full) - len(service.command or []) - 1])
    keep: list[str] = []
    for option in options:
        if option in ("--detach", "--replace") or option.startswith("--restart"):
            continue
        if option in NOT_FOR_A_CHECK:
            next(options)
            continue
        keep.append(option)
    return [
        "podman", "run", "--rm", *(["-i"] if stdin else []), "--network", "none",
        # An image that ignores the command and starts something of its own is stopped.
        f"--timeout={PATIENCE}", *keep,
        *(f"--tmpfs={v.path}:rw,size=16m" for v in service.volumes),
        image, *command,
    ]  # fmt: skip


def for_check(config: dict[str, Any]) -> dict[str, Any]:
    """The configuration as it can be checked outside the entry's own container: the
    one file it names (the root certificate of your certificate authority) is a secret
    of the running entry and not there. The full configuration is checked again inside
    the running container before it is loaded.
    """
    out = copy.deepcopy(config)
    policies = out.get("apps", {}).get("tls", {}).get("automation", {}).get("policies", [])
    for policy in policies:
        for issuer in policy.get("issuers", []):
            issuer.pop("trusted_roots_pem_files", None)
    return out


def _reason(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("Error:") or '"level":"error"' in line:
            return line[:400]
    return (lines[-1] if lines else "no answer")[:400]


async def _sealed(runner: Runner, argv: list[str], stdin: bytes | None = None) -> Result:
    """Run one check. An image that does not come back in time counts as one that did
    not answer; Podman has stopped and removed its container by then."""
    try:
        return await runner.run(argv, input_data=stdin, check=False, timeout=PATIENCE + 120)
    except (TimeoutError, CommandError) as exc:
        return Result(argv, 124, "", str(exc) or "it did not finish")


async def check(
    runner: Runner, entry: Workload, image: str, config: dict[str, Any], adapter: Any
) -> str:
    """Whether `image` can run this entry: fetched on the entry's host, asked for its
    Caddy version and given the configuration OpsTend writes, each in a sealed container
    that is removed afterwards. Returns Caddy's version; raises `Refused` with what is
    wrong. Nothing of the running entry is touched.
    """
    if wrong := problem(image):
        raise Refused(wrong)
    try:
        pulled = await runner.run(["podman", "pull", "-q", image], check=False, timeout=900)
    except (TimeoutError, CommandError) as exc:
        pulled = Result(["podman", "pull"], 124, "", str(exc) or "it did not finish")
    if pulled.code != 0:
        raise Refused(
            tr(
                "The entry's host could not fetch this image: {reason}",
                reason=_reason(pulled.stderr or pulled.stdout),
            )
        )
    seen = await _sealed(runner, sealed_argv(entry, image, ["caddy", "version"]))
    version = version_of(seen.stdout) if seen.code == 0 else None
    if version is None:
        raise Refused(
            tr(
                "This image does not answer the command caddy version: {reason} It must "
                "contain Caddy, run the command it is given and start with a read-only "
                "file system.",
                reason=_reason(seen.stderr or seen.stdout).rstrip(".") + ".",
            )
        )
    wanted = default_version(adapter).split(".")[0]
    if str(version[0]) != wanted:
        raise Refused(
            tr(
                "This image contains Caddy {found}. OpsTend writes its configuration for "
                "Caddy {wanted}.",
                found=".".join(map(str, version)),
                wanted=wanted,
            )
        )
    checked = await _sealed(
        runner,
        sealed_argv(entry, image, ["caddy", "validate", "--config", "-"], stdin=True),
        caddy.text(for_check(config)).encode(),
    )
    if checked.code != 0:
        raise Refused(
            tr(
                "Caddy in this image refuses the configuration OpsTend writes: {reason}",
                reason=_reason(checked.stderr or checked.stdout),
            )
        )
    return ".".join(map(str, version))
