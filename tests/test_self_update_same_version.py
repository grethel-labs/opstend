"""Asked for the version that already runs (a leader that took over asks again about the
node that just updated itself): nothing to do, and no failure is written down."""

from __future__ import annotations

import argparse

import pytest

from opstend import __version__, cli
from opstend.updates import selfupdate


@pytest.fixture
def written(monkeypatch):
    results: list[tuple] = []
    monkeypatch.setattr(selfupdate.SelfUpdater, "find", lambda self, version: None)
    monkeypatch.setattr(selfupdate, "write_result", lambda *args: results.append(args))
    return results


def ask(version):
    return cli._self_update(
        argparse.Namespace(
            background=False, version=version, check=False, channel="stable", health_url=""
        )
    )


def test_the_running_version_is_already_there(written, capsys):
    assert ask(__version__) == 0
    assert written == [] and "up to date" in capsys.readouterr().out


def test_another_version_that_cannot_be_had_is_still_a_failure(written):
    assert ask("99999.0.0") == 1
    assert written and written[0][1:3] == ("99999.0.0", False)
