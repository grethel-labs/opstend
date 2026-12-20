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


def test_platforms_without_a_standalone_python_use_the_distributions():
    """Regression: the install on 32-bit x86 failed on every release."""
    text = INSTALLER.read_text()
    fallback = text.split('if ! retry "$PREFIX/bin/uv" python install -q "$PYTHON"; then')[1]
    assert "sys.version_info < (3, 12)" in fallback.split("\nfi\n")[0]
    assert 'venv -q --python "$PYTHON"' in text and "python3-dev" in text


def test_releases_do_not_wait_for_the_slow_architecture_tests():
    """Regression: hours of emulation held back every following release."""
    import yaml

    workflows = INSTALLER.parent.parent / ".github/workflows"
    release = yaml.safe_load((workflows / "release.yml").read_text())["jobs"]
    assert not any("qemu" in str(job).lower() for job in release.values())
    assert "gh workflow run architectures.yml" in str(release["architectures"])


def test_arch_is_never_left_partly_upgraded():
    """Seen in the lab: the installer ran `pacman -Sy` and then installed single packages,
    a partial upgrade that Arch does not support and that can break the system."""
    calls = re.findall(r"pacman (-[A-Za-z]+)", INSTALLER.read_text())
    assert calls, "the installer installs on Arch"
    for flags in calls:
        if "y" in flags:
            assert "u" in flags, f"pacman {flags} refreshes without upgrading"


def test_the_service_user_gets_its_own_group_everywhere():
    """Seen in the lab: openSUSE does not make a group per user by default
    (USERGROUPS_ENAB no), and the install failed with "invalid group 'opstend'"."""
    line = next(x for x in INSTALLER.read_text().splitlines() if "useradd --system" in x)
    assert "--user-group" in line


def test_a_service_user_without_its_group_from_an_earlier_attempt_gets_one():
    text = INSTALLER.read_text()
    assert "! getent group opstend" in text and "usermod -g opstend opstend" in text


def test_a_running_firewalld_lets_the_cluster_and_the_web_app_in():
    """Seen in the lab: openSUSE runs firewalld, which refused the cluster port, so the
    new node joined but was never heard of ("the new host did not report")."""
    text = INSTALLER.read_text()
    block = text.split("firewall-cmd -q --state")[1].split("\nfi\n")[0]
    assert "--add-port=8443/tcp" in block and "--add-port=47471/tcp" in block
    assert "--permanent" in block and "--reload" in block


def test_the_installer_gives_up_on_a_new_release_that_does_not_answer_in_time():
    """Regression (lab): with the web port silent, each health check waited for TCP to
    give up, about two minutes, ten times over, before going back to the old release.
    """
    import re

    text = INSTALLER.read_text()
    loop = text.split("ok=no\n", 1)[1].split("\ndone\n", 1)[0]
    check = re.search(r"curl [^;]*https://127\.0\.0\.1:8443/api/session", loop).group(0)
    assert "--max-time" in check or re.search(r"(^| )-m ", check), check


def test_installer_repairs_existing_tls_permissions_without_rotating_the_pair(tmp_path):
    cert, key = tmp_path / "tls.crt", tmp_path / "tls.key"
    for path in (cert, key):
        path.write_text(path.name)
        path.chmod(0o600)
    config_block = (
        'if [ ! -f "$CONF/tls.key" ]; then\n'
        + INSTALLER.read_text()
        .split('if [ ! -f "$CONF/tls.key" ]; then\n', 1)[1]
        .split('\nif [ -n "$JOIN" ]; then', 1)[0]
    )
    # The test account cannot assign the installer files to the service account.
    script = 'set -eu; CONF="$1"; chown() { test "$1" = root:opstend; };\n' + config_block
    subprocess.run(["sh", "-c", script, "test", str(tmp_path)], check=True)  # noqa: S607
    for path in (cert, key):
        assert path.stat().st_mode & 0o777 == 0o640
        assert path.read_text() == path.name


def test_release_signing_retries_and_nothing_is_published_unsigned():
    """Regression (#264): Rekor answered HTTP 500 now and then and one failure ended the release."""
    import yaml

    workflows = INSTALLER.parent.parent / ".github/workflows"
    jobs = yaml.safe_load((workflows / "release.yml").read_text())["jobs"]
    steps = jobs["build"]["steps"]
    signing = [s for s in steps if "sigstore-python" in s.get("uses", "")]
    assert len(signing) == 3
    assert all(s.get("continue-on-error") is True for s in signing)
    last = next(i for i, s in enumerate(steps) if s is signing[-1])
    final = steps[last + 1]
    assert "exit 1" in final["run"] and "sign3.outcome" in final["if"]
    assert "build" in jobs["publish"]["needs"]


def test_the_service_starts_once_after_the_release_and_the_tls_pair_are_readable():
    """Found live: right after an install the service failed to start for about 40 s,
    first executing the release, then reading the certificate. Every permission is in
    place before the first start, and a fresh install starts each unit once."""
    text = INSTALLER.read_text()
    start = text.index("systemctl daemon-reload")
    for repair in (
        'chmod -R a+rX "$REL" "$PREFIX/python"',
        'chown root:opstend "$CONF/tls.key" "$CONF/tls.crt"',
        'chmod 0640 "$CONF/tls.key" "$CONF/tls.crt"',
    ):
        assert -1 < text.index(repair) < start, repair
    units = text[start:].split("\nelse\n", 1)[0]
    assert "--now" not in units, "enable, then one (re)start: not a start and a restart"
    assert units.count("systemctl restart opstend-agent.service opstend.service") == 1


def _core_choice(core: str, **env: str) -> str:
    """Run the installer's own choice of where the controller goes (`--core`)."""
    text = INSTALLER.read_text()
    block = text[text.index('GUEST="no"\nGUESTKIND="container"') :]
    block = block[: block.index("\nfi\n") + 4].replace("[ -d /etc/pve ]", "true")
    script = (
        'need() { return 0; }\ndie() { echo "DIE $*"; exit 3; }\n'
        f'JOIN="{env.get("JOIN", "")}"; APPLY=""; STAGE=no; INIT=systemd; CONF=/nonexistent\n'
        f'CORE="{core}"\n{block}\necho "$GUEST $GUESTKIND"\n'
    )
    done = subprocess.run(
        [shutil.which("sh") or "sh", "-c", script], capture_output=True, text=True, check=False
    )
    return (done.stdout + done.stderr).strip()


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a POSIX shell")
def test_a_new_install_on_proxmox_defaults_to_a_container_and_a_vm_can_be_chosen():
    assert _core_choice("") == "yes container"
    assert _core_choice("guest") == "yes container"
    assert _core_choice("vm") == "yes vm"
    assert _core_choice("host") == "no container"
    assert _core_choice("elsewhere").startswith("DIE --core takes guest, vm or host")
    # joining another OpsTend is never a new core
    assert _core_choice("guest", JOIN="x") == "no container"
