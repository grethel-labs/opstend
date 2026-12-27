"""OpsTend's own copy, brought back from the storage outside the fleet onto a fresh machine.

restic is faked: it answers like restic 0.16 (`snapshots --json`, `ls --json`, `restore`).
Everything else is the real code: the root side (`opstend offsite`), the service side,
the web app's setup routes, the staging and the next start.
"""

import argparse
import asyncio
import base64
import contextlib
import importlib
import io
import json
import os
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient

from opstend import cli as opstend_cli
from opstend import i18n, setup
from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.cluster.enrollment import ClusterCA, EnrollmentError
from opstend.cluster.node import Identity
from opstend.config import Config
from opstend.core.store import Store
from opstend.disaster import archive, rebuild
from opstend.disaster import cli as recovery_cli
from opstend.disaster import outside as from_outside
from opstend.i18n import tr
from opstend.runtime import Runtime
from opstend.workloads import offsite, outside
from test_disaster import a_payload

S3 = {"kind": "s3", "endpoint": "https://s3.example.com", "bucket": "copies", "prefix": "home"}
PASSWORD = "repository-password-1234"
SECRETS = {"password": PASSWORD, "access_key": "AKEY", "secret_key": "SKEY-very-secret"}
FOLDER = "/var/lib/opstend/recovery"
OLD, NEW = "aa11" * 16, "bb22" * 16


def name_of(stamp: str) -> str:
    return f"opstend-state-{stamp}.opr"


@pytest.fixture(autouse=True)
def nobody_else_answers(monkeypatch):
    """Where a restore asks the network whether another machine is already the
    controller (the restore guard), nobody answers: these tests reach no real address."""
    try:
        guard = importlib.import_module("opstend.disaster.guard")
    except ImportError:
        return

    class Nobody:
        def __init__(self, *args, **kwargs):
            pass

        def identity_at(self, host, port):
            return None

        def ask(self, url, node_id, of):
            return None

    monkeypatch.setattr(guard, "ClusterNetwork", Nobody)


class StateRestic:
    """A repository with copies of the state: {snapshot id: (time, file name, content)}."""

    def __init__(self, copies, *, exists=True, size=None, path=None):
        self.copies, self.exists, self.size, self.path = copies, exists, size, path
        self.calls = []

    def __call__(self, argv, env=None, **kw):
        assert argv[:2] == ["restic", "--repo"]
        assert not any(v in a for a in argv for v in SECRETS.values()), "secrets never on argv"
        args = argv[5:]
        self.calls.append(args)
        assert args[0] not in ("init", "backup", "forget"), "fetching never changes the storage"
        out, code, err = "", 0, ""
        if args[:2] == ["cat", "config"]:
            if not self.exists:
                code, err = (
                    1,
                    "Fatal: unable to open config file: Stat: The specified key does not exist.",
                )
            elif env["RESTIC_PASSWORD"] != PASSWORD:
                code, err = 1, "Fatal: wrong password or no key found"
        elif args[0] == "snapshots":
            assert "--tag" in args and offsite.STATE_TAG in args
            out = json.dumps(
                [
                    {"id": sid, "time": when, "tags": ["opstend", offsite.STATE_TAG]}
                    for sid, (when, _, _) in self.copies.items()
                ]
            )
        elif args[0] == "ls":
            _, name, blob = self.copies[args[2]]
            path = self.path or f"{FOLDER}/{name}"
            lines = [
                {"id": args[2], "struct_type": "snapshot"},
                {"name": "recovery", "type": "dir", "path": FOLDER, "struct_type": "node"},
                {
                    "name": name,
                    "type": "file",
                    "path": path,
                    "size": self.size if self.size is not None else len(blob),
                    "struct_type": "node",
                },
            ]
            out = "\n".join(json.dumps(line) for line in lines)
        elif args[0] == "restore":
            _, name, blob = self.copies[args[1]]
            target = Path(args[args.index("--target") + 1])
            include = args[args.index("--include") + 1]
            assert include == f"{FOLDER}/{name}"
            (target / include.lstrip("/")).parent.mkdir(parents=True)
            (target / include.lstrip("/")).write_bytes(blob)
        return type("R", (), {"returncode": code, "stdout": out, "stderr": err})()


def sealed(ca=None):
    code, public = archive.new_kit()
    return archive.seal(a_payload(ca or ClusterCA.create("home")), public), code


def two_copies(blob):
    return {
        OLD: ("2026-12-01T03:00:00.123456789+01:00", name_of("20261201T020000Z"), b"old"),
        NEW: ("2026-12-04T03:00:00.5+01:00", name_of("20261204T020000Z"), blob),
    }


# --- root side: `opstend offsite` ------------------------------------------------------


def test_the_copies_are_listed_newest_first_without_touching_the_storage():
    restic = StateRestic(two_copies(b"x" * 3000))
    found = offsite.handle({"op": "states", "target": S3, "secrets": SECRETS}, restic)["copies"]
    assert [c["snapshot"] for c in found] == [NEW, OLD]
    assert found[0] == {
        "snapshot": NEW,
        "time": "2026-12-04T02:00:00.500000+00:00",
        "name": name_of("20261204T020000Z"),
        "bytes": 3000,
        "verified": False,
    }
    assert restic.calls[0] == ["cat", "config"], "opened, never created"


def test_a_snapshot_without_a_single_copy_in_a_safe_place_is_not_offered():
    for path in (f"{FOLDER}/../../../etc/{name_of('20261204T020000Z')}", "relative/x.opr"):
        restic = StateRestic(two_copies(b"x"), path=path)
        found = offsite.handle({"op": "states", "target": S3, "secrets": SECRETS}, restic)
        assert found["copies"] == [], path


def test_a_copy_comes_back_checked_and_bounded(tmp_path):
    blob, _ = sealed()
    restic = StateRestic(two_copies(blob))
    request = {"op": "state-fetch", "target": S3, "secrets": SECRETS, "snapshot": NEW}
    done = offsite.handle(request, restic)
    assert base64.b64decode(done["copy"]) == blob and done["snapshot"] == NEW
    with pytest.raises(offsite.OffsiteError) as refused:
        offsite.handle({**request, "limit": len(blob) - 1}, StateRestic(two_copies(blob)))
    assert refused.value.kind == "large"
    restic = StateRestic(two_copies(blob), size=10)  # the listing lies about the size
    with pytest.raises(offsite.OffsiteError) as refused:
        offsite.handle({**request, "limit": 100}, restic)
    assert refused.value.kind == "large", "the file itself is measured too"
    with pytest.raises(offsite.OffsiteError, match="not a copy"):
        offsite.handle({**request, "snapshot": OLD}, StateRestic(two_copies(blob)))
    with pytest.raises(offsite.OffsiteError) as refused:
        offsite.handle({**request, "snapshot": "cc33" * 16}, StateRestic(two_copies(blob)))
    assert refused.value.kind == "gone"
    with pytest.raises(offsite.OffsiteError, match="not usable"):  # never by a prefix
        offsite.handle({**request, "snapshot": NEW[:12]}, StateRestic(two_copies(blob)))


def test_a_wrong_password_and_a_missing_repository_are_named():
    copies = two_copies(b"x")
    wrong = {**SECRETS, "password": "not-it-at-all"}
    with pytest.raises(offsite.OffsiteError) as refused:
        offsite.handle({"op": "states", "target": S3, "secrets": wrong}, StateRestic(copies))
    assert refused.value.kind == "password"
    with pytest.raises(offsite.OffsiteError) as refused:
        offsite.handle(
            {"op": "states", "target": S3, "secrets": SECRETS}, StateRestic(copies, exists=False)
        )
    assert refused.value.kind == "missing"


def test_the_command_tells_the_service_why_it_refused(monkeypatch, capsys):
    monkeypatch.setattr(offsite, "ensure_restic", lambda: None)

    def refuse(request):
        raise offsite.OffsiteError("the repository password is wrong", kind="password")

    monkeypatch.setattr(offsite, "handle", refuse)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"op": "states"}) + "\n"))
    assert offsite.cli() == 1
    out = capsys.readouterr()
    assert json.loads(out.out) == {"refused": "password"} and "password" in out.err


# --- service side ----------------------------------------------------------------------


REAL_HANDLE = offsite.handle


class Agent:
    """The agent with `opstend offsite` behind it: the request goes in as a line on
    standard input and the answer comes back on standard output, as on a real node."""

    def __init__(self, restic):
        self.restic = restic

    async def run(self, argv, *, input_data=None, check=True, timeout=None, env=None):
        assert argv[1:] == ["offsite"]
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(offsite, "ensure_restic", lambda: None),
            mock.patch.object(offsite, "handle", lambda request: REAL_HANDLE(request, self.restic)),
            mock.patch("sys.stdin", io.StringIO(input_data.decode())),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = offsite.cli()
        return Result(argv, code, out.getvalue(), err.getvalue())


async def test_a_refusal_keeps_its_reason_through_the_agent():
    agent = Agent(StateRestic(two_copies(b"x")))
    with pytest.raises(outside.Refused) as refused:
        await from_outside.find(agent, S3, {**SECRETS, "password": "wrong-one-here"})
    assert refused.value.kind == "password"


def test_staging_opens_with_the_code_and_the_next_start_switches(tmp_path):
    ca = ClusterCA.create("home")
    blob, code = sealed(ca)
    # A fresh installation: a one-node cluster nobody has set up.
    Identity(tmp_path).bootstrap("opstend", "node-new", ["10.0.0.50"])
    Store(tmp_path / "state.db").put("node", "node-new", {"id": "node-new"})
    setup.ensure_code(tmp_path)
    _, other = sealed(ca)
    with pytest.raises(archive.ArchiveError):
        from_outside.stage(tmp_path, blob, other, address="10.0.0.50", cluster_port=47471)
    assert not (tmp_path / setup.STAGING).exists(), "a wrong code leaves nothing behind"
    with pytest.raises(from_outside.Unusable):
        from_outside.stage(
            tmp_path, blob, code, address="10.0.0.50", cluster_port=47471, take_over="zz"
        )
    assert not (tmp_path / setup.STAGING).exists()
    broken_code, public = archive.new_kit()
    broken = {**a_payload(ca), "ca_key": ClusterCA.create("other").key_pem().decode()}
    with pytest.raises(EnrollmentError):
        from_outside.stage(
            tmp_path, archive.seal(broken, public), broken_code, address="10.0.0.50", cluster_port=1
        )
    assert not (tmp_path / setup.STAGING).exists(), "a copy that does not restore neither"
    done = from_outside.stage(
        tmp_path, blob, code, address="10.0.0.50", cluster_port=47471, take_over="b"
    )
    assert done["node"] == "b" and done["cluster"] == "home" and from_outside.staged(tmp_path)
    assert Store(tmp_path / "state.db").get("user", "anna") is None, "nothing changes yet"
    assert setup.apply_pending_join(tmp_path)
    assert not (tmp_path / setup.CODE_FILE).exists(), "the setup code is used up"
    assert Store(tmp_path / "state.db").get("user", "anna")
    assert Identity(tmp_path).path("ca.crt").read_bytes() == ca.cert_pem
    assert Identity(tmp_path).membership()["voters"] == ["node-b"]
    assert json.loads((tmp_path / setup.NODE_FILE).read_text())["name"] == "b"


async def test_the_restored_machine_starts_as_the_controller_it_replaces(tmp_path):
    blob, code = sealed()
    from_outside.stage(tmp_path, blob, code, address="127.0.0.1", cluster_port=0, take_over="a")
    config = Config.model_validate(
        {
            "node": {"id": "node-fresh", "name": "fresh", "address": "127.0.0.1"},
            "data_dir": str(tmp_path),
            "listen": {"web": "127.0.0.1:0", "cluster": "127.0.0.1:0"},
        }
    )
    rt = Runtime(config)
    assert config.node.id == "node-a" and not rt.fresh()
    task = asyncio.create_task(rt.raft.run())
    try:
        for _ in range(100):
            if rt.raft.role == "leader":
                break
            await asyncio.sleep(0.05)
        assert rt.raft.role == "leader" and rt.store.get("user", "anna")
    finally:
        task.cancel()


# --- the web app's first screen --------------------------------------------------------


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    """A fresh machine with a setup code, whose agent reaches the faked storage."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    app = build_app(rt)
    with TestClient(app) as web:
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: True)
        monkeypatch.setattr(rt, "data_dir", tmp_path)
        monkeypatch.setattr(rt, "request_restart", lambda: None)
        # Root finds the data directory in its own configuration.
        (tmp_path / "opstend.yaml").write_text(f"data_dir: {tmp_path}\n")
        monkeypatch.setattr(offsite, "CONFIG", str(tmp_path / "opstend.yaml"))
        web.code = setup.ensure_code(tmp_path)
        web.rt = rt
        web.use = lambda restic: monkeypatch.setattr(rt, "runner_for", lambda node: Agent(restic))
        yield web
        rt.demo = True


def asked(web, **more):
    return {"code": web.code, "target": S3, **SECRETS, **more}


def test_the_first_screen_lists_the_copies_with_the_setup_code_only(fresh):
    blob, _ = sealed()
    fresh.use(StateRestic(two_copies(blob)))
    assert fresh.post("/api/setup/outside/copies", json=asked(fresh, code="")).status_code == 403
    refused = fresh.post("/api/setup/outside/copies", json=asked(fresh, code="2222-2222-2222"))
    assert refused.status_code == 403 and "setup-code" in refused.json()["detail"]
    found = fresh.post("/api/setup/outside/copies", json=asked(fresh))
    assert found.status_code == 200 and [c["snapshot"] for c in found.json()] == [NEW, OLD]
    assert not any(v in found.text for v in SECRETS.values())
    missing = fresh.post("/api/setup/outside/copies", json=asked(fresh, password=""))
    assert missing.status_code == 422 and "repository password" in missing.json()["detail"]


@pytest.mark.parametrize(
    ("restic", "more", "status", "text"),
    [
        (StateRestic({}), {}, 404, "There is no copy of OpsTend"),
        (StateRestic({}, exists=False), {}, 404, "No repository was found there"),
        (StateRestic({}), {"password": "a-wrong-password"}, 422, "password is wrong"),
    ],
)
def test_the_first_screen_says_what_to_do_when_nothing_is_found(fresh, restic, more, status, text):
    fresh.use(restic)
    answer = fresh.post("/api/setup/outside/copies", json=asked(fresh, **more))
    assert answer.status_code == status and text in answer.json()["detail"]


def test_restoring_needs_the_recovery_code_and_then_restarts(fresh):
    blob, code = sealed()
    restic = StateRestic(two_copies(blob))
    fresh.use(restic)
    path = "/api/setup/outside"
    assert (
        fresh.post(path, json=asked(fresh, code="", snapshot=NEW, recovery_code=code)).status_code
        == 403
    )
    _, other = sealed()
    wrong = fresh.post(path, json=asked(fresh, snapshot=NEW, recovery_code=other))
    assert wrong.status_code == 422 and "recovery code does not open" in wrong.json()["detail"]
    assert not from_outside.staged(fresh.rt.data_dir)
    not_a_copy = fresh.post(path, json=asked(fresh, snapshot=OLD, recovery_code=code))
    assert not_a_copy.status_code == 502
    done = fresh.post(path, json=asked(fresh, snapshot=NEW, recovery_code=code, take_over="c"))
    assert done.status_code == 200, done.text
    assert done.json()["restarting"] and done.json()["node"] == "c"
    assert not any(v in done.text for v in [*SECRETS.values(), code])
    again = fresh.post(path, json=asked(fresh, snapshot=NEW, recovery_code=code))
    assert again.status_code == 409, "one restore at a time"
    dumped = json.dumps(fresh.rt.store.dump())
    assert not any(v in dumped for v in [*SECRETS.values(), code]), "nothing given is stored"
    staged = Store(fresh.rt.data_dir / setup.STAGING / "state.db").dump()
    assert not any(v in json.dumps(staged) for v in [*SECRETS.values(), code])
    sent = restic.calls
    assert ["cat", "config"] in sent and not any(c[0] == "init" for c in sent)


def large_copy():
    """A copy of some 9 MiB: noise does not compress."""
    code, public = archive.new_kit()
    payload = a_payload(ClusterCA.create("home"))
    noise = base64.b64encode(os.urandom(9 * 1024 * 1024)).decode()
    payload["state"]["docs"]["finding"] = {"big": {"id": "big", "text": noise}}
    return archive.seal(payload, public), code, noise


def test_a_large_copy_comes_back_in_the_app_too(fresh):
    blob, code, noise = large_copy()
    assert len(blob) > 8 * 1024 * 1024, "twice what the agent's answer could carry"
    fresh.use(StateRestic(two_copies(blob)))
    listed = fresh.post("/api/setup/outside/copies", json=asked(fresh)).json()
    assert listed[0]["bytes"] == len(blob)
    done = fresh.post("/api/setup/outside", json=asked(fresh, snapshot=NEW, recovery_code=code))
    assert done.status_code == 200, done.text
    staged = Store(fresh.rt.data_dir / setup.STAGING / "state.db")
    assert staged.get("finding", "big")["text"] == noise
    assert not (fresh.rt.data_dir / setup.STAGING / offsite.DELIVERED).exists(), "read, then gone"


def test_a_copy_larger_than_any_copy_can_be_is_refused(fresh, monkeypatch):
    blob, code = sealed()
    fresh.use(StateRestic(two_copies(blob)))
    monkeypatch.setattr(archive, "MAX_ARCHIVE", len(blob) - 1)
    answer = fresh.post("/api/setup/outside", json=asked(fresh, snapshot=NEW, recovery_code=code))
    assert answer.status_code == 413 and "Choose another one" in answer.json()["detail"]
    assert not from_outside.staged(fresh.rt.data_dir)
    assert not (fresh.rt.data_dir / setup.STAGING / offsite.DELIVERED).exists()


def test_root_hands_the_copy_over_without_following_links(tmp_path, monkeypatch):
    blob, _ = sealed()
    (tmp_path / "opstend.yaml").write_text(f"data_dir: {tmp_path}\n")
    monkeypatch.setattr(offsite, "CONFIG", str(tmp_path / "opstend.yaml"))
    request = {"op": "state-fetch", "target": S3, "secrets": SECRETS, "snapshot": NEW}
    victim = tmp_path / "victim"
    victim.write_text("untouched")
    (tmp_path / setup.STAGING).mkdir(mode=0o755)
    (tmp_path / setup.STAGING / offsite.DELIVERED).symlink_to(victim)
    done = offsite.handle({**request, "deliver": True}, StateRestic(two_copies(blob)))
    delivered = tmp_path / setup.STAGING / offsite.DELIVERED
    assert done["delivered"] == offsite.DELIVERED and done["bytes"] == len(blob)
    assert "copy" not in done, "nothing of it in the answer"
    assert victim.read_text() == "untouched" and not delivered.is_symlink()
    assert delivered.read_bytes() == blob and delivered.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / setup.STAGING).stat().st_mode & 0o777 == 0o700
    delivered.unlink()
    (tmp_path / setup.STAGING).rmdir()
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / setup.STAGING).symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        offsite.handle({**request, "deliver": True}, StateRestic(two_copies(blob)))
    assert not list((tmp_path / "elsewhere").iterdir()), "never through a linked folder"


def test_refusals_of_the_restore_come_in_the_readers_language(fresh, monkeypatch):
    blob, code = sealed()
    fresh.use(StateRestic(two_copies(blob)))
    german = {"accept-language": "de"}
    why = "Wrong setup code. On this machine, `sudo opstend setup-code` shows it."

    def refuse(*args, **kwargs):
        raise rebuild.RebuildError(tr(why))

    monkeypatch.setattr(rebuild, "restore", refuse)
    answer = fresh.post(
        "/api/setup/outside", json=asked(fresh, snapshot=NEW, recovery_code=code), headers=german
    )
    expected = i18n.translate("This copy cannot be restored here: {reason}", "de").format(
        reason=i18n.translate(why, "de")
    )
    assert answer.status_code == 409 and answer.json()["detail"] == expected
    assert i18n.translate(why, "de") != why
    unknown = fresh.post(
        "/api/setup/outside",
        json=asked(fresh, snapshot=NEW, recovery_code=code, take_over="zz"),
        headers=german,
    )
    template = "This copy has no machine named {name}. Take one of: {names}"
    assert unknown.status_code == 422
    assert unknown.json()["detail"] == i18n.translate(template, "de").format(
        name="zz", names="a, b, c, vps"
    )


def test_the_restore_guard_refuses_in_the_app_too_in_the_readers_language(fresh, monkeypatch):
    """The guard runs inside rebuild.restore: while the cluster of the copy still works,
    the first screen refuses as `recovery restore` does, and stages nothing.
    """
    from opstend.disaster import guard

    blob, code = sealed()
    fresh.use(StateRestic(two_copies(blob)))
    leads = {"leader": "node-a", "leader_name": "a", "healthy": 2, "controllers": 3}

    class Working:
        def __init__(self, *args, **kwargs):
            pass

        def identity_at(self, host, port):
            return None

        def ask(self, url, node_id, of):
            return {"known": True, "lost": False, "seen_seconds_ago": 999.0, "cluster": leads}

    monkeypatch.setattr(guard, "ClusterNetwork", Working)
    answer = fresh.post(
        "/api/setup/outside",
        json=asked(fresh, snapshot=NEW, recovery_code=code, take_over="c"),
        headers={"accept-language": "de"},
    )
    template = "The cluster still works: {leader} leads it with {healthy} of {controllers} controllers. Do not restore from a copy: it would undo what the cluster decided since the copy was made. To replace {name}, open Cluster and roles, choose Remove next to it and approve, then add the new machine with Connect a node."
    reason = i18n.translate(template, "de").format(leader="a", healthy=2, controllers=3, name="c")
    expected = i18n.translate("This copy cannot be restored here: {reason}", "de").format(
        reason=reason
    )
    assert answer.status_code == 409 and answer.json()["detail"] == expected
    assert reason != template.format(leader="a", healthy=2, controllers=3, name="c")
    assert not from_outside.staged(fresh.rt.data_dir)
    assert not (fresh.rt.data_dir / setup.STAGING).exists(), "nothing is left behind"


def test_what_was_given_is_never_sent_back_even_when_unusable(fresh):
    fresh.use(StateRestic({}))
    long_secret = "S" * 300
    answer = fresh.post(
        "/api/setup/outside",
        json=asked(fresh, secret_key=long_secret, snapshot="x", recovery_code="r"),
    )
    assert answer.status_code == 422
    assert long_secret not in answer.text and "secret_key" in answer.text
    assert "snapshot" in answer.json()["detail"]


def test_a_machine_that_is_set_up_or_the_demo_refuses(fresh, monkeypatch):
    fresh.use(StateRestic({}))
    monkeypatch.setattr(fresh.rt, "fresh", lambda: False)
    assert fresh.post("/api/setup/outside/copies", json=asked(fresh)).status_code == 409
    monkeypatch.setattr(fresh.rt, "fresh", lambda: True)
    monkeypatch.setattr(fresh.rt, "demo", True)
    answer = fresh.post("/api/setup/outside/copies", json=asked(fresh))
    assert answer.status_code == 409 and "demo" in answer.json()["detail"]


# --- the command line ------------------------------------------------------------------


def test_the_command_line_lists_and_saves_the_newest_copy(tmp_path, monkeypatch, capsys):
    blob, code = sealed()
    restic = StateRestic(two_copies(blob))
    real = offsite.perform
    monkeypatch.setattr(offsite, "perform", lambda *given: real(*given, restic))
    monkeypatch.setattr(offsite, "ensure_restic", lambda: None)
    monkeypatch.setenv("RESTIC_PASSWORD", PASSWORD)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKEY")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "SKEY-very-secret")
    parser = argparse.ArgumentParser()
    recovery_cli.add_parser(parser.add_subparsers(dest="command"))
    url = "https://s3.example.com/copies/home"
    listing = parser.parse_args(["recovery", "fetch", "--s3", url, "--list"])
    assert recovery_cli.run(listing) == 0
    out = capsys.readouterr().out
    assert NEW[:12] in out and OLD[:12] in out and not list(tmp_path.iterdir())
    args = parser.parse_args(["recovery", "fetch", "--s3", url, "--to", str(tmp_path)])
    assert recovery_cli.run(args) == 0
    saved = tmp_path / name_of("20261204T020000Z")
    assert saved.read_bytes() == blob and saved.stat().st_mode & 0o777 == 0o600
    assert archive.open_copy(saved.read_bytes(), code)["cluster"] == "home"
    out = capsys.readouterr().out
    assert "recovery restore" in out and OLD[:12] not in out, "only what was saved"
    # Seen in the lab: the same copy again said "[Errno 17] File exists".
    assert recovery_cli.run(args) == 0
    again = capsys.readouterr()
    assert f"This copy is saved already: {saved}" in again.out and "Errno" not in again.err
    assert "recovery restore" in again.out
    saved.write_bytes(b"something else")
    # The exit code of the command itself, not of a pipe.
    assert opstend_cli.main(["recovery", "fetch", "--s3", url, "--to", str(tmp_path)]) == 1
    refused = capsys.readouterr().err
    assert "holds something else" in refused and "Errno" not in refused
    assert saved.read_bytes() == b"something else", "an existing file is never overwritten"
    # Seen in the lab: a folder that is not there yet said "[Errno 2]".
    deeper = tmp_path / "copies" / "today"
    assert (
        recovery_cli.run(parser.parse_args(["recovery", "fetch", "--s3", url, "--to", str(deeper)]))
        == 0
    )
    assert (deeper / saved.name).read_bytes() == blob
    assert deeper.stat().st_mode & 0o777 == 0o700
    monkeypatch.setenv("RESTIC_PASSWORD", "a-wrong-password")
    assert recovery_cli.run(listing) == 1
    assert "password is wrong" in capsys.readouterr().err
    assert restic.calls and all(c[0] != "init" for c in restic.calls)


async def test_state_copy_goes_to_each_location():
    """OpsTend's own newest copy follows the applications' copies to each location,
    once each; the value from before locations belongs to the location it names."""
    from opstend.disaster import copies
    from opstend.workloads import locations
    from test_backups import BID, STATE, a_location, storage_lab

    one, two = a_location("l1"), a_location("l2", "sftp")
    store, _record, ops, keeper = await storage_lab(one, two)
    store.set_meta(copies.LATEST, json.dumps({"name": STATE}))
    old = {"state": "copied", "name": STATE, "snapshot": "cd34" * 16, "at": "x",
           "to": locations.describe(one)}  # fmt: skip
    store.set_meta(copies.OUTSIDE, json.dumps(old))
    assert copies.outside_copies(store) == {"l1": old}
    await ops.push_outside(BID, "l1")
    assert [s["op"] for s in keeper.sent] == ["push", "forget"], "already there"
    keeper.sent.clear()
    await ops.push_outside(BID, "l2")
    assert [s["op"] for s in keeper.sent] == ["push", "forget", "state"]
    assert keeper.sent[-1]["name"] == STATE and keeper.sent[-1]["target"]["kind"] == "sftp"
    found = copies.outside_copies(store)
    assert set(found) == {"l1", "l2"} and found["l2"]["state"] == "copied"
    assert found["l2"]["to"] == locations.describe(two)
    keeper.sent.clear()
    keeper.answers["state"] = [(1, {"refused": "missing"})]
    store.set_meta(copies.LATEST, json.dumps({"name": STATE.replace("02", "03")}))
    await ops.push_outside(BID, "l2")  # the application's copy stands
    found = copies.outside_copies(store)
    assert found["l2"]["state"] == "failed" and found["l1"]["state"] == "copied"
    assert copies.outside_copies(Store()) == {}


# --- every kind from the command line ----------------------------------------------------


REMOTE = "[nas]\ntype = sftp\nhost = 192.0.2.7\nuser = backup\n"


class Calls:
    """Stands in for `offsite.perform`: records each call and answers like a storage that
    holds one copy of the state."""

    def __init__(self, blob, sign_in=()):
        self.blob = blob
        self.calls = []
        self.sign_ins = list(sign_in)

    def __call__(self, target, secrets, request):
        self.calls.append((dict(target), dict(secrets), dict(request)))
        if request["op"] == "sign-in":
            answer = self.sign_ins.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        if request["op"] == "states":
            return {
                "copies": [
                    {
                        "snapshot": NEW,
                        "time": "2026-12-04T03:00:00+01:00",
                        "name": name_of("20261204T020000Z"),
                        "bytes": len(self.blob),
                    }
                ]
            }
        return {"copy": base64.b64encode(self.blob).decode()}


def command(*words):
    parser = argparse.ArgumentParser()
    recovery_cli.add_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(["recovery", "fetch", *words])


@pytest.fixture
def storage(monkeypatch):
    blob, _ = sealed()
    calls = Calls(blob)
    monkeypatch.setattr(offsite, "perform", calls)
    monkeypatch.setattr(offsite, "ensure_restic", lambda: None)
    monkeypatch.setenv("RESTIC_PASSWORD", PASSWORD)
    monkeypatch.delenv("OPSTEND_STORAGE_LOGIN", raising=False)
    return calls


def test_webdav_asks_for_the_servers_password_apart_from_the_repository_password(
    storage, monkeypatch
):
    monkeypatch.setenv("OPSTEND_STORAGE_LOGIN", "dav-login")
    args = command(
        "--webdav", "https://cloud.example.com/dav", "--user", "ann", "--vendor", "nextcloud",
        "--path", "opstend", "--list",
    )  # fmt: skip
    assert recovery_cli.run(args) == 0
    target, secrets, request = storage.calls[0]
    assert target == {
        "kind": "webdav", "url": "https://cloud.example.com/dav", "vendor": "nextcloud",
        "user": "ann", "path": "opstend",
    }  # fmt: skip
    assert secrets == {"password": PASSWORD, "login": "dav-login"}
    assert request == {"op": "states"}


def test_a_servers_password_can_come_from_a_file_and_never_from_the_command_line(storage, tmp_path):
    login = tmp_path / "login"
    login.write_text("from-a-file\n")
    args = command(
        "--webdav", "https://cloud.example.com/dav", "--user", "ann", "--path", "x",
        "--login-file", str(login), "--list",
    )  # fmt: skip
    assert recovery_cli.run(args) == 0
    assert storage.calls[0][1]["login"] == "from-a-file"
    assert storage.calls[0][0]["vendor"] == "other"
    with pytest.raises(SystemExit):
        command("--webdav", "https://cloud.example.com/", "--webdav-password", "secret")


def test_webdav_and_the_rclone_kinds_need_a_folder(storage, capsys):
    args = command("--webdav", "https://cloud.example.com/dav", "--user", "ann", "--list")
    assert recovery_cli.run(args) == 1
    assert "--path" in capsys.readouterr().err and not storage.calls
    assert recovery_cli.run(command("--webdav", "https://cloud.example.com/", "--list")) == 1
    assert "--user" in capsys.readouterr().err and not storage.calls


def test_an_rclone_config_with_the_only_remote_is_passed_as_that_section(storage, tmp_path):
    config = tmp_path / "rclone.conf"
    config.write_text("# mine\r\n" + REMOTE.replace("\n", "\r\n"))
    args = command("--rclone-config", str(config), "--path", "opstend", "--list")
    assert recovery_cli.run(args) == 0
    target, secrets, _ = storage.calls[0]
    assert target == {"kind": "rclone", "path": "opstend"}
    assert secrets["remote"].startswith("[nas]") and "host = 192.0.2.7" in secrets["remote"]
    assert "login" not in secrets and "# mine" not in secrets["remote"]


def test_an_rclone_config_with_several_remotes_names_them_and_takes_the_chosen_one(
    storage, tmp_path, capsys
):
    config = tmp_path / "rclone.conf"
    config.write_text(REMOTE + "\n[other]\ntype = sftp\nhost = 192.0.2.8\nuser = x\n")
    args = command("--rclone-config", str(config), "--path", "opstend", "--list")
    assert recovery_cli.run(args) == 1
    err = capsys.readouterr().err
    assert "nas" in err and "other" in err and "--rclone-remote" in err and not storage.calls
    chosen = command(
        "--rclone-config", str(config), "--rclone-remote", "other", "--path", "opstend", "--list"
    )
    assert recovery_cli.run(chosen) == 0
    assert "192.0.2.8" in storage.calls[0][1]["remote"]
    assert "192.0.2.7" not in storage.calls[0][1]["remote"]
    missing = command("--rclone-config", str(config), "--rclone-remote", "zzz", "--path", "p")
    assert recovery_cli.run(missing) == 1
    assert "zzz" in capsys.readouterr().err


def test_an_rclone_remote_that_could_reach_the_machine_is_refused_before_anything_runs(
    storage, tmp_path, capsys
):
    config = tmp_path / "rclone.conf"
    config.write_text("[bad]\ntype = local\n")
    args = command("--rclone-config", str(config), "--path", "opstend", "--list")
    assert recovery_cli.run(args) == 1
    assert "bad" in capsys.readouterr().err and not storage.calls


def test_internxt_signs_in_and_then_reads_with_the_remote_it_got(storage, monkeypatch):
    monkeypatch.setenv("OPSTEND_STORAGE_LOGIN", "x-login")
    storage.sign_ins = [{"remote": "[opstend]\ntype = internxt\ntoken = t\n"}]
    args = command("--internxt", "ann@example.com", "--path", "opstend", "--list")
    assert recovery_cli.run(args) == 0
    sign, states = storage.calls
    assert sign == (
        {"kind": "internxt", "email": "ann@example.com", "path": "opstend"},
        {"login": "x-login"},
        {"op": "sign-in"},
    )
    assert states[0]["kind"] == "internxt" and states[2] == {"op": "states"}
    assert states[1] == {"password": PASSWORD, "remote": "[opstend]\ntype = internxt\ntoken = t\n"}


def test_internxt_asks_for_the_two_factor_code_only_when_it_is_wanted(
    storage, monkeypatch, tmp_path
):
    monkeypatch.setenv("OPSTEND_STORAGE_LOGIN", "x-login")
    monkeypatch.setenv("OPSTEND_STORAGE_CODE", "123456")
    remote = "[opstend]\ntype = internxt\ntoken = t\n"
    storage.sign_ins = [offsite.OffsiteError("asks for a code", kind="code"), {"remote": remote}]
    args = command("--internxt", "ann@example.com", "--path", "opstend", "--to", str(tmp_path))
    assert recovery_cli.run(args) == 0
    first, second, states, fetched = storage.calls
    assert first[1] == {"login": "x-login"}
    assert second[1] == {"login": "x-login", "code": "123456"}
    assert states[1]["remote"] == remote and fetched[2]["op"] == "state-fetch"
    assert fetched[1]["remote"] == remote and "code" not in fetched[1]
    assert list(tmp_path.iterdir()), "the copy was saved"


def test_a_rotated_internxt_token_is_used_for_the_next_step(storage, monkeypatch, tmp_path):
    monkeypatch.setenv("OPSTEND_STORAGE_LOGIN", "x-login")
    storage.sign_ins = [{"remote": "[opstend]\ntype = internxt\ntoken = old\n"}]
    real = storage.__call__

    def rotating(target, secrets, request):
        answer = real(target, secrets, request)
        if request["op"] == "states":
            answer = {**answer, "remote": "[opstend]\ntype = internxt\ntoken = new\n"}
        return answer

    monkeypatch.setattr(offsite, "perform", rotating)
    args = command("--internxt", "ann@example.com", "--path", "o", "--to", str(tmp_path))
    assert recovery_cli.run(args) == 0
    assert "token = new" in storage.calls[-1][1]["remote"]


def test_a_rest_server_with_and_without_a_user(storage, monkeypatch, tmp_path):
    monkeypatch.setenv("OPSTEND_STORAGE_LOGIN", "rest-login")
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n")
    args = command(
        "--rest", "https://rest.example.com:8000/", "--user", "bob", "--path", "home",
        "--cacert", str(ca), "--list",
    )  # fmt: skip
    assert recovery_cli.run(args) == 0
    target, secrets, _ = storage.calls[0]
    assert target["kind"] == "rest" and target["user"] == "bob" and target["path"] == "home"
    assert target["url"] == "https://rest.example.com:8000/"
    assert target["cacert"].startswith("-----BEGIN CERTIFICATE-----")
    assert secrets == {"password": PASSWORD, "login": "rest-login"}
    storage.calls.clear()
    assert recovery_cli.run(command("--rest", "https://rest.example.com/", "--list")) == 0
    target, secrets, _ = storage.calls[0]
    assert target == {"kind": "rest", "url": "https://rest.example.com/", "path": ""}
    assert secrets == {"password": PASSWORD}


# --- every kind on the first screen --------------------------------------------------------


class Wire:
    """An agent that records what `opstend offsite` was asked and answers as a prepared
    storage would: sign-ins from a queue, one copy of the state."""

    def __init__(self, blob, data_dir, sign_ins=()):
        self.blob, self.data_dir = blob, data_dir
        self.sent = []
        self.sign_ins = list(sign_ins)
        self.rotate = ""  # the remote the next listing reports as changed
        self.stale = ""  # a remote the storage no longer accepts

    async def run(self, argv, *, input_data=None, check=True, timeout=None, env=None):
        assert argv[1:] == ["offsite"]
        body = json.loads(input_data.decode())
        self.sent.append(body)
        op = body["op"]
        if self.stale and body["secrets"].get("remote") == self.stale:
            refused = json.dumps({"refused": "signin"})
            return Result(argv, 1, refused + "\n", "the token is lost")
        if op == "sign-in":
            answer = self.sign_ins.pop(0)
            if answer == "code":
                refused = json.dumps({"refused": "code"})
                return Result(argv, 1, refused + "\n", "Internxt asks for a code")
            if answer == "wrong":
                return Result(argv, 1, "", "rclone could not sign in to Internxt")
            return Result(argv, 0, json.dumps(answer) + "\n", "")
        if op == "states":
            copy = {"snapshot": NEW, "time": "2026-12-04T03:00:00+01:00", "bytes": len(self.blob)}
            copies = [{**copy, "name": name_of("20261204T020000Z")}]
            answer = {"copies": copies, **({"remote": self.rotate} if self.rotate else {})}
            return Result(argv, 0, json.dumps(answer) + "\n", "")
        staging = self.data_dir / setup.STAGING
        staging.mkdir(mode=0o700, exist_ok=True)
        (staging / offsite.DELIVERED).write_bytes(self.blob)
        return Result(argv, 0, json.dumps({"bytes": len(self.blob)}) + "\n", "")


class Clock:
    def __init__(self):
        self.at = 1000.0

    def __call__(self):
        return self.at


@pytest.fixture(autouse=True)
def nothing_kept(monkeypatch):
    """Each test starts without a signed-in Internxt remote and with a clock of its own."""
    from opstend.api import setup_restore

    setup_restore._signed_in.clear()
    clock = Clock()
    monkeypatch.setattr(setup_restore, "now", clock)
    yield clock
    setup_restore._signed_in.clear()


@pytest.fixture
def wire(fresh, monkeypatch):
    blob, code = sealed()
    agent = Wire(blob, fresh.rt.data_dir)
    monkeypatch.setattr(fresh.rt, "runner_for", lambda node: agent)
    agent.code = code
    return agent


KINDS = [
    (
        {"kind": "webdav", "url": "https://cloud.example.com/dav", "vendor": "nextcloud",
         "user": "ann", "path": "opstend"},
        {"login": "dav-login-secret"},
    ),
    ({"kind": "rclone", "path": "opstend"}, {"remote": REMOTE}),
    (
        {"kind": "rest", "url": "https://rest.example.com:8000/", "user": "bob", "path": "home"},
        {"login": "rest-login-secret"},
    ),
    ({"kind": "rest", "url": "https://rest.example.com/", "path": "home"}, {}),
]  # fmt: skip


@pytest.mark.parametrize(("target", "more"), KINDS)
def test_the_first_screen_reads_every_kind_of_storage(fresh, wire, target, more):
    body = {"code": fresh.code, "target": target, "password": PASSWORD, **more}
    found = fresh.post("/api/setup/outside/copies", json=body)
    assert found.status_code == 200, found.text
    assert [c["snapshot"] for c in found.json()] == [NEW]
    sent = wire.sent[0]
    assert sent["op"] == "states" and sent["target"] == target
    assert sent["secrets"] == {"password": PASSWORD, **more}
    assert not any(v in found.text for v in [PASSWORD, *more.values()] if v)
    path = "/api/setup/outside"
    done = fresh.post(
        path, json={**body, "snapshot": NEW, "recovery_code": wire.code, "take_over": "c"}
    )
    assert done.status_code == 200, done.text
    assert not any(v in done.text for v in [PASSWORD, wire.code, *more.values()] if v)
    assert wire.sent[-1]["op"] == "state-fetch" and wire.sent[-1]["target"] == target


def test_a_second_factor_is_asked_for_and_the_sign_in_is_not_kept(fresh, wire):
    remote = "[opstend]\ntype = internxt\ntoken = tok-secret\nmnemonic = words-secret\n"
    wire.sign_ins = ["code", {"remote": remote}, {"remote": remote}]
    target = {"kind": "internxt", "email": "ann@example.com", "path": "opstend"}
    body = {"code": fresh.code, "target": target, "password": PASSWORD, "login": "x-login-secret"}
    asked_for = fresh.post("/api/setup/outside/copies", json=body)
    assert asked_for.status_code == 409
    assert asked_for.json()["detail"]["need"] == "code"
    assert "x-login-secret" not in asked_for.text
    assert [s["op"] for s in wire.sent] == ["sign-in"]
    found = fresh.post("/api/setup/outside/copies", json={**body, "login_code": "123456"})
    assert found.status_code == 200, found.text
    sign, states = wire.sent[1:]
    assert sign["secrets"] == {"login": "x-login-secret", "code": "123456"}
    assert sign["target"] == target and states["op"] == "states"
    assert states["secrets"] == {"password": PASSWORD, "remote": remote}
    assert "tok-secret" not in found.text and "words-secret" not in found.text
    # The restore signs in again: the page keeps nothing of the first sign-in.
    done = fresh.post(
        "/api/setup/outside",
        json={**body, "login_code": "654321", "snapshot": NEW, "recovery_code": wire.code},
    )
    assert done.status_code == 200, done.text
    assert wire.sent[-1]["op"] == "state-fetch"
    assert wire.sent[-1]["secrets"] == {"password": PASSWORD, "remote": remote}
    assert "tok-secret" not in done.text and "x-login-secret" not in done.text


def test_a_refused_sign_in_says_so_without_the_login(fresh, wire):
    wire.sign_ins = ["wrong"]
    target = {"kind": "internxt", "email": "ann@example.com", "path": "opstend"}
    body = {"code": fresh.code, "target": target, "password": PASSWORD, "login": "x-login-secret"}
    refused = fresh.post("/api/setup/outside/copies", json=body)
    assert refused.status_code == 422
    assert "Internxt did not accept" in refused.json()["detail"]
    assert "x-login-secret" not in refused.text
    missing = fresh.post("/api/setup/outside/copies", json={**body, "login": ""})
    assert missing.status_code == 422 and "password" in missing.json()["detail"]
    assert [s["op"] for s in wire.sent] == ["sign-in"]


def test_a_kind_that_is_not_one_of_the_six_is_refused(fresh, wire):
    body = {"code": fresh.code, "target": {"kind": "ftp"}, "password": PASSWORD}
    assert fresh.post("/api/setup/outside/copies", json=body).status_code == 422
    assert not wire.sent


INTERNXT = {"kind": "internxt", "email": "ann@example.com", "path": "opstend"}
SIGNED = "[opstend]\ntype = internxt\ntoken = tok-secret\nmnemonic = words-secret\n"


def internxt_body(fresh, **more):
    return {"code": fresh.code, "target": INTERNXT, "password": PASSWORD, **more}


def test_one_second_factor_code_serves_the_listing_and_the_restore(fresh, wire):
    wire.sign_ins = [{"remote": SIGNED}]
    first = internxt_body(fresh, login="x-login-secret", login_code="123456")
    assert fresh.post("/api/setup/outside/copies", json=first).status_code == 200
    # The restore comes without the login and the code: the sign-in is still held.
    again = internxt_body(fresh, snapshot=NEW, recovery_code=wire.code)
    done = fresh.post("/api/setup/outside", json=again)
    assert done.status_code == 200, done.text
    assert [s["op"] for s in wire.sent] == ["sign-in", "states", "state-fetch"]
    assert wire.sent[-1]["secrets"] == {"password": PASSWORD, "remote": SIGNED}
    assert "tok-secret" not in done.text and "x-login-secret" not in done.text
    from opstend.api import setup_restore

    assert not setup_restore._signed_in, "once restored it is not held any more"


def test_a_held_sign_in_expires_after_ten_minutes(fresh, wire, nothing_kept):
    wire.sign_ins = [{"remote": SIGNED}, {"remote": SIGNED}]
    body = internxt_body(fresh, login="x-login-secret")
    assert fresh.post("/api/setup/outside/copies", json=body).status_code == 200
    nothing_kept.at += 599
    assert fresh.post("/api/setup/outside/copies", json=internxt_body(fresh)).status_code == 200
    assert [s["op"] for s in wire.sent] == ["sign-in", "states", "states"]
    nothing_kept.at += 601
    assert fresh.post("/api/setup/outside/copies", json=internxt_body(fresh)).status_code == 422
    assert fresh.post("/api/setup/outside/copies", json=body).status_code == 200
    assert [s["op"] for s in wire.sent][-2:] == ["sign-in", "states"]


def test_a_rotated_remote_replaces_the_held_one(fresh, wire):
    newer = SIGNED.replace("tok-secret", "tok-newer")
    wire.sign_ins = [{"remote": SIGNED}]
    wire.rotate = newer
    body = internxt_body(fresh, login="x-login-secret")
    found = fresh.post("/api/setup/outside/copies", json=body)
    assert found.status_code == 200 and "tok-" not in found.text
    wire.rotate = ""
    assert fresh.post("/api/setup/outside/copies", json=internxt_body(fresh)).status_code == 200
    assert wire.sent[-1]["secrets"]["remote"] == newer


def test_a_held_sign_in_the_storage_refuses_is_dropped_and_signed_in_again(fresh, wire):
    wire.sign_ins = [{"remote": SIGNED}, {"remote": SIGNED.replace("tok-secret", "tok-two")}]
    body = internxt_body(fresh, login="x-login-secret")
    assert fresh.post("/api/setup/outside/copies", json=body).status_code == 200
    wire.stale = SIGNED
    found = fresh.post("/api/setup/outside/copies", json=body)
    assert found.status_code == 200, found.text
    assert [s["op"] for s in wire.sent] == ["sign-in", "states", "states", "sign-in", "states"]
    # With a code needed it asks for it instead.
    wire.stale = wire.sent[-1]["secrets"]["remote"]
    wire.sign_ins = ["code"]
    asked_for = fresh.post("/api/setup/outside/copies", json=body)
    assert asked_for.status_code == 409 and asked_for.json()["detail"]["need"] == "code"
    # Without a login there is nothing to sign in with.
    nothing = fresh.post("/api/setup/outside/copies", json=internxt_body(fresh))
    assert nothing.status_code == 422
