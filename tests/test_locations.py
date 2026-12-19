"""Storage locations and backup rules as data, and the move from the single storage."""

import json

import pytest

from opstend.core.store import Store
from opstend.workloads import locations as loc
from opstend.workloads import outside

S3 = {
    "kind": "s3",
    "endpoint": "https://s3.example.com",
    "bucket": "copies",
    "prefix": "opstend",
    "region": "",
}
OLD = {
    "target": S3,
    "secrets": {
        "password": "offsite:password",
        "access_key": "offsite:access_key",
        "secret_key": "offsite:secret_key",
    },
    "keep": {"daily": 7, "weekly": 4, "monthly": 6},
}


def apply(store: Store, ops: list[dict]) -> None:
    for op in ops:
        if op["op"] == "put":
            store.put(op["kind"], op["id"], op["data"])
        else:
            store.set_meta(op["key"], op["value"])


def make(kind: str, ident: str = "L1", /, **target) -> loc.Location:
    target.pop("kind", None)
    return loc.Location(id=ident, name="x", kind=kind, target=target)


def test_migration_turns_offsite_into_one_location(tmp_path):
    store = Store(tmp_path / "s.db")
    store.set_meta("offsite", json.dumps(OLD))
    ops = loc.migration(store)
    apply(store, ops)
    [found] = loc.list_locations(store)
    assert found.kind == "s3" and found.target == S3 and found.name == "s3.example.com"
    assert "password" not in found.secrets
    assert found.secrets["access_key"] == "offsite:access_key"
    assert store.meta(loc.SHARED) == "offsite:password"
    [(only, keep)] = loc.targets(store)
    assert only.id == found.id and keep.model_dump() == OLD["keep"]
    assert loc.migration(store) == []
    assert store.meta("offsite") == json.dumps(OLD)


def test_migration_has_nothing_to_do_without_old_storage(tmp_path):
    assert loc.migration(Store(tmp_path / "s.db")) == []


def test_old_copy_state_counts_for_migrated_location():
    record = {"outside": {"state": "copied", "to": outside.describe(S3), "snapshot": "abcd1234"}}
    assert loc.copy_state(record, make("s3", **S3))["state"] == "copied"
    other = make("s3", "L2", **{**S3, "bucket": "else"})
    assert loc.copy_state(record, other) == {}


def test_new_copy_state_is_per_location():
    record = {"outside": {"L1": {"state": "copied"}}}
    assert loc.copy_state(record, make("s3", "L1"))["state"] == "copied"
    assert loc.copy_state(record, make("s3", "L2")) == {}


def test_describe_each_kind():
    sftp = {"kind": "sftp", "host": "198.51.100.7", "user": "backup", "path": "/srv/x"}
    assert loc.describe(make("s3", **S3)) == outside.describe(S3)
    assert loc.describe(make("sftp", **sftp)) == outside.describe(sftp)
    assert loc.describe(make("webdav", url="https://dav.example.com/", path="/b")) == (
        "https://dav.example.com/b"
    )
    assert loc.describe(make("rclone", type="b2", path="bucket/x")) == "rclone:b2:bucket/x"
    assert loc.describe(make("internxt", email="a@example.com", path="/o")) == (
        "internxt:a@example.com:/o"
    )
    assert loc.describe(make("rest", url="https://rest.example.com", path="repo")) == (
        "https://rest.example.com/repo"
    )


def test_internxt_is_exclusive():
    assert loc.exclusive(make("internxt")) and not loc.exclusive(make("s3"))


def test_targets_follow_rule_order_and_skip_unknown(tmp_path):
    store = Store(tmp_path / "s.db")
    for ident in ("a", "b"):
        store.put(loc.KIND, ident, make("s3", ident, **S3).model_dump(mode="json"))
    wanted = [{"location": ident} for ident in ("b", "gone", "a")]
    store.set_meta(loc.RULES, json.dumps({"backup": {"targets": wanted}}))
    assert [found.id for found, _ in loc.targets(store)] == ["b", "a"]


def test_secrets_use_the_shared_password_unless_own(tmp_path):
    class Vault:
        def reveal(self, sid):
            return "v:" + sid

    store = Store(tmp_path / "s.db")
    store.set_meta(loc.SHARED, "storage:password")
    plain = loc.Location(id="L1", name="x", kind="s3", secrets={"access_key": "k"})
    own = loc.Location(id="L2", name="x", kind="s3", secrets={"password": "p"})
    assert loc.secrets_for(Vault(), store, plain) == {
        "password": "v:storage:password",
        "access_key": "v:k",
    }
    assert loc.secrets_for(Vault(), store, own) == {"password": "v:p"}


def test_migration_is_safe_to_retry_after_a_partial_write(tmp_path):
    store = Store(tmp_path / "s.db")
    store.set_meta("offsite", json.dumps(OLD))
    apply(store, loc.migration(store)[:1])  # the leader stopped after the location
    apply(store, loc.migration(store))
    assert len(loc.list_locations(store)) == 1
    assert len(loc.targets(store)) == 1


def test_old_value_is_matched_by_one_helper(tmp_path):
    store = Store(tmp_path / "s.db")
    found = make("s3", **S3)
    store.put(loc.KIND, found.id, found)
    assert loc.by_description(store, outside.describe(S3)) == found.id
    for other in ("", None, 5, "https://elsewhere/x"):
        assert loc.by_description(store, other) is None
        assert not loc.describes(found, other)


# -- testing a location from every node ------------------------------------------------


class Node:
    """A node's agent: answers `opstend offsite` requests like the real one."""

    def __init__(self, fail="", about=None, remote=None):
        self.fail, self.about, self.remote, self.sent = fail, about, remote, []

    async def run(self, argv, input_data=None, **kw):
        body = json.loads(input_data)
        self.sent.append(body["op"])
        out = {"created": False, "copies": 2}
        if body["op"] == "about":
            if self.about is None:
                return type(
                    "R", (), {"code": 1, "stdout": "", "stderr": "about is not supported"}
                )()
            out = self.about
        if self.remote:
            out = {**out, "remote": self.remote}
        if self.fail:
            return type("R", (), {"code": 1, "stdout": "", "stderr": self.fail})()
        return type("R", (), {"code": 0, "stdout": json.dumps(out), "stderr": ""})()


def checking(tmp_path, kind, /, **target):
    from opstend.secrets import DataKey, Vault
    from opstend.workloads.backup_ops import BackupOps

    store = Store(tmp_path / "s.db")
    found = make(kind, **target)
    store.put(loc.KIND, found.id, found.model_dump(mode="json"))

    async def write(command):
        return store.apply(command)

    ops = BackupOps(store=store, write=write, vault=Vault(store, DataKey.generate()),
                    pull=None, side=None, restore_checks=lambda _w: None)  # fmt: skip
    return store, ops


async def test_check_records_reachable_nodes(tmp_path):
    store, ops = checking(tmp_path, "s3", **S3)
    done = await ops.check_location("L1", {"a": Node(), "b": Node(fail="no route to host")})
    assert done["ok"] is True and done["reachable_from"] == ["a"]
    assert list(done["errors"]) == ["b"] and "no route to host" in done["errors"]["b"]
    assert "free_bytes" not in done, "S3 has no free space to ask for"
    told = {k: done.pop(k) for k in ("created", "copies")}
    assert told == {"created": False, "copies": 2}, "told, not kept"
    assert loc.get(store, "L1").checked == done and done["at"]


async def test_check_ok_when_one_node_reaches(tmp_path):
    store, ops = checking(tmp_path, "s3", **S3)
    none = await ops.check_location("L1", {"a": Node(fail="down"), "b": None})
    assert none["ok"] is False and none["reachable_from"] == []
    assert set(none["errors"]) == {"a", "b"}
    one = await ops.check_location("L1", {"a": Node(fail="down"), "b": Node()})
    assert one["ok"] is True and one["reachable_from"] == ["b"]
    assert not loc.reaches(loc.get(store, "L1"), "a") and loc.reaches(loc.get(store, "L1"), "b")


async def test_check_stores_free_space_for_rclone(tmp_path):
    about = {"free_bytes": 5, "total_bytes": 100}
    _store, ops = checking(tmp_path, "webdav", url="https://192.0.2.20/dav", path="x")
    first, second = Node(about=about), Node(about=about)
    done = await ops.check_location("L1", {"a": first, "b": second})
    assert done["free_bytes"] == 5 and done["total_bytes"] == 100
    assert first.sent == ["check", "about"] and second.sent == ["check"]
    # A server that cannot tell is no failure.
    unknown = await ops.check_location("L1", {"a": Node()})
    assert unknown["ok"] is True and "free_bytes" not in unknown


async def test_an_exclusive_location_is_tested_one_node_after_the_other(tmp_path):
    import asyncio

    _store, ops = checking(tmp_path, "internxt", email="me@example.com", path="x")
    running, most = 0, 0

    class Slow(Node):
        async def run(self, argv, input_data=None, **kw):
            nonlocal running, most
            running += 1
            most = max(most, running)
            await asyncio.sleep(0.01)
            running -= 1
            return await super().run(argv, input_data, **kw)

    await ops.check_location("L1", {"a": Slow(), "b": Slow(), "c": Slow()})
    assert most == 1


async def test_a_node_that_does_not_answer_is_an_error_not_a_hang(tmp_path, monkeypatch):
    import asyncio

    from opstend.workloads import backup_ops

    _store, ops = checking(tmp_path, "s3", **S3)
    monkeypatch.setattr(backup_ops, "CHECK_TIMEOUT", 0.05)

    class Silent:
        """A machine that does not answer: its runner gives up after the limit given."""

        def __init__(self):
            self.limits = []

        async def run(self, *a, timeout=None, **kw):
            self.limits.append(timeout)
            await asyncio.sleep(min(timeout, 5))
            raise TimeoutError

    silent = Silent()

    done = await ops.check_location("L1", {"a": silent, "b": Node()})
    assert done["reachable_from"] == ["b"] and "a" in done["errors"]
    assert silent.limits == [0.05], "the machine's own limit, no cancel that loses its answer"


async def test_a_rotated_remote_is_sealed_again_by_the_check(tmp_path):
    store, ops = checking(tmp_path, "rclone", type="s3", path="x")
    await ops.check_location("L1", {"a": Node(remote="[opstend]\ntype = s3\n")})
    assert "remote" in loc.get(store, "L1").secrets


def test_checks_are_due_daily_and_when_a_node_joined():
    from datetime import UTC, datetime, timedelta

    now = datetime(2026, 12, 12, 12, tzinfo=UTC)
    fresh = {"ok": True, "at": now.isoformat(), "reachable_from": ["a"], "errors": {"b": "x"}}
    found = make("s3")
    assert loc.check_due(found, {"a"}, now), "never checked"
    found.checked = fresh
    assert not loc.check_due(found, {"a", "b"}, now)
    assert loc.check_due(found, {"a", "b", "c"}, now), "a node joined"
    assert not loc.check_due(found, {"a"}, now + timedelta(hours=23))
    assert loc.check_due(found, {"a"}, now + timedelta(hours=25))


def test_low_space_insight_below_ten_percent():
    from datetime import UTC, datetime

    from opstend.selfmanage import storage

    now = datetime(2026, 12, 12, 12, tzinfo=UTC)
    full = make("webdav", "L1")
    full.checked = {"ok": True, "at": now.isoformat(), "reachable_from": ["a"],
                    "errors": {}, "free_bytes": 9, "total_bytes": 100}  # fmt: skip
    roomy = make("webdav", "L2")
    roomy.checked = {**full.checked, "free_bytes": 10}
    unknown = make("s3", "L3")
    unknown.checked = {**full.checked}
    unknown.checked.pop("free_bytes")
    full.checked["errors"] = roomy.checked["errors"] = unknown.checked["errors"] = {}
    found = storage.propose([full, roomy, unknown], {"a"}, now, set(), [], None)
    [warning] = found
    assert warning.steps == [] and warning.key == "storage-space:L1"
    assert "9 %" in warning.reason or "9" in warning.reason
    due = make("s3", "L4")
    [job] = storage.propose([due], {"a"}, now, set(), [], None)
    assert job.steps[0].action == "storage.check" and job.steps[0].params == {"location": "L4"}
    assert job.key == "storage-check:L4"


def _failing(hours_ago, *, success_hours_ago=None, now=None):
    """One application whose copies to L1 failed for `hours_ago` hours."""
    from datetime import timedelta

    def stamp(h):
        return (now - timedelta(hours=h)).isoformat()

    states = [{"state": "failed", "at": stamp(hours_ago), "error": "no space left"}]
    if hours_ago > 3:
        states.append({"state": "failed", "at": stamp(1), "error": "no route"})
    if success_hours_ago is not None:
        states.append({"state": "copied", "at": stamp(success_hours_ago)})
    return [
        {"id": f"b{i}", "workload_id": "w1", "created_at": s["at"], "outside": {"L1": s}}
        for i, s in enumerate(states)
    ]


def test_failing_copies_say_so_after_a_day():
    from datetime import UTC, datetime

    from opstend.selfmanage import storage

    now = datetime(2026, 12, 12, 12, tzinfo=UTC)
    place = make("s3", "L1")
    place.checked = {"ok": True, "at": now.isoformat(), "reachable_from": ["a"], "errors": {}}

    def insights(records, loc=place):
        found = storage.propose([loc], {"a"}, now, {"L1"}, records, None)
        return [p for p in found if p.key == "storage-failing:L1"]

    [late] = insights(_failing(25, now=now))
    assert late.steps == [] and "no route" in late.reason
    assert insights(_failing(2, now=now)) == []
    assert insights(_failing(30, success_hours_ago=10, now=now)) == []
    assert storage.propose([place], {"a"}, now, set(), _failing(25, now=now), None) == []


def test_a_location_that_fails_its_check_for_a_day_is_failing():
    from datetime import UTC, datetime, timedelta

    from opstend.selfmanage import storage

    now = datetime(2026, 12, 12, 12, tzinfo=UTC)
    place = make("s3", "L1")

    def down(ok_ago, first_ago=None):
        found = {"ok": False, "at": now.isoformat(), "reachable_from": [],
                 "errors": {"a": "connection refused"}}  # fmt: skip
        if ok_ago is not None:
            found["ok_at"] = (now - timedelta(hours=ok_ago)).isoformat()
        found["first_at"] = (now - timedelta(hours=first_ago or 100)).isoformat()
        return found

    for ago, expected in ((25, 1), (2, 0)):
        place.checked = down(ago)
        found = storage.propose([place], {"a"}, now, {"L1"}, [], None)
        assert len([p for p in found if p.key == "storage-failing:L1"]) == expected
    place.checked = down(None, first_ago=30)  # never worked since it was first tested
    assert any(
        p.key == "storage-failing:L1"
        for p in storage.propose([place], {"a"}, now, {"L1"}, [], None)
    )


async def test_check_keeps_when_it_last_worked(tmp_path):
    _store, ops = checking(tmp_path, "s3", **S3)
    first = await ops.check_location("L1", {"a": Node()})
    assert first["ok_at"] == first["at"] == first["first_at"]
    down = await ops.check_location("L1", {"a": Node(fail="down")})
    assert (
        down["ok"] is False
        and down["ok_at"] == first["ok_at"]
        and down["first_at"] == first["first_at"]
    )


def test_a_webdav_location_takes_no_ca_certificate():
    """rclone has no per-remote CA, so a WebDAV certificate would be a silent no-op."""
    target = {
        "url": "https://192.0.2.20/dav",
        "user": "me",
        "cacert": "-----BEGIN CERTIFICATE-----",
    }
    with pytest.raises(loc.Invalid, match="cacert"):
        loc.clean_target("webdav", target, {})
    rest = {"url": "https://192.0.2.20", "cacert": "-----BEGIN CERTIFICATE-----"}
    assert loc.clean_target("rest", rest, {})["cacert"].startswith("-----BEGIN")


def test_a_new_location_is_no_push_target_until_its_first_check_passed(tmp_path):
    """A new location joins the rules before its check (so that nothing after a check
    that made a repository can fail): until that check has passed, no copy goes there
    and no machine is chosen for it. Migrated and checked locations are targets."""
    store = Store(tmp_path / "s.db")
    new = make("s3", "new", **S3).model_copy(update={"checked": {"pending": True}})
    migrated = make("s3", "old", **S3)  # never checked from the nodes: every node counts
    tested = make("s3", "ok", **S3).model_copy(
        update={"checked": {"ok": True, "at": "2026-12-12T08:00:00+00:00", "reachable_from": ["a"]}}
    )
    for found in (new, migrated, tested):
        store.put(loc.KIND, found.id, found.model_dump(mode="json"))
    rules = {"backup": {"targets": [{"location": i} for i in ("new", "old", "ok")]}}
    store.set_meta(loc.RULES, json.dumps(rules))
    assert [found.id for found, _keep in loc.ready_targets(store)] == ["old", "ok"]
    assert loc.push_targets(store, {"a", "b"}) == [("old", "x", {"a", "b"}), ("ok", "x", {"a"})]
    assert not loc.tested(new) and loc.tested(migrated) and loc.tested(tested)


@pytest.mark.parametrize("kind", ["s3", "webdav", "internxt"])
async def test_only_one_machine_creates_the_repository_and_before_the_others(tmp_path, kind):
    """Found in the lab: the first check ran on every machine at once, and each made a
    repository of its own in the same place (two keys of different master keys, the
    config written twice); from then on every machine failed with "ciphertext
    verification failed". One machine creates it; the others check after that, and only
    open it."""
    import asyncio

    target = {
        "s3": S3,
        "webdav": {"url": "https://192.0.2.20/dav", "path": "x"},
        "internxt": {"email": "me@example.com", "path": "x"},
    }[kind]
    _store, ops = checking(tmp_path, kind, **target)
    events, repository = [], {"made": 0}

    class Empty(Node):
        """A machine in front of storage that holds no repository yet."""

        def __init__(self, name):
            super().__init__()
            self.name = name

        async def run(self, argv, input_data=None, **kw):
            body = json.loads(input_data)
            if body["op"] != "check":
                return await super().run(argv, input_data, **kw)
            events.append(("start", self.name, body.get("create", True)))
            await asyncio.sleep(0.01)
            if not repository["made"]:
                if body.get("create", True) is False:
                    events.append(("missing", self.name))
                    out = {"refused": "missing"}
                    return type("R", (), {"code": 1, "stdout": json.dumps(out), "stderr": "no repository"})()  # fmt: skip
                repository["made"] += 1
                events.append(("init", self.name))
            events.append(("end", self.name))
            out = {"created": events[-2] == ("init", self.name), "copies": 0}
            return type("R", (), {"code": 0, "stdout": json.dumps(out), "stderr": ""})()

    done = await ops.check_location("L1", {"a": Empty("a"), "b": Empty("b"), "c": Empty("c")})
    assert repository["made"] == 1 and done["created"] is True
    assert sorted(done["reachable_from"]) == ["a", "b", "c"]
    creators = [e for e in events if e[0] == "start" and e[2] is not False]
    assert creators == [("start", "a", True)], "one machine may create"
    first_end = events.index(("end", "a"))
    assert all(events.index(("start", n, False)) > first_end for n in "bc"), "the others after"
    # A machine that cannot be reached is no creator: the next one is.
    events.clear()
    repository["made"] = 0
    done = await ops.check_location("L1", {"a": None, "b": Empty("b"), "c": Empty("c")})
    assert repository["made"] == 1 and done["reachable_from"] == ["b", "c"]
    assert [e for e in events if e[0] == "start"] == [("start", "b", True), ("start", "c", False)]


async def test_two_checks_of_one_location_at_once_make_one_repository(tmp_path):
    """Found in the lab: saving a new WebDAV location checked it, and the job "Test the
    storage" checked it at the same moment; both created a repository in the same place.
    A check may create one, so checks of a location run one after the other, whatever
    its kind."""
    import asyncio

    _store, ops = checking(tmp_path, "webdav", url="https://192.0.2.20/dav", path="x")
    repository = {"made": 0, "config": False}

    class Racy(Node):
        """Storage that, like restic, looks for the config and creates it if missing."""

        async def run(self, argv, input_data=None, **kw):
            body = json.loads(input_data)
            if body["op"] != "check":
                return await super().run(argv, input_data, **kw)
            missing = not repository["config"]
            await asyncio.sleep(0.02)  # between `cat config` and `init`
            if missing and body.get("create", True) is not False:
                repository["made"] += 1
                repository["config"] = True
            out = {"created": missing, "copies": 0}
            return type("R", (), {"code": 0, "stdout": json.dumps(out), "stderr": ""})()

    await asyncio.gather(
        ops.check_location("L1", {"a": Racy()}), ops.check_location("L1", {"a": Racy()})
    )
    assert repository["made"] == 1
