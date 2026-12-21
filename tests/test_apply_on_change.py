"""`apply` on the careful path of a change (docs/adapters.md): the new value is passed on
to the copy first, then to the application; a failure on the copy changes nothing, a
failure for real goes back and passes the value from before on again, and when even that
fails, the job says so plainly."""

import asyncio
import json

import pytest

from opstend.adapters.runner import Result
from opstend.core.jobs import StepFailed
from opstend.core.models import NodeState
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import Workload
from opstend.workloads.update_ops import UpdateOps
from test_app_updates import Updating
from test_backups import cluster, operations, puller, sides

OLD_PW, NEW_PW = "old-password-long", "new-password-long"

ADAPTER = {
    "id": "notes",
    "name": "Notes",
    "version": "1.0.0",
    "description": "Keeps notes.",
    "services": [
        {"name": "db", "image": "docker.io/library/postgres:17",
         "volumes": [{"name": "db", "path": "/var/lib/postgresql/data"}]},
        {"name": "web", "image": "ghcr.io/acme/notes:2.1",
         "ports": [{"container": 8080, "exposure": "lan"}],
         "volumes": [{"name": "cache", "path": "/cache", "backup": False}]},
    ],
    "tests": [{"name": "web", "service": "web", "port": 8080, "path": "/"}],
    "actions": [{"id": "set-admin-password", "label": "Set the admin password",
                 "service": "web", "command": ["set-admin-password"],
                 "input": {"type": "object", "properties": {"value": {"type": "string"}}}}],
    "settings": [{"name": "admin_password", "label": "Admin password", "type": "secret",
                  "env": "ADMIN_PASSWORD", "service": "web",
                  "apply": {"action": "set-admin-password"}}],
}  # fmt: skip


class Applying(Updating):
    """Answers the action `set-admin-password` like the software would; `refuse` names
    values it refuses, in a copy ("copy:<value>") or for real ("live:<value>")."""

    def __init__(self, log, name, refuse=()):
        super().__init__(log, name)
        self.refuse = set(refuse)
        self.applied: list[tuple[str, str]] = []

    async def run(self, argv, **kw):
        if '--entrypoint=["set-admin-password"]' in argv:
            network = argv[argv.index("--network") + 1]
            where = "copy" if ("vfy-" in network or "upd-" in network) else "live"
            value = json.loads(kw["input_data"])["value"]
            self.applied.append((where, value))
            self.log.append(f"{self.name}: apply {where}")
            if f"{where}:{value}" in self.refuse:
                said = {"format": 1, "error": f"refused {value}"}
                return Result(argv, 1, json.dumps(said), "")
            return Result(argv, 0, json.dumps({"format": 1, "data": {}}), "")
        return await super().run(argv, **kw)


def setup(monkeypatch, data=True, refuse=()):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store = cluster(
        ("a", "home", NodeState.HEALTHY, False), ("b", "home", NodeState.HEALTHY, False)
    )
    source, storage = sides(log)
    source.runner = Applying(log, "a", refuse)
    base = operations(log, store, source, storage, puller(log))
    ops = UpdateOps(
        **{
            k: getattr(base, k)
            for k in ("store", "write", "vault", "pull", "side", "restore_checks")
        }
    )
    adapter = Adapter.model_validate(ADAPTER)
    if not data:
        adapter.services[0].volumes = []
    store.put("secret", "pw-old", ops.vault.seal("pw-old", OLD_PW, "test", "workload/notes"))
    store.put("secret", "pw-new", ops.vault.seal("pw-new", NEW_PW, "test", "workload/notes"))
    w = adapter.instantiate("notes", "Notes", {}, {"admin_password": "pw-old"})
    w.host_id, w.state = "linux:a", "running"
    store.put("workload", "notes", w.model_dump(mode="json"))
    return log, store, ops, source.runner


def changed(ops):
    current = ops.running("notes")
    target = current.model_copy(deep=True)
    target.secrets = {**target.secrets, "ADMIN_PASSWORD": "pw-new"}
    return current, target


@pytest.mark.parametrize("data", [True, False])
async def test_the_new_value_goes_to_the_copy_first_then_for_real(monkeypatch, data):
    _log, store, ops, host = setup(monkeypatch, data)
    await ops.configure(*changed(ops))
    assert host.applied == [("copy", NEW_PW), ("live", NEW_PW)]
    after = Workload.model_validate(store.get("workload", "notes"))
    assert after.state == "running" and after.secrets["ADMIN_PASSWORD"] == "pw-new"
    assert NEW_PW not in json.dumps([*store.list("workload"), *store.list("job")])


async def test_a_value_the_copy_refuses_changes_nothing(monkeypatch):
    log, store, ops, host = setup(monkeypatch, refuse=[f"copy:{NEW_PW}"])
    with pytest.raises(StepFailed) as caught:
        await ops.configure(*changed(ops))
    assert "did not work on a copy" in str(caught.value)
    assert NEW_PW not in str(caught.value)
    assert host.applied == [("copy", NEW_PW)]  # never for real
    after = Workload.model_validate(store.get("workload", "notes"))
    assert after.state == "running" and after.secrets["ADMIN_PASSWORD"] == "pw-old"
    assert not any("rm -f --time 10 --depend notes-web" in x for x in log)


async def test_a_failure_for_real_goes_back_and_passes_the_old_value_on_again(monkeypatch):
    _log, store, ops, host = setup(monkeypatch, data=False, refuse=[f"live:{NEW_PW}"])
    with pytest.raises(RuntimeError, match="runs as before") as caught:
        await ops.configure(*changed(ops))
    assert NEW_PW not in str(caught.value)
    assert host.applied == [("copy", NEW_PW), ("live", NEW_PW), ("live", OLD_PW)]
    after = Workload.model_validate(store.get("workload", "notes"))
    assert after.state == "running" and after.secrets["ADMIN_PASSWORD"] == "pw-old"


async def test_with_data_going_back_brings_the_old_value_back_with_the_data(monkeypatch):
    log, store, ops, _host = setup(monkeypatch, refuse=[f"live:{NEW_PW}"])
    with pytest.raises(RuntimeError, match="runs as before"):
        await ops.configure(*changed(ops))
    final = max(store.list("backup"), key=lambda d: d["created_at"])
    assert any(f"copy backup:notes/{final['id']}/" in x for x in log[log.index("a: apply live") :])
    after = Workload.model_validate(store.get("workload", "notes"))
    assert after.state == "running" and after.secrets["ADMIN_PASSWORD"] == "pw-old"


async def test_when_going_back_fails_too_the_job_says_so(monkeypatch):
    _log, store, ops, _host = setup(
        monkeypatch, data=False, refuse=[f"live:{NEW_PW}", f"live:{OLD_PW}"]
    )
    with pytest.raises(RuntimeError, match="may still use the value of the change") as caught:
        await ops.configure(*changed(ops))
    assert NEW_PW not in str(caught.value) and OLD_PW not in str(caught.value)
    after = store.get("workload", "notes")
    assert after["state"] == "failed"
    assert "Settings and secrets" in after["message"]


async def test_an_update_passes_the_value_on_again(monkeypatch):
    _log, store, ops, host = setup(monkeypatch)
    from test_app_updates import NEW, news

    store.put("app_update", "notes", news("minor"))
    await ops.update("notes", {"web": NEW})
    assert host.applied == [("copy", OLD_PW), ("live", OLD_PW)]
