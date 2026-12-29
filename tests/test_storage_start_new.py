"""A damaged storage outside the fleet: a new folder takes the copies, the damaged one
stays for reading only (#1128)."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from opstend import actions
from opstend.core.store import Store
from opstend.disaster import audit_archive
from opstend.secrets import DataKey, Vault
from opstend.settings_connections import BackupTargets
from opstend.workloads import locations, superseded, thinning
from opstend.workloads.backup_ops import BackupOps

NOW = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)
TARGETS = {
    "s3": {"endpoint": "https://s3.example.com", "bucket": "copies"},
    "sftp": {"host": "192.0.2.5", "user": "b", "path": "/srv/copies/", "host_key": "k"},
    "webdav": {"url": "https://192.0.2.20/dav", "user": "b"},
    "internxt": {"email": "me@example.com", "path": "x"},
}


class Node:
    """A machine that reaches every folder; what it holds is what the test says."""

    def __init__(self, copies=0, fail=""):
        self.copies, self.fail, self.asked = copies, fail, []

    async def run(self, argv, input_data=None, **kw):
        body = json.loads(input_data)
        self.asked.append(body)
        if self.fail:
            return SimpleNamespace(code=1, stdout="", stderr=self.fail)
        out = {"created": body.get("create", True), "copies": self.copies}
        return SimpleNamespace(code=0, stdout=json.dumps(out), stderr="")


def fleet(tmp_path, kind="sftp", damage="affected"):
    store = Store(tmp_path / "s.db")
    vault = Vault(store, DataKey.generate())
    secrets = {}
    for name in ("password", *locations.SECRET_NEEDS[kind]):
        sid = locations.secret_id("old", name)
        store.put("secret", sid, vault.seal(sid, f"v-{name}", label=name, owner="offsite"))
        secrets[name] = sid
    old = locations.Location(
        id="old", name="Cellar", kind=kind, target=TARGETS[kind], secrets=secrets
    )
    other = locations.Location(id="other", name="Other", kind="s3", target=TARGETS["s3"])
    for found in (old, other):
        store.put(locations.KIND, found.id, found.model_dump(mode="json"))
    rules = {
        "backup": {"targets": [{"location": "other"}, {"location": "old", "keep": {"daily": 3}}]}
    }
    store.set_meta(locations.RULES, json.dumps(rules))
    for ident, outside in (("a", ["old", "other"]), ("b", "all"), ("c", "none")):
        store.put("workload", ident, {"id": ident, "name": ident, "backup": {"outside": outside}})
    for number, (app, size) in enumerate((("a", 1_000_000_000), ("a", 2_000_000_000), ("b", 500_000_000), ("c", 7_000_000_000))):  # fmt: skip
        copy = {"state": "copied", "snapshot": f"s{number}"}
        if damage:
            copy["damage"] = damage
        store.put(
            "backup",
            f"k{number}",
            {"id": f"k{number}", "workload_id": app, "state": "complete", "volumes": [{"volume": "v", "name": "data", "bytes": size}],
             "created_at": f"2026-12-2{number}T01:00:00+00:00", "outside": {"old": copy}},
        )  # fmt: skip

    async def write(command):
        return store.apply(command)

    ops = BackupOps(store=store, write=write, vault=vault, pull=None, side=None,
                    restore_checks=lambda _w: None)  # fmt: skip
    return store, vault, write, ops


async def start(tmp_path, node=None, **kw):
    store, vault, write, ops = fleet(tmp_path, **kw)
    done = await superseded.start_new(
        store=store, vault=vault, write=write, ops=ops, nodes={"n": node or Node()},
        location_id="old", now=NOW,
    )  # fmt: skip
    return store, vault, done


async def test_the_new_folder_takes_the_place_of_the_damaged_one(tmp_path):
    store, vault, done = await start(tmp_path)
    new = locations.get(store, done["id"])
    assert new.id != "old" and new.kind == "sftp"
    # Told apart wherever a location is named: the new one carries the day.
    assert new.name == "Cellar (2026-12-29)"
    assert new.target == {**TARGETS["sftp"], "path": "/srv/copies/2026-12-29"}
    assert [(t.location, t.keep.daily) for t in locations.rules(store).backup_targets] == [
        ("other", 7),
        (new.id, 3),
    ]
    assert store.get("workload", "a")["backup"]["outside"] == [new.id, "other"]
    assert store.get("workload", "b")["backup"]["outside"] == "all"
    # The same way in, sealed for the new place; the old one keeps its own.
    own = locations.secrets_for(vault, store, new)
    assert own == {"password": "v-password", "ssh_key": "v-ssh_key"}
    assert set(new.secrets.values()).isdisjoint(locations.get(store, "old").secrets.values())
    assert superseded.get(store, "old") == {"id": "old", "at": "2026-12-29", "by": new.id}
    assert locations.get(store, "old").target == TARGETS["sftp"], "it stays as it was"


@pytest.mark.parametrize(
    "kind, key, expected",
    [
        ("s3", "prefix", "2026-12-29"),
        ("webdav", "path", "2026-12-29"),
        ("sftp", "path", "/srv/copies/2026-12-29"),
    ],
)
def test_the_folder_is_named_after_the_day_alone(kind, key, expected):
    old = locations.Location(id="old", name="Cellar", kind=kind, target=TARGETS[kind])
    assert superseded.folder(old, NOW, [])[key] == expected
    taken = [superseded.folder(old, NOW, [])]
    assert superseded.folder(old, NOW, taken)[key] == expected + "-2"
    # The next time it lies beside the last one, not ever deeper.
    later = old.model_copy(update={"target": superseded.folder(old, NOW, [])})
    assert superseded.folder(later, NOW, [], made=True)[key] == expected + "-2"
    # A folder of that shape which a person chose is not one of those: it stays above.
    assert (
        superseded.folder(later, NOW, [])[key]
        == f"{superseded.folder(old, NOW, [])[key]}/2026-12-29"
    )


@pytest.mark.parametrize(
    "kind, damage, why",
    [("internxt", "affected", "Internxt"), ("sftp", "", "Nothing damaged")],
)
async def test_what_cannot_be_started_is_refused_before_anything_is_touched(
    tmp_path, kind, damage, why
):
    node = Node()
    store, vault, write, ops = fleet(tmp_path, kind=kind, damage=damage)
    before = store.meta(locations.RULES)
    with pytest.raises(superseded.Refused, match=why):
        await superseded.start_new(
            store=store, vault=vault, write=write, ops=ops, nodes={"n": node},
            location_id="old", now=NOW,
        )  # fmt: skip
    assert node.asked == [] and store.meta(locations.RULES) == before
    assert len(locations.list_locations(store)) == 2


@pytest.mark.parametrize(
    "name, expected",
    [
        ("Cellar (2026-11-02)", "Cellar (2026-12-29)"),
        ("x" * 80, "x" * 67 + " (2026-12-29)"),
    ],
)
def test_the_name_carries_one_day_and_fits(name, expected):
    assert superseded.named(name, NOW) == expected


async def test_only_a_backup_target_can_be_replaced_and_only_once(tmp_path):
    store, _vault, _done = await start(tmp_path)
    assert "reading only" in str(superseded.refused(store, locations.get(store, "old")))
    spare = locations.Location(id="spare", name="Spare", kind="s3", target=TARGETS["s3"])
    assert "not a backup target" in str(superseded.refused(store, spare))


@pytest.mark.parametrize("node", [Node(fail="permission denied"), Node(copies=4)])
async def test_a_folder_that_cannot_be_used_changes_nothing(tmp_path, node):
    store, vault, write, ops = fleet(tmp_path)
    before = (store.meta(locations.RULES), {d["id"] for d in store.list("secret")})
    with pytest.raises(superseded.Refused, match="yourself"):
        await superseded.start_new(
            store=store, vault=vault, write=write, ops=ops, nodes={"n": node},
            location_id="old", now=NOW,
        )  # fmt: skip
    assert (store.meta(locations.RULES), {d["id"] for d in store.list("secret")}) == before
    assert [x.id for x in locations.list_locations(store)] in (["old", "other"], ["other", "old"])
    assert superseded.get(store, "old") is None
    assert store.get("workload", "a")["backup"]["outside"] == ["old", "other"]


async def test_the_old_folder_gets_no_new_copies_and_no_reminder(tmp_path):
    store, _vault, done = await start(tmp_path)
    # Also not when someone writes it into the rules by hand.
    rules = {"backup": {"targets": [{"location": "old"}, {"location": done["id"]}]}}
    store.set_meta(locations.RULES, json.dumps(rules))
    assert [x.id for x, _keep in locations.targets(store)] == [done["id"]]
    with pytest.raises(Exception, match="reading only"):
        BackupTargets().check(SimpleNamespace(store=store), "", {"targets": [{"id": "old", "keep": {}}]})  # fmt: skip
    held = {"old|": {"kind": "damaged", "reason": "x", "since": NOW.isoformat()}}
    store.set_meta(thinning.META, json.dumps(held))
    assert thinning.told(store) == []


async def test_finished_years_of_the_log_move_on_to_the_new_folder(tmp_path):
    store, vault, write, ops = fleet(tmp_path)
    store.set_meta(audit_archive.SETTING, "old")
    done = await superseded.start_new(
        store=store, vault=vault, write=write, ops=ops, nodes={"n": Node()},
        location_id="old", now=NOW,
    )  # fmt: skip
    assert audit_archive.chosen(store) == done["id"]


def test_the_job_says_how_much_is_copied_again(tmp_path):
    store, *_ = fleet(tmp_path)
    # The newest complete backup of each application that has a copy asked there.
    assert superseded.to_copy(store, "old") == 2_500_000_000
    _category, title = actions.descriptions(store)["storage.start_new"]
    said = str(title({"location": "old"}))
    assert "2.5 GB" in said and "Cellar" in said and "both" in said
    assert "storage.start_new" in actions.ADMIN_ONLY
    assert "storage.start_new" in actions.OWN_ENDPOINT


async def test_it_is_known_whether_another_folder_lies_inside_one(tmp_path):
    store, _vault, done = await start(tmp_path)
    old, new = locations.get(store, "old"), locations.get(store, done["id"])
    assert superseded.within(store, old) == ["2026-12-29"]
    assert superseded.within(store, new) == []
    # Another account or server with the same path is not inside.
    elsewhere = new.model_copy(update={"id": "x", "target": {**new.target, "host": "192.0.2.9"}})
    store.put(locations.KIND, "x", elsewhere.model_dump(mode="json"))
    assert superseded.within(store, old) == ["2026-12-29"]
    assert superseded.shown(store, old)["inside"] == ["2026-12-29"]


def test_an_empty_folder_holds_every_other_one_of_its_bucket(tmp_path):
    store = Store(tmp_path / "s.db")
    top = locations.Location(id="a", name="A", kind="s3", target=TARGETS["s3"])
    inner = top.model_copy(update={"id": "b", "target": {**TARGETS["s3"], "prefix": "2026-12-29"}})
    for found in (top, inner):
        store.put(locations.KIND, found.id, found.model_dump(mode="json"))
    assert superseded.within(store, top) == ["2026-12-29"]
    assert superseded.within(store, inner) == []
