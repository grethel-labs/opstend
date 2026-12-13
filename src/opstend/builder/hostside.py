"""What runs as root on a host for images built from source.

* `opstend build-source` fetches the source of one commit from GitHub into a folder of
  its own, or removes that folder again. Its input is a small JSON document on standard
  input; the address is put together here, never taken from the caller.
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
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

from opstend.agent_rules import BUILD_ROOT, BUILT_IMAGE
from opstend.forge import Repository

MAX_ARCHIVE = 512 * 1024 * 1024  # bytes of a source archive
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


def fetch(request: dict[str, Any], root: str = BUILD_ROOT, opener: Any = None) -> dict[str, Any]:
    build, owner, repo, commit = (
        str(request.get(k, "")) for k in ("build", "owner", "repo", "commit")
    )
    if not BUILD.fullmatch(build) or not COMMIT.fullmatch(commit):
        raise ValueError("invalid build request")
    if request.get("repository"):
        source = Repository.parse(str(request["repository"]))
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
    url = source.archive(commit)
    if opener is None and source.host != "github.com":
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


def remove(request: dict[str, Any], root: str = BUILD_ROOT) -> dict[str, Any]:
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
    request = json.loads(sys.stdin.buffer.read(64 * 1024) or b"{}")
    try:
        if request.get("action") == "fetch":
            answer = fetch(request)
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
