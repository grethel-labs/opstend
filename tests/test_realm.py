import io
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from opstend import agent, realm
from opstend.realm import Request

CA = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
JOIN = {"action": "join", "server": "ipa01.ipa.home.arpa", "domain": "ipa.home.arpa",
        "realm": "IPA.HOME.ARPA", "ca_pem": CA, "otp": "Secret0ne"}  # fmt: skip


class Host:
    """subprocess.run on a host with apt-get and, once installed, the FreeIPA client."""

    def __init__(self, monkeypatch, tmp_path, client=True, fail=""):
        self.ran: list[list[str]] = []
        self.ca_seen = ""
        self.tools = {"apt-get", "kinit"} | ({realm.INSTALL} if client else set())
        self.fail = fail
        self.conf = tmp_path / "default.conf"
        monkeypatch.setattr(realm, "DEFAULT_CONF", self.conf)
        monkeypatch.setattr(realm, "fqdn", lambda: "cn-0001.home")
        monkeypatch.setattr(
            realm.shutil, "which", lambda t: f"/usr/bin/{t}" if t in self.tools else None
        )
        monkeypatch.setattr(realm.subprocess, "run", self.run)

    def run(self, argv, **kw):
        self.ran.append(argv)
        if argv[0] == "apt-get" and argv[1] == "install":
            self.tools.add(realm.INSTALL)
        if argv[0] == realm.INSTALL and "--uninstall" not in argv:
            self.ca_seen = Path(argv[argv.index("--ca-cert-file") + 1]).read_text()
            if self.fail:
                return subprocess.CompletedProcess(argv, 1, "", self.fail)
            self.conf.write_text("[global]\nrealm = IPA.HOME.ARPA\nserver = ipa01.ipa.home.arpa\n")
        if argv[0] == realm.INSTALL and "--uninstall" in argv:
            self.conf.unlink()
        return subprocess.CompletedProcess(argv, 0, "", "")


def test_join_keeps_the_host_name_and_time_and_removes_the_ca_file(monkeypatch, tmp_path):
    host = Host(monkeypatch, tmp_path)
    out = realm.apply(Request.model_validate(JOIN))
    assert out == {"fqdn": "cn-0001.home", "joined": True, "keytab": True}
    install = next(a for a in host.ran if a[0] == realm.INSTALL)
    assert "--hostname" not in install and "--no-ntp" in install and "--unattended" in install
    assert install[install.index("--server") + 1] == "ipa01.ipa.home.arpa"
    assert host.ca_seen == CA
    assert not Path(install[install.index("--ca-cert-file") + 1]).exists()
    assert ["kinit", "-k", "host/cn-0001.home@IPA.HOME.ARPA"] in host.ran


def test_the_client_is_installed_when_missing(monkeypatch, tmp_path):
    host = Host(monkeypatch, tmp_path, client=False)
    realm.apply(Request.model_validate(JOIN))
    assert ["apt-get", "install", "-y", "-q", "freeipa-client"] in host.ran


def test_joining_again_does_nothing_and_another_realm_is_refused(monkeypatch, tmp_path):
    host = Host(monkeypatch, tmp_path)
    realm.apply(Request.model_validate(JOIN))
    host.ran.clear()
    assert realm.apply(Request.model_validate(JOIN))["joined"] is False
    assert not any(a[0] == realm.INSTALL for a in host.ran)
    with pytest.raises(RuntimeError, match=r"already in the realm IPA\.HOME\.ARPA"):
        realm.apply(Request.model_validate({**JOIN, "realm": "OTHER.TEST"}))


def test_a_host_without_a_full_name_is_not_renamed(monkeypatch, tmp_path):
    Host(monkeypatch, tmp_path)
    monkeypatch.setattr(realm, "fqdn", lambda: "")
    with pytest.raises(RuntimeError, match="fully qualified name"):
        realm.apply(Request.model_validate(JOIN))


def test_the_one_time_password_never_comes_back(monkeypatch, tmp_path, capsys):
    Host(monkeypatch, tmp_path, fail="ERROR: password Secret0ne was refused")
    monkeypatch.setattr("sys.stdin", io.StringIO('{"action": "join", "server": "ipa01.ipa.home.arpa", '
                        '"domain": "ipa.home.arpa", "realm": "IPA.HOME.ARPA", "ca_pem": "' + CA.replace("\n", "\\n")
                        + '", "otp": "Secret0ne"}'))  # fmt: skip
    assert realm.cli() == 1
    err = capsys.readouterr().err
    assert "refused" in err and "Secret0ne" not in err
    monkeypatch.setattr(
        "sys.stdin", io.StringIO('{"action": "join", "otp": "Secret0ne with space"}')
    )
    assert realm.cli() == 1
    err = capsys.readouterr().err
    assert "otp" in err and "Secret0ne" not in err


def test_leave_puts_back_what_was_changed(monkeypatch, tmp_path):
    host = Host(monkeypatch, tmp_path)
    assert realm.apply(Request(action="leave")) == {"fqdn": "cn-0001.home", "left": False}
    realm.apply(Request.model_validate(JOIN))
    assert realm.apply(Request(action="leave"))["left"] is True
    assert [realm.INSTALL, "--uninstall", "--unattended"] in host.ran


def test_status(monkeypatch, tmp_path):
    Host(monkeypatch, tmp_path, client=False)
    assert realm.apply(Request(action="status")) == {
        "fqdn": "cn-0001.home", "enrolled": None, "client": False, "installable": True,
    }  # fmt: skip


@pytest.mark.parametrize(
    "bad",
    [
        {**JOIN, "server": "ipa01 --hostname x"},
        {**JOIN, "realm": "ipa.home.arpa; rm"},
        {**JOIN, "ca_pem": "not a certificate"},
        {**JOIN, "extra": "--hostname=x"},
        {"action": "rename"},
    ],
)
def test_requests_that_could_do_anything_else_are_refused(bad):
    with pytest.raises(ValidationError):
        Request.model_validate(bad)


def test_the_agent_runs_only_the_bare_command():
    owned = "/opt/opstend/current/bin/opstend"
    agent.check([owned, "realm-apply"])
    for bad in ([owned, "realm-apply", "--leave"], ["ipa-client-install", "--unattended"]):
        with pytest.raises(PermissionError):
            agent.check(bad)
