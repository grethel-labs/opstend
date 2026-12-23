"""A node that cannot join for an expected reason says so in one line (#764)."""

import argparse
import os
from pathlib import Path

import pytest
import yaml

from opstend import cli
from opstend.cluster.node import Identity


def serve(folder: Path) -> argparse.Namespace:
    """`opstend serve` of a node without an identity, with a join code waiting."""
    config = folder / "opstend.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "data_dir": str(folder / "data"),
                "node": {"id": "node-far", "address": "127.0.0.1"},
                "listen": {"cluster": "127.0.0.1:0"},
                "cluster": {"join_token_file": str(folder / "join-token")},
                "updates": {"check": False},
            }
        )
    )
    return argparse.Namespace(config=str(config), listen="127.0.0.1:0", tls_cert=None, tls_key=None)


def failed_start(args: argparse.Namespace, capfd, caplog) -> str:
    """Everything said: by the web server (its own handlers) and by OpsTend (the log)."""
    with pytest.raises(SystemExit) as stopped:
        cli._serve(args, demo=False)
    assert stopped.value.code == 3  # as before: systemd starts it again
    said = capfd.readouterr()
    own = [r.getMessage() for r in caplog.records if r.name.startswith("opstend")]
    return "\n".join([said.out, said.err, *own])


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("not-a-code", "malformed join token"),
        ("opstend1." + "a" * 32 + ".abcde", "malformed join token"),  # broken in the middle
        ("opstend1." + "a" * 32 + ".YWJj", "carries no address"),
    ],
)
def test_a_code_that_does_not_work_is_one_line(tmp_path, capfd, caplog, code, reason):
    args = serve(tmp_path)
    (tmp_path / "join-token").write_text(code)
    said = failed_start(args, capfd, caplog)
    assert "Traceback" not in said
    lines = [line for line in said.splitlines() if "could not join with the code" in line]
    assert len(lines) == 1, said
    assert reason in lines[0]


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read everything")
def test_a_code_it_may_not_read_is_one_line(tmp_path, capfd, caplog):
    args = serve(tmp_path)
    code = tmp_path / "join-token"
    code.write_text("x")
    code.chmod(0)
    said = failed_start(args, capfd, caplog)
    assert "Traceback" not in said
    assert len([line for line in said.splitlines() if "may not read the join code" in line]) == 1


def test_an_unexpected_failure_keeps_its_traceback(tmp_path, capfd, caplog, monkeypatch):
    async def broken(self, *args):
        raise KeyError("something nobody expected")

    monkeypatch.setattr(Identity, "join", broken)
    args = serve(tmp_path)
    (tmp_path / "join-token").write_text("x")
    said = failed_start(args, capfd, caplog)
    assert "Traceback" in said and "something nobody expected" in said
