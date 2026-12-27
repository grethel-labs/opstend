"""The unit drop-in of the boot gate: brought to every computer, and podman-restart is
never restarted for it, as its stop would stop every container."""

from pathlib import Path

from opstend.cluster.node import _address_note
from opstend.security import fleet
from opstend.updates import selfupdate

DROPIN = Path("podman-restart.service.d/opstend.conf")
SHIPPED = Path(__file__).parents[1] / "src/opstend/service/systemd" / DROPIN


def release(tmp_path):
    source = tmp_path / "release/lib/python3.12/site-packages/opstend/service/systemd"
    (source / DROPIN).parent.mkdir(parents=True)
    (source / DROPIN).write_text(SHIPPED.read_text())
    return tmp_path / "release"


def test_the_distributions_own_start_stays_as_it_is():
    text = SHIPPED.read_text()
    assert "ExecStart=" not in text
    # 77 and nothing else skips it: a failing, missing or slow OpsTend leaves it alone.
    assert "ExecCondition=/bin/sh -c 'timeout 3600 " in text and "[ $$? -ne 77 ]'" in text


def test_the_drop_in_is_put_beside_those_of_others_and_nothing_is_restarted(tmp_path, monkeypatch):
    units, ran = tmp_path / "units", []
    theirs = units / "podman-restart.service.d/mine.conf"
    theirs.parent.mkdir(parents=True)
    theirs.write_text("[Service]\nNice=5\n")
    monkeypatch.setattr(selfupdate.subprocess, "run", lambda argv, **kw: ran.append(argv))
    selfupdate.install_dropin(release(tmp_path), units)
    assert (units / DROPIN).read_text() == SHIPPED.read_text()
    assert theirs.read_text() == "[Service]\nNice=5\n"
    selfupdate.install_dropin(tmp_path / "release", units)
    assert ran == [["systemctl", "daemon-reload"]]  # once, and only that


def test_an_agent_that_starts_brings_it_to_a_computer_that_was_updated(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(selfupdate, "SYSTEMD", tmp_path)
    monkeypatch.setattr(selfupdate, "install_dropin", lambda release: seen.append(release))
    selfupdate.install_scripts(tmp_path / "release")
    assert seen == [tmp_path / "release"]


def test_rules_that_were_not_there_in_time_are_said_on_the_computer():
    assert _address_note({"boot_rules": "failed"}) == {"boot_rules": "failed"}
    nodes = [
        {"id": "a", "host_id": "linux:a", "name": "a", "address_note": {"boot_rules": "failed"}},
        {"id": "b", "host_id": "linux:b", "name": "b"},
    ]
    (found,) = fleet.boot_notices(nodes)
    assert found.target == "linux:a" and found.id == "boot-rules:linux:a"


def test_what_it_started_lives_on_when_the_unit_is_skipped():
    """Podman leaves conmon in the unit's cgroup. A skipped unit is stopped at once: by
    default systemd then kills all of it, 90 seconds after the boot."""
    assert "\nKillMode=process\n" in SHIPPED.read_text()
