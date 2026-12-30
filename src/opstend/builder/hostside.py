"""What runs as root on a host for images built from source.

* `opstend build-source` fetches the source of one commit from a code forge into a folder
  of its own, reads one file of it, or removes that folder again. Its input is a small JSON
  document on one line of standard input; the address is put together here, never taken
  from the caller. For a private repository a second line carries the read-only access
  token: it lives only in this process's memory, goes only to the forge it was registered
  for (never along a redirect to another host) and is never written, logged or passed to
  the build.
* `opstend volume-export image:<id>` and `volume-import image:<id>` carry a built image
  from one host to another over OpsTend's own connection between nodes (the one that
  carries volumes, with a one-time ticket from the leader): `podman save` as an OCI
  archive on one side, `podman load` on the other. The receiver checks that it got
  exactly the image of that ID and removes anything else.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

from opstend.agent_places import BUILDS, drop_former_builds
from opstend.agent_rules import BUILT_IMAGE
from opstend.forge import Repository

MAX_ARCHIVE = 512 * 1024 * 1024  # bytes of a source archive
MAX_FILE = 64 * 1024
MAX_FILES = 200_000
MAX_UNPACKED = 4 * 1024 * 1024 * 1024
CHUNK = 1024 * 1024
BUILD = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
COMMIT = re.compile(r"[0-9a-f]{40}")
IMAGE = re.compile(r"image:([0-9a-f]{64})")
PODMAN = "podman"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect of a download (GitHub hands the archive to another host), only over
    https. The token is an unredirected header: it never goes along to the next address."""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> Any:
        if not newurl.startswith("https://"):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Refused(ValueError):
    """The forge said no. The first word names why, so the host that asked can say it in
    the reader's language: `token`, `missing`, `certificate`, `forge`."""


def _opener(source: Repository, token: str, ca_pem: str) -> Any:
    context = ssl.create_default_context(cadata=ca_pem) if ca_pem else ssl.create_default_context()
    handler = urllib.request.build_opener(
        _Redirects(), urllib.request.HTTPSHandler(context=context)
    )
    header, value = source.header(token) if token else ("", "")

    def open_(url: str, timeout: float = 60) -> Any:
        if not url.startswith("https://"):
            raise Refused("forge address")
        request = urllib.request.Request(url)  # noqa: S310 - https only, checked above
        if header:
            request.add_unredirected_header(header, value)
        try:
            return handler.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise Refused("token") from None
            if exc.code == 404:
                raise Refused("missing") from None
            raise Refused(f"forge {exc.code}") from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, ssl.SSLError):
                raise Refused("certificate") from None
            raise Refused(f"forge {type(exc.reason).__name__}") from None

    return open_


def _members(tar: tarfile.TarFile) -> Iterator[tarfile.TarInfo]:
    """The archive's entries without GitHub's top folder (`<repo>-<commit>/`)."""
    count = total = 0
    for member in tar:
        count += 1
        total += max(member.size, 0)
        if count > MAX_FILES or total > MAX_UNPACKED:
            raise ValueError("the source is too large")
        top, _, rest = member.name.partition("/")
        if not rest or not top:
            continue
        member = member.replace(name=rest, deep=False)
        if member.islnk():
            linked = member.linkname.partition("/")[2]
            if not linked:
                continue
            member = member.replace(linkname=linked, deep=False)
        yield member


def fetch(
    request: dict[str, Any], root: str = BUILDS, opener: Any = None, token: str = ""
) -> dict[str, Any]:
    build, owner, repo, commit = (
        str(request.get(k, "")) for k in ("build", "owner", "repo", "commit")
    )
    if not BUILD.fullmatch(build) or not COMMIT.fullmatch(commit):
        raise ValueError("invalid build request")
    if request.get("repository"):
        source = Repository.parse(str(request["repository"]), str(request.get("kind", "")))
    elif NAME.fullmatch(owner) and NAME.fullmatch(repo):
        source = Repository.parse(f"https://github.com/{owner}/{repo}")
    else:
        raise ValueError("invalid build request")
    base = Path(root)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = base / build
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(mode=0o700)
    url = source.archive(commit, private=bool(token))
    if opener is None and (token or not source.known):
        # A forge of your own (or any with a token): its certificate may be one you made.
        opener = _opener(source, token, str(request.get("ca", "")))
    elif opener is None and source.host != "github.com":
        opener = urllib.request.build_opener(_NoRedirect()).open
    digest = hashlib.sha256()
    size = 0
    with tempfile.TemporaryFile(dir=folder) as archive:
        with (opener or urllib.request.urlopen)(url, timeout=60) as response:
            while chunk := response.read(CHUNK):
                size += len(chunk)
                if size > MAX_ARCHIVE:
                    raise ValueError("the source archive is too large")
                digest.update(chunk)
                archive.write(chunk)
        archive.seek(0)
        extracted = folder / "src"
        extracted.mkdir(mode=0o700)
        with tarfile.open(fileobj=archive, mode="r:gz") as tar:
            # The "data" filter refuses absolute paths, links that leave the folder,
            # devices, and clears set-ID bits.
            tar.extractall(extracted, members=_members(tar), filter="data")
    return {"sha256": digest.hexdigest(), "bytes": size}


def read(request: dict[str, Any], root: str = BUILDS) -> dict[str, Any]:
    """One file of the fetched source (the Containerfile), so a private repository is read
    on this host only, never by the host that leads."""
    build, path = str(request.get("build", "")), str(request.get("path", ""))
    if not BUILD.fullmatch(build) or not re.fullmatch(r"[\w.@+-]+(/[\w.@+-]+)*", path):
        raise ValueError("invalid build request")
    if ".." in path.split("/"):
        raise ValueError("invalid build request")
    top = Path(root) / build / "src"
    file = (top / path).resolve()
    if not file.is_relative_to(top.resolve()) or not file.is_file():
        raise ValueError("missing: the file is not in the repository")
    with file.open("rb") as handle:
        text = handle.read(MAX_FILE)
    return {"text": text.decode("utf-8", errors="replace")}


def remove(request: dict[str, Any], root: str = BUILDS) -> dict[str, Any]:
    build = str(request.get("build", ""))
    if not BUILD.fullmatch(build):
        raise ValueError("invalid build request")
    folder = Path(root) / build
    if folder.exists():
        shutil.rmtree(folder)
    return {"removed": True}


def cli_source() -> int:
    """`opstend build-source`: {"action": "fetch" | "remove", ...} on standard input."""
    if os.geteuid() != 0:
        print("must run as root", file=sys.stderr)
        return 1
    first, _, rest = sys.stdin.buffer.read(64 * 1024).partition(b"\n")
    request = json.loads(first or b"{}")
    drop_former_builds()
    try:
        if request.get("action") == "fetch":
            answer = fetch(request, token=rest.decode().strip())
        elif request.get("action") == "read":
            answer = read(request)
        elif request.get("action") == "remove":
            answer = remove(request)
        else:
            raise ValueError("unknown action")
    except (OSError, ValueError, tarfile.TarError) as exc:
        print(f"build-source: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(answer))
    return 0


# -- carrying a built image between hosts ------------------------------------------------


def image_id(name: str) -> str | None:
    """The 64 hex digits of `image:<id>`, or None for any other name."""
    found = IMAGE.fullmatch(name)
    return found.group(1) if found else None


def export(name: str, out: IO[bytes]) -> int:
    ident = image_id(name)
    if ident is None:
        raise ValueError("invalid image")
    out.flush()
    return subprocess.run(
        [PODMAN, "save", "--format", "docker-archive", ident], stdout=out, check=False
    ).returncode


def receive(name: str, options: dict[str, Any], stream: IO[bytes]) -> dict[str, Any]:
    ident = image_id(name)
    tag = str(options.get("image", ""))
    if ident is None or (tag and not BUILT_IMAGE.fullmatch(tag)):
        raise ValueError("invalid image")
    # What podman says goes to files: it cannot block while the archive streams in, and
    # standard input is closed only once (Python 3.12 flushes it again in communicate).
    with tempfile.TemporaryFile() as said, tempfile.TemporaryFile() as complained:
        with subprocess.Popen(
            [PODMAN, "load", "--quiet"], stdin=subprocess.PIPE, stdout=said, stderr=complained
        ) as load:
            assert load.stdin is not None  # noqa: S101 - asked for above
            try:
                with load.stdin:
                    while chunk := stream.read(CHUNK):
                        load.stdin.write(chunk)
            except BrokenPipeError:
                pass  # podman stopped reading; its exit code says why
            code = load.wait()
        said.seek(0)
        complained.seek(0)
        out, err = said.read(), complained.read()
    loaded = re.findall(r"[0-9a-f]{64}", out.decode(errors="replace"))
    if code != 0:
        raise RuntimeError(err.decode(errors="replace").strip()[-300:] or "podman load failed")
    for other in loaded:
        if other != ident:  # not what was asked for: it does not stay
            subprocess.run([PODMAN, "image", "rm", "--force", other], check=False)
    present = subprocess.run([PODMAN, "image", "exists", ident], check=False).returncode == 0
    if not present:
        raise RuntimeError("the image that arrived is not the one asked for")
    if tag:
        subprocess.run([PODMAN, "tag", ident, tag], check=False)
    return {"image_id": f"sha256:{ident}"}
