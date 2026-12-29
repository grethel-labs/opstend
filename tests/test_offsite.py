"""Backups outside the fleet: what reaches restic, and which backups go where."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from opstend.agent import check
from opstend.core.models import Node, NodeState
from opstend.selfmanage import backups as planner
from opstend.workloads import offsite, outside, rclone_remote, transfer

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
    with pytest.raises(ValueError):
        offsite.handle(
            {"op": "forget", "target": S3, "secrets": SECRETS, "workload": "../x"}, restic
        )


def test_the_newest_backup_on_your_own_machines_is_copied_once():
    from opstend.workloads.backups import Backup
    from opstend.workloads.locations import Location, describe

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
    a = Location(id="la", name="A", kind="s3", target={**S3, "bucket": "a"})
    b = Location(id="lb", name="B", kind="s3", target={**S3, "bucket": "b"})

    old = ("la", describe(a))  # the location the single storage became

    def propose(at=now, where=a):
        place = (where.id, where.name, {"own"})
        return planner._outside(w, mine, at, lambda x: "Notes", place, old)

    mine = [record(2, "managed", 1), record(1, "own", 2)]
    found = propose()
    assert found[0].steps[0].params == {
        "workload": "notes",
        "backup": f"{1:012d}",
        "location": "la",
    }
    copied = {"state": "copied", "verified": {"at": now.isoformat()}}
    mine[1].outside = {**copied, "to": describe(a)}  # before storage locations
    assert propose() == []
    mine[1].outside = {"la": copied}
    assert propose() == [], "copied in the shape per location"
    moved = propose(where=b)
    assert moved[0].key != found[0].key, "a new storage gets its own copy"
    assert moved[0].key == "copy:notes:lb"
    assert moved[0].steps[0].params["location"] == "lb"
    assert moved[0].budget != found[0].budget, "not held up by the pause after the first"
    failed = {"state": "failed", "at": now.isoformat(), "error": "no route"}
    for shape in ({**failed, "to": describe(a)}, {"la": failed}):
        mine[1].outside = shape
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
    from opstend.workloads import locations
    from opstend.workloads.backup_ops import BackupOps

    store, writes = Store(), []
    vault = Vault(store, DataKey.generate())

    async def write(command):
        writes.append(command)
        return store.apply(command)  # like the cluster: whether it was applied

    class Runner:
        def __init__(self, created=True, code=0, stderr="denied", refused=""):
            self.created, self.code, self.sent, self.stderr = created, code, [], stderr
            self.refused = refused

        async def run(self, argv, input_data=None, **kw):
            self.sent.append(json.loads(input_data))
            out = json.dumps({"created": self.created, "copies": 0})
            if self.refused:
                out = json.dumps({"refused": self.refused})
            return type("R", (), {"code": self.code, "stdout": out, "stderr": self.stderr})()

    ops = BackupOps(
        store=store, write=write, vault=vault, pull=None, side=None, restore_checks=None
    )

    async def configure(given, runner):
        return await outside.configure(
            wanted, given, store=store, vault=vault, write=write, ops=ops, nodes={"n": runner}
        )

    wanted = outside.Settings(target=outside.Target(**S3))
    with pytest.raises(RuntimeError, match="denied"):
        await configure({"access_key": "AK", "secret_key": "SK"}, Runner(code=1))
    assert locations.list_locations(store) == [] and locations.targets(store) == []
    assert store.list("secret") == [] and not store.meta(locations.SHARED)
    with pytest.raises(RuntimeError, match="Enter its password"):
        await configure(
            {"access_key": "AK", "secret_key": "SK"},
            Runner(code=1, refused="password"),
        )
    runner = Runner()
    done = await configure({"access_key": "AK", "secret_key": "SECRET-VALUE"}, runner)
    assert done["password"] and runner.sent[0]["secrets"]["password"] == done["password"]
    assert "SECRET-VALUE" not in json.dumps(store.dump()) and done["password"] not in json.dumps(
        store.dump()
    )
    again = await configure({}, Runner(created=False))
    assert again["password"] is None
    [(loc, _keep)] = locations.targets(store)
    assert locations.secrets_for(vault, store, loc)["secret_key"] == "SECRET-VALUE"


def test_a_wrong_repository_password_is_a_refusal_not_a_failure():
    class Said:
        def __init__(self, code, text):
            self.returncode, self.stderr, self.stdout = code, text, ""

    for code, text in ((12, ""), (1, "Fatal: wrong password or no key found")):
        restic = offsite.Restic("s3:x", {}, [], run=lambda *a, __s=Said(code, text), **k: __s)
        with pytest.raises(offsite.OffsiteError) as caught:
            restic.open_or_create()
        assert caught.value.kind == "password"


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
    assert done["bytes"] == 28 and len(done["sha256"]) == 64
    pushed = next(c for c in restic.calls if c[0] == "backup")
    assert "opstend,opstend-state" in pushed and pushed[-1] == str(tmp_path / "recovery" / name)
    forgot = restic.calls[-1]
    assert forgot[0] == "forget" and "opstend-state" in forgot and "--prune" in forgot
    assert forgot[forgot.index("--keep-last") + 1] == "7"
    for bad in ("../../etc/shadow", "opstend-state-x.opr", "notes.opr"):
        with pytest.raises(offsite.OffsiteError, match="not a copy"):
            offsite.handle({"op": "state", "target": S3, "secrets": SECRETS, "name": bad}, Restic())
    with pytest.raises(offsite.OffsiteError, match="not on this machine") as absent:
        offsite.handle(
            {"op": "state", "target": S3, "secrets": SECRETS, "name": name.replace("01", "02")},
            Restic(),
        )
    assert absent.value.kind == "absent"
    # An append-only location refuses thinning out: the copy is there, nothing is forgotten.
    restic = Restic()
    asked = {"op": "state", "target": S3, "secrets": SECRETS, "name": name, "thin": False}
    assert offsite.handle(asked, restic) == done
    assert [c[0] for c in restic.calls if c[0] == "forget"] == []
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
    from opstend.workloads.locations import Location

    store = Store()

    async def write(command):
        return store.apply(command)

    ops = BackupOps(store=store, write=write, vault=Vault(store, DataKey.generate()),
                    pull=None, side=None, restore_checks=lambda _w: None)  # fmt: skip
    loc = Location(id="l1", name="S3", kind="s3", target=S3)

    class Runner:
        def __init__(self, code=0):
            self.code, self.sent = code, []

        async def run(self, argv, input_data=None, **kw):
            self.sent.append(json.loads(input_data))
            out = json.dumps({"snapshot": "cd34" * 16, "name": "x"})
            return type("R", (), {"code": self.code, "stdout": out, "stderr": "no space left"})()

    await ops.state_outside(Runner(), loc)
    assert store.meta(copies.OUTSIDE) is None, "nothing to send before the first copy"
    name = "opstend-state-20261202T013221Z.opr"
    store.apply({"op": "meta", "key": copies.LATEST, "value": json.dumps({"name": name})})
    failing = Runner(code=1)
    await ops.state_outside(failing, loc)
    told = json.loads(store.meta(copies.OUTSIDE))["l1"]
    assert told["state"] == "failed" and "no space left" in told["error"]
    runner = Runner()
    await ops.state_outside(runner, loc)
    assert runner.sent[0]["op"] == "state" and runner.sent[0]["name"] == name
    assert json.loads(store.meta(copies.OUTSIDE))["l1"]["state"] == "copied"
    again = Runner()
    await ops.state_outside(again, loc)
    assert again.sent == [], "the same copy goes outside once"
    # Found in the lab: a new copy is made on one machine, and the others fetch it a little
    # later. A machine that has not got it yet is no failure; the next copy brings it.
    newer = "opstend-state-20261202T023221Z.opr"
    store.apply({"op": "meta", "key": copies.LATEST, "value": json.dumps({"name": newer})})

    class Absent(Runner):
        async def run(self, argv, input_data=None, **kw):
            self.sent.append(json.loads(input_data))
            out = json.dumps({"refused": "absent", "error": "this copy is not on this machine"})
            return type("R", (), {"code": 1, "stdout": out, "stderr": ""})()

    absent = Absent()
    await ops.state_outside(absent, loc)
    assert absent.sent and json.loads(store.meta(copies.OUTSIDE))["l1"]["name"] == name
    assert json.loads(store.meta(copies.OUTSIDE))["l1"]["state"] == "copied"
    later = Runner()
    await ops.state_outside(later, loc)
    assert later.sent[0]["name"] == newer


# WebDAV, rclone, Internxt and REST servers: rclone runs from OpsTend's pinned path and
# reads its one remote from a private file; nothing secret reaches a command line.

RCLONE = "/opt/pinned/rclone"
LOGIN = "login-secret-value"
WEBDAV = {
    "kind": "webdav",
    "url": "https://192.0.2.20:8443/remote.php/dav/files/backup",
    "vendor": "nextcloud",
    "user": "backup@example.com",
    "path": "opstend/copies",
}
REMOTE = "[mine]\ntype = s3\nprovider = Minio\naccess_key_id = AK\nsecret_access_key = SK\n"
INTERNXT_REMOTE = (
    "[internxt]\ntype = internxt\nemail = me@example.com\npass = OBSCURED\n"
    'mnemonic = MNEMONIC\ntoken = {"access_token":"old","expiry":"2026-12-12T10:00:00Z"}\n'
)
INTERNXT = {"kind": "internxt", "email": "me@example.com", "path": "opstend"}
REST = {"kind": "rest", "url": "https://192.0.2.30:8000/", "path": "fleet", "user": "copies"}
CERT = "-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIU\n-----END CERTIFICATE-----\n"


def done(code=0, out="", err=""):
    return type("R", (), {"returncode": code, "stdout": out, "stderr": err})()


def obscured(secret):
    # Stands in for rclone's reversible obscuring: a value that is not the secret itself.
    return "obs" + secret[::-1].encode().hex()


class Rclone:
    """Answers like `rclone obscure -`, like `rclone config` and like restic over rclone;
    remembers every command line and environment."""

    def __init__(self, restic=None, config=None):
        self.argv, self.envs, self.inputs, self.timeouts = [], [], [], []
        self.restic, self.config = restic, config

    def __call__(self, argv, env=None, input=None, **kw):
        self.timeouts.append(kw.get("timeout"))
        self.argv.append(list(argv))
        self.envs.append(dict(env or {}))
        self.inputs.append(input)
        if argv[1:] == ["obscure", "-"]:
            return done(out=obscured(input) + "\n")
        if argv[0] == "restic":
            return self.restic(argv, env) if self.restic else done(out="[]")
        return self.config(argv, env)


def test_webdav_repository_and_config_file(tmp_path):
    run = Rclone()
    secrets = {"password": "p" * 20, "login": LOGIN}
    repo, env, options = offsite.repository(WEBDAV, secrets, tmp_path, run=run, program=RCLONE)
    conf = tmp_path / "rclone.conf"
    assert repo == "rclone:opstend:opstend/copies"
    assert env["RCLONE_CONFIG"] == str(conf) and env["RESTIC_PASSWORD"] == "p" * 20
    assert options == ["-o", f"rclone.program={RCLONE}", "--pack-size", "64"]
    assert conf.stat().st_mode & 0o777 == 0o600
    written = rclone_remote.parse(conf.read_text())
    assert conf.read_text().startswith("[opstend]\n")
    assert written == {
        "type": "webdav",
        "url": WEBDAV["url"],
        "vendor": "nextcloud",
        "user": "backup@example.com",
        "pass": obscured(LOGIN),
    }
    assert run.argv == [[RCLONE, "obscure", "-"]] and run.inputs == [LOGIN]
    assert LOGIN not in conf.read_text() and LOGIN not in json.dumps([repo, env, options])
    for bad in (
        {**WEBDAV, "url": "ftp://192.0.2.20/dav"},
        {**WEBDAV, "url": "https://user:pw@192.0.2.20/dav"},
        {**WEBDAV, "url": "https://192.0.2.20/dav?x=1"},
        {**WEBDAV, "url": "https://192.0.2.20/dav#x"},
        {**WEBDAV, "url": "https://192.0.2.20/a/../b"},
        {**WEBDAV, "url": "https://bad host/dav"},
        {**WEBDAV, "vendor": "sharepoint\nprogram = x"},
        {**WEBDAV, "vendor": "fastmail"},
        {**WEBDAV, "user": "a b"},
        {**WEBDAV, "user": "a:b"},
        {**WEBDAV, "user": '"quoted'},
        {**WEBDAV, "user": ""},
        {**WEBDAV, "path": "a/../b"},
        {**WEBDAV, "path": ""},
    ):
        with pytest.raises(offsite.OffsiteError):
            offsite.repository(bad, secrets, tmp_path, run=Rclone(), program=RCLONE)
    with pytest.raises(offsite.OffsiteError, match="password"):
        offsite.repository(WEBDAV, {"password": "p" * 20}, tmp_path, run=Rclone(), program=RCLONE)
    plain, _, _ = offsite.repository(
        {**WEBDAV, "url": "http://192.0.2.20/dav"}, secrets, tmp_path, run=run, program=RCLONE
    )
    assert plain == "rclone:opstend:opstend/copies", "http is allowed; the form warns"


def test_rclone_repository_refuses_local(tmp_path):
    secrets = {"password": "p" * 20, "remote": REMOTE}
    target = {"kind": "rclone", "type": "local", "path": "/fleet/copies"}
    repo, env, options = offsite.repository(target, secrets, tmp_path, program=RCLONE)
    conf = (tmp_path / "rclone.conf").read_text()
    assert repo == "rclone:opstend:/fleet/copies" and env["RCLONE_CONFIG"].endswith("rclone.conf")
    assert conf.startswith("[opstend]\n") and "[mine]" not in conf, "only our own name"
    assert rclone_remote.parse(conf)["type"] == "s3", "the pasted type counts, not target"
    assert "--pack-size" in options
    for remote in (
        "[x]\ntype = local\n",
        "[x]\ntype = s3\n[y]\ntype = local\n",
        "[x]\ntype = sftp\nssh = sh -c id\n",
        "",
    ):
        with pytest.raises(offsite.OffsiteError):
            offsite.repository(
                {"kind": "rclone", "path": "copies"},
                {"password": "p" * 20, "remote": remote},
                tmp_path,
                program=RCLONE,
            )
    with pytest.raises(offsite.OffsiteError):
        offsite.repository({"kind": "rclone", "path": "../x"}, secrets, tmp_path, program=RCLONE)


def test_internxt_needs_internxt_type(tmp_path):
    with pytest.raises(offsite.OffsiteError, match="Internxt"):
        offsite.repository(
            INTERNXT, {"password": "p" * 20, "remote": REMOTE}, tmp_path, program=RCLONE
        )
    secrets = {"password": "p" * 20, "remote": INTERNXT_REMOTE}
    repo, env, _ = offsite.repository(INTERNXT, secrets, tmp_path, program=RCLONE)
    assert repo == "rclone:opstend:opstend" and "RCLONE_CONFIG" in env
    assert rclone_remote.parse((tmp_path / "rclone.conf").read_text())["mnemonic"] == "MNEMONIC"


def test_rest_repository_with_cacert(tmp_path):
    secrets = {"password": "p" * 20, "login": LOGIN}
    repo, env, options = offsite.repository({**REST, "cacert": CERT}, secrets, tmp_path)
    assert repo == "", "the repository travels in the environment only"
    assert env["RESTIC_REPOSITORY"] == f"rest:https://copies:{LOGIN}@192.0.2.30:8000/fleet"
    assert "RESTIC_REST_USERNAME" not in env and "RESTIC_REST_PASSWORD" not in env
    assert options == ["--cacert", str(tmp_path / "ca.pem")]
    assert (tmp_path / "ca.pem").read_text() == CERT
    assert LOGIN not in json.dumps(options)
    _, env, options = offsite.repository({**REST, "path": "/a/b"}, secrets, tmp_path)
    assert env["RESTIC_REPOSITORY"].endswith("@192.0.2.30:8000/a/b") and options == []
    _, env, _ = offsite.repository({**REST, "user": ""}, {"password": "p" * 20}, tmp_path)
    assert env["RESTIC_REPOSITORY"] == "rest:https://192.0.2.30:8000/fleet", "no login"
    for bad in (
        {**REST, "url": "http://192.0.2.30:8000/"},
        {**REST, "url": "https://u:p@192.0.2.30/"},
        {**REST, "url": "https://192.0.2.30/x?y=1"},
        {**REST, "url": "https://192.0.2.30/other"},
        {**REST, "user": "a b"},
        {**REST, "user": "x" * 65},
        {**REST, "path": "a/../b"},
        {**REST, "cacert": "not a certificate"},
        {**REST, "cacert": CERT + "A" * 8192},
    ):
        with pytest.raises(offsite.OffsiteError):
            offsite.repository(bad, secrets, tmp_path)
    with pytest.raises(offsite.OffsiteError):
        offsite.repository(REST, {"password": "p" * 20}, tmp_path)
    with pytest.raises(offsite.OffsiteError, match="S3, SFTP, WebDAV, rclone, Internxt or a REST"):
        offsite.repository({"kind": "ftp"}, secrets, tmp_path)


TRICKY = "p@ss:w/rd%?#"


def test_rest_login_is_encoded_and_never_on_argv_or_in_errors(tmp_path):
    from urllib.parse import quote, urlsplit

    secrets = {"password": "p" * 20, "login": TRICKY}
    _, env, _ = offsite.repository(REST, secrets, tmp_path)
    encoded = quote(TRICKY, safe="")
    assert env["RESTIC_REPOSITORY"] == f"rest:https://copies:{encoded}@192.0.2.30:8000/fleet"
    parsed = urlsplit(env["RESTIC_REPOSITORY"][len("rest:") :])
    assert parsed.hostname == "192.0.2.30" and parsed.port == 8000 and parsed.path == "/fleet"
    assert parsed.username == "copies"
    seen = []

    def restic(argv, env=None, **kw):
        seen.append(list(argv))
        assert env["RESTIC_REPOSITORY"].startswith("rest:https://copies:")
        return done(out="[]")

    offsite.perform(REST, secrets, {"op": "list"}, restic)
    assert seen and all("--repo" not in argv for argv in seen), "no --repo for REST"
    flat = " ".join(a for argv in seen for a in argv)
    assert TRICKY not in flat and encoded not in flat and "copies:" not in flat
    echoed = (
        f"Fatal: unable to open repository at rest:https://copies:{encoded}@192.0.2.30:8000/fleet:"
        f" Get https://copies:{TRICKY}@192.0.2.30:8000/fleet/config: connection refused"
    )
    for code, op in ((1, "list"), (1, "states"), (10, "states"), (1, "check")):

        def failing(argv, env=None, code=code, **kw):
            return done(code=code, err=echoed)

        with pytest.raises(offsite.OffsiteError) as refused:
            offsite.perform(REST, secrets, {"op": op}, failing)
        told = str(refused.value)
        assert TRICKY not in told and encoded not in told and "copies:" not in told, op
        assert "192.0.2.30" in told, "the server is still named"
    s3_seen = []
    offsite.perform(
        S3, SECRETS, {"op": "list"}, lambda a, **kw: s3_seen.append(a) or done(out="[]")
    )
    assert s3_seen[0][:2] == ["restic", "--repo"], "other kinds keep --repo"


def rotating(token):
    """restic over rclone that finds the remote's token rotated, as Internxt does."""

    def restic(argv, env):
        conf = Path(env["RCLONE_CONFIG"])
        text = conf.read_text()
        if token:
            old = rclone_remote.parse(text)
            conf.write_text(
                rclone_remote.render("opstend", {**old, "token": json.dumps({"t": token})})
            )
        args = argv[argv.index("--pack-size") + 2 :]
        if args[:2] == ["cat", "config"]:
            return done()
        return done(out="[]")

    return restic


def test_changed_config_comes_back_as_remote():
    secrets = {"password": "p" * 20, "remote": INTERNXT_REMOTE}
    run = Rclone(restic=rotating("new-one"))
    answer = offsite.perform(INTERNXT, secrets, {"op": "list"}, run, ensure=lambda: RCLONE)
    assert answer["copies"] == []
    assert answer["remote"].startswith("[opstend]\n")
    assert json.loads(rclone_remote.parse(answer["remote"])["token"]) == {"t": "new-one"}
    assert rclone_remote.parse(answer["remote"])["mnemonic"] == "MNEMONIC"
    unchanged = offsite.perform(
        INTERNXT, secrets, {"op": "list"}, Rclone(restic=rotating("")), ensure=lambda: RCLONE
    )
    assert "remote" not in unchanged


def test_a_rotated_token_comes_back_with_a_refusal_too(capsys, monkeypatch):
    def failing(argv, env):
        rotating("newer")(argv, env)
        return done(code=1, err="Fatal: unable to save snapshot: no space left")

    secrets = {"password": "p" * 20, "remote": INTERNXT_REMOTE}
    with pytest.raises(offsite.OffsiteError) as refused:
        offsite.perform(
            INTERNXT, secrets, {"op": "list"}, Rclone(restic=failing), ensure=lambda: RCLONE
        )
    assert json.loads(rclone_remote.parse(refused.value.remote)["token"]) == {"t": "newer"}

    def handle(request):
        raise refused.value

    monkeypatch.setattr(offsite, "handle", handle)
    monkeypatch.setattr(offsite, "ensure_restic", lambda: None)
    monkeypatch.setattr("sys.stdin", type("S", (), {"readline": lambda self: "{}"})())
    assert offsite.cli() == 1
    out, err = capsys.readouterr()
    told = json.loads(out.strip().splitlines()[-1])
    assert told["refused"] == "" and "newer" in told["remote"]
    assert "newer" not in err, "the remote is never written to the log"


def test_pack_size_for_rclone_kinds(tmp_path):
    seen = []

    def restic(argv, env):
        seen.append(argv)
        return done(out="[]")

    secrets = {"password": "p" * 20, "remote": REMOTE, "login": LOGIN}
    for target in (WEBDAV, {"kind": "rclone", "path": "copies"}, INTERNXT):
        given = {**secrets, "remote": INTERNXT_REMOTE} if target is INTERNXT else secrets
        run = Rclone(restic=restic)
        offsite.perform(target, given, {"op": "list"}, run, ensure=lambda: RCLONE)
        argv = seen[-1]
        assert argv[argv.index("--pack-size") + 1] == "64"
        assert f"rclone.program={RCLONE}" in argv
        assert not any(LOGIN in a or a == "SK" for line in run.argv for a in line)
    calls = []

    def s3(argv, env=None, **kw):
        calls.append(argv)
        return done(out="[]")

    def never():
        raise AssertionError("rclone is not needed for S3")

    offsite.perform(S3, SECRETS, {"op": "list"}, s3, ensure=never)
    assert "--pack-size" not in calls[-1]


def test_lost_token_is_signin_refusal():
    lost = (
        'rclone: Failed to create file system for "opstend:opstend": failed to get token - '
        "please run: rclone config reconnect opstend: - empty token found\n"
        "Fatal: unable to open repository at rclone:opstend:opstend: error talking HTTP to rclone"
    )

    def restic(argv, env):
        return done(code=1, err=lost)

    secrets = {"password": "p" * 20, "remote": INTERNXT_REMOTE}
    for op in ("list", "check", "states"):
        with pytest.raises(offsite.OffsiteError) as refused:
            offsite.perform(
                INTERNXT, secrets, {"op": op}, Rclone(restic=restic), ensure=lambda: RCLONE
            )
        assert refused.value.kind == "signin", op

    def s3(argv, env=None, **kw):
        return done(code=1, err=lost)

    with pytest.raises(offsite.OffsiteError) as refused:
        offsite.perform(S3, SECRETS, {"op": "list"}, s3)
    assert refused.value.kind == "", "only a remote reached through rclone signs in again"

    def glitch(argv, env):
        return done(code=1, err="Fatal: connection reset by peer, will reconnect")

    secrets = {"password": "p" * 20, "login": LOGIN}
    with pytest.raises(offsite.OffsiteError) as refused:
        offsite.perform(WEBDAV, secrets, {"op": "list"}, Rclone(glitch), ensure=lambda: RCLONE)
    assert refused.value.kind == "", "a network glitch is not a lost sign-in"


def answer(state="", option=None, error=""):
    return done(out=json.dumps({"State": state, "Option": option, "Error": error, "Result": ""}))


TWO_FA = {"Name": "config_2fa", "Help": "Two-factor authentication code", "Required": True}


def signs_in(asks_code):
    """`rclone config update opstend` as Internxt's state machine answers it."""

    def config(argv, env):
        conf = Path(env["RCLONE_CONFIG"])
        options = rclone_remote.parse(conf.read_text())
        assert argv[:4] == [RCLONE, "config", "update", "opstend"] and "--non-interactive" in argv
        assert options["type"] == "internxt" and options["email"] == "me@example.com"
        assert options["pass"] == obscured(LOGIN)
        state = argv[argv.index("--state") + 1] if "--state" in argv else ""
        if state == "" and asks_code:
            return answer("2fa", TWO_FA)
        if state == "login" and asks_code:
            assert "--continue" in argv and options["2fa_code"] == "123456"
        elif state not in ("", "login"):
            return done(code=1, err=f"unknown state {state!r}")
        token = '{"access_token":"fresh","expiry":"2026-12-13T10:00:00Z"}'
        conf.write_text(
            rclone_remote.render(
                "opstend", {**options, "mnemonic": "MNEMONIC", "token": token, "2fa_code": ""}
            )
        )
        return answer()

    return config


def test_sign_in_asks_for_code():
    run = Rclone(config=signs_in(asks_code=True))
    with pytest.raises(offsite.OffsiteError, match="two-factor") as refused:
        offsite.perform(INTERNXT, {"login": LOGIN}, {"op": "sign-in"}, run, ensure=lambda: RCLONE)
    assert refused.value.kind == "code"
    assert not any(LOGIN in a or "me@example.com" in a for line in run.argv for a in line)
    assert all(e.get("RCLONE_CONFIG", "").endswith("rclone.conf") for e in run.envs[1:])
    for target, secrets, request in (
        ({**INTERNXT, "email": "me @example.com"}, {"login": LOGIN}, {}),
        ({**INTERNXT, "email": "nobody"}, {"login": LOGIN}, {}),
        (INTERNXT, {}, {}),
        (INTERNXT, {"login": LOGIN, "code": "12345"}, {}),
        (INTERNXT, {"login": LOGIN, "code": "123456\n"}, {}),
        ({**INTERNXT, "kind": "webdav"}, {"login": LOGIN}, {}),
    ):
        with pytest.raises(offsite.OffsiteError):
            offsite.perform(
                target, secrets, {"op": "sign-in", **request}, Rclone(), ensure=lambda: RCLONE
            )


def test_sign_in_with_code_returns_remote():
    run = Rclone(config=signs_in(asks_code=True))
    secrets = {"login": LOGIN, "code": "123456"}
    got = offsite.perform(INTERNXT, secrets, {"op": "sign-in"}, run, ensure=lambda: RCLONE)
    assert set(got) == {"remote"}
    remote = rclone_remote.parse(got["remote"])
    assert got["remote"].startswith("[opstend]\n") and "2fa_code" not in remote
    assert remote["mnemonic"] == "MNEMONIC" and "fresh" in remote["token"]
    assert remote["pass"] == obscured(LOGIN) and remote["email"] == "me@example.com"
    flat = [a for line in run.argv for a in line]
    assert "123456" not in " ".join(flat) and LOGIN not in " ".join(flat), "never on argv"
    assert run.argv[-1][-3:] == ["--continue", "--state", "login"]
    without = Rclone(config=signs_in(asks_code=False))
    got = offsite.perform(
        INTERNXT, {"login": LOGIN}, {"op": "sign-in"}, without, ensure=lambda: RCLONE
    )
    assert "fresh" in rclone_remote.parse(got["remote"])["token"]
    assert len([a for a in without.argv if a[1] == "config"]) == 1

    def wrong(argv, env):
        return done(code=1, err="Error: login failed: wrong email or password")

    with pytest.raises(offsite.OffsiteError, match="login failed"):
        offsite.perform(
            INTERNXT,
            {"login": LOGIN},
            {"op": "sign-in"},
            Rclone(config=wrong),
            ensure=lambda: RCLONE,
        )


def stdin(text):
    return type("S", (), {"readline": lambda self: text})()


def test_a_rotated_token_survives_a_timeout_too(capsys, monkeypatch):
    import subprocess

    def slow(argv, env):
        rotating("after-hours")(argv, env)
        raise subprocess.TimeoutExpired(argv[:3], offsite.TIMEOUT)

    secrets = {"password": "p" * 20, "remote": INTERNXT_REMOTE}

    def handle(request):
        return offsite.perform(
            INTERNXT, secrets, {"op": "list"}, Rclone(restic=slow), ensure=lambda: RCLONE
        )

    monkeypatch.setattr(offsite, "handle", handle)
    monkeypatch.setattr(offsite, "ensure_restic", lambda: None)
    monkeypatch.setattr("sys.stdin", stdin("{}"))
    assert offsite.cli() == 1
    out, err = capsys.readouterr()
    told = json.loads(out.strip().splitlines()[-1])
    assert told["refused"] == ""
    assert json.loads(rclone_remote.parse(told["remote"])["token"]) == {"t": "after-hours"}
    assert "timed out" in err and "after-hours" not in err

    def broken(argv, env):
        raise subprocess.TimeoutExpired(argv[:3], offsite.TIMEOUT)

    with pytest.raises(subprocess.TimeoutExpired):
        offsite.perform(
            INTERNXT, secrets, {"op": "list"}, Rclone(restic=broken), ensure=lambda: RCLONE
        )


def test_a_check_ends_on_the_node_before_the_controller_stops_waiting(monkeypatch):
    """Regression: the controller gave up on a check after `CHECK_TIMEOUT` and with it
    on a token rclone had rotated meanwhile. The node ends a check itself before that,
    and a rotated token still comes back in the answer."""
    from opstend.workloads import backup_ops

    assert offsite.CHECK_DEADLINE < backup_ops.CHECK_TIMEOUT
    secrets = {"password": "p" * 20, "remote": INTERNXT_REMOTE}
    run = Rclone(restic=rotating(""))
    offsite.perform(INTERNXT, secrets, {"op": "check"}, run, ensure=lambda: RCLONE)
    waits = [t for argv, t in zip(run.argv, run.timeouts, strict=True) if argv[0] == "restic"]
    assert waits and all(0 < t <= offsite.CHECK_DEADLINE for t in waits)
    pushing = Rclone(restic=rotating(""))
    offsite.perform(INTERNXT, secrets, {"op": "list"}, pushing, ensure=lambda: RCLONE)
    assert offsite.TIMEOUT in pushing.timeouts, "other operations keep the long limit"

    now = [0.0]
    monkeypatch.setattr(offsite, "_clock", lambda: now[0])
    rotate = rotating("in-time")

    def late(argv, env):
        answer = rotate(argv, env)
        now[0] += offsite.CHECK_DEADLINE  # the first call took all the time there is
        return answer

    with pytest.raises(offsite.OffsiteError) as ended:
        offsite.perform(
            INTERNXT, secrets, {"op": "check"}, Rclone(restic=late), ensure=lambda: RCLONE
        )
    assert json.loads(rclone_remote.parse(ended.value.remote)["token"]) == {"t": "in-time"}


def test_a_short_login_is_masked_only_where_it_is_a_login():
    secrets = {"password": "p" * 20, "login": "1"}
    echoed = (
        "Fatal: unable to open repository at rest:https://copies:1@192.0.2.30:8000/fleet: "
        "dial tcp 192.0.2.30:8000: connection refused (1 try)"
    )

    def failing(argv, env=None, **kw):
        return done(code=1, err=echoed)

    with pytest.raises(offsite.OffsiteError) as refused:
        offsite.perform(REST, secrets, {"op": "list"}, failing)
    told = str(refused.value)
    assert "copies:1@" not in told and "://***@192.0.2.30:8000/fleet" in told
    assert "dial tcp 192.0.2.30:8000" in told and "(1 try)" in told, "nothing else garbled"
    long_login = "s3cr3t-l0gin"
    loose = f"Fatal: server said: bad password {long_login}"

    def echoes(argv, env=None, **kw):
        return done(code=1, err=loose)

    with pytest.raises(offsite.OffsiteError) as refused:
        offsite.perform(REST, {"password": "p" * 20, "login": long_login}, {"op": "list"}, echoes)
    assert long_login not in str(refused.value)


def test_encoded_dots_and_port_zero_are_refused(tmp_path):
    secrets = {"password": "p" * 20, "login": LOGIN}
    for bad in (
        {**WEBDAV, "url": "https://192.0.2.20/dav/%2e%2e/x"},
        {**WEBDAV, "url": "https://192.0.2.20/dav/a%20b"},
        {**WEBDAV, "url": "https://192.0.2.20:0/dav"},
    ):
        with pytest.raises(offsite.OffsiteError):
            offsite.repository(bad, secrets, tmp_path, run=Rclone(), program=RCLONE)
    with pytest.raises(offsite.OffsiteError, match="port"):
        offsite.repository({**REST, "url": "https://192.0.2.30:0/"}, secrets, tmp_path)


def test_a_bad_target_never_fetches_rclone_and_sign_in_needs_no_restic(capsys, monkeypatch):
    def never():
        raise AssertionError("rclone must not be fetched for a refused target")

    secrets = {"password": "p" * 20, "login": LOGIN, "remote": "[x]\ntype = local\n"}
    for target in (
        {**WEBDAV, "url": "ftp://192.0.2.20/"},
        {**WEBDAV, "path": "../x"},
        {"kind": "rclone", "path": "copies"},
        {**INTERNXT, "path": ""},
    ):
        with pytest.raises(offsite.OffsiteError):
            offsite.perform(target, secrets, {"op": "list"}, Rclone(), ensure=never)
    with pytest.raises(offsite.OffsiteError):
        offsite.perform(
            {**INTERNXT, "email": "x"}, {"login": LOGIN}, {"op": "sign-in"}, Rclone(), ensure=never
        )

    def no_restic():
        raise AssertionError("sign-in needs no restic")

    monkeypatch.setattr(offsite, "ensure_restic", no_restic)
    monkeypatch.setattr(offsite, "handle", lambda request: {"remote": "[opstend]\n"})
    monkeypatch.setattr("sys.stdin", stdin(json.dumps({"op": "sign-in"})))
    assert offsite.cli() == 0
    assert json.loads(capsys.readouterr().out) == {"remote": "[opstend]\n"}


def test_about_asks_rclone_for_free_space_with_the_private_config(tmp_path):
    seen = []

    def config(argv, env):
        seen.append((argv, env))
        text = Path(env["RCLONE_CONFIG"]).read_text()
        assert text.startswith("[opstend]\n")
        return done(out=json.dumps({"total": 1000, "used": 400, "free": 600, "other": 0}))

    secrets = {"password": "p" * 20, "login": LOGIN}
    answer = offsite.perform(
        WEBDAV, secrets, {"op": "about"}, Rclone(config=config), ensure=lambda: RCLONE
    )
    assert answer == {"free_bytes": 600, "total_bytes": 1000}
    assert seen[0][0] == [RCLONE, "about", "--json", "opstend:"]


def test_about_works_out_free_space_from_used_and_refuses_other_kinds():
    def config(argv, env):
        return done(out=json.dumps({"total": 1000, "used": 250}))

    secrets = {"password": "p" * 20, "login": LOGIN}
    got = offsite.perform(
        WEBDAV, secrets, {"op": "about"}, Rclone(config=config), ensure=lambda: RCLONE
    )
    assert got == {"free_bytes": 750, "total_bytes": 1000}
    with pytest.raises(offsite.OffsiteError, match="rclone"):
        offsite.perform(S3, SECRETS, {"op": "about"}, Rclone())


def test_about_a_server_that_cannot_tell_fails_and_a_rotated_remote_still_comes_back():
    def config(argv, env):
        conf = Path(env["RCLONE_CONFIG"])
        old = rclone_remote.parse(conf.read_text())
        conf.write_text(rclone_remote.render("opstend", {**old, "token": json.dumps({"t": "z"})}))
        return done(code=1, err="Failed to about: about not supported")

    secrets = {"password": "p" * 20, "remote": INTERNXT_REMOTE}
    with pytest.raises(offsite.OffsiteError) as failed:
        offsite.perform(
            INTERNXT, secrets, {"op": "about"}, Rclone(config=config), ensure=lambda: RCLONE
        )
    assert json.loads(rclone_remote.parse(failed.value.remote)["token"]) == {"t": "z"}


def test_a_machine_told_not_to_create_only_opens(tmp_path, monkeypatch):
    """Only one machine creates a repository (`BackupOps.check_location`); a check,
    push or state copy with `create: false` finds none and says so, and makes none."""
    from opstend.workloads import transfer

    (tmp_path / "copy").mkdir()
    monkeypatch.setattr(transfer, "backup_source", lambda *_a: str(tmp_path / "copy"))
    config = tmp_path / "opstend.yaml"
    config.write_text(f"data_dir: {tmp_path}\n")
    monkeypatch.setattr(offsite, "CONFIG", str(config))
    (tmp_path / "recovery").mkdir()
    name = "opstend-state-20261202T013221Z.opr"
    (tmp_path / "recovery" / name).write_bytes(b"sealed")
    for op in ("check", "push", "state"):
        restic = Restic(exists=False)
        asked = {"op": op, "target": S3, "secrets": SECRETS, "create": False, "name": name}
        asked |= {"workload": "notes", "backup": "0123456789ab"}
        with pytest.raises(offsite.OffsiteError) as missing:
            offsite.handle(asked, restic)
        assert missing.value.kind == "missing"
        assert ["init"] not in [c[:1] for c in restic.calls], f"{op} made no repository"
    allowed = Restic(exists=False)
    done = offsite.handle({"op": "check", "target": S3, "secrets": SECRETS}, allowed)
    assert done["created"] is True and ["init"] in [c[:1] for c in allowed.calls]


def test_opstends_own_state_goes_outside_without_waiting_for_the_next_backup():
    """The state copy is made every ten minutes, a backup once a day: the copy outside
    must not lag by a day (a site loss would undo what was decided since)."""
    from opstend.workloads.backups import Backup

    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    w = type("W", (), {"id": "notes"})()
    done = Backup(
        id="0123456789ab",
        workload_id="notes",
        name="Notes",
        state="complete",
        created_at=now - timedelta(hours=3),
        host_id="h",
        stored_on="s",
        node_id="own",
        outside={"l1": {"state": "copied"}},
    )
    found = planner._state_outside(w, [done], ("l1", "s3/a", {"own"}), "opstend-state-2.opr")
    assert [s.params for s in found[0].steps] == [
        {"workload": "notes", "backup": "0123456789ab", "location": "l1", "state_only": True}
    ]
    again = planner._state_outside(w, [done], ("l1", "s3/a", {"own"}), "opstend-state-3.opr")
    assert again[0].key != found[0].key, "every new copy is sent"
    # no backup of this application is outside, or on a machine that may copy: nothing here
    done.outside = None
    assert planner._state_outside(w, [done], ("l1", "s3/a", {"own"}), "x.opr") == []
    done.outside = {"l1": {"state": "copied"}}
    assert planner._state_outside(w, [done], ("l1", "s3/a", {"other"}), "x.opr") == []

    sent = planner.propose(
        [
            {
                "id": "notes",
                "name": "Notes",
                "adapter": "x",
                "environment": "production",
                "state": "running",
                "host_id": "h",
                "services": [
                    {
                        "name": "a",
                        "image": "i",
                        "volumes": [{"name": "d", "path": "/d", "backup": True}],
                    }
                ],
            }
        ],
        [done.model_dump(mode="json")],
        now,
        "UTC",
        lambda x: "Notes",
        [("l1", "s3/a", {"own"})],
        state_to_outside={"l1": "opstend-state-2.opr"},
    )
    assert any(p.key.startswith("offsite-state:") for p in sent)
    assert len([p for p in sent if p.key.startswith("offsite-state:")]) == 1, "once per round"


def test_the_state_copy_is_not_resent_and_a_failed_try_waits():
    import json

    from opstend.disaster import copies

    class Meta:
        def __init__(self, **values):
            self.values = {k: json.dumps(v) for k, v in values.items()}

        def meta(self, key):
            return self.values.get(key)

    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    newest = {"name": "n2.opr"}
    assert copies.unsent_outside(Meta(), "l1", now) is None, "no copy yet"
    assert copies.unsent_outside(Meta(**{copies.LATEST: newest}), "l1", now) == "n2.opr"
    done = {"name": "n2.opr", "state": "copied", "to": "s3/a"}
    assert (
        copies.unsent_outside(
            Meta(**{copies.LATEST: newest, copies.OUTSIDE: {"l1": done}}), "l1", now
        )
        is None
    )
    assert (
        copies.unsent_outside(
            Meta(**{copies.LATEST: newest, copies.OUTSIDE: {"l1": done}}), "l2", now
        )
        == "n2.opr"
    ), "another storage"
    failed = {"name": "n2.opr", "state": "failed", "to": "s3/a", "at": now.isoformat()}
    held = Meta(**{copies.LATEST: newest, copies.OUTSIDE: {"l1": failed}})
    assert copies.unsent_outside(held, "l1", now + timedelta(minutes=5)) is None
    assert copies.unsent_outside(held, "l1", now + timedelta(minutes=11)) == "n2.opr"


@pytest.mark.parametrize(
    "target, asked",
    [
        ({"kind": "sftp", "host": "backup.example", "port": 2222}, ("backup.example", 2222)),
        ({"kind": "sftp", "host": "backup.example"}, ("backup.example", 22)),
        ({"kind": "s3", "endpoint": "https://s3.example"}, ("s3.example", 443)),
        ({"kind": "webdav", "url": "http://dav.example/x"}, ("dav.example", 80)),
        ({"kind": "rest", "url": "https://rest.example:8000/"}, ("rest.example", 8000)),
        ({"kind": "internxt", "email": "me@example.com"}, None),
    ],
)
@pytest.mark.parametrize("answers", [True, False])
def test_asking_whether_a_location_answers_signs_in_nowhere(monkeypatch, target, asked, answers):
    import contextlib
    import socket

    from opstend.workloads import offsite

    tried = []

    def connect(address, timeout=None):
        tried.append(address)
        if not answers:
            raise TimeoutError
        return contextlib.nullcontext()

    def run(*_args, **_kwargs):
        raise AssertionError("no program is run to ask")

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(socket, "create_connection", connect)
    answer = offsite.handle({"op": "reach", "target": target, "secrets": {}}, run)
    assert answer == {"reached": answers if asked else None}
    assert tried == ([asked] if asked else [])
    if asked and asked[1] in (80, 443, 8000):  # a proxy answers for these, not the server
        monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
        assert offsite.handle({"op": "reach", "target": target}, run) == {"reached": None}


def test_the_repository_can_be_checked_on_its_own():
    """For a location nothing is removed from: as the leading node asks for it."""
    restic = Restic(snapshots=[snapshot()])
    asked = {"op": "sound", "target": S3, "secrets": SECRETS}

    assert offsite.handle(asked, restic) == {"held": None}
    assert [call[0] for call in restic.calls] == ["check"]
