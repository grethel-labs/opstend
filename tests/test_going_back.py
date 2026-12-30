"""Going back to an earlier version names what that version would not keep (#709)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from opstend import cli
from opstend.core.store import Store
from opstend.updates import selfupdate
from opstend.workloads import going_back, holdback
from test_selfupdate import release, updater

INSTALLER = Path(__file__).resolve().parent.parent / "packaging/install.sh"
SECRET = "a-value-nobody-must-see"


def _store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "state.db")
    store.put("publication", "p", {
        "id": "p", "hostname": "app.example.org", "public": False, "access": ["10.0.0.0/8"],
        "paths": [{"path": "/admin", "mode": "blocked"}],
        "upstream_trust": {"check": "certificate", "pem": SECRET},
        "sign_in": {"mode": "required"},
    })  # fmt: skip
    store.put("workload", "w", {
        "id": "w", "name": "Notes", "closed_off": {"web": {}},
        "definition": {"settings": [{"name": "pw", "hash": "bcrypt", "value": SECRET}]},
    })  # fmt: skip
    store.put("user", "u", {"id": "u", "name": "ann", "second_factor": {"secret": SECRET}})
    return store


def _lost(tmp_path: Path, target: str) -> set[tuple[str, str]]:
    return set(going_back.lost(going_back.Reader(tmp_path / "state.db"), target))


def test_every_loss_is_named_by_what_a_person_knows(tmp_path):
    _store(tmp_path)
    assert _lost(tmp_path, "0.13.0") == {
        ("app.example.org", "paths"),
        ("app.example.org", "certificate"),
        ("app.example.org", "sign-in"),
        ("app.example.org", "access"),
        ("Notes", "closed-off"),
        ("Notes", "unreadable"),
        ("ann", "second-factor"),
    }


def test_a_limited_name_behind_an_entry_in_a_machine_is_named_with_the_way_out(tmp_path):
    store = _store(tmp_path)
    assert ("app.example.org", "caller") not in _lost(tmp_path, "1.213.5")
    store.put("workload", "e", {"id": "e", "adapter": "caddy", "guest": {"server": "node-a"}})
    assert ("app.example.org", "caller") in _lost(tmp_path, "1.213.5")
    assert ("app.example.org", "caller") not in _lost(tmp_path, "1.213.6")
    told = going_back.said([("app.example.org", "caller")])
    assert "app.example.org" in told and "everyone who reaches the public entry" in told
    assert "back to its server first" in told and "sign in" in told


def test_only_what_the_version_asked_for_does_not_know(tmp_path):
    _store(tmp_path)
    assert _lost(tmp_path, "1.119.0") == {
        ("app.example.org", "paths"),
        ("app.example.org", "certificate"),
        ("Notes", "unreadable"),
    }
    assert _lost(tmp_path, "1.124.0") == set()


def test_a_waiting_change_that_asks_for_a_proof_is_named(tmp_path):
    store = _store(tmp_path)
    step = {"params": {"asks": "password"}}
    store.put("job", "job-1", {"id": "job-1", "state": "awaiting_approval", "steps": [step]})
    store.put("job", "job-2", {"id": "job-2", "state": "succeeded", "steps": [step]})
    assert ("job-1", "proof") in _lost(tmp_path, "1.161.0")
    assert ("job-2", "proof") not in _lost(tmp_path, "1.161.0")
    assert ("job-1", "proof") not in _lost(tmp_path, "1.162.0")


def test_a_chosen_memory_limit_is_named(tmp_path):
    store = _store(tmp_path)
    store.put("workload", "m", {"id": "m", "name": "Docs", "memory": {"web": 3072}})
    assert ("Docs", "memory") in _lost(tmp_path, "1.214.0")
    assert ("Docs", "memory") not in _lost(tmp_path, "1.215.0")
    assert "Docs" in going_back.said([["Docs", "memory"]])


def test_an_application_kept_from_the_local_network_is_named(tmp_path):
    store = _store(tmp_path)
    store.put("workload", "l", {"id": "l", "name": "Home", "network": {"lan": True}})
    assert ("Notes", "local-network") in _lost(tmp_path, "0.7.0")
    assert ("Home", "local-network") not in _lost(tmp_path, "0.7.0")
    assert ("Notes", "local-network") not in _lost(tmp_path, "0.7.1")


def test_reading_changes_nothing_and_cannot_write(tmp_path):
    _store(tmp_path)
    reader = going_back.Reader(tmp_path / "state.db")
    with pytest.raises(Exception, match="readonly"):
        reader._db.execute("DELETE FROM docs")


def test_the_command_prints_names_and_never_a_value(tmp_path, capsys):
    _store(tmp_path)
    config = tmp_path / "opstend.yaml"
    config.write_text(f"data_dir: {tmp_path}\n")
    assert cli.main(["newer-settings", "--than", "1.0.0", "--config", str(config)]) == 0
    out = capsys.readouterr().out
    assert "app.example.org: " in out and "Notes: " in out
    assert SECRET not in out


def test_the_command_says_that_it_cannot_tell_without_a_store(tmp_path):
    config = tmp_path / "opstend.yaml"
    config.write_text(f"data_dir: {tmp_path}\n")
    command = ["newer-settings", "--than", "1.0.0", "--config", str(config)]
    assert cli.main(command) == cli.CANNOT_TELL
    assert not (tmp_path / "state.db").exists()


def test_every_setting_held_back_from_older_nodes_has_a_version():
    from opstend.entry import paths, trust
    from opstend.workloads import ingress, subscribed

    held = [feature for _, feature, _ in holdback._kept()]
    held += [feature for _, feature in holdback._setting_keys()]
    held += [paths.FEATURE, trust.FEATURE, ingress.PROXY_FEATURE]
    held += [subscribed.BINDING_FEATURE, subscribed.HIDDEN_NAMES_FEATURE]
    missing = sorted(set(held) - set(going_back.SINCE))
    assert not missing, (
        f"add to going_back.SINCE the first release that knows: {missing}; and, if losing it "
        "makes something more open than an unreadable application, a finder in going_back.lost"
    )


def test_an_update_that_goes_back_writes_down_what_is_lost(tmp_path, monkeypatch):
    up, layout = updater(tmp_path, "something else", monkeypatch, [])
    asked = []

    def told(release_dir, version, run=None):
        asked.append((release_dir.name, version))
        return [["app.example.org", "paths"]]

    monkeypatch.setattr(selfupdate, "lost_by_going_back", told)
    with pytest.raises(selfupdate.UpdateError):
        up.apply(release("0.2.0"), "https://x")
    assert asked == [("0.2.0", "0.1.0")]
    assert selfupdate.read_result(tmp_path)["lost"] == [["app.example.org", "paths"]]
    assert layout.active_version() == "0.1.0"


def test_the_way_back_is_taken_when_the_question_fails(tmp_path):
    def broken(*args, **kwargs):
        raise subprocess.CalledProcessError(2, "opstend")

    assert selfupdate.lost_by_going_back(tmp_path, "0.1.0", run=broken) == []


def _installer(
    tmp_path: Path, *, told: str | None, running: bool, lose=False, to="1.0.0", now="2.0.0",
    stored=True,
):  # fmt: skip
    """Run the installer's own check before going back, with `now` the current release
    (whose Python is broken: the comparison must not need it)."""
    text = INSTALLER.read_text()
    block = text[text.index("running() {") : text.index("# uv and a standalone Python")]
    current = tmp_path / "releases" / now / "bin"
    current.mkdir(parents=True)
    (tmp_path / "current").symlink_to(tmp_path / "releases" / now)
    if stored:
        (tmp_path / "state.db").write_text("")
    opstend = current / "opstend"
    body = "exit 2" if told is None else f"printf '%s' '{told}'"
    opstend.write_text(f"#!/bin/sh\n{body}\n")
    opstend.chmod(0o755)
    script = (
        'set -eu\nsay() { echo "$*"; }\ndie() { echo "DIE $*"; exit 3; }\n'
        f'PREFIX="{tmp_path}"; CONF="{tmp_path}"; DATA="{tmp_path}"; INIT=systemd; '
        f'VERSION="{to}"; LOSE={"yes" if lose else "no"}\n'
        f"systemctl() {{ return {0 if running else 1}; }}\n{block}\necho went-on\n"
    )
    done = subprocess.run(
        [shutil.which("sh") or "sh", "-c", script], capture_output=True, text=True, check=False
    )
    return done.stdout + done.stderr


needs_sh = pytest.mark.skipif(not shutil.which("sh"), reason="needs a POSIX shell")


@needs_sh
@pytest.mark.parametrize(
    ("told", "running", "lose", "goes"),
    [
        ("app: the paths would be open", True, False, False),
        ("app: the paths would be open", True, True, True),
        ("", True, False, True),  # nothing to lose
        (None, True, False, False),  # the command is not there or cannot tell
        ("", False, False, False),  # not running
        ("", False, True, True),  # the way back in an emergency stays open
    ],
)
def test_the_installer_goes_back_only_knowingly(tmp_path, told, running, lose, goes):
    out = _installer(tmp_path, told=told, running=running, lose=lose)
    assert ("went-on" in out) == goes
    assert ("DIE" in out) == (not goes)
    if told:
        assert told in out


@needs_sh
@pytest.mark.parametrize(
    ("now", "to", "asks"),
    [
        ("2.0.0", "3.0.0", False),
        ("2.0.0", "2.0.0", False),  # a repair
        ("1.10.0", "1.9.0", True),
        ("1.2.0", "1.2.0-rc1", True),
        ("1.2.0-rc1", "1.2.0", False),
    ],
)
def test_the_installer_asks_only_on_the_way_back(tmp_path, now, to, asks):
    out = _installer(tmp_path, told=None, running=False, now=now, to=to)
    assert ("DIE" in out) == asks


@needs_sh
def test_a_machine_that_stores_nothing_is_not_asked(tmp_path):
    assert "went-on" in _installer(tmp_path, told=None, running=False, stored=False)


@needs_sh
@pytest.mark.parametrize(
    "written", ["{}", '"{}"', "'{}'", "{}  # where it is", '"{}" # where', "{}   "]
)
def test_the_installer_finds_the_data_however_the_path_is_written(tmp_path, written):
    elsewhere = tmp_path / "data"
    elsewhere.mkdir()
    (elsewhere / "state.db").write_text("")
    (tmp_path / "opstend.yaml").write_text(f"data_dir: {written.format(elsewhere)}\n")
    out = _installer(tmp_path, told=None, running=False, stored=False)
    assert "DIE" in out


def test_the_list_of_a_node_reaches_the_cluster_bounded():
    from opstend.cluster.node import _update_result

    told = json.loads('{"version": "1", "ok": false, "lost": [["a\\nb", "paths"], "x", [1]]}')
    assert _update_result(told)["lost"] == [["a b", "paths"]]
