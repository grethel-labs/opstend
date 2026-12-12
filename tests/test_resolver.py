import io
import json
import subprocess

import pytest
from pydantic import ValidationError

from opstend import agent, resolver
from opstend.resolver import BEGIN, END, Request


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A host without systemd-resolved: names come from /etc/resolv.conf."""
    resolv = tmp_path / "resolv.conf"
    resolv.write_text("# from the installer\nnameserver 1.1.1.1\nsearch example.org\n")
    resolv.chmod(0o644)
    monkeypatch.setattr(resolver, "RESOLV", resolv)
    monkeypatch.setattr(resolver, "DROPIN", tmp_path / "resolved.conf.d" / "opstend-directory.conf")
    monkeypatch.setattr(
        resolver.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.96.0.10", 0))]
    )
    return resolv


WANT = Request(zone="ipa.home.arpa", servers=["10.96.0.10"], name="ipa01.ipa.home.arpa")


def test_the_directory_goes_first_and_the_old_servers_stay(host):
    out = resolver.apply(WANT)
    text = host.read_text()
    assert text.splitlines()[:4] == [
        BEGIN,
        "nameserver 10.96.0.10",
        "options timeout:1 attempts:2",
        END,
    ]
    assert "nameserver 1.1.1.1" in text and "search example.org" in text
    assert out == {"backend": "resolv.conf", "zone": "ipa.home.arpa", "resolved": ["10.96.0.10"]}
    assert host.stat().st_mode & 0o777 == 0o644  # every user still resolves names


def test_applying_twice_writes_one_block_and_off_removes_exactly_it(host):
    before = host.read_text()
    resolver.apply(WANT)
    resolver.apply(WANT)
    assert host.read_text().count(BEGIN) == 1
    resolver.apply(Request())
    assert host.read_text() == before


def test_a_linked_resolv_conf_of_another_program_is_left_alone(tmp_path, monkeypatch, host):
    other = tmp_path / "nm-resolv.conf"
    other.write_text("nameserver 192.168.1.1\n")
    host.unlink()
    host.symlink_to(other)
    with pytest.raises(RuntimeError, match="managed by another program"):
        resolver.apply(WANT)
    assert other.read_text() == "nameserver 192.168.1.1\n"


def test_with_systemd_resolved_a_routing_domain_is_set(tmp_path, monkeypatch, host):
    monkeypatch.setattr(resolver, "_resolved", lambda: True)
    ran = []
    monkeypatch.setattr(resolver.subprocess, "run", lambda argv, **kw: ran.append(argv))
    before = host.read_text()
    out = resolver.apply(WANT)
    assert resolver.DROPIN.read_text().splitlines()[-2:] == [
        "DNS=10.96.0.10",
        "Domains=~ipa.home.arpa",
    ]
    assert ran == [["systemctl", "restart", "systemd-resolved"]]
    assert out["backend"] == "resolved"
    assert resolver.DROPIN.stat().st_mode & 0o004  # readable by systemd-resolved's user
    assert host.read_text() == before
    resolver.apply(Request())
    assert not resolver.DROPIN.exists()


def test_an_unknown_name_still_answers(host, monkeypatch):
    def fail(*a, **k):
        raise OSError("no such name")

    monkeypatch.setattr(resolver.socket, "getaddrinfo", fail)
    assert resolver.apply(WANT)["resolved"] == []


@pytest.mark.parametrize(
    "bad",
    [
        {"zone": "ipa.home.arpa", "servers": ["1.1.1.1"]},
        {"zone": "ipa.home.arpa", "servers": ["127.0.0.1"]},
        {"zone": "ipa.home.arpa\nnameserver 1.1.1.1", "servers": ["10.96.0.10"]},
        {"zone": "ipa.home.arpa", "servers": ["10.96.0.10"], "options": "rotate"},
        {"zone": "x", "servers": ["10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4"]},
    ],
)
def test_requests_that_could_write_anything_else_are_refused(bad):
    with pytest.raises(ValidationError):
        Request.model_validate(bad)


def test_the_cli_reads_json_and_reports_failures(host, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(WANT.model_dump_json()))
    assert resolver.cli() == 0
    assert json.loads(capsys.readouterr().out)["resolved"] == ["10.96.0.10"]
    monkeypatch.setattr("sys.stdin", io.StringIO('{"zone": "a b"}'))
    assert resolver.cli() == 1


def test_resolved_restart_failure_is_reported(host, monkeypatch, capsys):
    monkeypatch.setattr(resolver, "_resolved", lambda: True)

    def fail(argv, **kw):
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(resolver.subprocess, "run", fail)
    monkeypatch.setattr("sys.stdin", io.StringIO(WANT.model_dump_json()))
    assert resolver.cli() == 1


def test_the_agent_runs_only_the_bare_command():
    owned = "/opt/opstend/current/bin/opstend"
    agent.check([owned, "resolver-apply"])
    for bad in (
        [owned, "resolver-apply", "--file", "/etc/passwd"],
        ["resolvectl", "dns", "eth0", "1.1.1.1"],
    ):
        with pytest.raises(PermissionError):
            agent.check(bad)
