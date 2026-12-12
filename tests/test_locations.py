"""Storage locations and backup rules as data, and the move from the single storage."""

import json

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
