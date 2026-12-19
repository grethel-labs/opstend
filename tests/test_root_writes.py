"""Root writes into the data directory, which the service user owns. If that user were
taken over, a symbolic link it planted there must not make root write, hand over or
remove a file elsewhere.
"""

import argparse
import os
import stat
from pathlib import Path

import pytest

from opstend import cli, service_folder
from opstend.disaster import cli as disaster_cli


@pytest.fixture
def data(tmp_path, monkeypatch):
    """A data directory, and `cli` acting as root on it."""
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    config = tmp_path / "opstend.yaml"
    config.write_text(f"data_dir: {folder}\n")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(cli, "_on_terminal", lambda: True)
    monkeypatch.setattr(cli, "_show_secret", lambda text: None)
    monkeypatch.setattr(cli, "RESET_WAIT", 0.2)
    monkeypatch.setattr(cli, "RESET_TAKEN_WAIT", 0.2)
    return folder


@pytest.fixture
def victim(tmp_path):
    """What root must never touch: a folder and a file outside the data directory."""
    folder = tmp_path / "etc"
    folder.mkdir(mode=0o755)
    file = folder / "passwd"
    file.write_text("root:x:0:0::/root:/bin/sh\n")
    file.chmod(0o644)
    return folder


def untouched(victim: Path) -> None:
    assert sorted(p.name for p in victim.iterdir()) == ["passwd"]
    assert (victim / "passwd").read_text() == "root:x:0:0::/root:/bin/sh\n"
    assert stat.S_IMODE(victim.stat().st_mode) == 0o755
    assert stat.S_IMODE((victim / "passwd").stat().st_mode) == 0o644


def second_factor_off(data: Path) -> int:
    config = str(data.parent / "opstend.yaml")
    return cli._second_factor_off(argparse.Namespace(user="anna", config=config))


def emergency_reset(data: Path) -> int:
    config = str(data.parent / "opstend.yaml")
    return cli._emergency_reset(argparse.Namespace(user=None, confirm="reset", config=config))


def test_second_factor_off_leaves_its_request(data):
    assert second_factor_off(data) == 0
    request = data / "requests" / "second-factor-off"
    assert request.read_text() == "anna\n"
    assert stat.S_IMODE((data / "requests").stat().st_mode) == 0o700
    assert stat.S_IMODE(request.stat().st_mode) == 0o600
    # Once more, as after a request the service has not taken yet.
    assert second_factor_off(data) == 0
    assert request.read_text() == "anna\n"


def test_second_factor_off_refuses_a_linked_requests_folder(data, victim, capsys):
    (data / "requests").symlink_to(victim)
    assert second_factor_off(data) == 1
    assert "link" in capsys.readouterr().err
    untouched(victim)


def test_second_factor_off_never_writes_through_a_linked_request(data, victim):
    (data / "requests").mkdir(mode=0o700)
    (data / "requests" / "second-factor-off").symlink_to(victim / "passwd")
    assert second_factor_off(data) == 0
    untouched(victim)
    request = data / "requests" / "second-factor-off"
    assert not request.is_symlink() and request.read_text() == "anna\n"


def test_emergency_reset_refuses_a_linked_requests_folder(data, victim, capsys):
    (data / "requests").symlink_to(victim)
    assert emergency_reset(data) == 1
    untouched(victim)


def test_emergency_reset_never_reads_or_removes_through_links(data, victim):
    (data / "requests").mkdir(mode=0o700)
    (data / "requests" / "emergency-reset.answer").symlink_to(victim / "passwd")
    assert emergency_reset(data) == 1  # no service answers here
    untouched(victim)
    assert not [p for p in (data / "requests").iterdir() if p.name.startswith("emergency-reset.")]


def test_a_linked_data_directory_is_followed_only_through_folders_root_trusts(
    tmp_path, data, victim
):
    """The configured path may be a link (made by root). A folder above the data
    directory that others may change is refused: a link there could be swapped."""
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    moved = shared / "data"
    data.rename(moved)
    Path(data).symlink_to(moved)
    with pytest.raises(service_folder.Unsafe):
        service_folder.Folder.data_dir(data)
    shared.chmod(0o755)
    with service_folder.Folder.data_dir(data) as folder:
        assert folder.uid == moved.stat().st_uid


def test_a_folder_that_belongs_to_someone_else_is_refused(data, monkeypatch):
    (data / "requests").mkdir(mode=0o700)
    real = os.fstat

    def other_owner(fd):
        found = real(fd)
        if stat.S_ISDIR(found.st_mode) and found.st_ino == (data / "requests").stat().st_ino:
            return os.stat_result((found.st_mode, found.st_ino, *found[2:4], 4242, *found[5:]))
        return found

    monkeypatch.setattr(service_folder.os, "fstat", other_owner)
    with service_folder.Folder.data_dir(data) as folder, pytest.raises(service_folder.Unsafe):
        folder.folder("requests")


def test_disaster_recovery_refuses_links_where_it_writes(data, victim):
    (data / "cluster").mkdir()
    (data / "cluster" / "node.key").symlink_to(victim / "passwd")
    with pytest.raises(service_folder.Unsafe):
        disaster_cli._no_links(data)
    (data / "cluster" / "node.key").unlink()
    (data / "state.db").symlink_to(victim / "passwd")
    with pytest.raises(service_folder.Unsafe):
        disaster_cli._no_links(data)
    (data / "state.db").unlink()
    disaster_cli._no_links(data)
