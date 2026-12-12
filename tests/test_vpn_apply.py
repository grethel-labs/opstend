"""Applying the WireGuard interface on a host: where the configuration goes for `wg`, and
what a failure says.

Found on an Ubuntu external host: its packaged AppArmor profile for `wg` lets it read
configuration only under /etc/wireguard, so a file in /run was denied even to root, and
the onboarding task showed a Python traceback without WireGuard's own words.
"""

import io
import stat
import subprocess
import sys

import pytest

from opstend import cli
from opstend.vpn import system

KEY = system.new_private_key()
PSK = system.new_preshared_key()
PUB = system.public_key(system.new_private_key())


def _peer() -> system.SystemConfig:
    return system.SystemConfig(
        role="peer",
        address="10.8.0.2/32",
        private_key=KEY,
        peers=[
            system.WgPeer(
                public_key=PUB,
                preshared_key=PSK,
                allowed_ips=["10.0.0.0/24"],
                endpoint="vpn.example.com:51820",
            )
        ],
    )


@pytest.fixture
def wg_dir(tmp_path, monkeypatch):
    folder = tmp_path / "etc" / "wireguard"
    folder.parent.mkdir()
    monkeypatch.setattr(system, "WG_DIR", folder)
    return folder


@pytest.mark.parametrize("sync", [False, True])
def test_the_configuration_is_read_from_the_wireguard_folder(wg_dir, monkeypatch, sync):
    """Ubuntu's AppArmor profile for `wg` allows /etc/wireguard; nothing else."""
    seen = {}

    def run(argv, **kw):
        path = system.Path(argv[-1])
        seen["argv"] = argv
        seen["parent"] = path.parent
        seen["mode"] = stat.S_IMODE(path.stat().st_mode)
        seen["text"] = path.read_text()
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(system, "_run", run)
    system._set_wireguard(_peer(), KEY, sync=sync)

    assert seen["argv"][:3] == ["wg", "syncconf" if sync else "setconf", system.IFACE]
    assert seen["parent"] == wg_dir
    assert seen["mode"] == 0o600, "the file holds the private key"
    assert f"PrivateKey = {KEY}" in seen["text"]
    assert stat.S_IMODE(wg_dir.stat().st_mode) == 0o700
    assert list(wg_dir.iterdir()) == [], "the key does not stay on disk"


def test_the_file_is_not_a_configuration_wg_quick_would_start(wg_dir, monkeypatch):
    """wg-quick starts /etc/wireguard/<name>.conf; ours is hidden and never such a name."""
    names = []
    monkeypatch.setattr(
        system,
        "_run",
        lambda argv, **kw: (
            names.append(system.Path(argv[-1]).name) or subprocess.CompletedProcess(argv, 0, "", "")
        ),
    )
    system._set_wireguard(_peer(), KEY, sync=False)
    assert names[0].startswith("."), names


def test_the_file_is_removed_when_wireguard_fails(wg_dir, monkeypatch):
    def fail(argv, **kw):
        raise system.CommandFailed(1, argv, stderr="fopen: Permission denied")

    monkeypatch.setattr(system, "_run", fail)
    with pytest.raises(system.CommandFailed, match="Permission denied"):
        system._set_wireguard(_peer(), KEY, sync=False)
    assert list(wg_dir.iterdir()) == []


def test_an_existing_folder_keeps_its_files(wg_dir, monkeypatch):
    """A person's own wg-quick configuration next to ours is left alone."""
    wg_dir.mkdir(mode=0o700)
    (wg_dir / "wg0.conf").write_text("[Interface]\n")
    monkeypatch.setattr(
        system, "_run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", "")
    )
    system._set_wireguard(_peer(), KEY, sync=True)
    assert [p.name for p in wg_dir.iterdir()] == ["wg0.conf"]


def test_a_failing_command_says_what_it_printed():
    with pytest.raises(system.CommandFailed) as caught:
        system._run([sys.executable, "-c", "import sys; sys.exit('fopen: Permission denied')"])
    assert "fopen: Permission denied" in str(caught.value)
    assert caught.value.returncode == 1


def test_a_failing_command_without_check_still_returns_its_result():
    res = system._run([sys.executable, "-c", "import sys; sys.exit(3)"], check=False)
    assert res.returncode == 3


def test_keys_in_what_wireguard_printed_are_hidden():
    """`wg` repeats a line it cannot parse; such a line could hold a key."""
    error = system.CommandFailed(
        1,
        ["wg", "setconf", system.IFACE, "/etc/wireguard/.x"],
        stderr=f"Line unrecognized: `PrivateKey={KEY}'\nConfiguration parsing error\n",
    )
    assert KEY not in str(error)
    assert "Configuration parsing error" in str(error)


def test_vpn_apply_prints_the_reason_instead_of_a_traceback(monkeypatch, capsys):
    def fail(cfg):
        raise system.CommandFailed(
            1,
            ["wg", "setconf", system.IFACE, "/etc/wireguard/.x"],
            stderr="fopen: Permission denied",
        )

    monkeypatch.setattr(system, "apply", fail)
    monkeypatch.setattr(sys, "stdin", io.StringIO(_peer().model_dump_json()))
    assert cli.main(["vpn-apply"]) == 1
    err = capsys.readouterr().err
    assert "fopen: Permission denied" in err and "wg setconf" in err
    assert "Traceback" not in err
    assert KEY not in err
