"""The new folder lies inside the damaged one (`superseded.folder`): what restic does to the
old repository, over SFTP, must leave the one inside alone (#1128)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SFTP = next(
    (p for p in ("/usr/lib/openssh/sftp-server", "/usr/libexec/openssh/sftp-server") if Path(p).exists()),
    None,
)  # fmt: skip
pytestmark = [
    pytest.mark.restic,
    pytest.mark.skipif(not shutil.which("restic") or SFTP is None, reason="needs restic and SFTP"),
]


def restic(repository: Path, *args: str) -> str:
    """restic over the SFTP protocol: the server program is run directly instead of ssh."""
    done = subprocess.run(
        [
            shutil.which("restic") or "restic",
            "-r",
            f"sftp:x:{repository}",
            "-o",
            f"sftp.command={SFTP}",
            "--no-cache",
            *args,
        ],
        env={**os.environ, "RESTIC_PASSWORD": "a test password"},
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def files(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_tidying_the_old_repository_leaves_the_one_inside_it_alone(tmp_path):
    old, data = tmp_path / "copies", tmp_path / "data"
    new = old / "2026-12-29"
    data.mkdir()
    restic(old, "init")
    for _number in range(2):
        (data / "f").write_bytes(os.urandom(200_000))
        restic(old, "backup", str(data))
    restic(new, "init")
    restic(new, "backup", str(data))
    before = files(new)

    restic(old, "forget", "--keep-last", "1", "--prune")
    restic(old, "check", "--read-data")

    assert files(new) == before
    restic(new, "check", "--read-data")
    assert restic(new, "snapshots", "--json").count('"short_id"') == 1
