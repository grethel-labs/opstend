"""The files the root agent keeps itself (`opstend.agent_places`)."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from opstend import agent_places as places
from opstend import agent_rules

IMAGE = "a" * 64


def test_the_folders_of_root_lie_beside_the_one_of_the_service():
    assert Path(places.BUILDS).parent == Path("/var/lib")


def test_a_build_reads_the_folder_of_this_host():
    named, own = f"{agent_rules.BUILD_ROOT}/b1/src", f"{places.BUILDS}/b1/src"
    argv = ["podman", "build", "--rm", "--label=x=" + named, f"--file={named}/Dockerfile", named]
    assert places.with_own_folders(argv) == [
        "podman", "build", "--rm", "--label=x=" + named, f"--file={own}/Dockerfile", own,
    ]  # fmt: skip
    other = ["podman", "run", named]
    assert places.with_own_folders(other) == other


def save(folder: Path) -> list[str]:
    return ["podman", "image", "save", "--format=docker-archive",
            f"--output={folder}/{IMAGE}.tar", IMAGE]  # fmt: skip


def test_the_archive_for_the_scanner_is_a_new_file(tmp_path: Path):
    argv = save(tmp_path)
    with places.ready(argv) as command:
        assert command[:4] == argv[:4] and command[5:] == argv[5:]
        path = command[4].removeprefix("--output=")
        assert re.fullmatch(rf"/proc/{os.getpid()}/fd/[0-9]+", path)
        Path(path).write_text("layers")
    held = tmp_path / f"{IMAGE}.tar"
    assert held.read_text() == "layers" and held.stat().st_mode & 0o777 == 0o600
    assert not os.path.exists(path)  # closed again


@pytest.mark.parametrize("kind", ["link", "dangling", "file", "folder is a link", "no folder"])
def test_nothing_that_is_there_already_is_written_to(tmp_path: Path, kind: str):
    folder, other = tmp_path / "data", tmp_path / "other"
    other.write_text("as before")
    place = folder / f"{IMAGE}.tar"
    if kind == "folder is a link":
        (tmp_path / "elsewhere").mkdir()
        folder.symlink_to(tmp_path / "elsewhere")
    elif kind != "no folder":
        folder.mkdir()
    if kind == "link":
        place.symlink_to(other)
    elif kind == "dangling":
        place.symlink_to(tmp_path / "new")
    elif kind == "file":
        place.write_text("as before")
    with (
        pytest.raises(PermissionError, match="archive for the scanner"),
        places.ready(save(folder)),
    ):
        pytest.fail("it must not run")
    assert other.read_text() == "as before" and not (tmp_path / "new").exists()
    assert not list((tmp_path / "elsewhere").glob("*"))


def test_sources_of_an_earlier_version_are_removed_and_no_link_is_followed(tmp_path: Path):
    former = tmp_path / "data" / "builds"
    (former / "b1" / "src").mkdir(parents=True)
    places.drop_former_builds(str(former))
    assert not former.exists()
    kept = tmp_path / "kept"
    kept.mkdir()
    former.symlink_to(kept)
    places.drop_former_builds(str(former))
    assert kept.is_dir()
    places.drop_former_builds(str(tmp_path / "nowhere" / "builds"))
