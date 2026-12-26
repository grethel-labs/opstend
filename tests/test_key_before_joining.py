"""A node writes a data key to disk only once it is clear which one: its own when it
founds a cluster, the cluster's when the leader hands it over. A node that only carries
out never writes one (#628).
"""

import logging
import os
import ssl
import types
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from opstend import setup
from opstend.api.app import build_app
from opstend.cluster import node as cluster_node
from opstend.cluster.consensus import Role as RaftRole
from opstend.cluster.enrollment import EnrollmentError
from opstend.cluster.node import Identity
from opstend.config import Config
from opstend.runtime import JoinRefused, Runtime
from opstend.secrets import DataKey


class Leader:
    """A controller's real join endpoint. Only the network between the two is left out."""

    def __init__(self, folder: Path, monkeypatch):
        self.rt = rt = Runtime(Config(), demo=True)
        me = rt.config.node.id
        rt.raft.voters, rt.raft.role, rt.raft.leader_id = [me], RaftRole.LEADER, me

        async def propose(command, timeout=5.0):
            return rt.store.apply(command)

        rt.raft.propose = propose
        rt.identity = Identity(folder)
        rt.identity.bootstrap("home", me, ["192.0.2.1"])
        rt.web_certificate = rt.identity.path("node.crt")
        self.app = FastAPI()
        cluster_node.web_routes(self.app, rt)
        self.reachable = True

        async def certificate(_server):
            if not self.reachable:
                raise EnrollmentError("cannot be reached")
            return rt.web_certificate.read_bytes()

        def client(verify: ssl.SSLContext, timeout: float):
            return httpx.AsyncClient(transport=httpx.ASGITransport(self.app))

        monkeypatch.setattr(cluster_node, "_web_certificate_of", certificate)
        monkeypatch.setattr(cluster_node, "httpx", types.SimpleNamespace(AsyncClient=client))


class Joining:
    def __init__(self, folder: Path):
        self.data = folder / "data"
        self.code = folder / "join-token"
        self.key = self.data / "cluster" / "data.key"

    def runtime(self) -> Runtime:
        return Runtime(
            Config.model_validate(
                {
                    "data_dir": str(self.data),
                    "node": {"id": "node-far", "name": "far", "address": "127.0.0.1"},
                    "listen": {"cluster": "127.0.0.1:0"},
                    "cluster": {"join_token_file": str(self.code)},
                }
            )
        )


@pytest.fixture
def leader(tmp_path, monkeypatch):
    return Leader(tmp_path / "leader", monkeypatch)


@pytest.fixture
def far(tmp_path):
    (tmp_path / "far").mkdir()
    return Joining(tmp_path / "far")


@pytest.fixture
def written(far, monkeypatch):
    """Every key file opened for writing on the joining node, also one removed again."""
    found: list[str] = []
    real = os.open

    def spy(path, flags, *args, **kwargs):
        name = os.fspath(path)
        if flags & (os.O_WRONLY | os.O_RDWR) and str(far.data / "cluster") in str(name):
            found.append(Path(name).name)
        return real(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy)
    return found


def view_only_entries(rt: Runtime) -> list:
    return [e for e in rt.audit.entries(100) if e["action"] == "node.view_only"]


async def test_a_node_that_only_carries_out_never_writes_a_key(leader, far, written):
    far.code.write_text(await leader.rt.issue_join_token(external=True))
    rt = far.runtime()
    assert not far.key.exists(), "before it joined"
    await rt._cluster_setup()
    try:
        assert rt.identity.membership()["view_only"]
        assert not far.key.exists(), "joined, and no view arrived yet"
        # Nothing done with the vault later reaches the disk either.
        assert rt.vault.main is None
        other = DataKey.generate()
        rt.vault.add(other)
        rt.vault.use(other.id)
        assert rt.vault.key.key != leader.rt.vault.key.key
        assert not view_only_entries(rt), "there was nothing to remove"
    finally:
        await rt.stop()
    # Restarted before any view arrived.
    again = far.runtime()
    assert again.vault.main is None and leader.rt.vault.key.id not in again.vault.ring
    assert not far.key.exists() and not (far.data / "cluster" / "keys").exists()
    assert written == []


async def test_a_key_left_by_an_earlier_version_goes_when_the_node_joins(leader, far):
    left = DataKey.load_or_create(far.key)
    left.save(far.key.with_name("keys") / left.id)
    far.code.write_text(await leader.rt.issue_join_token(external=True))
    rt = far.runtime()
    await rt._cluster_setup()
    try:
        assert not far.key.exists() and not far.key.with_name("keys").exists()
        assert left.id not in rt.vault.ring and rt.vault.main is None
        assert len(view_only_entries(rt)) == 1
    finally:
        await rt.stop()


async def test_a_join_that_fails_leaves_no_key_and_the_node_can_still_found(leader, far, written):
    far.code.write_text(await leader.rt.issue_join_token(external=True))
    leader.reachable = False
    for _ in range(2):  # the service manager starts it again
        rt = far.runtime()
        with pytest.raises(EnrollmentError):
            await rt._cluster_setup()
        assert not far.key.exists() and not rt.identity.exists
        rt.raft.close()
    assert written == []
    rt = far.runtime()
    far.code.unlink()  # decided otherwise, even while it is starting
    await rt._cluster_setup()
    try:
        assert rt.identity.membership()["founder"] is True
        assert far.key.read_bytes() == rt.vault.key.key and rt.vault.main == far.key
        sealed = rt.vault.seal("s1", "a-password", label="x", owner="notifications")
        rt.store.put("secret", "s1", sealed)
    finally:
        await rt.stop()
    # What it sealed opens after a restart.
    assert far.runtime().vault.reveal("s1") == "a-password"


async def test_a_fully_trusted_node_gets_the_clusters_key_and_no_other(leader, far, written):
    far.code.write_text(await leader.rt.issue_join_token(external=True, trust="member"))
    rt = far.runtime()
    assert not far.key.exists()
    await rt._cluster_setup()
    try:
        assert not rt.identity.membership()["view_only"]
        assert far.key.read_bytes() == leader.rt.vault.key.key == rt.vault.key.key
        assert rt.vault.main == far.key
        assert written == [".data.key.part"], "written once: the cluster's"
    finally:
        await rt.stop()


async def test_nothing_is_sealed_before_the_node_is_in_a_cluster(far, monkeypatch):
    """The key used until then is only in memory, so nothing may depend on it."""
    used = []
    monkeypatch.setattr(DataKey, "encrypt", lambda self, value, context: used.append(context))
    far.code.write_text("a code")
    rt = far.runtime()
    build_app(rt)

    async def reached():
        raise RuntimeError("the cluster comes now")

    monkeypatch.setattr(rt, "_cluster_setup", reached)
    with pytest.raises(RuntimeError, match="the cluster comes now"):
        await rt.start()
    assert used == [] and rt.store.list("secret") == []
    assert rt._tasks == [], "no background work runs before the node is in a cluster"


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read everything")
@pytest.mark.parametrize("closed", ["the folder", "the file"])
async def test_a_join_code_we_may_not_read_starts_no_cluster_of_its_own(
    leader, far, closed, caplog
):
    """Also the case of a code put there by root with mode 0600 (#747)."""
    far.code = far.data.parent / "secrets" / "join-token"
    far.code.parent.mkdir()
    far.code.write_text(await leader.rt.issue_join_token(external=True))
    locked = far.code.parent if closed == "the folder" else far.code
    mode = locked.stat().st_mode
    locked.chmod(0)
    try:
        rt = far.runtime()  # building it works, also on Python 3.12 and 3.13
        try:
            with pytest.raises(RuntimeError, match="may not read the join code"):
                await rt._cluster_setup()
        finally:
            await rt.stop()
    finally:
        locked.chmod(mode)
    assert not rt.identity.exists and not far.key.exists()
    assert not (far.data / "cluster" / "membership.json").exists()

    rt = far.runtime()  # the same node, now allowed to read it
    try:
        await rt._cluster_setup()
        assert rt.identity.membership()["founder"] is False
    finally:
        await rt.stop()

    # A member needs no code any more: it starts and only says so.
    far.code.write_text("left over")
    locked.chmod(0)
    try:
        rt = far.runtime()
        try:
            with caplog.at_level(logging.INFO, "opstend"):
                await rt._cluster_setup()
        finally:
            await rt.stop()
    finally:
        locked.chmod(mode)
    assert caplog.text.count("may not read the join code") == 1


# -- the setup code of a node that joined (#916) ------------------------------


async def test_the_setup_code_goes_once_the_node_has_joined(leader, far):
    far.data.mkdir()
    setup.ensure_code(far.data)
    far.code.write_text(await leader.rt.issue_join_token(external=True))
    rt = far.runtime()
    await rt._cluster_setup()
    try:
        assert not (far.data / "setup-code").exists()
    finally:
        await rt.stop()
    # A node that joined before this was fixed still has the file: gone at its next start.
    setup.ensure_code(far.data)
    again = far.runtime()
    await again._cluster_setup()
    try:
        assert not (far.data / "setup-code").exists()
    finally:
        await again.stop()


async def test_a_refused_join_leaves_a_fresh_node_its_code(leader, far):
    far.data.mkdir()
    code = setup.ensure_code(far.data)
    token = await leader.rt.issue_join_token(external=True)
    parts = token.split(".")
    parts[2] = ("A" if parts[2][0] != "A" else "B") + parts[2][1:]
    far.code.write_text(".".join(parts))
    rt = far.runtime()
    with pytest.raises(JoinRefused):
        await rt._cluster_setup()
    assert setup.ensure_code(far.data) == code


async def test_a_node_of_its_own_keeps_its_code(far):
    far.data.mkdir()
    code = setup.ensure_code(far.data)
    rt = far.runtime()
    await rt._cluster_setup()
    try:
        assert rt.fresh() and setup.ensure_code(far.data) == code
    finally:
        await rt.stop()
