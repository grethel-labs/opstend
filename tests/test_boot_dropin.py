"""The unit drop-in of the boot gate: brought to every computer, and podman-restart is
never restarted for it, as its stop would stop every container."""

from pathlib import Path

from opstend.cluster.node import _address_note
from opstend.security import fleet
from opstend.updates import selfupdate

DROPIN = Path("podman-restart.service.d/opstend.conf")
UNITS = Path(__file__).parents[1] / "src/opstend/service/systemd"
SHIPPED = UNITS / DROPIN
OURS = "opstend-boot-containers.service"


def release(tmp_path):
    source = tmp_path / "release/lib/python3.12/site-packages/opstend/service/systemd"
    (source / DROPIN).parent.mkdir(parents=True)
    (source / DROPIN).write_text(SHIPPED.read_text())
    (source / OURS).write_text((UNITS / OURS).read_text())
    return tmp_path / "release"


def test_the_distributions_own_start_stays_as_it_is():
    text = SHIPPED.read_text()
    assert "ExecStart=" not in text
    # 77 and nothing else skips it: a failing, missing or slow OpsTend leaves it alone.
    assert "ExecCondition=/bin/sh -c 'timeout 120 " in text and "[ $$? -ne 77 ]'" in text


def test_the_drop_in_is_put_beside_those_of_others_and_nothing_is_restarted(tmp_path, monkeypatch):
    units, ran = tmp_path / "units", []
    theirs = units / "podman-restart.service.d/mine.conf"
    theirs.parent.mkdir(parents=True)
    theirs.write_text("[Service]\nNice=5\n")
    monkeypatch.setattr(selfupdate.subprocess, "run", lambda argv, **kw: ran.append(argv))
    selfupdate.install_dropin(release(tmp_path), units)
    assert (units / DROPIN).read_text() == SHIPPED.read_text()
    assert theirs.read_text() == "[Service]\nNice=5\n"
    assert (units / OURS).read_text() == (UNITS / OURS).read_text()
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


def test_one_container_that_does_not_start_takes_no_watcher_from_the_others():
    """#983. The distribution's own stop stays: it runs while the unit is active, which
    it now stays; only the processes that watch the containers are no longer ended. This
    replaces a test that allowed no KillMode here at all, as long as nobody had measured
    what a failed unit does to those processes and to stopping."""
    text = SHIPPED.read_text()
    assert "ExecStop" not in text
    assert "\nKillMode=process\n" in text and "\nSuccessExitStatus=125\n" in text


def test_our_unit_stops_what_it_started_as_the_distributions_would():
    text = (UNITS / OURS).read_text()
    assert "\nRemainAfterExit=true\n" in text and "[Install]" not in text
    assert "After=network-online.target" in text  # so it stops while the network is there
    assert "ExecStart=/opt/opstend/current/bin/opstend boot-containers\n" in text
    assert "--filter restart-policy=always --filter restart-policy=unless-stopped" in text
