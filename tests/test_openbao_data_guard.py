"""A managed OpenBao is never started on empty data, so a lost site cannot turn into a new,
empty secret store that looks healthy (see docs/secrets.md and docs/disaster-recovery.md)."""

from types import SimpleNamespace

import pytest

from opstend import actions
from opstend.adapters.runner import Result
from opstend.core.models import Host as Machine
from opstend.core.store import Store
from opstend.workloads import backups
from opstend.workloads.catalog import load_builtin


class Host:
    """A host where the named podman volumes exist."""

    def __init__(self, volumes):
        self.volumes = set(volumes)
        self.calls = []

    async def run(self, argv, **_kw):
        self.calls.append(argv)
        if argv[:3] == ["podman", "volume", "exists"]:
            return Result(argv, 0 if argv[3] in self.volumes else 1, "", "")
        return Result(argv, 0, "", "")


def openbao():
    return load_builtin()["openbao"].instantiate(
        "openbao", "OpenBao", {"tls_cert": "c"}, {"tls_key": "s"}
    )


def test_openbao_keeps_its_raft_data_in_a_volume_that_is_backed_up():
    w = openbao()
    assert [v.name for s in w.services for v in s.volumes if v.backup] == ["data"]
    assert backups.data_volumes(w), "so a backup exists to restore from after a site loss"


async def test_a_replacement_host_without_the_data_is_not_started_empty():
    w = openbao()
    here = Host(volumes=[])  # a fresh machine: no volume
    gone = await backups.missing_data(w, here)
    assert gone == ["data"]
    message = backups.data_is_gone(gone)
    assert "Nothing is started with empty data" in message and "backup" in message
    assert not [c for c in here.calls if c[:3] == ["podman", "volume", "create"]], (
        "checking never creates the volume"
    )


async def test_the_host_that_still_has_its_data_is_fine():
    assert await backups.missing_data(openbao(), Host(volumes=["opstend-openbao-data"])) == []


async def test_an_ordinary_application_with_a_missing_volume_is_still_refused():
    w = load_builtin()["gitea"].instantiate("gitea", "Gitea", {}, {})
    w.host_id = "linux:a"
    store = Store()
    store.put(
        "host",
        "linux:a",
        Machine(
            id="linux:a", name="a", kind="linux", platform="linux", address="10.0.0.9"
        ).model_dump(mode="json"),
    )
    store.put("workload", w.id, {**w.model_dump(mode="json"), "has_data": True})
    here = Host(volumes=[])
    backend = actions.LiveBackend(store, {}, {}, {"linux:a": SimpleNamespace(runner=here)})
    with pytest.raises(RuntimeError, match="Nothing is started with empty data"):
        await backend.call("workload.deploy", {"workload": w.id, "host": "linux:a"})
    assert not [c for c in here.calls if c[:3] == ["podman", "volume", "create"]]
