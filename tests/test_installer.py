import re
import shutil
import subprocess
from pathlib import Path

import pytest

INSTALLER = Path(__file__).resolve().parent.parent / "packaging/install.sh"


def test_os_release_cannot_overwrite_installer_settings():
    """Regression: sourcing os-release replaced VERSION=latest with "13 (trixie)"."""
    for line in INSTALLER.read_text().splitlines():
        stripped = line.strip()
        if re.match(r"(\.|source)\s+/etc/os-release", stripped):
            pytest.fail(f"os-release is sourced in the installer's own shell: {stripped}")


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a POSIX shell")
def test_reading_os_release_keeps_version(tmp_path):
    fake = tmp_path / "os-release"
    fake.write_text('PRETTY_NAME="Debian 13"\nVERSION="13 (trixie)"\nNAME="Debian"\n')
    line = next(
        x for x in INSTALLER.read_text().splitlines() if x.startswith('PRETTY_NAME="$(')
    ).replace("/etc/os-release", str(fake))
    script = (
        f'VERSION=latest; NAME=node1; {line}; printf "%s|%s|%s" "$VERSION" "$NAME" "$PRETTY_NAME"'
    )
    out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout  # noqa: S607
    assert out == "latest|node1|Debian 13"
