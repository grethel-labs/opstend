"""Build an image from a project's source, sealed in like an application.

For software that publishes no image, OpsTend builds it from the repository's
Containerfile (or Dockerfile) at one exact commit, on one of the fleet's hosts:

1. The host fetches the source of that commit from GitHub (`opstend build-source`, as
   root, into a folder of its own) and records the archive's SHA-256.
2. The base images the Containerfile names are pulled first, from public registries
   only, and recorded with their digests. The build itself pulls nothing.
3. The build runs in a network of its own that has no route out: an outbound proxy with
   an allowlist is its only way to the internet, exactly as for an application with
   `egress: allowlist`. It cannot reach the host, the local network or other
   applications. The steps of the build run in a user namespace of their own, without
   capabilities beyond those of every container, with a memory, CPU and time limit.
   No secrets: the only build arguments are the proxy's address.
4. The proxy's log says which hosts the build reached and which it was refused. A
   person approves that list, like the network access of an adapter.
5. The image (OCI format, with the standard labels of its source) is named by its ID,
   the digest of its configuration. Containers run exactly that ID. Trivy lists its
   contents (an SBOM). The advisories service checks them, as for other images.
6. Whatever happened, the network, the proxy and the source are removed.

How the image reaches other hosts: see `opstend.builder.built`.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from pydantic import Field

from opstend.adapters.runner import Result, Runner
from opstend.agent_rules import BUILD_CAPS, BUILD_EMULATORS, BUILD_IDS, BUILD_ROOT
from opstend.builder import forges
from opstend.core import journal
from opstend.core.models import Localized, utcnow
from opstend.forge import Repository
from opstend.i18n import joined, said, tr, trn
from opstend.memory_guard import throwaway
from opstend.security import advisories, imagechecks, images, isolated
from opstend.workloads import manager, pulling
from opstend.workloads.models import Egress, Environment, NetworkPolicy, Workload
from opstend.workloads.plan import OPSTEND, Command, podman_plan
from opstend.workloads.registry import Registry, RegistryError, image_parts, public_name

log = logging.getLogger("opstend.builder.image")

KIND = "built_image"
BUILT = "localhost/opstend-built/"
# The IDs the steps of a build run as are their own range (BUILD_IDS), apart from those
# of applications (`--userns=auto` hands out 2147483647 and above) and of the host's users.
BUILD_CAPABILITIES = tuple(sorted(BUILD_CAPS))
PROXY_PORT = 3128
PROXY_ARGS = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
NO_PROXY = "localhost,127.0.0.1"
TIMEOUT = 3600.0  # seconds a build may take
MEMORY_MB = 4096
CPUS = 2.0
STORAGE_GB = 20  # free space a host needs to build on
LOG_CHARS = 6000
MAX_BASES = 12
COMMIT = re.compile(r"[0-9a-f]{40}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
NETNS = re.compile(r"/run/netns/netns-[0-9a-f-]{8,64}")
HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
RELATIVE = re.compile(r"[\w.@+-]+(/[\w.@+-]+)*")
STAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

# Hosts a build usually needs, by the tools its Containerfile runs. A proposal only: a
# person approves the list, and the proxy's log shows what was really needed.
PACKAGE_HOSTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (r"\bapk\s", ("dl-cdn.alpinelinux.org",)),
    (
        r"\bapt(-get)?\s",
        (
            "deb.debian.org",
            "security.debian.org",
            "archive.ubuntu.com",
            "security.ubuntu.com",
            "ports.ubuntu.com",
        ),
    ),
    (r"\b(dnf|microdnf|yum)\s", ("mirrors.fedoraproject.org", "dl.fedoraproject.org")),
    (r"\b(pip3?|uv|poetry|pipenv)\s", ("pypi.org", "files.pythonhosted.org")),
    (r"\b(npm|npx|yarn|pnpm|corepack)\s", ("registry.npmjs.org", "registry.yarnpkg.com")),
    (r"\bgo\s+(build|mod|install|get|generate)\b", ("proxy.golang.org", "sum.golang.org")),
    (r"\bcargo\s", ("index.crates.io", "static.crates.io", "crates.io")),
    (r"\b(gem|bundle)\s", ("rubygems.org", "index.rubygems.org")),
    (r"\bcomposer\s", ("repo.packagist.org", "api.github.com", "codeload.github.com")),
    (r"\b(mvn|gradle|gradlew)\b", ("repo.maven.apache.org", "repo1.maven.org")),
    (r"\bgit\s+clone\b", ("github.com", "codeload.github.com")),
)


class BuildError(RuntimeError):
    """The build could not run or failed; the text is for people."""


class BuildFailed(BuildError):
    """A build that ran and failed: what its proxy refused, and its last lines."""

    def __init__(self, message: str, refused: list[str], log: str) -> None:
        super().__init__(message)
        self.refused = refused
        self.log = log


# -- what the Containerfile needs ------------------------------------------------------


def _lines(text: str) -> list[str]:
    """Instructions of a Containerfile, with continued lines joined and comments dropped."""
    out: list[str] = []
    current = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not current and (not line or line.startswith("#")):
            continue
        if line.startswith("#"):
            continue
        if line.endswith("\\"):
            current += line[:-1] + " "
            continue
        out.append((current + line).strip())
        current = ""
    if current.strip():
        out.append(current.strip())
    return out


VARIABLE = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}|\$(\w+)")


def _expand(value: str, args: dict[str, str]) -> str:
    """Fill in `$NAME`, `${NAME}` and `${NAME:-default}` from the ARGs before FROM."""

    def one(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(3)
        if args.get(name):
            return args[name]
        if match.group(2) is not None:
            return match.group(2)
        raise BuildError(
            tr("The Containerfile names a base image through {arg} without a value.", arg=name)
        )

    return VARIABLE.sub(one, value)


def public_image(ref: str) -> str:
    """The full reference of an image from a public registry, or BuildError."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,254}", ref):
        raise BuildError(tr("{image} is not an image name.", image=ref[:80]))
    registry, repository, suffix = image_parts(ref)
    if not public_name(registry):
        raise BuildError(tr("{image} does not come from a public registry.", image=ref[:80]))
    return f"{registry}/{repository}{suffix or ':latest'}"


def _base_references(containerfile: str, target: str | None = None) -> dict[str, str]:
    """The images a build starts from: `FROM` and `COPY --from` that name no stage."""
    args: dict[str, str] = {}
    stages: set[str] = set()
    found: dict[str, str] = {}
    seen_from = False
    for line in _lines(containerfile):
        word, _, rest = line.partition(" ")
        word = word.upper()
        if word == "ARG" and not seen_from:
            for item in rest.split():
                name, _, default = item.partition("=")
                args[name] = default.strip("\"'")
        elif word == "FROM":
            seen_from = True
            parts = [p for p in rest.split() if not p.startswith("--")]
            if not parts:
                raise BuildError(tr("The Containerfile has a FROM without an image."))
            name = _expand(parts[0], args)
            if len(parts) >= 3 and parts[1].lower() == "as":
                stages.add(parts[2].lower())
            if name.lower() == "scratch" or name.lower() in stages:
                continue
            found[name] = public_image(name)
        elif word in ("COPY", "ADD") or (word == "RUN" and "--mount" in rest):
            for match in re.finditer(r"--from=(\S+)", rest):
                name = _expand(match.group(1).strip("\"'"), args)
                if name.lower() in stages or name.isdigit():
                    continue
                found[name] = public_image(name)
    if not found and not seen_from:
        raise BuildError(tr("The Containerfile has no FROM."))
    if target is not None and target.lower() not in stages:
        raise BuildError(tr("The Containerfile has no stage {target}.", target=target))
    if len(found) > MAX_BASES:
        raise BuildError(tr("The Containerfile names too many images."))
    return found


def built_stages(containerfile: str, target: str | None = None) -> str:
    """The Containerfile with every line of a stage that `--target` (or, without one, the
    last stage) does not build left empty, so that the lines keep their numbers. What
    cannot be told apart for sure (heredocs, another escape character, an unknown stage
    name) stays as a whole: a check then reads more, never less."""
    lines = containerfile.splitlines()
    if "<<" in containerfile or re.search(r"(?im)^\s*#\s*escape\s*=", containerfile):
        return containerfile
    args: dict[str, str] = {}
    stages: list[tuple[int, str, list[str]]] = []  # first line, name, what it builds on
    at = 0
    while at < len(lines):
        first, line = at, lines[at].strip()
        at += 1
        if not line or line.startswith("#"):
            continue
        while line.endswith("\\") and at < len(lines):
            more = lines[at].strip()
            at += 1
            if not more.startswith("#"):
                line = line[:-1] + " " + more
        word, _, rest = line.partition(" ")
        word = word.upper()
        if word == "ARG" and not stages:
            for item in rest.split():
                name, _, default = item.partition("=")
                args[name] = default.strip("\"'")
        elif word == "FROM":
            parts = [p for p in rest.split() if not p.startswith("--")]
            try:
                base = _expand(parts[0], args).lower() if parts else ""
            except BuildError:
                return containerfile
            name = parts[2].lower() if len(parts) >= 3 and parts[1].lower() == "as" else ""
            stages.append((first, name, [base]))
        elif stages and word in ("COPY", "ADD", "RUN"):
            for used in re.findall(r"(?:--from=|[=,]from=)([^\s,]+)", rest):
                stages[-1][2].append(used.strip("\"'").lower())
    names = [name for _, name, _ in stages]
    if target is not None and target.lower() not in names:
        return containerfile
    if not stages:
        return containerfile
    wanted = [len(stages) - 1 if target is None else names.index(target.lower())]
    for index in wanted:  # grows while it is walked
        for used in stages[index][2]:
            found = (
                int(used) if used.isdigit() else names.index(used) if used in names[:index] else -1
            )
            if 0 <= found < index and found not in wanted:
                wanted.append(found)
    ends = [first for first, _, _ in stages[1:]] + [len(lines)]
    out = list(lines)
    for index, ((first, _, _), end) in enumerate(zip(stages, ends, strict=True)):
        if index not in wanted:
            out[first:end] = [""] * (end - first)
    return "\n".join(out) + ("\n" if containerfile.endswith("\n") else "")


def base_images(containerfile: str, target: str | None = None) -> list[str]:
    return list(dict.fromkeys(_base_references(containerfile, target).values()))


def proposed_hosts(containerfile: str) -> list[str]:
    """Hosts a build of this Containerfile will probably need, by the tools it runs."""
    runs = " ".join(
        line.partition(" ")[2] for line in _lines(containerfile) if line.upper().startswith("RUN")
    )
    out: list[str] = []
    for pattern, hosts in PACKAGE_HOSTS:
        if re.search(pattern, runs + " "):
            out += [h for h in hosts if h not in out]
    return out


def proxy_log(text: str) -> tuple[list[str], list[str]]:
    """(reached, refused) hosts in the outbound proxy's access log (Squid's format)."""
    reached: list[str] = []
    refused: list[str] = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 7 or "/" not in fields[3]:
            continue
        action, method, url = fields[3], fields[5], fields[6]
        if method == "CONNECT":
            host = url.rsplit(":", 1)[0]
        else:
            try:
                host = urlsplit(url).hostname or ""
            except ValueError:
                continue
        host = host.lower().strip("[]")
        if not HOST.fullmatch(host) or re.fullmatch(r"[\d.]+", host):
            continue  # an address is never allowed by name; nothing to ask for
        into = refused if "DENIED" in action else reached
        if host not in into:
            into.append(host)
    return reached, [h for h in refused if h not in reached]


# -- the commands ------------------------------------------------------------------------


FetchSource = Callable[[Runner, str, str, forges.Source], Awaitable[Result]]


@dataclass
class Request:
    """One image to build."""

    build_id: str  # names the folder, network and proxy of this build
    repository: str  # canonical URL of the source repository
    commit: str
    image: str  # the name it gets, under BUILT
    context: str = "."
    containerfile: str = "Dockerfile"
    target: str | None = None
    hosts: list[str] = field(default_factory=list)
    version: str | None = None
    memory_mb: int = MEMORY_MB
    cpus: float = CPUS
    architecture: str = ""  # optional cross-build target, otherwise native
    # The forge of this repository when it is one of your own or needs a token. The token
    # itself is never part of a request: the host that fetches reads it itself.
    forge: forges.Source | None = None


def check_request(req: Request) -> None:
    if req.architecture and req.architecture not in BUILD_EMULATORS:
        raise BuildError(
            tr("This processor architecture cannot be used for a cross-platform build.")
        )
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", req.build_id):
        raise BuildError(tr("Invalid build id."))
    try:
        Repository.parse(req.repository, req.forge.kind if req.forge else "")
    except ValueError as exc:
        raise BuildError(
            tr("Use a public GitHub, GitLab.com, or Codeberg repository URL.")
        ) from exc
    if not COMMIT.fullmatch(req.commit):
        raise BuildError(tr("A build needs the exact commit."))
    if not re.fullmatch(
        re.escape(BUILT) + r"[a-z0-9][a-z0-9-]{0,80}:[a-z0-9][a-z0-9_.-]{0,127}", req.image
    ):
        raise BuildError(tr("{image} is not an image name.", image=req.image[:80]))
    for path in (req.context, req.containerfile):
        if path != "." and (not RELATIVE.fullmatch(path) or ".." in path.split("/")):
            raise BuildError(tr("{path} is not a path inside the repository.", path=path[:80]))
    if req.target is not None and not STAGE.fullmatch(req.target):
        raise BuildError(tr("The Containerfile has no stage {target}.", target=req.target[:64]))
    bad = [h for h in req.hosts if not HOST.fullmatch(h.removeprefix("*."))]
    if bad:
        raise BuildError(tr("{hosts} are not host names.", hosts=", ".join(bad)[:200]))


def image_name(adapter_id: str, service: str, commit: str, version: str | None) -> str:
    """`localhost/opstend-built/<adapter>-<service>:<version>-<commit>`."""
    tag = re.sub(r"[^a-z0-9_.-]+", "-", (version or "").lower()).strip("-.")[:60]
    short = commit[:12]
    return f"{BUILT}{adapter_id}-{service}:{f'{tag}-{short}' if tag else short}"


def folder(build_id: str) -> str:
    return f"{BUILD_ROOT}/{build_id}"


def sandbox(req: Request) -> Workload:
    """The network the build runs in: no route out, only its proxy and allowlist."""
    egress = Egress.ALLOWLIST if req.hosts else Egress.NONE
    return Workload(
        id=f"build-{req.build_id}",
        name=f"Build {req.image}",
        environment=Environment.SANDBOX,
        network=NetworkPolicy(egress=egress, egress_hosts=list(req.hosts)),
    )


def anchor(w: Workload) -> list[str]:
    """A container that only holds the build's network open: the steps of the build join
    its network namespace, which has no other way out than the proxy."""
    return [
        "podman", "run", "--detach", "--replace", "--name", f"{w.id}-anchor",
        "--label", f"opstend.workload={w.id}", "--network", w.network_name,
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--userns=auto",
        "--memory=32m", "--pids-limit=16", "--read-only", manager.PROBE_IMAGE, "sleep", "7200",
    ]  # fmt: skip


def build_command(
    req: Request, netns: str, proxy: str | None, bases: dict[str, str] | None = None
) -> list[str]:
    """`podman build` sealed in: see the module's description."""
    root = f"{folder(req.build_id)}/src"
    context = root if req.context == "." else f"{root}/{req.context}"
    first, size = BUILD_IDS
    argv = [
        "podman", "build", "--pull=never", f"--network=ns:{netns}", "--http-proxy=false",
        "--cap-drop=ALL", "--cap-add=" + ",".join(BUILD_CAPABILITIES),
        "--security-opt=no-new-privileges",
        f"--userns-uid-map=0:{first}:{size}", f"--userns-gid-map=0:{first}:{size}",
        f"--memory={req.memory_mb}m", "--cpu-period=100000",
        f"--cpu-quota={int(req.cpus * 100000)}", "--layers=false", "--rm", "--force-rm",
        "--format=oci", "--no-hosts",
    ]  # fmt: skip
    if req.architecture:
        argv.append(f"--platform=linux/{req.architecture}")
        argv.extend(
            f"--build-context={name}=container-image://{ident}"
            for name, ident in (bases or {}).items()
        )
    if proxy:
        argv += [f"--build-arg={name}=http://{proxy}:{PROXY_PORT}" for name in PROXY_ARGS]
        argv += [f"--build-arg=NO_PROXY={NO_PROXY}", f"--build-arg=no_proxy={NO_PROXY}"]
    labels = {
        "org.opencontainers.image.source": req.repository,
        "org.opencontainers.image.revision": req.commit,
        "org.opencontainers.image.version": req.version or req.commit[:12],
        "opstend.build": req.build_id,
    }
    argv += [f"--label={k}={v}" for k, v in labels.items()]
    argv += [f"--tag={req.image}", f"--file={root}/{req.containerfile}"]
    if req.target:
        argv.append(f"--target={req.target}")
    argv.append(context)
    return argv


def source_request(action: str, req: Request) -> str:
    body: dict[str, Any] = {"action": action, "build": req.build_id}
    if action == "fetch":
        source = Repository.parse(req.repository, req.forge.kind if req.forge else "")
        if source.host == "github.com" and not (req.forge and req.forge.secret):
            owner, repo = source.path.split("/")
            body |= {"owner": owner, "repo": repo, "commit": req.commit}
        else:
            body |= {"repository": source.url, "commit": req.commit, "kind": source.kind}
            if req.forge and req.forge.ca_pem:
                body["ca"] = req.forge.ca_pem
    return json.dumps(body)


# -- the result ----------------------------------------------------------------------------


class BuiltImage(Localized):
    """An image OpsTend built. The id is the image ID without `sha256:`."""

    id: str
    image: str  # its name, under BUILT
    image_id: str  # sha256:…
    repository: str
    commit: str
    version: str | None = None
    context: str = "."
    containerfile: str = "Dockerfile"
    target: str | None = None
    architecture: str = ""
    source_sha256: str = ""  # of the archive the source came in
    base_images: dict[str, str] = Field(default_factory=dict)  # reference -> digest
    hosts: list[str] = Field(default_factory=list)  # where it is now
    built_on: str = ""
    allowed: list[str] = Field(default_factory=list)
    reached: list[str] = Field(default_factory=list)
    components: int | None = None  # in its SBOM
    # What is embedded in the image (sanitized: rule, place and severity, never a value),
    # and why that could not be checked. `secrets` is None until a check completed.
    secrets: list[dict[str, str]] | None = None
    checks_error: str = ""
    # The image's own settings that a check dislikes, each with what the deployment does
    # about it (`deployment`: overridden | limited | empty), and the same for the exact
    # Containerfile before it was built. None: not checked (`config_error` says why).
    config: list[dict[str, str]] | None = None
    config_error: str = ""
    containerfile_checks: list[dict[str, str]] | None = None
    containerfile_error: str = ""
    # The license report, when a person asked for one (security.licenses): bound to this
    # image's ID, with its scope and whether the scan finished.
    licenses: dict[str, Any] | None = None
    vulnerabilities: dict[str, int] = Field(default_factory=dict)  # by severity
    scan_error: str = ""
    built_at: datetime = Field(default_factory=utcnow)

    def key(self) -> str:
        return source_key(
            self.repository,
            self.commit,
            self.context,
            self.containerfile,
            self.target,
            self.architecture,
        )


def source_key(
    repository: str,
    commit: str,
    context: str,
    containerfile: str,
    target: str | None,
    architecture: str = "",
) -> str:
    """What makes two builds the same build."""
    fields = [repository, commit, context, containerfile, target or ""]
    if architecture:
        fields.append(architecture)
    text = "\n".join(fields)
    return hashlib.sha256(text.encode()).hexdigest()[:24]


@dataclass
class Outcome:
    ok: bool = False
    image: BuiltImage | None = None
    error: str = ""
    log: str = ""
    reached: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)


def _tail(text: str) -> str:
    return _ANSI.sub("", text).strip()[-LOG_CHARS:]


async def _inspect(runner: Runner, argv: list[str]) -> str:
    result = await runner.run(argv, check=False, timeout=60)
    return result.stdout.strip() if result.code == 0 else ""


async def _proxy_address(runner: Runner, w: Workload) -> str:
    text = await _inspect(
        runner,
        ["podman", "inspect", "--format", "{{json .NetworkSettings.Networks}}", f"{w.id}-egress"],
    )
    try:
        address = str(json.loads(text or "{}").get(w.network_name, {}).get("IPAddress", ""))
    except (ValueError, AttributeError):
        address = ""
    if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", address):
        raise BuildError(tr("The build's outbound proxy did not start."))
    return address


async def _pull_bases(runner: Runner, bases: list[str]) -> dict[str, str]:
    digests: dict[str, str] = {}
    for ref in bases:
        argv = ["podman", "pull", "--quiet", ref]
        pulled = await pulling.retried(
            ref, argv, functools.partial(runner.run, argv, check=False, timeout=900)
        )
        if pulled.code != 0:
            raise BuildError(
                tr(
                    "The base image {image} could not be downloaded: {error}",
                    image=ref,
                    error=(pulled.stderr.strip().splitlines() or ["?"])[-1][:200],
                )
            )
        digest = await _inspect(
            runner, ["podman", "image", "inspect", "--format", "{{.Digest}}", ref]
        )
        digests[ref] = digest if IMAGE_ID.fullmatch(digest) else ""
    return digests


async def _cross_bases(
    runner: Runner, bases: dict[str, str], architecture: str
) -> tuple[dict[str, str], dict[str, str]]:
    """Keep foreign images under digest references and bind the build to their IDs."""
    registry = Registry()
    digests: dict[str, str] = {}
    ids: dict[str, str] = {}
    for ref in dict.fromkeys(bases.values()):
        try:
            digest = await registry.platform_digest(ref, architecture)
        except RegistryError as exc:
            raise BuildError(tr(
                "The base image {image} could not be downloaded: {error}",
                image=ref, error=said(exc, 200),
            )) from exc  # fmt: skip
        server, repo, _ = image_parts(ref)
        argv = [
            "podman", "pull", "--quiet", f"--platform=linux/{architecture}",
            f"{server}/{repo}@{digest}",
        ]  # fmt: skip
        pulled = await pulling.retried(
            ref, argv, functools.partial(runner.run, argv, check=False, timeout=900)
        )
        ident = pulled.stdout.strip().removeprefix("sha256:")
        if pulled.code != 0 or not IMAGE_ID.fullmatch(f"sha256:{ident}"):
            raise BuildError(tr(
                "The base image {image} could not be downloaded: {error}",
                image=ref, error=(pulled.stderr.strip().splitlines() or ["?"])[-1][:200],
            ))  # fmt: skip
        actual = await _inspect(
            runner, ["podman", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", ident]
        )
        if actual != f"linux/{architecture}":
            raise BuildError(
                tr("The image {image} is not for linux/{arch}.", image=ref, arch=architecture)
            )
        digests[ref], ids[ref] = digest, ident
    return digests, {name: ids[ref] for name, ref in bases.items()}


async def check(runner: Runner, record: BuiltImage, ref: str) -> None:
    """Look for secrets in the image's files and configuration, before anyone approves
    the image for production. Needs no vulnerability data."""
    done = await images.scan_image([runner], ref, imagechecks.CHECKS)
    if done.report is None:
        record.secrets, record.checks_error = None, done.reason
        record.config, record.config_error = None, done.reason
        return
    checks = imagechecks.from_report(done.report)
    imagechecks.remember(checks)
    record.secrets, record.checks_error = checks.secrets, ""
    if checks.history:
        record.config = [imagechecks.describe(i) for i in checks.config]
        record.config_error = ""
    else:
        record.config = None
        record.config_error = tr("the image carries no build history to read its settings from")


async def check_containerfile(
    runner: Runner, text: str, target: str | None = None
) -> tuple[list[dict[str, str]] | None, str]:
    """The exact Containerfile of the build, checked before anything is built from it: the
    stages that `target` builds (see `built_stages`)."""
    data = built_stages(text, target).encode()
    if len(data) > imagechecks.MAX_CONTAINERFILE:
        return None, tr("the Containerfile is too large to check")
    done = await isolated.scan_files(
        runner, images.TRIVY, {"Containerfile": data}, imagechecks.CONTAINERFILE, "Containerfile"
    )
    if done.report is None:
        return None, done.reason
    return list(done.report.get("config") or []), ""


async def scan(runner: Runner, record: BuiltImage, service: advisories.Client | None) -> None:
    """List the image's contents and check them with the fleet's advisories service."""
    ref = images.built_ref(record.image_id)
    await check(runner, record, ref)
    doc, reason = await images.image_bom(runner, ref)
    if doc is None:
        record.scan_error = tr("Not scanned: {reason}", reason=reason)
        return
    record.components = len(doc.get("components") or [])
    if service is None:
        record.scan_error = tr("No vulnerability data service is set up.")
        return
    try:
        report = await service.report_bom(doc)
    except advisories.Unavailable as exc:
        record.scan_error = tr("Not scanned: {reason}", reason=exc.reason)
        return
    target = f"image/{record.image_id}"
    for finding in advisories.findings(report, target):
        severity = str(finding.severity)
        record.vulnerabilities[severity] = record.vulnerabilities.get(severity, 0) + 1
    gaps = advisories.gaps(report, target, ref) + advisories.unsupported(report, target, ref)
    if gaps:
        record.scan_error = gaps[0].detail


async def _read_containerfile(runner: Runner, req: Request) -> str:
    """The Containerfile of a source that only the building host may read (a private
    repository): read from what that host fetched, so the token never needs to leave it."""
    answer = await runner.run(
        [OPSTEND, "build-source"],
        input_data=json.dumps(
            {"action": "read", "build": req.build_id, "path": req.containerfile}
        ).encode(),
        check=False,
        timeout=120,
    )
    if answer.code != 0:
        raise BuildError(tr("{path} is not in the repository.", path=req.containerfile[:80]))
    return str(json.loads(answer.stdout or "{}").get("text", ""))


async def build(
    runner: Runner,
    req: Request,
    containerfile: str | None,
    host_id: str,
    *,
    service: advisories.Client | None = None,
    fetch_source: FetchSource | None = None,
    dns: Sequence[str] = (),
) -> Outcome:
    """`_build`, with what happened on the way (a base image asked for again) before
    the build's own log."""
    runner = throwaway.grouped(runner, req.memory_mb)
    with journal.collect() as told:
        outcome = await _build(
            runner,
            req,
            containerfile,
            host_id,
            service=service,
            fetch_source=fetch_source,
            dns=dns,
        )
    if told:
        outcome.log = "\n".join([*told, outcome.log]).rstrip("\n")
    return outcome


async def _build(
    runner: Runner,
    req: Request,
    containerfile: str | None,
    host_id: str,
    *,
    service: advisories.Client | None = None,
    fetch_source: FetchSource | None = None,
    dns: Sequence[str] = (),
) -> Outcome:
    """Build one image on the host of `runner`. Never raises for what the build did;
    everything it set up is removed again. `containerfile` is None when the repository is
    private: it is then read on the host after that fetched the source. `dns`: the servers
    the build's networks ask for other names, on a host that has the Directory first
    (`directory_resolver.container_dns`)."""
    outcome = Outcome()
    try:
        check_request(req)
        bases = _base_references(containerfile, req.target) if containerfile is not None else {}
    except BuildError as exc:
        outcome.error = said(exc)
        return outcome
    w = sandbox(req)
    try:
        await manager.execute(podman_plan(w, "127.0.0.1", [], dns=dns), runner, None)  # type: ignore[arg-type]
        await manager.execute(
            [
                Command(
                    anchor(w),
                    tr("Open the build's network"),
                    undo=["podman", "rm", "-f", f"{w.id}-anchor"],
                )
            ],
            runner,
            None,  # type: ignore[arg-type]
        )
        netns = await _inspect(
            runner,
            ["podman", "inspect", "--format", "{{.NetworkSettings.SandboxKey}}", f"{w.id}-anchor"],
        )
        if not NETNS.fullmatch(netns):
            raise BuildError(tr("The build's network could not be opened."))
        proxy = await _proxy_address(runner, w) if req.hosts else None
        if req.forge is not None and req.forge.secret and fetch_source is None:
            raise BuildError(tr("This host cannot read a private repository."))
        if req.forge is not None and fetch_source is not None:
            fetched = await fetch_source(runner, host_id, source_request("fetch", req), req.forge)
        else:
            fetched = await runner.run(
                [OPSTEND, "build-source"],
                input_data=source_request("fetch", req).encode(),
                check=False,
                timeout=900,
            )
        if fetched.code != 0:
            if req.forge is not None:
                raise BuildError(forges.refusal(fetched.stderr, req.forge, req.forge.host))
            raise BuildError(
                tr(
                    "The source could not be fetched: {error}",
                    error=(fetched.stderr.strip().splitlines() or ["?"])[-1][:300],
                )
            )
        source = json.loads(fetched.stdout or "{}")
        if containerfile is None:
            containerfile = await _read_containerfile(runner, req)
            bases = _base_references(containerfile, req.target)
        if req.architecture:
            digests, contexts = await _cross_bases(runner, bases, req.architecture)
        else:
            digests, contexts = await _pull_bases(runner, list(dict.fromkeys(bases.values()))), {}
        containerfile_checks, containerfile_error = await check_containerfile(
            runner, containerfile, req.target
        )
        built = await runner.run(
            build_command(req, netns, proxy, contexts), check=False, timeout=TIMEOUT
        )
        outcome.log = _tail(f"{built.stdout}\n{built.stderr}")
        if req.hosts:
            logs = await runner.run(["podman", "logs", f"{w.id}-egress"], check=False, timeout=60)
            outcome.reached, outcome.refused = proxy_log(f"{logs.stdout}\n{logs.stderr}")
        if built.code != 0:
            outcome.error = (
                trn(
                    "The build stopped after {minutes} minute.",
                    "The build stopped after {minutes} minutes.",
                    by="minutes",
                    minutes=int(TIMEOUT // 60),
                )
                if built.code in (124, -1) and "timed out" in built.stderr
                else tr("The build failed.")
            )
            if outcome.refused:
                refused = tr(
                    "It was refused: {hosts}. If it needs them, allow them and build again.",
                    hosts=", ".join(outcome.refused),
                )
                outcome.error = joined([outcome.error, refused], " ")
            return outcome
        image_id = await _inspect(
            runner, ["podman", "image", "inspect", "--format", "{{.Id}}", req.image]
        )
        image_id = image_id if image_id.startswith("sha256:") else f"sha256:{image_id}"
        if not IMAGE_ID.fullmatch(image_id):
            raise BuildError(tr("The built image was not found."))
        if req.architecture:
            actual = await _inspect(
                runner,
                ["podman", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image_id],
            )
            if actual != f"linux/{req.architecture}":
                raise BuildError(tr("The image {image} is not for linux/{arch}.",
                                    image=req.image, arch=req.architecture))  # fmt: skip
        record = BuiltImage(
            id=image_id.removeprefix("sha256:"),
            image=req.image,
            image_id=image_id,
            repository=req.repository,
            commit=req.commit,
            version=req.version,
            context=req.context,
            containerfile=req.containerfile,
            target=req.target,
            architecture=req.architecture,
            source_sha256=str(source.get("sha256", ""))[:64],
            base_images=digests,
            hosts=[host_id],
            built_on=host_id,
            allowed=list(req.hosts),
            reached=outcome.reached,
        )
        record.containerfile_checks = containerfile_checks
        record.containerfile_error = containerfile_error
        await scan(runner, record, service)
        outcome.ok, outcome.image = True, record
        return outcome
    except BuildError as exc:
        outcome.error = said(exc)
        return outcome
    except Exception as exc:
        log.warning("build %s failed", req.build_id, exc_info=True)
        outcome.error = tr("The build failed: {error}", error=said(exc, 300))
        return outcome
    finally:
        await _clean(runner, req, w)


async def _clean(runner: Runner, req: Request, w: Workload) -> None:
    with contextlib.suppress(Exception):
        await runner.run(["podman", "rm", "-f", f"{w.id}-anchor"], check=False, timeout=120)
    with contextlib.suppress(Exception):
        await manager.remove(w, runner, purge=True)
    with contextlib.suppress(Exception):
        await runner.run(
            [OPSTEND, "build-source"],
            input_data=source_request("remove", req).encode(),
            check=False,
            timeout=300,
        )


def report(outcome: Outcome) -> str:
    """What a model reads about a build."""
    lines = [f"image built: {'yes' if outcome.ok else 'no'}"]
    if outcome.error:
        lines.append(f"error: {outcome.error}")
    if outcome.refused:
        lines.append(f"the build's proxy refused: {', '.join(outcome.refused)}")
    if outcome.log:
        lines.append(f"--- last lines of the build ---\n{outcome.log[-3000:]}")
    return "\n".join(lines)
