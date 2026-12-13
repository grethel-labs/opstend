"""Backups outside the fleet: what reaches restic, and which backups go where."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from opstend.agent import check
from opstend.core.models import Node, NodeState
from opstend.selfmanage import backups as planner
from opstend.workloads import offsite, outside, transfer

S3 = {
    "kind": "s3",
    "endpoint": "https://s3.example.com:9000",
    "bucket": "opstend-copies",
    "prefix": "home",
    "region": "eu-central-1",
}
SFTP = {
    "kind": "sftp",
    "host": "10.1.2.3",
    "port": 2222,
    "user": "backup",
    "path": "/srv/opstend",
    "host_key": "ssh-ed25519 " + "A" * 68,
}
SECRETS = {"password": "p" * 20, "access_key": "AK", "secret_key": "SK", "ssh_key": "KEY"}


def test_repositories_are_built_from_checked_parts(tmp_path):
    repo, env, options = offsite.repository(S3, SECRETS, tmp_path)
    assert repo == "s3:https://s3.example.com:9000/opstend-copies/home" and not options
    assert env["RESTIC_PASSWORD"] == "p" * 20 and env["AWS_SECRET_ACCESS_KEY"] == "SK"
    assert env["AWS_DEFAULT_REGION"] == "eu-central-1"
    repo, env, options = offsite.repository(SFTP, SECRETS, tmp_path)
    assert repo == "sftp://backup@10.1.2.3:2222//srv/opstend"
    assert (tmp_path / "known_hosts").read_text() == f"[10.1.2.3]:2222 {SFTP['host_key']}\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["known_hosts"], "no key on disk"
    assert f"IdentityAgent={tmp_path / offsite.AGENT}" in options[1]
    assert "StrictHostKeyChecking=yes" in options[1] and "BatchMode=yes" in options[1]
    for bad in (
        {**SFTP, "user": "x -oProxyCommand=sh"},
        {**SFTP, "host": "-oProxyCommand=id"},
        {**SFTP, "host": "a b"},
        {**SFTP, "path": "/srv/../etc"},
        {**SFTP, "path": "/srv/x y"},
        {**SFTP, "host_key": "ssh-ed25519 AAAA\n* ssh-rsa BBBB"},
        {**SFTP, "host_key": ""},
        {**S3, "endpoint": "file:///etc"},
        {**S3, "endpoint": "https://user:pw@s3.example.com"},
        {**S3, "endpoint": "https://s3.example.com/path?x=1"},
        {**S3, "bucket": "../x"},
        {**S3, "prefix": "a/../b"},
        {"kind": "local", "path": "/"},
    ):
        with pytest.raises(offsite.OffsiteError):
            offsite.repository(bad, SECRETS, tmp_path)
    with pytest.raises(offsite.OffsiteError, match="password"):
        offsite.repository(S3, {}, tmp_path)


def test_the_agent_runs_only_the_fixed_command():
    check(["/opt/opstend/current/bin/opstend", "offsite"])
    with pytest.raises(PermissionError):
        check(["opstend", "offsite", "--repo", "x"])


class Restic:
    """Answers like restic; remembers what was asked."""

    def __init__(self, exists=True, snapshots=(), restore_record=None):
        self.calls, self.exists = [], exists
        self.listed, self.restore_record = list(snapshots), restore_record

    def __call__(self, argv, env=None, **kw):
        assert argv[:2] == ["restic", "--repo"] and "RESTIC_PASSWORD" in env
        assert not any("p" * 20 in a for a in argv), "the password is never an argument"
        assert argv[3:5] == ["--retry-lock", offsite.LOCK_WAIT], "waits for a lock"
        args = argv[5:]
        while args[0] == "-o":
            args = args[2:]
        self.calls.append(args)
        out, code, err = "", 0, ""
        if args[:2] == ["cat", "config"] and not self.exists:
            code, err = 10, "Fatal: repository does not exist"
        elif args[0] == "backup":
            out = json.dumps(
                {
                    "message_type": "summary",
                    "snapshot_id": "ab12" * 16,
                    "data_added": 5,
                    "total_bytes_processed": 9,
                }
            )
        elif args[0] == "snapshots":
            out = json.dumps(self.listed)
        elif args[0] == "restore":
            target = Path(args[args.index("--target") + 1])
            (target / offsite.RECORD).write_text(json.dumps(self.restore_record))
        return type("R", (), {"returncode": code, "stdout": out, "stderr": err})()


def snapshot(app="notes", backup="0123456789ab"):
    return {
        "id": "ab12" * 16,
        "time": "2026-11-30T07:00:00Z",
        "tags": ["opstend", f"app={app}", f"backup={backup}"],
    }


def test_copying_thinning_out_and_bringing_back(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "BACKUP_ROOT", str(tmp_path / "backups"))
    (tmp_path / "backups" / "notes" / "0123456789ab").mkdir(parents=True)
    restic = Restic(exists=False)
    done = offsite.handle(
        {
            "op": "push",
            "target": S3,
            "secrets": SECRETS,
            "workload": "notes",
            "backup": "0123456789ab",
            "record": {"id": "0123456789ab"},
        },
        restic,
    )
    assert done["snapshot"] == "ab12" * 16 and done["added_bytes"] == 5
    assert restic.calls[1] == ["init"], "a new repository is created once"
    assert restic.calls[2] == ["unlock"], "stale locks only"
    pushed = restic.calls[3]
    assert pushed[:4] == ["backup", "--json", "--host", "opstend"]
    assert "opstend,app=notes,backup=0123456789ab" in pushed
    restic = Restic(snapshots=[snapshot()])
    offsite.handle(
        {
            "op": "forget",
            "target": S3,
            "secrets": SECRETS,
            "workload": "notes",
            "keep": {"daily": 7, "weekly": 0, "monthly": 6},
        },
        restic,
    )
    forgot = restic.calls[0]
    assert forgot[0] == "forget" and "app=notes" in forgot and "--keep-weekly" not in forgot
    assert forgot[forgot.index("--keep-last") + 1] == "2", "never all of them"
    assert forgot[forgot.index("--keep-tag") + 1] == offsite.VERIFIED, "the verified copy stays"
    directory = tmp_path / "backups" / "notes" / "ba9876543210"
    restic = Restic(snapshots=[snapshot(backup="ba9876543210")], restore_record={"id": "x"})
    got = offsite.handle(
        {"op": "fetch", "target": S3, "secrets": SECRETS, "snapshot": "ab12" * 16}, restic
    )
    assert got["workload"] == "notes" and got["record"] == {"id": "x"} and directory.is_dir()
    assert restic.calls[-1][1].endswith(f":{directory}")
    with pytest.raises(offsite.OffsiteError, match="already"):
        offsite.handle(
            {"op": "fetch", "target": S3, "secrets": SECRETS, "snapshot": "ab12" * 16}, restic
        )
    with pytest.raises(offsite.OffsiteError, match="not usable"):  # never a prefix
        offsite.handle(
            {"op": "fetch", "target": S3, "secrets": SECRETS, "snapshot": "ab12ab12"}, restic
        )
    with pytest.raises(ValueError):
        offsite.handle(
            {"op": "forget", "target": S3, "secrets": SECRETS, "workload": "../x"}, restic
        )


def test_the_newest_backup_on_your_own_machines_is_copied_once():
    from opstend.workloads.backups import Backup

    now = datetime(2026, 11, 30, 12, tzinfo=UTC)

    def record(i, node, age, copied=None):
        return Backup(
            id=f"{i:012d}",
            workload_id="notes",
            name="Notes",
            state="complete",
            created_at=now - timedelta(hours=age),
            host_id="h",
            stored_on="s",
            node_id=node,
            outside=copied,
        )

    w = type("W", (), {"id": "notes"})()

    def propose(at=now, where="s3/a"):
        return planner._outside(w, mine, at, lambda x: "Notes", where, {"own"})

    mine = [record(2, "managed", 1), record(1, "own", 2)]
    found = propose()
    assert found[0].steps[0].params == {"workload": "notes", "backup": f"{1:012d}"}
    mine[1].outside = {"state": "copied", "to": "s3/a"}
    # A copy outside counts once it was read back; then again every week.
    checking = propose()
    assert checking[0].steps[0].action == "workload.offsite_verify"
    assert checking[0].steps[0].params == {"workload": "notes", "backup": f"{1:012d}"}
    mine[1].outside = {"state": "copied", "to": "s3/a", "verified": {"at": now.isoformat()}}
    assert propose() == []
    assert propose(now + timedelta(days=8))[0].steps[0].action == "workload.offsite_verify"
    mine[1].outside["verify_failed"] = {"at": now.isoformat(), "error": "damaged"}
    mine[1].outside["verified"] = {"at": (now - timedelta(days=1)).isoformat()}
    flagged = propose()
    assert flagged[0].steps == [] and flagged[0].urgent and "damaged" in flagged[0].reason
    assert propose(now + timedelta(hours=7))[0].steps[0].action == "workload.offsite_verify"
    mine[1].outside = {"state": "copied", "to": "s3/a", "verified": {"at": now.isoformat()}}
    moved = propose(where="s3/b")
    assert moved[0].key != found[0].key, "a new storage gets its own copy"
    assert moved[0].budget != found[0].budget, "not held up by the pause after the first"
    mine[1].outside = {"state": "failed", "at": now.isoformat(), "error": "no route", "to": "s3/a"}
    waiting = propose()
    assert waiting[0].steps == [] and "no route" in waiting[0].reason, "not retried at once"
    assert propose(now + timedelta(hours=7))[0].steps[0].action == "workload.offsite_push"


def test_only_your_own_machines_get_the_storage_credentials():
    own = Node(id="a", name="a", address="x", state=NodeState.HEALTHY)
    managed = Node(id="b", name="b", address="x", labels={"external": "yes"})
    assert outside.may_copy(own) and not outside.may_copy(managed) and not outside.may_copy(None)


async def test_settings_are_tried_before_they_are_kept_and_secrets_sealed():
    from opstend.core.store import Store
    from opstend.secrets import DataKey, Vault

    store, writes = Store(), []
    vault = Vault(store, DataKey.generate())

    async def write(command):
        writes.append(command)
        store.apply(command)

    class Runner:
        def __init__(self, created=True, code=0):
            self.created, self.code, self.sent = created, code, []

        async def run(self, argv, input_data=None, **kw):
            self.sent.append(json.loads(input_data))
            out = json.dumps({"created": self.created, "copies": 0})
            return type("R", (), {"code": self.code, "stdout": out, "stderr": "denied"})()

    wanted = outside.Settings(target=outside.Target(**S3))
    with pytest.raises(RuntimeError, match="denied"):
        await outside.configure(
            wanted,
            {"access_key": "AK"},
            store=store,
            vault=vault,
            write=write,
            runner=Runner(code=1),
        )
    assert outside.settings(store) is None and not writes
    with pytest.raises(RuntimeError, match="Enter its password"):
        await outside.configure(
            wanted, {}, store=store, vault=vault, write=write, runner=Runner(created=False)
        )
    runner = Runner()
    done = await outside.configure(
        wanted,
        {"access_key": "AK", "secret_key": "SECRET-VALUE"},
        store=store,
        vault=vault,
        write=write,
        runner=runner,
    )
    assert done["password"] and runner.sent[0]["secrets"]["password"] == done["password"]
    assert "SECRET-VALUE" not in json.dumps(store.dump()) and done["password"] not in json.dumps(
        store.dump()
    )
    again = await outside.configure(
        wanted, {}, store=store, vault=vault, write=write, runner=Runner(created=False)
    )
    assert again["password"] is None
    assert outside.reveal(vault, outside.settings(store))["secret_key"] == "SECRET-VALUE"


def test_the_login_key_lives_only_in_an_agent_for_one_operation(tmp_path):
    """The real ssh-agent and ssh-add: the key arrives on stdin and is never a file."""
    import shutil
    import subprocess

    if not shutil.which("ssh-agent") or not shutil.which("ssh-keygen"):
        pytest.skip("needs the OpenSSH client")
    made = tmp_path / "made"
    keygen = [shutil.which("ssh-keygen"), "-q", "-t", "ed25519", "-N", "", "-f", str(made)]
    subprocess.run(keygen, check=True)
    key = made.read_text()
    made.unlink()
    private = tmp_path / "private"
    private.mkdir()
    env = {"SSH_AUTH_SOCK": str(private / offsite.AGENT)}
    listing = [shutil.which("ssh-add"), "-l"]
    with offsite.login_agent(private, key):
        held = subprocess.run(listing, env=env, capture_output=True, text=True, check=False)
        assert "ED25519" in held.stdout
        files = [p for p in private.rglob("*") if p.is_file()]
        assert not files, "nothing written"
    after = subprocess.run(listing, env=env, capture_output=True, text=True, check=False)
    assert after.returncode != 0, "gone with the operation"
    with (
        pytest.raises(offsite.OffsiteError, match="without a passphrase"),
        offsite.login_agent(private, "not a key"),
    ):
        pass


def test_opstends_own_copy_goes_outside_by_its_checked_name(tmp_path, monkeypatch):
    config = tmp_path / "opstend.yaml"
    config.write_text(f"data_dir: {tmp_path}\n")
    monkeypatch.setattr(offsite, "CONFIG", str(config))
    (tmp_path / "recovery").mkdir()
    name = "opstend-state-20261202T013221Z.opr"
    (tmp_path / "recovery" / name).write_bytes(b"sealed for the recovery code")
    restic = Restic()
    done = offsite.handle({"op": "state", "target": S3, "secrets": SECRETS, "name": name}, restic)
    assert done["snapshot"] == "ab12" * 16 and done["name"] == name
    assert done["sha256"] == hashlib.sha256(b"sealed for the recovery code").hexdigest()
    assert done["bytes"] == len(b"sealed for the recovery code")
    pushed = next(c for c in restic.calls if c[0] == "backup")
    assert "opstend,opstend-state" in pushed and pushed[-1] == str(tmp_path / "recovery" / name)
    forgot = restic.calls[-1]
    assert forgot[0] == "forget" and "opstend-state" in forgot and "--prune" in forgot
    assert forgot[forgot.index("--keep-last") + 1] == "7"
    assert forgot[forgot.index("--keep-tag") + 1] == offsite.VERIFIED, "the verified copy stays"
    for bad in ("../../etc/shadow", "opstend-state-x.opr", "notes.opr"):
        with pytest.raises(offsite.OffsiteError, match="not a copy"):
            offsite.handle({"op": "state", "target": S3, "secrets": SECRETS, "name": bad}, Restic())
    with pytest.raises(offsite.OffsiteError, match="not on this machine"):
        offsite.handle(
            {"op": "state", "target": S3, "secrets": SECRETS, "name": name.replace("01", "02")},
            Restic(),
        )
    # Only copies of applications are listed as such.
    restic = Restic(
        snapshots=[
            snapshot(),
            {"id": "cd34" * 16, "time": "x", "tags": ["opstend", "opstend-state"]},
        ]
    )
    assert [
        c["workload"]
        for c in offsite.handle({"op": "list", "target": S3, "secrets": SECRETS}, restic)["copies"]
    ] == ["notes"]


async def test_after_an_application_opstends_own_newest_copy_follows_once():
    from opstend.core.store import Store
    from opstend.disaster import copies
    from opstend.secrets import DataKey, Vault
    from opstend.workloads.backup_ops import BackupOps

    store = Store()

    async def write(command):
        return store.apply(command)

    ops = BackupOps(store=store, write=write, vault=Vault(store, DataKey.generate()),
                    pull=None, side=None, restore_checks=lambda _w: None)  # fmt: skip

    class Runner:
        def __init__(self, code=0):
            self.code, self.sent = code, []

        async def run(self, argv, input_data=None, **kw):
            self.sent.append(json.loads(input_data))
            out = json.dumps({"snapshot": "cd34" * 16, "name": "x"})
            return type("R", (), {"code": self.code, "stdout": out, "stderr": "no space left"})()

    await ops.state_outside(Runner(), {"target": S3}, SECRETS)
    assert store.meta(copies.OUTSIDE) is None, "nothing to send before the first copy"
    name = "opstend-state-20261202T013221Z.opr"
    store.apply({"op": "meta", "key": copies.LATEST, "value": json.dumps({"name": name})})
    failing = Runner(code=1)
    await ops.state_outside(failing, {"target": S3}, SECRETS)
    told = json.loads(store.meta(copies.OUTSIDE))
    assert told["state"] == "failed" and "no space left" in told["error"]
    runner = Runner()
    await ops.state_outside(runner, {"target": S3}, SECRETS)
    assert runner.sent[0]["op"] == "state" and runner.sent[0]["name"] == name
    assert json.loads(store.meta(copies.OUTSIDE))["state"] == "copied"
    again = Runner()
    await ops.state_outside(again, {"target": S3}, SECRETS)
    assert again.sent == [], "the same copy goes outside once"
