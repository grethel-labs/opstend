"""Part 8b on the Directory's VM: `opstend directory-serve` installs FreeIPA in the pinned
container, opens its ports to the fleet only and never shows a password."""

import io
import json
import subprocess

import pytest
from pydantic import ValidationError

from opstend import agent, directory_serve, directory_vm
from opstend.directory_serve import Request

ADMIN = "A" * 30
MANAGER = "M" * 30
INSTALL = {"action": "install", "fqdn": "ipa01.ipa.home.arpa", "address": "10.0.0.20",
           "forwarders": ["10.0.0.1"], "clients": ["10.0.0.0/24", "10.213.0.0/24"],
           "admin_password": ADMIN, "manager_password": MANAGER}  # fmt: skip
PEM = "-----BEGIN CERTIFICATE-----\nY2E=\n-----END CERTIFICATE-----\n"


@pytest.fixture
def vm(tmp_path, monkeypatch):
    for name in ("QUADLET", "FIREWALL", "SYSCTL", "INSTALLED"):
        monkeypatch.setattr(directory_serve, name, tmp_path / name.lower())
    monkeypatch.setattr("opstend.workloads.hostprep.prepare", lambda: None)
    monkeypatch.setattr(directory_serve, "HOSTS", tmp_path / "hosts")
    (tmp_path / "hosts").write_text("127.0.0.1 localhost\n::1 localhost ip6-localhost\n")
    return tmp_path


class Host:
    """systemctl, podman and nft as the VM answers them."""

    def __init__(self, healthy=True, volume=False):
        self.calls: list[list[str]] = []
        self.inputs: list[str] = []
        self.healthy = healthy
        self.volume = volume

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        if "input" in kw:
            self.inputs.append(kw["input"])
        code, out = 0, ""
        if argv[:3] == ["podman", "healthcheck", "run"]:
            code = 0 if self.healthy else 1
        elif argv[:3] == ["podman", "volume", "exists"]:
            code = 0 if self.volume else 1
        elif argv[:2] == ["systemctl", "is-active"]:
            out = "active\n"
        elif argv[:2] == ["podman", "exec"]:
            out = PEM
        return subprocess.CompletedProcess(argv, code, out, "")


def test_the_container_pins_its_name_to_its_address_and_mounts_options_only_to_install():
    req = Request.model_validate(INSTALL).checked()
    first = directory_serve.quadlet(req, bootstrap=True)
    steady = directory_serve.quadlet(req, bootstrap=False)
    assert "AddHost=ipa01.ipa.home.arpa:10.0.0.20" in first
    assert directory_serve.IMAGE in first and "Network=host" in first and "ReadOnly=true" in first
    assert "Secret=directory-ipa-bootstrap" in first and "Secret=" not in steady
    assert ADMIN not in first + steady and MANAGER not in first + steady
    assert "Restart=on-failure" in steady and "podman volume exists" in steady


def test_install_options_name_the_realm_and_the_forwarders():
    options = directory_serve.install_options(Request.model_validate(INSTALL).checked())
    lines = options.splitlines()
    assert "--realm=IPA.HOME.ARPA" in lines and "--domain=ipa.home.arpa" in lines
    assert "--ip-address=10.0.0.20" in lines and "--reverse-zone=0.0.10.in-addr.arpa." in lines
    assert "--forwarder=10.0.0.1" in lines and "--forward-policy=only" in lines
    assert f"--admin-password={ADMIN}" in lines and f"--ds-password={MANAGER}" in lines


def test_the_firewall_opens_the_ports_to_the_fleet_only():
    rules = directory_serve.firewall(Request.model_validate(INSTALL).checked())
    assert "ip saddr { 10.0.0.0/24, 10.213.0.0/24 } tcp dport" in rules
    assert "tcp dport { 53, 80, 88, 389, 443, 464, 636 } drop" in rules


@pytest.mark.parametrize(
    "bad",
    [
        {**INSTALL, "admin_password": "short"},
        {**INSTALL, "manager_password": ADMIN},
        {**INSTALL, "admin_password": "A" * 29 + ";"},
        {**INSTALL, "clients": []},
        {**INSTALL, "fqdn": "ipa01"},
    ],
)
def test_requests_it_should_not_carry_out_are_refused(bad, vm):
    with pytest.raises((ValueError, ValidationError)):
        Request.model_validate(bad).checked()
    with pytest.raises(ValidationError):
        Request.model_validate({**INSTALL, "address": "8.8.8.8"})
    with pytest.raises(ValidationError):
        Request.model_validate({**INSTALL, "clients": ["0.0.0.0/0"]})


def test_install_passes_the_options_on_stdin_then_drops_them(vm):
    host = Host()
    out = directory_serve.handle(Request.model_validate(INSTALL), host, lambda s: None)
    assert out == {"state": "healthy", "installed": True, "ca_pem": PEM}
    assert host.inputs == [directory_serve.install_options(Request.model_validate(INSTALL))]
    assert not any(ADMIN in " ".join(c) or MANAGER in " ".join(c) for c in host.calls)
    dropped = max(i for i, c in enumerate(host.calls) if c[:3] == ["podman", "secret", "rm"])
    steady = host.calls.index(["systemctl", "restart", directory_serve.UNIT])
    assert dropped > steady  # the options go once the steady unit runs
    assert "Secret=" not in directory_serve.QUADLET.read_text()
    assert directory_serve.INSTALLED.exists()
    for path in (directory_serve.QUADLET, directory_serve.FIREWALL, directory_serve.SYSCTL):
        assert path.stat().st_mode & 0o077 == 0


def test_an_installed_realm_is_never_installed_again(vm):
    directory_serve.INSTALLED.write_text("{}\n")
    host = Host()
    req = Request.model_validate({**INSTALL, "admin_password": "", "manager_password": ""})
    out = directory_serve.handle(req, host, lambda s: None)
    assert out["installed"] is False and host.inputs == []
    assert not any(c[:2] == ["podman", "secret"] for c in host.calls)


def test_a_half_finished_install_starts_again_from_an_empty_volume(vm):
    host = Host(volume=True)
    directory_serve.handle(Request.model_validate(INSTALL), host, lambda s: None)
    assert ["podman", "volume", "rm", directory_serve.VOLUME] in host.calls


def test_an_unhealthy_directory_fails_and_the_options_are_still_dropped(vm, monkeypatch):
    host = Host(healthy=False)
    monkeypatch.setattr(directory_serve, "HEALTHY_WITHIN_S", 0)
    with pytest.raises(RuntimeError, match="did not become healthy"):
        directory_serve.handle(Request.model_validate(INSTALL), host, lambda s: None)
    assert host.calls[-1] == ["podman", "secret", "rm", directory_serve.SECRET]
    assert not directory_serve.INSTALLED.exists()


def test_the_command_never_shows_a_password(vm, monkeypatch, capsys):
    def leak(req, run=None, sleep=None):
        raise RuntimeError(f"ipa-server-install --admin-password={ADMIN} failed")

    monkeypatch.setattr(directory_serve, "handle", leak)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(INSTALL)))
    assert directory_serve.cli() == 1
    err = capsys.readouterr().err
    assert ADMIN not in err and "***" in err
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({**INSTALL, "fqdn": "x y"})))
    assert directory_serve.cli() == 2
    err = capsys.readouterr().err
    assert err.startswith("invalid request: fqdn") and ADMIN not in err


def test_the_agent_runs_it_as_root():
    assert "directory-serve" in agent.OPSTEND_COMMANDS


def test_a_newer_pinned_image_never_moves_an_installed_directory_by_itself(vm):
    older = "quay.io/freeipa/freeipa-server:almalinux-9@sha256:" + "a" * 64
    directory_serve.INSTALLED.write_text("{}\n")
    req = Request.model_validate({**INSTALL, "admin_password": "", "manager_password": ""})
    directory_serve.QUADLET.write_text(
        directory_serve.quadlet(req.checked(), bootstrap=False, image=older)
    )
    host = Host()
    directory_serve.handle(req, host, lambda s: None)
    assert f"Image={older}\n" in directory_serve.QUADLET.read_text()
    assert not any(c[:2] == ["systemctl", "restart"] for c in host.calls)


def test_a_new_directory_gets_the_mirrored_image_that_stays(vm):
    """quay.io removes a digest once its tag is rebuilt; the Directory project's copy stays."""
    assert directory_serve.IMAGE.startswith("ghcr.io/grethel-labs/directory-freeipa@sha256:")


# --- the ports FreeIPA needs (#1336) and what the installer says (#1335) ----------------


class Taken(Host):
    """A VM where something already listens."""

    def __init__(self, *listeners):
        super().__init__()
        self.listeners = listeners

    def __call__(self, argv, **kw):
        if argv[:1] == ["ss"]:
            self.calls.append(argv)
            out = "".join(
                f'LISTEN 0 128 {local} 0.0.0.0:* users:(("{name}",pid=7,fd=3))\n'
                for local, name in self.listeners
            )
            return subprocess.CompletedProcess(argv, 0, out, "")
        return super().__call__(argv, **kw)


@pytest.mark.parametrize("local", ["0.0.0.0:8443", "127.0.0.1:8443", "[::]:443", "*:8080"])
def test_a_taken_port_of_freeipa_stops_before_anything_is_installed(vm, local):
    host = Taken((local, "opstend"))
    port = local.rsplit(":", 1)[1]
    with pytest.raises(RuntimeError, match=rf"port {port} .*opstend"):
        directory_serve.handle(Request.model_validate(INSTALL), host, lambda s: None)
    assert not any(c[:2] == ["systemctl", "start"] for c in host.calls)
    assert not any(c[:3] == ["podman", "secret", "create"] for c in host.calls)


def test_what_does_not_get_in_the_way_of_freeipa_is_left_alone(vm):
    host = Taken(
        (directory_vm.NODE_WEB, "opstend"),
        ("0.0.0.0:47471", "opstend"),
        ("127.0.0.53%lo:53", "systemd-resolve"),
        ("0.0.0.0:22", "sshd"),
    )
    assert directory_serve.handle(Request.model_validate(INSTALL), host, lambda s: None)


def test_the_nodes_own_ports_are_none_of_freeipas():
    from opstend.onboarding.linux import CLUSTER_PORT

    web = int(directory_vm.NODE_WEB.rsplit(":", 1)[1])
    assert directory_vm.NODE_WEB.startswith("127.0.0.1:"), "nobody outside needs it"
    assert not {web, CLUSTER_PORT} & directory_serve.FREEIPA_PORTS
    assert 8443 in directory_serve.FREEIPA_PORTS
    assert set(map(int, directory_serve.TCP.split(", "))) <= directory_serve.FREEIPA_PORTS


LOG = (
    "2026-12-31T19:25:28Z DEBUG importing plugin module update_password\n"
    "2026-12-31T19:25:28Z DEBUG check_port_bindable: failed to bind to port 8443/TCP: "
    "[Errno 98] Address already in use\n"
    f"2026-12-31T19:25:28Z DEBUG args=['pki', '--password={ADMIN}'] failed\n"
    f"2026-12-31T19:25:28Z ERROR could not use '{ADMIN[:17]}\n"
    f'2026-12-31T19:25:28Z ERROR bind as cn=Directory Manager with "{MANAGER}" refused\n'
    "2026-12-31T19:25:28Z ERROR The ipa-server-install command failed. See /var/log/x\n"
)


def test_a_failed_installation_says_what_the_installer_said_without_a_password(vm, tmp_path):
    data = tmp_path / "volume"
    (data / "var/log").mkdir(parents=True)
    (data / "var/log/ipaserver-install.log").write_text("x" * 400_000 + "\n" + LOG)

    class Failing(Host):
        def __call__(self, argv, **kw):
            if argv[:3] == ["podman", "volume", "inspect"]:
                return subprocess.CompletedProcess(argv, 0, f"{data}\n", "")
            if argv[:2] == ["systemctl", "is-active"]:
                return subprocess.CompletedProcess(argv, 3, "failed\n", "")
            return super().__call__(argv, **kw)

    with pytest.raises(RuntimeError) as failed:
        directory_serve.handle(
            Request.model_validate(INSTALL), Failing(healthy=False), lambda s: None
        )
    said = str(failed.value)
    assert "failed to bind to port 8443/TCP" in said
    assert "AAAAAA" not in said and "MMMMMM" not in said
    assert len(said) <= 600
    assert "importing plugin" not in said


def test_a_failed_restore_never_quotes_the_installer_log_of_the_original(vm, tmp_path):
    """The log in the restored volume is that of the first installation: its reason is
    another one, and a restore knows no password that could be hidden in it."""
    data = tmp_path / "volume"
    (data / "var/log").mkdir(parents=True)
    (data / "var/log/ipaserver-install.log").write_text(
        "2026-01-02T03:04:05Z ERROR old reason Probe-9f3c1a7e\n"
    )

    class Failing(Host):
        def __call__(self, argv, **kw):
            if argv[:3] == ["podman", "volume", "inspect"]:
                return subprocess.CompletedProcess(argv, 0, f"{data}\n", "")
            if argv[:2] == ["systemctl", "is-active"]:
                return subprocess.CompletedProcess(argv, 3, "failed\n", "")
            return super().__call__(argv, **kw)

    settings = {k: v for k, v in INSTALL.items() if "password" not in k and k != "action"}
    request = Request(
        action="start-restored", **settings, image=directory_serve.IMAGE, image_id="a" * 64
    )
    with pytest.raises(RuntimeError) as failed:
        directory_serve.handle(request, Failing(healthy=False, volume=True), lambda s: None)
    said = str(failed.value)
    assert "did not become healthy" in said
    assert "old reason" not in said and "Probe-9f3c1a7e" not in said


# --- the VM's own name (#1327) --------------------------------------------------------


def test_the_containers_hosts_file_is_not_the_one_of_the_vm():
    """A line of the VM's /etc/hosts for its own name on the loopback address would come
    along, and ipa-server-install refuses that."""
    req = Request.model_validate(INSTALL).checked()
    for bootstrap in (True, False):
        unit = directory_serve.quadlet(req, bootstrap=bootstrap)
        assert "--hosts-file=none" in unit and "AddHost=ipa01.ipa.home.arpa:10.0.0.20" in unit


def test_an_installed_directory_is_not_restarted_for_the_new_argument(vm):
    req = Request.model_validate(INSTALL).checked()
    old = directory_serve.quadlet(req, bootstrap=False).replace(" --hosts-file=none", "")
    assert "--hosts-file" not in old
    directory_serve.QUADLET.write_text(old)
    directory_serve.INSTALLED.write_text("{}")
    host = Host()
    directory_serve.handle(req, host, lambda s: None)
    assert directory_serve.QUADLET.read_text() == old
    assert not any(c[:2] == ["systemctl", "restart"] for c in host.calls)


@pytest.mark.parametrize(
    "line",
    ["127.0.0.1 ipa01.ipa.home.arpa ipa01", "::1 localhost IPA01.ipa.home.arpa # cloud-init"],
)
def test_a_name_on_the_loopback_address_is_refused_before_anything_is_installed(vm, line):
    directory_serve.HOSTS.write_text(f"{line}\n10.0.0.20 ipa01.ipa.home.arpa\n")
    host = Host()
    with pytest.raises(RuntimeError, match=r"ipa01\.ipa\.home\.arpa.*/etc/hosts"):
        directory_serve.handle(Request.model_validate(INSTALL), host, lambda s: None)
    assert not any(c[:2] == ["systemctl", "start"] for c in host.calls)
    assert not any(c[:3] == ["podman", "secret", "create"] for c in host.calls)


def _failing(data, journal=""):
    class Failing(Host):
        def __call__(self, argv, **kw):
            if argv[:3] == ["podman", "volume", "inspect"]:
                return subprocess.CompletedProcess(argv, 0, f"{data}\n", "")
            if argv[:2] == ["systemctl", "is-active"]:
                return subprocess.CompletedProcess(argv, 3, "failed\n", "")
            if argv[:1] == ["journalctl"]:
                return subprocess.CompletedProcess(argv, 0, journal, "")
            return super().__call__(argv, **kw)

    return Failing(healthy=False)


def _said(tmp_path, log, journal=""):
    data = tmp_path / "volume"
    (data / "var/log").mkdir(parents=True)
    (data / "var/log/ipaserver-install.log").write_text(log)
    with pytest.raises(RuntimeError) as failed:
        directory_serve.handle(
            Request.model_validate(INSTALL), _failing(data, journal), lambda s: None
        )
    return str(failed.value)


def test_a_message_of_several_lines_is_said_whole_with_passwords_masked(tmp_path, vm):
    said = _said(
        tmp_path,
        "2027-01-01T00:00:00Z DEBUG ScriptError: Password policy is not met:\n"
        "the password of admin must not be 'Zk3-zzzzzzzzzzzzzzzzzzzzzzzzz'\n"
        f"or {ADMIN}\n"
        "2027-01-01T00:00:01Z DEBUG importing plugin module x\n"
        "2027-01-01T00:00:02Z ERROR The ipa-server-install command failed. See /var/log/x\n",
    )
    assert "Password policy is not met: the password of admin must not be" in said
    assert "zzzzzzzzzz" not in said and "AAAAAA" not in said
    assert "importing plugin" not in said


def test_an_installer_without_a_message_is_explained_by_what_it_printed(tmp_path, vm):
    """#1327: ipa-server-install raises an empty ScriptError and prints why only to its
    output, which is in the unit's journal."""
    said = _said(
        tmp_path,
        "2027-01-01T00:00:00Z DEBUG The ipa-server-install command failed, exception: "
        "ScriptError: \n"
        "2027-01-01T00:00:00Z ERROR The ipa-server-install command failed. See /var/log/x\n",
        "Checking DNS domain ipa.home.arpa., please wait ...\n"
        "The hostname resolves to the localhost address (127.0.0.1/::1)\n"
        "Please change your /etc/hosts file so that the hostname\n"
        "resolves to the ip address of your network interface.\n"
        "The ipa-server-install command failed. See /var/log/x\n",
    )
    assert "resolves to the localhost address" in said
    assert len(said) <= 700


# The end of a real installer log of a VM whose name was on the loopback address too
# (names and addresses changed, the traceback shortened).
LOOPBACK_LOG = r"""2026-12-31T21:56:46Z INFO Checking DNS domain example.test., please wait ...
2026-12-31T21:56:46Z DEBUG Name ipa01.example.test resolved to {UnsafeIPAddress('::1'), UnsafeIPAddress('127.0.0.1'), UnsafeIPAddress('10.0.0.20')}
2026-12-31T21:56:46Z DEBUG   File "/usr/lib/python3.9/site-packages/ipapython/admintool.py", line 219, in execute
    return_value = self.run()
  File "/usr/lib/python3.9/site-packages/ipaserver/install/dns.py", line 360, in install_check
    ip_addresses = get_server_ip_address(hostname, options.unattended,
  File "/usr/lib/python3.9/site-packages/ipaserver/install/installutils.py", line 531, in get_server_ip_address
    raise ScriptError()

2026-12-31T21:56:46Z DEBUG The ipa-server-install command failed, exception: ScriptError: 
2026-12-31T21:56:46Z ERROR The ipa-server-install command failed. See /var/log/ipaserver-install.log for more information
"""


def test_the_real_log_of_an_installer_that_refused_without_a_message(tmp_path, vm):
    said = _said(
        tmp_path,
        LOOPBACK_LOG,
        "The hostname resolves to the localhost address (127.0.0.1/::1)\n"
        "The ipa-server-install command failed. See /var/log/ipaserver-install.log\n",
    )
    assert "resolves to the localhost address" in said
    assert "site-packages" not in said
