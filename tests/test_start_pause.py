"""A service that keeps failing to start is restarted less and less often, and nothing that
starts it from outside waits (#778)."""

import json
import logging

import pytest

from opstend import start_pause

ERROR = "PermissionError: join code"


def fail(data, times, version="1.0.0", error=ERROR):
    return [start_pause.failed(data, error, version=version) for _ in range(times)]


def test_the_first_failures_are_retried_as_before_then_the_pause_grows_to_five_minutes(tmp_path):
    pauses = [f.pause for f in fail(tmp_path, 18)]
    assert pauses[:10] == [0] * 10, "an update and the installer wait about 90 seconds"
    assert pauses[10:] == [10, 20, 40, 80, 160, 300, 300, 300]


def test_only_a_new_error_is_told_in_full(tmp_path):
    first, second = fail(tmp_path, 2)
    assert not first.known and second.known
    assert not start_pause.failed(tmp_path, "OSError: other", version="1.0.0").known


def test_another_version_begins_again_and_so_does_the_one_taken_back_to(tmp_path):
    fail(tmp_path, 14)
    assert start_pause.failed(tmp_path, ERROR, version="1.1.0").pause == 0
    assert start_pause.failed(tmp_path, ERROR, version="1.0.0").pause == 0


def test_a_start_that_works_forgets_the_failures(tmp_path):
    fail(tmp_path, 14)
    start_pause.started(tmp_path)
    assert start_pause.failed(tmp_path, ERROR, version="1.0.0").pause == 0


@pytest.mark.parametrize("content", ["{", "[]", '{"version": "1.0.0", "count": "many"}', "\x00"])
def test_a_broken_record_counts_as_none(tmp_path, content):
    (tmp_path / start_pause.FILE).write_text(content)
    assert start_pause.failed(tmp_path, ERROR, version="1.0.0").pause == 0


def test_without_a_place_to_write_nothing_waits_and_nothing_else_fails(tmp_path):
    nowhere = tmp_path / "file"
    nowhere.write_text("")
    assert [f.pause for f in fail(nowhere, 15)] == [0] * 15
    start_pause.started(nowhere)


def test_while_it_pauses_it_is_not_running(tmp_path):
    fail(tmp_path, 11)
    assert start_pause.pausing(tmp_path)
    start_pause.started(tmp_path)
    assert not start_pause.pausing(tmp_path)
    (tmp_path / start_pause.FILE).write_text(json.dumps({"until": "soon"}))
    assert not start_pause.pausing(tmp_path)


def test_the_pause_happens_in_a_process_that_holds_nothing(tmp_path, monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(start_pause.os, "execv", lambda path, argv: ran.append(argv))
    fail(tmp_path, 10, version=start_pause.__version__)

    def broken():
        raise PermissionError("join code")

    assert start_pause.run(tmp_path, broken) == 1
    assert ran and ran[0][-2:] == ["10", "1"]
    assert "Next try in 10 seconds" in capsys.readouterr().err


def test_an_exit_of_the_web_server_keeps_its_status_and_a_restart_never_waits(
    tmp_path, monkeypatch
):
    ran = []
    monkeypatch.setattr(start_pause.os, "execv", lambda path, argv: ran.append(argv))
    fail(tmp_path, 10, version=start_pause.__version__)
    assert start_pause.run(tmp_path, lambda: 75) == 75
    assert not ran

    def startup_failed():
        logging.getLogger("uvicorn.error").error(
            "Traceback (most recent call last):\n  x\nOSError: in use\n"
        )
        raise SystemExit(3)

    assert start_pause.run(tmp_path, startup_failed) == 3
    assert ran[-1][-1] == "3"


def test_a_restart_for_an_update_neither_waits_nor_counts_also_after_many_failures(
    tmp_path, monkeypatch
):
    ran = []
    monkeypatch.setattr(start_pause.os, "execv", lambda path, argv: ran.append(argv))
    fail(tmp_path, 40, version=start_pause.__version__)
    before = (tmp_path / start_pause.FILE).read_text()
    for _ in range(20):
        assert start_pause.run(tmp_path, lambda: 75) == 75
    assert not ran and (tmp_path / start_pause.FILE).read_text() == before
