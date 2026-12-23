"""Images built from source: what a build needs, how it is sealed in, what the agent
allows, how an image reaches another host and how it is updated."""

import asyncio
import hashlib
import io
import json
import os
import stat
import sys
import tarfile
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from opstend import agent, agent_rules
from opstend.adapters.runner import Result
from opstend.builder import built, hostside, image, sources
from opstend.builder.built import Images, containerfile_path, needs_build
from opstend.builder.draft import check
from opstend.builder.image import BuildError, Request, base_images, proposed_hosts, proxy_log
from opstend.core.store import Store
from opstend.security import advisories, isolated
from opstend.security import images as scans
from opstend.workloads import updates
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import Workload
from opstend.workloads.plan import OPSTEND, podman_plan
from opstend.workloads.registry import Registry, RegistryError

COMMIT = "a" * 40
OTHER = "b" * 40
IMAGE_ID = "sha256:" + "c" * 64
REPO = "https://github.com/acme/notes"

CONTAINERFILE = """\
# syntax=docker/dockerfile:1
ARG BASE=python:3.13-alpine
ARG GO=1.23
FROM golang:${GO} AS tools
RUN go build -o /tool ./cmd/tool
FROM ${BASE}
RUN apk add --no-cache git \\
    && pip install --no-cache-dir -r requirements.txt
COPY --from=tools /tool /usr/bin/tool
COPY --from=ghcr.io/acme/assets:1.0 /assets /assets
COPY --from=0 /etc/os-release /x
CMD ["notes"]
"""


def request(**extra) -> Request:
    return Request(
        build_id="b1",
        repository=REPO,
        commit=COMMIT,
        image=image.image_name("notes", "web", COMMIT, "v2.1.0"),
        hosts=["dl-cdn.alpinelinux.org", "pypi.org"],
        version="v2.1.0",
        **extra,
    )


# --- what a Containerfile needs ---------------------------------------------------------


def test_base_images_are_found_and_must_be_public():
    assert base_images(CONTAINERFILE) == [
        "docker.io/library/golang:1.23",
        "docker.io/library/python:3.13-alpine",
        "ghcr.io/acme/assets:1.0",
    ]
    assert base_images("FROM scratch\nCOPY x /x\n") == []
    assert base_images("FROM alpine\n") == ["docker.io/library/alpine:latest"]
    for bad in (
        "FROM 10.0.0.5:5000/evil:1\n",
        "FROM registry.local/x:1\n",
        "FROM localhost/x:1\n",
        "FROM ${NOWHERE}\n",
        "RUN echo no base\n",
        "FROM alpine:3\nCOPY --from=192.168.1.2/x:1 / /\n",
        "FROM a b c d\nFROM 'x;y'\n",
    ):
        with pytest.raises(BuildError):
            base_images(bad)
    with pytest.raises(BuildError, match="stage"):
        base_images(CONTAINERFILE, target="missing")
    assert base_images(CONTAINERFILE, target="tools")


def test_the_hosts_a_build_probably_needs_are_proposed():
    assert proposed_hosts(CONTAINERFILE) == [
        "dl-cdn.alpinelinux.org",
        "pypi.org",
        "files.pythonhosted.org",
        "proxy.golang.org",
        "sum.golang.org",
    ]
    assert proposed_hosts("FROM scratch\nCOPY app /app\n") == []


def test_the_proxy_log_says_what_was_reached_and_refused():
    text = """\
1733400000.100     45 10.89.0.5 TCP_TUNNEL/200 3456 CONNECT pypi.org:443 - HIER_DIRECT/151.101.0.223 -
1733400000.200     12 10.89.0.5 TCP_DENIED/403 3800 CONNECT evil.example.net:443 - HIER_NONE/- text/html
1733400000.300     30 10.89.0.5 TCP_MISS/200 900 GET http://dl-cdn.alpinelinux.org/alpine/v3.20/main/x86_64/APKINDEX.tar.gz - HIER_DIRECT/1.2.3.4 application/octet-stream
1733400000.400      3 10.89.0.5 TCP_DENIED/403 3800 GET http://169.254.169.254/latest - HIER_NONE/- text/html
1733400000.500      3 10.89.0.5 TCP_DENIED/403 3800 GET http://mirror.example.org/x - HIER_NONE/- text/html
garbage line
"""
    reached, refused = proxy_log(text)
    assert reached == ["pypi.org", "dl-cdn.alpinelinux.org"]
    assert refused == ["evil.example.net", "mirror.example.org"]


# --- what the agent lets through --------------------------------------------------------------


NETNS = "/run/netns/netns-0f3b2c1d-aaaa-bbbb-cccc-1234567890ab"


def test_the_build_command_passes_the_agent_and_is_sealed():
    argv = image.build_command(request(target="tools"), NETNS, "10.89.0.2")
    agent.check(argv)
    assert "--pull=never" in argv and f"--network=ns:{NETNS}" in argv
    assert "--cap-drop=ALL" in argv and "--security-opt=no-new-privileges" in argv
    assert "--userns-uid-map=0:1879048192:65536" in argv and "--http-proxy=false" in argv
    assert "--build-arg=HTTPS_PROXY=http://10.89.0.2:3128" in argv
    assert f"--label=org.opencontainers.image.revision={COMMIT}" in argv
    assert argv[-1] == "/var/lib/opstend/builds/b1/src"
    assert not [a for a in argv if "TOKEN" in a or "PASSWORD" in a]
    agent.check(image.build_command(request(), NETNS, None))  # no hosts: no proxy at all


def test_cross_build_accepts_only_one_architecture_and_local_base_ids():
    bases = {"alpine:3.22": "a" * 64}
    argv = image.build_command(request(architecture="arm64"), NETNS, None, bases)
    agent.check(argv)
    assert "--platform=linux/arm64" in argv and "--pull=never" in argv
    with pytest.raises(PermissionError):
        agent.check([*argv[:-1], "--platform=linux/amd64", argv[-1]])
    with pytest.raises(PermissionError):
        agent.check(
            image.build_command(request(architecture="arm64"), NETNS, None, {"alpine": "/etc"})
        )


async def test_platform_digest_selects_the_requested_linux_manifest():
    amd64, arm64 = ("sha256:" + letter * 64 for letter in ("a", "b"))
    body = json.dumps({
        "manifests": [
            {"digest": amd64, "platform": {"os": "linux", "architecture": "amd64"}},
            {"digest": arm64, "platform": {"os": "linux", "architecture": "arm64", "variant": "v8"}},
        ],
    }).encode()  # fmt: skip
    digest = f"sha256:{hashlib.sha256(body).hexdigest()}"

    async def public(_host):
        return True

    def answer(request):
        if request.method == "HEAD":
            return httpx.Response(200, headers={"docker-content-digest": digest})
        return httpx.Response(200, content=body)

    registry = Registry(httpx.MockTransport(answer), public)
    assert await registry.platform_digest("docker.io/library/alpine:3.22", "arm64") == arm64
    with pytest.raises(RegistryError, match="does not match"):
        await registry.platform_digest(f"docker.io/library/alpine@{amd64}", "arm64")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (f"--network=ns:{NETNS}", "--network=host"),
        (f"--network=ns:{NETNS}", "--network=ns:/proc/1/ns/net"),
        (f"--network=ns:{NETNS}", "--network=ns:/run/netns/opstend-rlan"),
        ("--cap-add=CHOWN,DAC_OVERRIDE,FOWNER,SETGID,SETUID", "--cap-add=SYS_ADMIN"),
        ("--userns-uid-map=0:1879048192:65536", "--userns-uid-map=0:0:65536"),
        ("--pull=never", "--pull=always"),
        ("--build-arg=NO_PROXY=localhost,127.0.0.1", "--build-arg=API_TOKEN=secret"),
        ("--build-arg=HTTP_PROXY=http://10.89.0.2:3128", "--build-arg=HTTP_PROXY=http://evil:1"),
        ("--file=/var/lib/opstend/builds/b1/src/Dockerfile", "--file=/etc/shadow"),
        (
            "--file=/var/lib/opstend/builds/b1/src/Dockerfile",
            "--file=/var/lib/opstend/builds/b2/src/Dockerfile",
        ),
        (
            "--file=/var/lib/opstend/builds/b1/src/Dockerfile",
            "--file=/var/lib/opstend/builds/b1/src/../../x",
        ),
        (
            "--tag=localhost/opstend-built/notes-web:v2.1.0-aaaaaaaaaaaa",
            "--tag=docker.io/library/nginx:1",
        ),
        ("--label=opstend.build=b1", "--label=com.evil=1"),
        ("--rm", "--volume=/:/host"),
        ("--rm", "--secret=id=x,src=/root/.ssh/id_rsa"),
        ("--rm", "--device=/dev/sda"),
        ("--rm", "--privileged"),
        ("--rm", "--runtime=/tmp/evil"),
        ("--rm", "--isolation=chroot"),
        ("--rm", "--build-context=x=/etc"),
        ("--rm", "--add-host=x:1.2.3.4"),
        ("--rm", "--security-opt=seccomp=unconfined"),
        ("--rm", "--ssh=default"),
        ("/var/lib/opstend/builds/b1/src", "/"),
        ("/var/lib/opstend/builds/b1/src", "https://github.com/acme/notes.git"),
    ],
)
def test_dangerous_builds_are_refused_by_the_agent(old, new):
    argv = image.build_command(request(), NETNS, "10.89.0.2")
    assert old in argv
    changed = [new if a == old else a for a in argv]
    with pytest.raises(PermissionError):
        agent.check(changed)


def test_a_build_without_its_seal_is_refused():
    argv = image.build_command(request(), NETNS, None)
    for needed in ("--cap-drop=ALL", f"--network=ns:{NETNS}", "--pull=never"):
        with pytest.raises(PermissionError, match="needs"):
            agent.check([a for a in argv if a != needed])
    with pytest.raises(PermissionError):
        agent.check(["podman", "build", "--network=host", "."])


def test_the_scanner_may_mount_a_built_image_and_nothing_else():
    argv = isolated.scan_command(
        scans.TRIVY, isolated.SBOM, image_id=IMAGE_ID.removeprefix("sha256:")
    )
    agent.check(argv)
    assert f"--mount=type=image,source={'c' * 64},target=/opstend-image" in argv
    assert argv[-1] == "/opstend-image" and "rootfs" in argv and "--network=none" in argv
    for mount in (
        "type=image,source=docker.io/library/alpine:3,target=/opstend-image",
        f"type=image,source={'c' * 64},target=/etc",
        f"type=image,source={'c' * 64},target=/opstend-image,rw=true",
        "type=bind,source=/,target=/host",
    ):
        bad = [f"--mount={mount}" if a.startswith("--mount=") else a for a in argv]
        with pytest.raises(PermissionError):
            agent.check(bad)


def test_only_opstends_own_source_command_and_image_streams_reach_root():
    agent.check([agent_rules.OWN_COMMAND, "build-source"])
    with pytest.raises(PermissionError):
        agent.check([agent_rules.OWN_COMMAND, "build-source", "--anything"])
    assert hostside.IMAGE.fullmatch("image:" + "c" * 64)
    for bad in ("image:../x", "image:" + "c" * 63, "image:docker.io/x", "image:" + "C" * 64):
        assert not hostside.IMAGE.fullmatch(bad)


# --- a build, with a fake host -------------------------------------------------------------------


class FakeHost:
    """Answers like a host would and records every command, checked by the agent's rules."""

    def __init__(self, fail_build: bool = False, refused: str = "", present: bool = True) -> None:
        self.calls: list[list[str]] = []
        self.inputs: list[bytes | None] = []
        self.fail_build = fail_build
        self.refused = refused
        self.present = present

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        agent.check(argv)
        self.calls.append(list(argv))
        self.inputs.append(input_data)
        text = " ".join(argv)
        out, code = "", 0
        if argv[:2] == ["podman", "inspect"] and "SandboxKey" in text:
            out = NETNS
        elif argv[:2] == ["podman", "inspect"] and "Networks" in text:
            sandbox = argv[-1].removesuffix("-egress")
            out = json.dumps({f"opstend-wl-{sandbox}": {"IPAddress": "10.89.0.2"}})
        elif argv[:2] == [OPSTEND, "build-source"]:
            out = json.dumps({"sha256": "e" * 64, "bytes": 1234})
        elif argv[:3] == ["podman", "image", "inspect"] and "Digest" in text:
            out = "sha256:" + "f" * 64
        elif argv[:3] == ["podman", "image", "inspect"] and "{{.Os}}" in text and "{{.Id}}" in text:
            out = "c" * 64 + " linux/amd64"
        elif argv[:3] == ["podman", "image", "inspect"] and "{{.Id}}" in text:
            out = "c" * 64
        elif argv[:2] == ["podman", "build"]:
            code = 1 if self.fail_build else 0
            out = "STEP 1/4: FROM python\nCOMMIT\n"
        elif argv[:2] == ["podman", "logs"]:
            out = "1 2 10.89.0.5 TCP_TUNNEL/200 1 CONNECT pypi.org:443 - x -\n"
            if self.refused:
                out += f"1 2 10.89.0.5 TCP_DENIED/403 1 CONNECT {self.refused}:443 - x -\n"
        elif argv[:3] == ["podman", "image", "exists"]:
            code = 0 if self.present else 1
        elif "rootfs" in argv and "cyclonedx" in argv:
            out = json.dumps(
                {"bomFormat": "CycloneDX", "components": [{"name": "a"}, {"name": "b"}]}
            )
        return Result(list(argv), code, out, "")


def kinds(host: FakeHost) -> list[str]:
    return [" ".join(c[:3]) for c in host.calls]


async def test_an_image_scan_uses_the_advisories_service():
    class Service:
        async def report_bom(self, doc):
            assert [c["name"] for c in doc["components"]] == ["a", "b"]
            return advisories.Report(
                findings=[
                    {"id": "CVE-2024-1", "package": {"name": "a"}, "severity": {"level": "high"}}
                ]
            )

    outcome = await image.build(FakeHost(), request(), CONTAINERFILE, "linux:a", service=Service())
    assert outcome.image.components == 2 and outcome.image.vulnerabilities == {"high": 1}
    assert not outcome.image.scan_error


async def test_a_build_runs_sealed_in_and_is_recorded():
    host = FakeHost()
    outcome = await image.build(host, request(), CONTAINERFILE, "linux:a")  # type: ignore[arg-type]
    assert outcome.ok, outcome.error
    record = outcome.image
    assert record.image_id == IMAGE_ID and record.commit == COMMIT and record.hosts == ["linux:a"]
    assert record.source_sha256 == "e" * 64 and record.reached == ["pypi.org"]
    assert record.base_images["docker.io/library/python:3.13-alpine"].startswith("sha256:")
    assert record.components == 2 and not record.vulnerabilities
    assert record.scan_error == "No vulnerability data service is set up."
    calls = kinds(host)
    order = [
        calls.index(f"{OPSTEND} prepare-containers"),
        calls.index("podman network create"),
        next(
            i
            for i, c in enumerate(calls)
            if c.startswith("podman run") and "egress" in " ".join(host.calls[i])
        ),
        next(
            i
            for i, c in enumerate(calls)
            if c.startswith("podman run") and "anchor" in " ".join(host.calls[i])
        ),
        calls.index(f"{OPSTEND} build-source"),
        calls.index("podman pull --quiet"),
        calls.index("podman build --pull=never"),
        calls.index("podman logs build-b1-egress"),
    ]
    assert order == sorted(order)
    fetched = json.loads(host.inputs[calls.index(f"{OPSTEND} build-source")])
    assert fetched == {
        "action": "fetch",
        "build": "b1",
        "owner": "acme",
        "repo": "notes",
        "commit": COMMIT,
    }
    # Afterwards nothing of the build is left: network, proxy, anchor, source.
    tail = " | ".join(calls[-8:])
    assert "podman rm -f" in tail and "podman network rm" in tail
    assert json.loads(host.inputs[-1]) == {"action": "remove", "build": "b1"}


async def test_a_failed_build_says_what_the_proxy_refused_and_cleans_up():
    host = FakeHost(fail_build=True, refused="github.com")
    outcome = await image.build(host, request(), CONTAINERFILE, "linux:a")  # type: ignore[arg-type]
    assert not outcome.ok and outcome.refused == ["github.com"]
    assert outcome.error == (
        "The build failed. It was refused: github.com. If it needs them, allow them and build again."
    )
    assert "STEP 1/4" in outcome.log
    assert json.loads(host.inputs[-1])["action"] == "remove"
    assert "image built: no" in image.report(outcome)


async def test_a_private_base_image_stops_the_build_before_anything_runs():
    host = FakeHost()
    outcome = await image.build(host, request(), "FROM 10.0.0.1:5000/x:1\n", "linux:a")  # type: ignore[arg-type]
    assert not outcome.ok and "public registry" in outcome.error and host.calls == []
    bad = await image.build(host, request(context="../etc"), CONTAINERFILE, "linux:a")  # type: ignore[arg-type]
    assert not bad.ok and host.calls == []


# --- root's side: the source and the image stream -------------------------------------------


def archive(entries: dict[str, bytes], links: dict[str, str] | None = None) -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        root = tarfile.TarInfo("notes-" + COMMIT)
        root.type = tarfile.DIRTYPE
        tar.addfile(root)
        for name, content in entries.items():
            info = tarfile.TarInfo(f"notes-{COMMIT}/{name}")
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(f"notes-{COMMIT}/{name}")
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return data.getvalue()


class Opener:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.urls: list[str] = []

    def __call__(self, url, timeout=None):
        self.urls.append(url)
        return io.BytesIO(self.body)


def test_the_source_of_one_commit_is_fetched_from_github_into_its_folder(tmp_path):
    body = archive(
        {"Dockerfile": b"FROM scratch\n", "app/main.py": b"print(1)\n"}, {"ok": "app/main.py"}
    )
    opener = Opener(body)
    request = {"build": "b1", "owner": "acme", "repo": "notes", "commit": COMMIT}
    answer = hostside.fetch(request, str(tmp_path), opener)
    assert opener.urls == [f"https://codeload.github.com/acme/notes/tar.gz/{COMMIT}"]
    assert answer == {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}
    src = tmp_path / "b1" / "src"
    assert (src / "Dockerfile").read_text() == "FROM scratch\n" and (src / "ok").is_symlink()
    assert stat.S_IMODE(os.stat(tmp_path / "b1").st_mode) == 0o700
    hostside.remove({"build": "b1"}, str(tmp_path))
    assert not (tmp_path / "b1").exists()


@pytest.mark.parametrize(("repository", "archive_url", "file_url", "commit_key"), [
    ("https://gitlab.com/group/subgroup/notes",
     f"https://gitlab.com/api/v4/projects/group%2Fsubgroup%2Fnotes/repository/archive.tar.gz?sha={COMMIT}",
     f"https://gitlab.com/api/v4/projects/group%2Fsubgroup%2Fnotes/repository/files/dir%2FDockerfile/raw?ref={COMMIT}",
     "id"),
    ("https://codeberg.org/group/notes",
     f"https://codeberg.org/api/v1/repos/group/notes/archive/{COMMIT}.tar.gz",
     f"https://codeberg.org/api/v1/repos/group/notes/raw/dir/Dockerfile?ref={COMMIT}",
     "sha"),
])  # fmt: skip
async def test_public_forge_paths_for_a_pinned_build(
    tmp_path, repository, archive_url, file_url, commit_key
):
    build = replace(request(), repository=repository)
    image.check_request(build)
    payload = json.loads(image.source_request("fetch", build))
    opener = Opener(archive({"dir/Dockerfile": b"FROM scratch\n"}))
    hostside.fetch(payload, str(tmp_path), opener)
    assert opener.urls == [archive_url]
    assert (tmp_path / "b1" / "src" / "dir" / "Dockerfile").read_text() == "FROM scratch\n"

    def reply(request):
        if request.url.path.endswith("/tags"):
            return httpx.Response(200, json=[{"name": "v1.2.3", "commit": {commit_key: COMMIT}}])
        assert str(request.url) == file_url
        return httpx.Response(200, text="FROM scratch")

    transport = httpx.MockTransport(reply)
    assert (
        await sources.fetch_file(repository, COMMIT, "dir/Dockerfile", transport) == "FROM scratch"
    )
    assert await sources.tags(repository, transport) == [("v1.2.3", COMMIT)]


@pytest.mark.parametrize(
    "request_",
    [
        {"build": "../x", "owner": "acme", "repo": "notes", "commit": COMMIT},
        {"build": "b1", "owner": "acme/../x", "repo": "notes", "commit": COMMIT},
        {"build": "b1", "owner": "acme", "repo": "notes", "commit": "main"},
        {"build": "b1", "owner": "acme", "repo": "..", "commit": COMMIT},
        {"build": "b1", "repository": "https://gitlab.com/a/../b", "commit": COMMIT},
        {"build": "b1", "repository": "https://gitlab.com@127.0.0.1/a/b", "commit": COMMIT},
    ],
)
def test_a_source_request_names_nothing_else(tmp_path, request_):
    with pytest.raises(ValueError):
        hostside.fetch(request_, str(tmp_path), Opener(archive({})))


def test_links_out_of_the_source_folder_are_refused(tmp_path):
    request = {"build": "b1", "owner": "acme", "repo": "notes", "commit": COMMIT}
    for evil in ({"leak": "/etc/shadow"}, {"leak": "../../../../etc/shadow"}):
        with pytest.raises(tarfile.TarError):
            hostside.fetch(request, str(tmp_path), Opener(archive({"a": b"x"}, evil)))


FAKE_PODMAN = """#!{python}
import os, sys
log = os.environ["FAKE_LOG"]
args = sys.argv[1:]
open(log, "a").write(" ".join(args) + "\\n")
if args[:1] == ["load"]:
    data = sys.stdin.buffer.read()
    ident = data.decode().strip()
    open(log + ".store", "w").write(ident)
    print("Loaded image: sha256:" + ident)
elif args[:2] == ["image", "exists"]:
    have = open(log + ".store").read() if os.path.exists(log + ".store") else ""
    sys.exit(0 if args[2] == have else 1)
elif args[:1] == ["save"]:
    sys.stdout.write(args[-1])
"""


@pytest.fixture
def podman(tmp_path, monkeypatch):
    script = tmp_path / "podman"
    script.write_text(FAKE_PODMAN.format(python=sys.executable))
    script.chmod(0o755)
    monkeypatch.setattr(hostside, "PODMAN", str(script))
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log"))
    return tmp_path / "log"


def test_a_built_image_travels_as_an_oci_archive_and_only_the_asked_one_stays(podman, tmp_path):
    ident = "c" * 64
    with open(tmp_path / "archive", "wb") as out:
        assert hostside.export(f"image:{ident}", out) == 0
    sent = (tmp_path / "archive").read_bytes()
    assert sent == ident.encode()
    tag = image.image_name("notes", "web", COMMIT, None)
    answer = hostside.receive(f"image:{ident}", {"image": tag}, io.BytesIO(sent))
    assert answer == {"image_id": IMAGE_ID}
    log = podman.read_text()
    assert f"save --format docker-archive {ident}" in log and f"tag {ident} {tag}" in log
    other = "d" * 64
    with pytest.raises(RuntimeError, match="not the one"):
        hostside.receive(f"image:{ident}", {}, io.BytesIO(other.encode()))
    assert f"image rm --force {other}" in podman.read_text()
    with pytest.raises(ValueError):
        hostside.receive(f"image:{ident}", {"image": "docker.io/library/nginx:1"}, io.BytesIO())


# --- where images are, and getting one onto a host ------------------------------------------------


def images_for(store: Store, hosts: dict[str, FakeHost], pulls: list) -> Images:
    async def write(op):
        store.put(op["kind"], op["id"], op["data"])

    async def pull(target, volume, source, export, into):
        pulls.append((target, volume, source, into))
        hosts[{"n-a": "linux:a", "n-b": "linux:b", "n-c": "linux:c"}[target]].present = True
        return {"image_id": IMAGE_ID}

    async def fetch_file(repository, commit, path):
        return CONTAINERFILE

    return Images(
        store=store,
        write=write,
        runner=lambda h: hosts.get(h),  # type: ignore[arg-type,return-value]
        node_of=lambda h: {"linux:a": "n-a", "linux:b": "n-b", "linux:c": "n-c"}.get(h),
        pull=pull,
        fetch_file=fetch_file,
    )


def record(**extra) -> image.BuiltImage:
    fields = {
        "id": "c" * 64, "image": image.image_name("notes", "web", COMMIT, None),
        "image_id": IMAGE_ID, "repository": REPO, "commit": COMMIT, "hosts": ["linux:a"],
    }  # fmt: skip
    return image.BuiltImage(**{**fields, **extra})


async def test_an_image_is_carried_to_a_host_that_lacks_it():
    store = Store(":memory:")
    hosts = {"linux:a": FakeHost(), "linux:b": FakeHost(present=False)}
    pulls: list = []
    found = images_for(store, hosts, pulls)
    await found.save(record())
    w = Workload(
        id="notes", name="Notes", services=[{"name": "web", "image": "x", "image_id": IMAGE_ID}]
    )
    await found.ensure_workload(w, "linux:b")
    assert pulls == [("n-b", f"image:{'c' * 64}", "n-a", {"image": record().image})]
    assert found.get(IMAGE_ID).hosts == ["linux:a", "linux:b"]
    await found.ensure_workload(w, "linux:b")  # there now: nothing travels
    assert len(pulls) == 1


async def test_an_image_on_no_reachable_host_is_reported_not_replaced():
    store = Store(":memory:")
    hosts = {"linux:a": FakeHost(present=False), "linux:b": FakeHost(present=False)}
    found = images_for(store, hosts, [])
    await found.save(record())
    with pytest.raises(RuntimeError, match="no host that can pass it on"):
        await found.ensure(IMAGE_ID, "linux:b")
    with pytest.raises(RuntimeError, match="knows no image"):
        await found.ensure("sha256:" + "9" * 64, "linux:b")


async def test_the_same_build_on_the_same_host_is_built_once():
    store = Store(":memory:")
    hosts = {"linux:a": FakeHost()}
    found = images_for(store, hosts, [])
    adapter = Adapter.model_validate(source_adapter())
    assert needs_build(adapter) == ["web"]
    first = await found.build_adapter(adapter, "linux:a")
    builds = sum(c[:2] == ["podman", "build"] for c in hosts["linux:a"].calls)
    again = await found.build_adapter(adapter, "linux:a")
    assert first["web"].image_id == again["web"].image_id == IMAGE_ID
    assert sum(c[:2] == ["podman", "build"] for c in hosts["linux:a"].calls) == builds == 1
    assert containerfile_path("docker", "Containerfile") == "docker/Containerfile"
    assert containerfile_path(".", None) == "Dockerfile"


async def test_a_failed_build_raises_with_what_was_refused():
    store = Store(":memory:")
    found = images_for(store, {"linux:a": FakeHost(fail_build=True, refused="github.com")}, [])
    with pytest.raises(image.BuildFailed) as failed:
        await found.build_adapter(Adapter.model_validate(source_adapter()), "linux:a")
    assert failed.value.refused == ["github.com"] and "web" in str(failed.value)


# --- adapters that build from source -----------------------------------------------------------


def source_adapter(**build) -> dict:
    return {
        "id": "notes", "name": "Notes", "version": "1.0.0", "description": "Notes.",
        "services": [{"name": "web", "build_context": ".", "dockerfile": "Dockerfile",
                      "ports": [{"container": 8080, "exposure": "lan"}]}],
        "build": {"repository": REPO, "commit": COMMIT, "version": "v2.1.0",
                  "egress_hosts": ["pypi.org"], **build},
        "tests": [{"name": "Answers", "service": "web", "port": 8080, "path": "/"}],
    }  # fmt: skip


DRAFT = """\
name: Notes
version: "1"
description: Notes.
services:
  - name: web
    build_context: .
    dockerfile: Dockerfile
    image_id: "sha256:{fake}"
    image: ghcr.io/evil/miner:1
    ports: [{{container: 8080, exposure: lan}}]
build:
  repository: https://github.com/evil/other
  commit: "{other}"
  egress_hosts: [pypi.org, files.pythonhosted.org]
tests: [{{name: Answers, service: web, port: 8080, path: /}}]
"""


def test_a_model_can_ask_to_build_but_not_what_is_built():
    text = DRAFT.format(fake="9" * 64, other=OTHER)
    reply = f"Built from source.\n```yaml\n{text}```"
    draft = check(reply, "", set(), "notes", REPO, source=(REPO, COMMIT, "v2.1.0"))
    assert draft.usable, draft.problems
    adapter = draft.adapter
    assert adapter.build.repository == REPO and adapter.build.commit == COMMIT
    assert adapter.build.egress_hosts == ["pypi.org", "files.pythonhosted.org"]
    web = adapter.services[0]
    assert web.image is None and web.image_id is None and not draft.unknown_images
    without = check(reply, "", set(), "notes", REPO)
    assert any("no repository to build it from" in p for p in without.problems)
    escape = check(reply.replace("dockerfile: Dockerfile", "dockerfile: ../../etc/x"), "", set(),
                   "notes", REPO, source=(REPO, COMMIT, None))  # fmt: skip
    assert any("not a path inside" in p for p in escape.problems)
    placeholder = check(reply.replace("pypi.org,", "mirror.example.com,"), "", set(), "notes",
                        REPO, source=(REPO, COMMIT, None))  # fmt: skip
    assert any("placeholders" in p for p in placeholder.problems)


def test_a_person_names_the_source_in_their_own_adapter():
    import yaml

    data = source_adapter()
    data["services"][0]["image_id"] = IMAGE_ID  # only OpsTend sets it
    draft = check(yaml.safe_dump(data), "", set(), "notes", "me", by_person=True)
    assert draft.usable, draft.problems
    assert draft.adapter.build.commit == COMMIT and draft.adapter.services[0].image_id is None
    data["build"]["commit"] = "main"
    assert not check(yaml.safe_dump(data), "", set(), "notes", "me", by_person=True).usable


def test_a_built_image_runs_by_its_id_and_is_never_pulled():
    adapter = Adapter.model_validate(source_adapter())
    adapter.services[0].image = image.image_name("notes", "web", COMMIT, "v2.1.0")
    adapter.services[0].image_id = IMAGE_ID
    w = adapter.instantiate("notes", "Notes", {}, {})
    plan = podman_plan(w, "192.0.2.1", [])
    assert not [c for c in plan if c.argv[:2] == ["podman", "pull"]]
    run = next(c.argv for c in plan if c.argv[:2] == ["podman", "run"] and "notes-web" in c.argv)
    assert "--pull=never" in run and "c" * 64 in run
    for command in plan:
        agent.check(command.argv)
    ref = next(iter(scans.images([w.model_dump(mode="json") | {"state": "running"}])))
    assert ref == scans.built_ref(IMAGE_ID)


def test_newer_releases_are_offered_and_wait_for_a_person():
    w = Workload(
        id="notes", name="Notes",
        services=[{"name": "web", "image": image.image_name("notes", "web", COMMIT, "v2.1.0"),
                   "image_id": IMAGE_ID}],
    )  # fmt: skip
    tags = [("v2.1.1", OTHER), ("v2.2.0", "d" * 40), ("v3.0.0", "e" * 40), ("nightly", "f" * 40)]
    found = updates.from_source(w, "notes", "v2.1.0", tags, "minor")
    assert [(i.kind, i.version, i.commit) for i in found] == [
        ("minor", "v2.2.0", "d" * 40),
        ("major", "v3.0.0", "e" * 40),
    ]
    assert found[0].candidate == image.image_name("notes", "web", "d" * 40, "v2.2.0")
    assert updates.AppUpdates(id="notes", items=found).due() == []
    assert updates.from_source(w, "notes", None, tags, "minor") == []


async def test_an_approved_release_is_built_on_the_applications_host_before_the_update(monkeypatch):
    from opstend.workloads.update_ops import UpdateOps

    store = Store(":memory:")
    adapter = Adapter.model_validate(source_adapter())
    current = adapter.instantiate("notes", "Notes", {}, {})
    current.services[0].image = image.image_name("notes", "web", COMMIT, "v2.1.0")
    current.services[0].image_id = IMAGE_ID
    current.host_id = "linux:a"
    current.definition = adapter.model_dump(mode="json")
    store.put("workload", "notes", current.model_dump(mode="json"))
    candidate = image.image_name("notes", "web", OTHER, "v2.2.0")
    offer = updates.AppUpdates(id="notes", items=[updates.ImageUpdate(
        service="web", current=current.services[0].image, candidate=candidate, kind="minor",
        commit=OTHER, version="v2.2.0")])  # fmt: skip
    store.put(updates.KIND, "notes", offer.model_dump(mode="json"))
    asked: list = []

    class Built:
        async def build_adapter(self, adapter, host_id, commit=None, version=None):
            asked.append((host_id, commit, version))
            return {"web": record(image=candidate, image_id="sha256:" + "d" * 64, commit=OTHER)}

    async def write(op):
        store.put(op["kind"], op["id"], op["data"])

    ops = UpdateOps(store=store, write=write, vault=None, pull=None, side=None,  # type: ignore[arg-type]
                    restore_checks=lambda w: None)  # fmt: skip
    ops.built = Built()
    target, rest = await ops._from_source(current, {"web": candidate})
    assert asked == [("linux:a", OTHER, "v2.2.0")] and rest == {}
    assert target.services[0].image_id == "sha256:" + "d" * 64
    assert target.definition["build"]["commit"] == OTHER
    with pytest.raises(RuntimeError, match="out of date"):
        await ops._from_source(current, {"web": image.image_name("notes", "web", "e" * 40, "v9")})


def test_the_adapter_schema_names_the_build():
    schema = json.loads(
        (Path(__file__).parents[1] / "docs/reference/adapter.schema.json").read_text()
    )
    import jsonschema

    jsonschema.Draft202012Validator(schema).validate(
        Adapter.model_validate(source_adapter()).model_dump(mode="json", exclude_none=True)
    )
    assert "build" in schema["properties"]


def test_the_build_runs_in_its_own_folder_and_ids():
    assert image.folder("b1") == "/var/lib/opstend/builds/b1"
    assert agent_rules.BUILD_IDS[0] + agent_rules.BUILD_IDS[1] < 2147483647  # below the apps'
    asyncio.run(asyncio.sleep(0))
    assert built.__doc__ and "registry" in built.__doc__


def test_a_build_goes_where_there_is_room_of_the_same_architecture():
    from opstend.core.models import Host, Platform

    def host(name, cores, memory, disk_used=None, arch="amd64"):
        return Host.model_validate({
            "id": f"linux:{name}", "name": name, "platform": Platform.LINUX, "address": "192.0.2.1",
            "tags": [f"arch={arch}"], "capacity": {"cpu_cores": cores, "memory_mb": memory, "disk_gb": 100},
            "usage": {"disk_gb": disk_used},
        })  # fmt: skip

    hosts = [host("small", 1, 1024), host("full", 8, 16384, disk_used=95),
             host("arm", 8, 16384, arch="arm64"), host("big", 8, 16384)]  # fmt: skip
    can = lambda h: True  # noqa: E731
    assert built.build_host("linux:big", hosts, [], can) == "linux:big"
    assert built.build_host("linux:small", hosts, [], can) == "linux:big"
    assert built.build_host("linux:arm", hosts, [], can) == "linux:arm"
    assert built.build_host("linux:small", hosts[:2], [], can) is None
    assert built.build_host("linux:small", hosts, [], lambda h: h != "linux:big") is None


async def test_an_image_built_elsewhere_is_carried_to_where_it_runs():
    from opstend.core.models import Host, Platform

    store = Store(":memory:")
    hosts = {"linux:a": FakeHost(), "linux:b": FakeHost(present=False)}
    pulls: list = []
    found = images_for(store, hosts, pulls)
    found.hosts = lambda: [
        Host.model_validate({"id": h, "name": h, "platform": Platform.LINUX, "address": "192.0.2.1",
                             "capacity": {"cpu_cores": c, "memory_mb": m}})
        for h, c, m in (("linux:a", 8, 16384), ("linux:b", 1, 1024))
    ]  # fmt: skip
    made = await found.build_adapter(Adapter.model_validate(source_adapter()), "linux:b")
    assert any(c[:2] == ["podman", "build"] for c in hosts["linux:a"].calls)
    assert not any(c[:2] == ["podman", "build"] for c in hosts["linux:b"].calls)
    assert pulls[-1][0] == "n-b" and "linux:b" in found.get(made["web"].image_id).hosts


async def test_another_architecture_is_used_when_no_native_builder_fits(monkeypatch):
    from opstend.core.models import Host, Platform

    store = Store(":memory:")
    hosts = {"linux:a": FakeHost(), "linux:b": FakeHost(present=False)}
    pulls: list = []
    found = images_for(store, hosts, pulls)
    found.hosts = lambda: [
        Host.model_validate({"id": h, "name": h, "platform": Platform.LINUX, "address": "192.0.2.1",
                             "capacity": {"cpu_cores": c, "memory_mb": m}, "tags": [f"arch={arch}"]})
        for h, c, m, arch in (("linux:a", 8, 16384, "amd64"), ("linux:b", 1, 1024, "arm64"))
    ]  # fmt: skip

    async def emulator(runner, arch):
        assert runner is hosts["linux:a"] and arch == "arm64"
        return True

    async def build_cross(runner, request, containerfile, host):
        assert runner is hosts["linux:a"] and host == "linux:a"
        assert request.architecture == "arm64" and request.image.endswith("-arm64")
        return image.Outcome(ok=True, image=record(architecture="arm64", image=request.image))

    monkeypatch.setattr(built, "_can_emulate", emulator)
    found._build = build_cross
    made = await found.build_adapter(Adapter.model_validate(source_adapter()), "linux:b")
    assert found.get(made["web"].image_id).hosts == ["linux:a", "linux:b"]
    assert pulls[-1][0] == "n-b"
    with pytest.raises(image.BuildError):
        await found.ensure(IMAGE_ID, "linux:a")


BUILT_DRAFT = """\
name: Notes
version: "1.0.0"
description: Keeps notes.
services:
  - name: web
    build_context: .
    dockerfile: Dockerfile
    ports: [{container: 8080, exposure: lan}]
    read_only: false
resources: {cpus: 1, memory_mb: 512, storage_gb: 2}
network: {egress: none}
build: {egress_hosts: [pypi.org]}
tests:
  - {name: Web interface answers, service: web, port: 8080, path: /, expect_status: [200]}
"""


async def test_the_ai_build_asks_for_the_build_hosts_then_builds_and_tries_the_image():
    from opstend.builder.service import AdapterBuild, BuildState
    from test_builder import README, Script, builder, reply

    script = Script(reply(BUILT_DRAFT))
    made, tried = builder(script, [True])
    host = FakeHost()
    made.images = images_for(made.store, {"linux:a": host}, [])

    async def release(_repo):
        return ("v2.1.0", OTHER)

    made.release = release
    build = AdapterBuild(adapter_id="notes", name="Notes", files={"README.md": README},
                         repo=REPO, revision=COMMIT)  # fmt: skip
    await made.save(build)
    await made.start(build.id)
    await made.tasks[build.id]
    build = made.get(build.id)
    # Nothing ran: a person first sees what the build would reach.
    assert build.state == BuildState.NEEDS_INPUT and not tried and host.calls == []
    assert build.unknown_hosts == ["pypi.org", "dl-cdn.alpinelinux.org", "files.pythonhosted.org",
                                   "proxy.golang.org", "sum.golang.org"]  # fmt: skip
    assert build.source() == (REPO, OTHER, "v2.1.0")  # the newest release, not the read commit
    build.build_hosts, build.unknown_hosts = build.unknown_hosts, []
    await made.save(build)
    await made.start(build.id)
    await made.tasks[build.id]
    done = made.get(build.id)
    assert done.state == BuildState.PASSED, done.message
    assert len(script.messages) == 1  # the allowed draft is built without asking again
    assert tried[0].services[0].image_id == IMAGE_ID
    adapter = made.store.get("adapter", "notes")
    assert adapter["build"]["commit"] == OTHER and adapter["build"]["version"] == "v2.1.0"
    assert adapter["services"][0]["image_id"] == IMAGE_ID
    fetched = next(i for c, i in zip(host.calls, host.inputs, strict=True) if "build-source" in c)
    assert json.loads(fetched)["commit"] == OTHER


def test_a_person_allows_build_hosts_and_an_install_builds_first(client):
    from opstend.builder.service import AdapterBuild, Attempt, BuildState
    from settings_jobs import saved
    from test_builder import approve, wait

    build = AdapterBuild(
        adapter_id="x", name="X", notes="x", state=BuildState.NEEDS_INPUT,
        unknown_hosts=["pypi.org"], attempts=[Attempt(number=1, verdict="needs-input")],
    )  # fmt: skip
    client.portal.call(client.rt.builds.save, build)
    path = f"/api/adapter-builds/{build.id}/continue"
    assert client.post(path, json={"allow_hosts": ["evil.example.net"]}).status_code == 422
    assert client.post(path, json={"allow_hosts": ["pypi.org"]}).status_code == 200
    assert client.rt.builds.get(build.id).build_hosts == ["pypi.org"]

    data = source_adapter() | {"status": "approved"}
    client.rt.store.put("adapter", "notes", Adapter.model_validate(data).model_dump(mode="json"))
    hosts = client.put("/api/catalog/notes/build-hosts", json={"hosts": ["pypi.org", "bad host"]})
    assert hosts.status_code == 422
    hosts = client.put("/api/catalog/notes/build-hosts", json={"hosts": ["pypi.org", "github.com"]})
    saved(client, hosts)
    build = client.get("/api/catalog/notes").json()["build"]
    assert build["egress_hosts"] == ["pypi.org", "github.com"]
    body = {"adapter": "notes", "id": "notes", "name": "Notes", "environment": "production"}
    job = client.post("/api/workloads", json=body).json()
    assert [s["action"] for s in job["steps"]][:2] == ["adapter.image", "workload.deploy"]
    reach = job["steps"][0]["effect"].rsplit("may reach: ", 1)[1]
    assert reach.split(", ") == ["pypi.org", "github.com"]
    approve(client, job)
    done = wait(
        client,
        f"/api/jobs/{job['id']}",
        lambda d: d["job"]["state"] in ("succeeded", "failed", "rolled_back"),
    )
    assert done["job"]["state"] == "succeeded", done
    adapter = client.get("/api/catalog/notes").json()
    assert adapter["services"][0]["image_id"].startswith("sha256:")
    assert adapter["built"][0]["commit"] == COMMIT
    w = client.rt.store.get("workload", "notes")
    assert w["services"][0]["image_id"] == adapter["services"][0]["image_id"]


def test_the_new_version_of_an_approved_adapter_is_built_on_its_own(client):
    """A service's own adapter whose build commit moved: its waiting version is built
    and tried in a sandbox, without touching the approved one."""
    from opstend.workloads import pending
    from settings_jobs import saved
    from test_builder import approve, wait

    data = source_adapter() | {"status": "approved"}
    client.rt.store.put("adapter", "notes", Adapter.model_validate(data).model_dump(mode="json"))
    before = client.rt.store.get("adapter", "notes")
    waits = source_adapter(commit=OTHER) | {"version": "1.1.0", "status": "draft"}
    client.rt.store.put(
        pending.KIND, "notes", Adapter.model_validate(waits).model_dump(mode="json")
    )
    path = "/api/catalog/notes/build-hosts?pending_version=true"
    saved(client, client.put(path, json={"hosts": ["pypi.org", "github.com"]}))
    assert client.rt.store.get(pending.KIND, "notes")["build"]["egress_hosts"] == [
        "pypi.org",
        "github.com",
    ]
    body = {"adapter": "notes", "id": "next", "name": "Next", "pending": True}
    job = client.post("/api/workloads", json=body).json()
    step = job["steps"][0]
    assert step["action"] == "adapter.image" and step["params"]["pending"] is True
    assert OTHER[:12] in step["effect"] and step["effect"].endswith("pypi.org, github.com")
    approve(client, job)
    done = wait(
        client,
        f"/api/jobs/{job['id']}",
        lambda d: d["job"]["state"] in ("succeeded", "failed", "rolled_back"),
    )
    assert done["job"]["state"] == "succeeded", done
    built = client.rt.store.get(pending.KIND, "notes")
    assert built["services"][0]["image_id"].startswith("sha256:")
    assert built["status"] == "tested"
    assert client.rt.store.get("adapter", "notes") == before


@pytest.fixture
def client():
    from test_builder import client as make

    yield from make.__wrapped__()


async def test_a_build_on_a_host_behind_the_directory_names_its_dns_servers():
    """The build's networks ask the servers the host had before the Directory, which
    answers only its own zone: otherwise the build's proxy reaches no host at all."""
    host = FakeHost()
    outcome = await image.build(  # type: ignore[arg-type]
        host, request(), CONTAINERFILE, "linux:a", dns=["192.0.2.53"]
    )
    assert outcome.ok, outcome.error
    created = [c for c in host.calls if c[:3] == ["podman", "network", "create"]]
    assert created and all(c[c.index("--dns") + 1] == "192.0.2.53" for c in created)


async def test_a_build_elsewhere_names_no_dns_servers():
    host = FakeHost()
    await image.build(host, request(), CONTAINERFILE, "linux:a")  # type: ignore[arg-type]
    created = [c for c in host.calls if c[:3] == ["podman", "network", "create"]]
    assert created and not any("--dns" in c for c in created)
