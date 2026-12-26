"""Images OpsTend built from source: where they are, and getting one onto a host.

A built image is in no registry. It stays in the Podman storage of the host that built
it, and OpsTend keeps a copy on one more host. When an application with such an image
lands on another host (installed, moved, started elsewhere after a failure), the image
is carried there first: `podman save` on a host that has it, `podman load` on the new
one, over OpsTend's own mutual-TLS connection between nodes with a one-time ticket from
the leader - the way volumes travel. The receiver keeps it only if it has exactly the
ID that was asked for. Containers run that ID with `--pull=never`, so nothing else can
run in its place.

This is simpler than a registry of OpsTend's own: no service to run, certify, back up
and keep reachable; no new port; no credentials on every host. The price: a host that
has none of these images gets it from another host that runs OpsTend, not from a
registry that is always there.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from opstend.adapters.runner import CommandError, Runner
from opstend.agent_rules import BUILD_EMULATORS
from opstend.builder import forges
from opstend.builder import image as images
from opstend.builder.image import KIND, BuiltImage, Outcome, Request
from opstend.core.models import Host, NodeState, Platform
from opstend.core.store import Store
from opstend.forge import Repository
from opstend.i18n import said, tr
from opstend.workloads import pending
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import Resources as WorkloadResources
from opstend.workloads.models import Workload
from opstend.workloads.plan import candidates, reservations

if TYPE_CHECKING:
    from opstend.runtime import Runtime

FEATURE = "source-image-build"
FORGES_FEATURE = "source-image-build-public-forges"
PRIVATE_FEATURE = forges.FEATURE

log = logging.getLogger("opstend.builder.built")

Pull = Callable[[str, str, str, dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]
Build = Callable[[Runner, Request, str | None, str], Awaitable[Outcome]]
FetchFile = Callable[[str, str, str], Awaitable[str]]


def readiness(rt: Runtime, feature: str = FEATURE) -> str:
    if rt.demo:
        return ""
    old = sorted(
        node.name
        for node in rt.fleet().nodes()
        if node.state != NodeState.LEFT and feature not in node.features
    )
    if old:
        return tr(
            "Update OpsTend on these nodes before building from source: {names}.",
            names=", ".join(old),
        )
    return ""


def hold_back(rt: Runtime, command: dict[str, Any]) -> None:
    data = command.get("data")
    kind = command.get("kind")
    if (
        command.get("op") != "put"
        or kind not in ("adapter", pending.KIND)
        or not isinstance(data, dict)
    ):
        return
    if data.get("build") and (reason := readiness(rt)):
        raise RuntimeError(reason)
    if isinstance(data.get("build"), dict) and (repository := data["build"].get("repository")):
        found = Repository.parse(repository)
        if found.host != "github.com" and (reason := readiness(rt, FORGES_FEATURE)):
            raise RuntimeError(reason)
        if not found.known and (reason := readiness(rt, PRIVATE_FEATURE)):
            raise RuntimeError(reason)


def needs_build(adapter: Adapter) -> list[str]:
    """Services that are built from source and have no image yet."""
    return [
        s.name for s in adapter.services if (s.build_context or s.dockerfile) and not s.image_id
    ]


# What a host must have free to build on: at least one CPU, 2 GB memory and 20 GB disk.
# A build may use up to `image.CPUS` and `image.MEMORY_MB`.
NEEDS = WorkloadResources(cpus=1.0, memory_mb=2048, storage_gb=images.STORAGE_GB)


def _arch(host: Host) -> str:
    return next((t.split("=", 1)[1] for t in host.tags if t.startswith("arch=")), "amd64")


def build_host(
    preferred: str,
    hosts: list[Host],
    workloads: list[Workload],
    usable: Callable[[str], bool],
    *,
    native: bool = True,
) -> str | None:
    """Where an image for `preferred` is built: there if it has room, else on another
    Linux host of the same processor architecture that has; the image is carried over."""
    target = next((h for h in hosts if h.id == preferred), None)
    linux = [h for h in hosts if h.platform == Platform.LINUX]
    need = Workload(id="image-build", name="Image build", resources=NEEDS)
    arch = [_arch(target)] if target is not None and native else None
    ranked = candidates(need, linux, [], reservations(workloads), arch)
    by_id = {h.id: h for h in linux}

    def disk(host: Host) -> bool:
        used, size = host.usage.disk_gb, host.capacity.disk_gb
        return used is None or not size or size - used >= NEEDS.storage_gb

    fitting = [c.host_id for c in ranked if c.fits and usable(c.host_id) and disk(by_id[c.host_id])]
    if preferred in fitting:
        return preferred
    return fitting[0] if fitting else None


async def _can_emulate(runner: Runner, arch: str) -> bool:
    with suppress(CommandError, OSError):
        state = await runner.run(["cat", BUILD_EMULATORS[arch]], check=False, timeout=15)
        lines = state.stdout.splitlines()
        return (
            state.code == 0
            and bool(lines)
            and lines[0] == "enabled"
            and any(line.startswith("flags: ") and "F" in line[7:] for line in lines)
        )
    return False


def containerfile_path(context: str | None, dockerfile: str | None) -> str:
    """Where the Containerfile is in the repository; Compose names it within the context."""
    base = (context or ".").strip("/") or "."
    name = (dockerfile or "Dockerfile").strip("/")
    return name if base == "." else f"{base}/{name}"


class Images:
    def __init__(
        self,
        *,
        store: Store,
        write: Callable[[dict[str, Any]], Awaitable[Any]],
        runner: Callable[[str], Runner | None],
        node_of: Callable[[str], str | None],
        pull: Pull | None,
        fetch_file: FetchFile,
        build: Build = images.build,
        hosts: Callable[[], list[Host]] | None = None,
        readiness: Callable[[], str] = lambda: "",
        forge_readiness: Callable[[], str] = lambda: "",
        private_readiness: Callable[[], str] = lambda: "",
        forge_of: Callable[[str], forges.Source | None] = lambda repository: None,
    ) -> None:
        self.store = store
        self.write = write
        self.runner = runner
        self.node_of = node_of
        self.pull = pull
        self.fetch_file = fetch_file
        self._build = build
        self.hosts = hosts
        self.readiness = readiness
        self.forge_readiness = forge_readiness
        self.private_readiness = private_readiness
        self.forge_of = forge_of

    def get(self, image_id: str) -> BuiltImage | None:
        doc = self.store.get(KIND, image_id.removeprefix("sha256:"))
        return BuiltImage.model_validate(doc) if doc else None

    def list(self) -> list[BuiltImage]:
        return [BuiltImage.model_validate(d) for d in self.store.list(KIND)]

    async def save(self, record: BuiltImage) -> None:
        record.remember_texts("scan_error", "checks_error", "config_error", "containerfile_error")
        await self.write(
            {"op": "put", "kind": KIND, "id": record.id, "data": record.model_dump(mode="json")}
        )

    async def present(self, image_id: str, host_id: str) -> bool:
        runner = self.runner(host_id)
        if runner is None:
            return False
        found = await runner.run(
            ["podman", "image", "exists", image_id.removeprefix("sha256:")],
            check=False,
            timeout=60,
        )
        return found.code == 0

    # -- building ------------------------------------------------------------------------

    async def build(self, req: Request, host_id: str) -> Outcome:
        """Build `req` on `host_id`, or reuse the same build (same source, same allowed
        hosts or fewer) that is already on that host."""
        key = images.source_key(
            req.repository, req.commit, req.context, req.containerfile, req.target, req.architecture
        )
        for record in self.list():
            if (
                record.key() == key
                and set(record.allowed) <= set(req.hosts)
                and host_id in record.hosts
                and await self.present(record.image_id, host_id)
            ):
                return Outcome(ok=True, image=record, reached=record.reached)
        runner = self.runner(host_id)
        if runner is None:
            return Outcome(error=tr("No managed Linux host for this workload"))
        text: str | None = None
        if req.forge is None:  # a private or own forge is read on the host that builds
            try:
                text = await self.fetch_file(req.repository, req.commit, req.containerfile)
            except (OSError, ValueError) as exc:
                return Outcome(
                    error=tr(
                        "{path} could not be read from the repository: {error}",
                        path=req.containerfile,
                        error=said(exc, 200),
                    )
                )
        outcome = await self._build(runner, req, text, host_id)
        if outcome.ok and outcome.image is not None:
            await self.save(outcome.image)
            await self.keep_copy(outcome.image)
        return outcome

    async def build_adapter(
        self, adapter: Adapter, host_id: str, commit: str | None = None,
        version: str | None = None,
    ) -> dict[str, BuiltImage]:  # fmt: skip
        """Build every service of `adapter` that comes from source, at its commit or at
        `commit`, for `host_id`: there if it has room, else on another host from which
        the image is carried there. Raises BuildFailed with what went wrong."""
        if reason := self.readiness():
            raise RuntimeError(reason)
        if adapter.build is None:
            raise RuntimeError(tr("This adapter names no source to build from."))
        found = Repository.parse(adapter.build.repository)
        if found.host != "github.com" and (reason := self.forge_readiness()):
            raise RuntimeError(reason)
        forge = self.forge_of(adapter.build.repository)
        if forge is not None and (reason := self.private_readiness()):
            raise RuntimeError(reason)
        target = host_id
        architecture = ""
        if self.hosts is not None:
            workloads = [Workload.model_validate(d) for d in self.store.list("workload")]
            hosts = self.hosts()
            chosen = build_host(host_id, hosts, workloads, lambda h: self.runner(h) is not None)
            target_host = next((h for h in hosts if h.id == target), None)
            if chosen is None and target_host is not None and _arch(target_host) in BUILD_EMULATORS:
                supported = set()
                arch = _arch(target_host)
                for host in hosts:
                    if host.platform == Platform.LINUX and _arch(host) != arch:
                        if (runner := self.runner(host.id)) is not None and await _can_emulate(
                            runner, arch
                        ):
                            supported.add(host.id)
                chosen = build_host(target, hosts, workloads, supported.__contains__, native=False)
                if chosen is not None:
                    architecture = arch
            if chosen is None:
                raise images.BuildFailed(
                    tr(
                        "No host has room to build the image: it needs one free CPU, 2 GB memory and {storage} GB disk.",
                        storage=NEEDS.storage_gb,
                    ),
                    [],
                    "",
                )
            host_id = chosen
        commit = commit or adapter.build.commit
        version = version if commit != adapter.build.commit else adapter.build.version
        out: dict[str, BuiltImage] = {}
        for service in adapter.services:
            if not (service.build_context or service.dockerfile):
                continue
            name = images.image_name(adapter.id, service.name, commit, version)
            req = Request(
                build_id=uuid.uuid4().hex[:12],
                repository=adapter.build.repository,
                commit=commit,
                version=version,
                image=f"{name}-{architecture}" if architecture else name,
                context=(service.build_context or ".").strip("/") or ".",
                containerfile=containerfile_path(service.build_context, service.dockerfile),
                target=service.build_target,
                hosts=list(adapter.build.egress_hosts),
                architecture=architecture,
                forge=forge,
            )
            outcome = await self.build(req, host_id)
            if not outcome.ok or outcome.image is None:
                raise images.BuildFailed(
                    tr("{service}: {error}", service=service.name, error=outcome.error),
                    outcome.refused,
                    outcome.log,
                )
            out[service.name] = outcome.image
        if host_id != target:  # built elsewhere: carried to where it runs
            for record in out.values():
                await self.ensure(record.image_id, target)
        return out

    # -- getting an image onto a host ----------------------------------------------------------

    async def _record_host(self, record: BuiltImage, host_id: str) -> None:
        if host_id not in record.hosts:
            record.hosts = [*record.hosts, host_id]
            await self.save(record)

    async def copy(self, record: BuiltImage, host_id: str) -> None:
        """Carry the image to `host_id` from a host that has it."""
        target = self.node_of(host_id)
        if self.pull is None or target is None:
            raise RuntimeError(
                tr("This needs hosts that run OpsTend themselves (add them as hosts).")
            )
        for source_host in record.hosts:
            source = self.node_of(source_host)
            if source_host == host_id or source is None:
                continue
            if not await self.present(record.image_id, source_host):
                continue
            await self.pull(target, f"image:{record.id}", source, {}, {"image": record.image})
            if await self.present(record.image_id, host_id):
                await self._record_host(record, host_id)
                return
        raise RuntimeError(
            tr(
                "The image {image}, built from source, is on no host that can pass it on. "
                "Build it again: install a newer version, or remove the application and "
                "install it again.",
                image=record.image,
            )
        )

    async def ensure(self, image_id: str, host_id: str) -> None:
        record = self.get(image_id)
        if record is not None and record.architecture and self.hosts is not None:
            target = next((h for h in self.hosts() if h.id == host_id), None)
            if target is not None and _arch(target) != record.architecture:
                raise images.BuildError(tr("The image {image} is not for linux/{arch}.",
                                           image=record.image, arch=_arch(target)))  # fmt: skip
        if await self.present(image_id, host_id):
            if record is not None:
                await self._record_host(record, host_id)
            return
        if record is None:
            raise RuntimeError(
                tr("OpsTend knows no image {image}; it was not built here.", image=image_id)
            )
        await self.copy(record, host_id)

    async def ensure_workload(self, w: Workload, host_id: str) -> None:
        """Before `w` starts on `host_id`: every image it built from source is there."""
        for service in w.services:
            if service.image_id:
                await self.ensure(service.image_id, host_id)

    async def keep_copy(self, record: BuiltImage) -> None:
        """One more host that runs OpsTend gets a copy, so the image outlives its host."""
        for doc in self.store.list("node"):
            host_id = str(doc.get("host_id") or "")
            if not host_id or host_id in record.hosts or self.runner(host_id) is None:
                continue
            if doc.get("state") == "down":
                continue
            try:
                await self.copy(record, host_id)
            except Exception as exc:
                log.info("no second copy of %s on %s: %s", record.image, host_id, exc)
                continue
            return


__all__ = ["Images", "containerfile_path", "needs_build"]
