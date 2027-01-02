import re
import shlex
import shutil
import subprocess
import sys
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
    check = re.search(r"curl [^;]*https://127\.0\.0\.1:\$WEB_PORT/api/session", loop).group(0)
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


def _fetch(tmp_path: Path, answers: list[str], *args: str) -> tuple[int, str, list[str]]:
    """Run the installer's `fetch` against a fake curl that gives one answer per attempt.

    An answer is "CODE" or "CODE:RC"; every attempt first writes half a file, as a cut-off
    download would.
    """
    text = INSTALLER.read_text()
    start = text.index('FETCHED=""\nfetch() {')
    block = text[start : text.index("\n}\n", start) + 3]
    (tmp_path / "answers").write_text("\n".join(answers) + "\n")
    script = (
        'say() { echo "SAY $*"; }\ndie() { echo "DIE $*"; exit 3; }\n'
        'sleep() { echo "SLEEP $1"; }\n'
        "curl() {\n"
        '  out=""; while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift 2 ;; *) last="$1"; shift ;; esac; done\n'
        '  answer="$(head -n1 "$ANSWERS")"; sed -i 1d "$ANSWERS"; echo "$last" >> "$CALLS"\n'
        '  code="${answer%%:*}"; rc=0; case "$answer" in *:*) rc="${answer#*:}" ;; esac\n'
        '  printf "half" > "$out"; [ "$code" = 200 ] && [ "$rc" = 0 ] && printf "whole" > "$out"\n'
        '  printf "%s %s" "$code" "$last"; return "$rc"\n'
        "}\n"
        f'{block}\nfetch "$@"\necho "RETURNED $?"\n'
    )
    env = {
        "ANSWERS": str(tmp_path / "answers"),
        "CALLS": str(tmp_path / "calls"),
        "PATH": "/usr/bin:/bin",
    }
    done = subprocess.run(
        ["/bin/sh", "-c", script, "fetch", *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    calls = (tmp_path / "calls").read_text().split() if (tmp_path / "calls").exists() else []
    return done.returncode, done.stdout + done.stderr, calls


URL = "https://github.com/astral-sh/uv/releases/download/0.13.8/uv.tar.gz"


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs a POSIX shell")
def test_a_download_that_is_refused_for_a_while_is_tried_again(tmp_path):
    """Regression (#492): one 403 for uv stopped the install with only "curl: (22)"."""
    dest = tmp_path / "uv.tar.gz"
    rc, out, calls = _fetch(tmp_path, ["403", "503", "200"], URL, str(dest))
    assert rc == 0 and "RETURNED 0" in out
    assert len(calls) == 3 and "SLEEP 5" in out and "SLEEP 15" in out
    assert dest.read_text() == "whole"
    assert not (tmp_path / "uv.tar.gz.part").exists()


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs a POSIX shell")
def test_a_missing_file_stops_at_once_and_says_where_and_why(tmp_path):
    dest = tmp_path / "uv.tar.gz"
    rc, out, calls = _fetch(tmp_path, ["404"], URL, str(dest))
    assert rc == 3 and len(calls) == 1 and "SLEEP" not in out
    assert f"DIE could not download {URL}: HTTP 404" in out
    assert not dest.exists() and not (tmp_path / "uv.tar.gz.part").exists()


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs a POSIX shell")
def test_a_download_that_keeps_failing_gives_up_after_three_attempts(tmp_path):
    dest = tmp_path / "uv.tar.gz"
    rc, out, calls = _fetch(tmp_path, ["403", "403", "403"], URL, str(dest))
    assert rc == 3 and len(calls) == 3
    assert f"DIE could not download {URL}: HTTP 403 after 3 attempts" in out
    # it does not claim to know the cause
    assert "GitHub may limit downloads per address" in out
    rc, out, _ = _fetch(tmp_path, ["503", "502", "500"], URL, str(dest))
    assert rc == 3 and "HTTP 500 after 3 attempts" in out
    assert not dest.exists()


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs a POSIX shell")
def test_no_connection_is_tried_again_and_named(tmp_path):
    rc, out, calls = _fetch(tmp_path, ["000:6", "000:6", "000:7"], URL, str(tmp_path / "f"))
    assert rc == 3 and len(calls) == 3
    assert "no connection after 3 attempts (curl error 7" in out


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs a POSIX shell")
def test_a_cut_off_download_never_counts(tmp_path):
    """A 200 whose transfer broke off (curl error 18) leaves half a file: it is tried again,
    and if every attempt breaks off there is no file at all."""
    dest = tmp_path / "uv.tar.gz"
    rc, out, calls = _fetch(tmp_path, ["200:18", "200"], URL, str(dest))
    assert rc == 0 and len(calls) == 2 and dest.read_text() == "whole"
    dest.unlink()
    rc, out, calls = _fetch(tmp_path, ["200:18", "200:18", "200:18"], URL, str(dest))
    assert "the transfer broke off 3 times (curl error 18" in out
    assert rc == 3 and not dest.exists() and not (tmp_path / "uv.tar.gz.part").exists()
    dest.write_text("from an earlier run")
    rc, _, _ = _fetch(tmp_path, ["404"], URL, str(dest))
    assert rc == 3 and dest.read_text() == "from an earlier run"


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs a POSIX shell")
def test_an_optional_download_only_says_it_is_missing(tmp_path):
    rc, out, _ = _fetch(tmp_path, ["404"], URL, str(tmp_path / "sig"), "optional")
    assert rc == 0 and "RETURNED 1" in out and "DIE" not in out
    assert "going on without it" in out


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs a POSIX shell")
def test_the_message_never_shows_the_query_of_an_address(tmp_path):
    rc, out, _ = _fetch(tmp_path, ["404"], URL + "?token=s3cr3t", str(tmp_path / "f"))
    assert rc == 3 and "s3cr3t" not in out and f"could not download {URL}:" in out


def test_every_download_goes_through_fetch_and_nothing_is_checked_less():
    text = INSTALLER.read_text()
    body = text[text.index("\n}\n", text.index("fetch() {")) :]
    curls = [x.strip() for x in body.splitlines() if re.search(r"\bcurl\b", x)]
    # only the local health check calls curl itself
    assert len(curls) == 1 and "https://127.0.0.1:$WEB_PORT/" in curls[0], curls
    for check in (
        '|| die "uv does not match its checksum"',
        'sha256sum -c - >/dev/null) || die "checksum mismatch for $WHEEL"',
        '|| die "signature of SHA256SUMS is not valid"',
    ):
        assert check in text, check


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a POSIX shell")
@pytest.mark.parametrize(
    ("answer", "link", "hint"),
    [
        ('{"setup": true}', True, False),
        ('{"setup": false}', False, False),  # joined, or set up already (#916)
        ("<html>", False, True),  # no readable answer: no link on a guess
    ],
)
def test_the_setup_link_shows_only_while_the_node_is_fresh(tmp_path, answer, link, hint):
    text = INSTALLER.read_text()
    block = text[text.index("\nFRESH=no\n") :]
    (tmp_path / "setup-code").write_text("ABCD-EFGH-JKMN\n")
    (tmp_path / "bin").mkdir()
    python = tmp_path / "bin" / "python"
    python.write_text(
        f'#!/bin/sh\ncase "$*" in *ssl*) echo AA:BB ;; *) exec {sys.executable} "$@" ;; esac\n'
    )
    python.chmod(0o755)
    script = (
        f'DATA={tmp_path}; REL={tmp_path}; PREFIX=/opt/x; URL=https://h:8443; JOIN=""\n'
        'say() { printf "%s\\n" "$*"; }\n'
        f"SESSION={shlex.quote(answer)}\n" + block
    )
    out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout  # noqa: S607
    assert ("code=ABCD-EFGH-JKMN" in out) is link
    assert ("opstend setup-code" in out) is (link or hint)
    assert "https://h:8443" in out


def test_a_download_that_stands_still_is_given_up_and_tried_again():
    """Met in the lab: a transfer stopped half way and the installer waited for ever."""
    text = INSTALLER.read_text()
    line = re.search(r'answer="\$\(curl [^\n]*', text).group(0)
    assert "--speed-limit" in line and "--speed-time" in line


def _web_port(tmp_path, config: str) -> str:
    """What the installer's own line reads from a node's configuration."""
    conf = tmp_path / "opstend.yaml"
    conf.write_text(config)
    line = next(x for x in INSTALLER.read_text().splitlines() if x.startswith('WEB_PORT="$('))
    script = f'CONF="{tmp_path}"; {line}; printf "%s" "${{WEB_PORT:-8443}}"'
    out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True)  # noqa: S607
    return out.stdout


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a POSIX shell")
@pytest.mark.parametrize(
    ("config", "port"),
    [
        ("listen:\n  web: 0.0.0.0:8443\n", "8443"),
        ("listen:\n  web: 127.0.0.1:18443\n", "18443"),
        ('listen:\n  web: "0.0.0.0:9000"  # ours\n  cluster: 0.0.0.0:47471\n', "9000"),
        ("data_dir: /var/lib/opstend\n", "8443"),
    ],
)
def test_the_installer_checks_the_port_the_node_listens_on(tmp_path, config, port):
    assert _web_port(tmp_path, config) == port


def test_the_installer_takes_where_the_web_app_listens_and_assumes_8443_nowhere_else():
    text = INSTALLER.read_text()
    assert '--web) WEB="$2"' in text and "web: ${WEB:-0.0.0.0:8443}" in text
    assert "127.0.0.1:8443" not in text


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a POSIX shell")
@pytest.mark.parametrize(
    ("web", "shown", "not_shown"),
    [
        ("0.0.0.0:8443", "ready: https://10.0.0.9:8443", "only on this machine"),
        ("0.0.0.0:9443", "ready: https://10.0.0.9:9443", "only on this machine"),
        ("127.0.0.1:18443", "only on this machine: https://127.0.0.1:18443", "10.0.0.9"),
    ],
)
def test_the_last_line_names_an_address_that_answers(tmp_path, web, shown, not_shown):
    text = INSTALLER.read_text()
    block = text[text.index('\nWEB_HOST="$(') :]
    (tmp_path / "opstend.yaml").write_text(f"listen:\n  web: {web}\ndata_dir: /x\n")
    script = (
        f"CONF={tmp_path}; DATA={tmp_path}; ADDR=10.0.0.9; WEB_PORT={web.rpartition(':')[2]}\n"
        'JOIN=x; APPLY=""; CARRIED=""; SESSION=""; say() { printf "%s\\n" "$*"; }\n' + block
    )
    out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout  # noqa: S607
    assert shown in out and not_shown not in out, out


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a POSIX shell")
def test_a_refused_join_says_why_instead_of_a_silent_port(tmp_path):
    """#1327: a lost machine still listed under the same name; the installer only said
    that nothing answered on the web port."""
    text = INSTALLER.read_text()
    block = text[text.index('if [ "$ok" != "yes" ]; then') : text.index('\nWEB_HOST="$(')]
    why = "OpsTend could not join with the code in /x: A node named pve is still listed."
    (tmp_path / "journalctl").write_text(f'#!/bin/sh\necho "INFO x"\necho "ERROR opstend: {why}"\n')
    (tmp_path / "journalctl").chmod(0o755)
    script = (
        f'PATH={tmp_path}:$PATH; ok=no; PREV=""; JOIN=x; INIT=systemd; WEB_PORT=8443; AS_ROOT=""\n'
        'PREFIX=/opt/x; say() { printf "%s\\n" "$*"; }; die() { say "$*"; exit 1; }\n'
        'need() { command -v "$1" >/dev/null; }\n' + block
    )
    out = subprocess.run(["sh", "-c", script], capture_output=True, text=True)  # noqa: S607
    assert out.returncode == 1 and why in out.stdout, out.stdout
