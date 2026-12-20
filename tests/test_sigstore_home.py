"""Sigstore keeps its trust root in the user's data and cache directories. The service
user's home can be closed (`ProtectHome=yes`) or belong to someone else (a machine whose
first user is also called opstend); then every signature check failed with
PermissionError. OpsTend keeps them under its own data directory."""

import os
import stat

import pytest

from opstend.builder import published


@pytest.fixture
def closed_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    home.chmod(0)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    yield home
    home.chmod(stat.S_IRWXU)


def test_the_trust_root_is_kept_under_the_data_directory(closed_home, tmp_path):
    from sigstore._internal.tuf import TrustUpdater, _get_dirs

    data = tmp_path / "data"
    data.mkdir()
    published.keep_trust_root(data)
    assert os.environ["XDG_DATA_HOME"] == str(data / ".local" / "share")
    assert os.environ["XDG_CACHE_HOME"] == str(data / ".cache")
    metadata, targets = _get_dirs("https://tuf-repo-cdn.sigstore.dev")
    assert str(metadata).startswith(str(data)) and str(targets).startswith(str(data))
    # It works although the home cannot be read (offline: from the bundled root).
    TrustUpdater("https://tuf-repo-cdn.sigstore.dev", offline=True).get_trusted_root_path()


def test_directories_a_person_chose_stay(closed_home, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "mine"))
    published.keep_trust_root(tmp_path / "data")
    assert os.environ["XDG_CACHE_HOME"] == str(tmp_path / "mine")
