"""Storage locations and backup rules over the API, with a node that answers like
`opstend offsite`."""

import json

import pytest
from fastapi.testclient import TestClient

from opstend import settings_change
from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import locations
from opstend.workloads.backup_ops import BackupOps
from settings_jobs import settled

S3 = {"endpoint": "https://198.51.100.7:9000", "bucket": "copies"}
S3_SECRETS = {"access_key": "AKIA-SECRET-1", "secret_key": "SK-SECRET-2"}
INTERNXT = {"email": "me@example.com", "path": "opstend"}
REMOTE = "[opstend]\ntype = internxt\ntoken = TOKEN-SECRET-3\n"
PW = "a long enough password"
WORDS = ("remote", "login", "password", "token")


class Node:
    """Answers like the node side: every storage works unless told otherwise."""

    def __init__(self):
        self.calls = []
        self.exists = False  # a repository is there already, with another password
        self.need_code = False
        self.down = False

    async def run(self, argv, input_data=b"", check=False, timeout=0):
        ask = json.loads(input_data)
        self.calls.append(ask)
        op, secrets = ask["op"], ask["secrets"]

        def fail(text, **more):
            return Result(
                argv, 1, json.dumps({"refused": more.get("kind", "")} | more) + "\n", text
            )

        if self.down:
            return Result(argv, 1, "", "no route to host")
        if op == "sign-in":
            if self.need_code and not secrets.get("code"):
                return fail("Internxt asks for a two-factor code", kind="code")
            if secrets["login"] == "wrong":
                return Result(argv, 1, "", "the password does not work")
            return Result(argv, 0, json.dumps({"remote": REMOTE}) + "\n", "")
        if op == "check" and self.exists and secrets.get("password") != "own-password-123456":
            return fail("the repository password is wrong", kind="password")
        if op == "check" and self.exists:
            return Result(argv, 0, json.dumps({"created": False, "copies": 5}) + "\n", "")
        if op == "about":
            return Result(argv, 1, "", "no space info")
        return Result(argv, 0, json.dumps({"created": True, "copies": 0}) + "\n", "")


class Backend:
    def __init__(self, rt, node):
        self.rt, self.node = rt, node

    def storage_nodes(self):
        return {"node-a": self.node}

    def backup_ops(self):
        rt = self.rt
        return BackupOps(
            store=rt.store,
            write=rt.write,
            vault=rt.vault,
            pull=None,
            side=None,
            restore_checks=None,
        )


@pytest.fixture
def api(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    node = Node()
    app = build_app(rt)
    with TestClient(app):
        rt.store.put(
            "user",
            "boss",
            {"id": "boss", "name": "Boss", "role": "admin", "password": hash_password(PW)},
        )
        # The demo has two locations; these tests start from none.
        rt.store.replace_kind(locations.KIND, {})
        rt.store.replace_kind("secret", {})  # and no secrets (the demo's Media library has some)
        rt.store.set_meta(locations.RULES, "")
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        client = TestClient(app, client=("10.1.0.1", 4000))
        r = client.post(
            "/api/session",
            json={"username": "boss", "password": PW},
            headers={"accept-language": "en"},
        )
        assert r.status_code == 200, r.text
        client.headers["x-csrf-token"] = r.json()["csrf"]
        assert client.put("/api/session/lang", json={"lang": "en"}).status_code == 200
        monkeypatch.setattr(rt, "backend", Backend(rt, node))
        # The other nodes of the demo do not say what they know outside of it.
        monkeypatch.setattr(settings_change, "old_nodes", lambda *_a, **_k: [])
        client.rt, client.node = rt, node  # type: ignore[attr-defined]
        yield client
        rt.demo = True


def add(api, name="NAS", kind="s3", target=None, secrets=None, **more):
    body = {
        "name": name,
        "kind": kind,
        "target": S3 if target is None else target,
        "secrets": S3_SECRETS if secrets is None else secrets,
        "your_password": PW,
    }
    return api.post("/api/storage/locations", json=body | more)


def keys(value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from keys(v)
    elif isinstance(value, list):
        for v in value:
            yield from keys(v)


def test_add_list_edit_delete_round_trip(api):
    done = add(api)
    assert done.status_code == 200, done.text
    answer = done.json()
    assert answer["created"] is True and len(answer["password"]) >= 32, "made once"
    ident = answer["id"]
    shown = api.get("/api/storage").json()
    [loc] = shown["locations"]
    assert loc["id"] == ident and loc["name"] == "NAS" and loc["checked"]["ok"] is True
    assert [t["location"] for t in shown["rules"]["backup_targets"]] == [ident]
    # The second location reuses the shared password: nothing is shown again.
    second = add(api, "Offsite", target={**S3, "bucket": "other"}).json()
    assert second["password"] is None
    # Edit with empty secrets keeps the old ones.
    edited = api.put(
        f"/api/storage/locations/{ident}",
        json={"name": "Home NAS", "kind": "s3", "target": S3, "your_password": PW},
    )
    assert edited.status_code == 200 and edited.json()["id"] == ident
    assert api.rt.vault.reveal(locations.get(api.rt.store, ident).secrets["secret_key"]) == "SK-SECRET-2"  # fmt: skip
    names = {x["name"] for x in api.get("/api/storage").json()["locations"]}
    assert names == {"Home NAS", "Offsite"}
    refused = api.request("DELETE", f"/api/storage/locations/{ident}", json={"your_password": PW})
    assert refused.status_code == 409, "it is a backup target"
    settled(api, api.put("/api/storage/rules", json={"backup_targets": [], "your_password": PW}))
    gone = api.request("DELETE", f"/api/storage/locations/{ident}", json={"your_password": PW})
    assert gone.status_code == 200
    assert [x["id"] for x in gone.json()["locations"]] == [second["id"]]
    assert api.rt.store.list("secret") and not [
        d for d in api.rt.store.list("secret") if d["id"].startswith(f"storage:{ident}:")
    ]
    logged = api.rt.audit.entries(limit=100)
    assert {"storage.add", "storage.edit", "storage.remove"} <= {e["action"] for e in logged}
    assert "SK-SECRET-2" not in json.dumps(logged)


def test_secrets_never_in_a_get(api):
    done = add(api).json()
    add(api, "Chest", "internxt", INTERNXT, {"login": "pw-LOGIN-4"})
    seen = []
    for path in ("/api/storage", "/api/offsite"):
        body = api.get(path).json()
        text = json.dumps(body)
        seen.append(text)
        for word in WORDS:
            assert not any(word == k or word in k for k in keys(body)), (path, word)
        for value in ("AKIA-SECRET-1", "SK-SECRET-2", "TOKEN-SECRET-3", "pw-LOGIN-4", done["password"]):  # fmt: skip
            assert value not in text
        assert "storage:" not in text
    assert api.get("/api/storage").json()["locations"]


def test_delete_target_in_rules_refused(api):
    ident = add(api).json()["id"]
    rules = {"backup_targets": [{"location": ident, "keep": {"daily": 3}}], "your_password": PW}
    assert (
        settled(api, api.put("/api/storage/rules", json=rules)).status_code == 200
    )  # already a target
    refused = api.request("DELETE", f"/api/storage/locations/{ident}", json={"your_password": PW})
    assert refused.status_code == 409 and "NAS" in refused.json()["detail"]
    assert "backup target 1" in refused.json()["detail"]
    assert locations.get(api.rt.store, ident) is not None
    settled(api, api.put("/api/storage/rules", json={"backup_targets": [], "your_password": PW}))
    assert api.request("DELETE", f"/api/storage/locations/{ident}", json={"your_password": PW}).status_code == 200  # fmt: skip


def test_rules_refuse_unknown_location(api):
    r = api.put(
        "/api/storage/rules",
        json={"backup_targets": [{"location": "nope"}], "your_password": PW},
    )
    assert r.status_code == 422


def test_unreachable_location_is_not_saved(api):
    api.node.down = True
    r = add(api)
    assert r.status_code == 409 and "no route" in r.json()["detail"]
    assert api.get("/api/storage").json()["locations"] == []
    assert api.rt.store.list("secret") == []
    assert not api.rt.store.meta(locations.SHARED), "the made password is taken back"


def test_existing_repository_asks_for_its_password(api):
    api.node.exists = True
    r = add(api)
    assert r.status_code == 409
    assert r.json()["detail"] == {
        "need": "password",
        "detail": "There is a repository already. Enter its password to use it.",
    }
    own = add(api, secrets={**S3_SECRETS, "password": "own-password-123456"})
    assert own.status_code == 200 and own.json()["password"] is None
    assert own.json()["created"] is False and own.json()["copies"] == 5, "as the node saw it"
    [loc] = locations.list_locations(api.rt.store)
    assert "password" in loc.secrets


def test_add_internxt_asks_for_code(api):
    api.node.need_code = True
    r = add(api, "Chest", "internxt", INTERNXT, {"login": "pw"})
    assert r.status_code == 409 and r.json()["detail"]["need"] == "code"
    assert api.get("/api/storage").json()["locations"] == []
    done = add(api, "Chest", "internxt", INTERNXT, {"login": "pw", "code": "123456"})
    assert done.status_code == 200
    [loc] = locations.list_locations(api.rt.store)
    assert api.rt.vault.reveal(loc.secrets["remote"]) == REMOTE
    signs = [c for c in api.node.calls if c["op"] == "sign-in"]
    assert signs[-1]["secrets"] == {"login": "pw", "code": "123456"}


def test_sign_in_again_clears_the_request(api):
    ident = add(api, "Chest", "internxt", INTERNXT, {"login": "pw"}).json()["id"]
    api.rt.store.put(locations.SIGN_IN, ident, {"id": ident, "at": "2026-12-12T00:00:00+00:00"})
    assert api.get("/api/storage").json()["locations"][0]["needs_sign_in"] is True
    r = api.post(
        f"/api/storage/locations/{ident}/sign-in", json={"login": "new", "your_password": PW}
    )
    assert r.status_code == 200, r.text
    assert api.rt.store.get(locations.SIGN_IN, ident) is None
    assert api.rt.vault.reveal(locations.get(api.rt.store, ident).secrets["login"]) == "new"
    api.node.need_code = True
    r = api.post(
        f"/api/storage/locations/{ident}/sign-in", json={"login": "new", "your_password": PW}
    )
    assert r.status_code == 409 and r.json()["detail"]["need"] == "code"


def test_rclone_remote_is_parsed(api):
    bad = add(api, "R", "rclone", {"path": "x"}, {"remote": "[a]\ntype = local\n"})
    assert bad.status_code == 422
    ok = add(api, "R", "rclone", {"path": "x"}, {"remote": "[a]\ntype = s3\nprovider = Other\n"})
    assert ok.status_code == 200, ok.text
    [loc] = locations.list_locations(api.rt.store)
    assert loc.target["type"] == "s3"


def test_check_endpoint_and_bad_input(api):
    ident = add(api).json()["id"]
    assert api.post(f"/api/storage/locations/{ident}/check").json()["ok"] is True
    assert api.post("/api/storage/locations/nope/check").status_code == 404
    assert add(api, kind="floppy").status_code == 422
    assert add(api, target={"bucket": "b"}).status_code == 422
    assert add(api, target={**S3, "host": "x"}).status_code == 422
    assert add(api, secrets={"access_key": "a"}).status_code == 422


def test_demo_refuses_changes(api):
    api.rt.demo = True
    r = add(api)
    assert r.status_code == 409 and "demo" in r.json()["detail"]


def test_offsite_compat_get_put(api):
    first = api.get("/api/offsite").json()
    assert first["configured"] is None and {r["outside"] for r in first["applications"]} == {None}
    body = {
        "settings": {"target": {"kind": "s3", **S3}, "keep": {"daily": 2}},
        "your_password": PW,
        **S3_SECRETS,
    }
    done = api.put("/api/offsite", json=body)
    assert done.status_code == 200, done.text
    assert set(done.json()) == {"created", "copies", "password"} and done.json()["password"]
    shown = api.get("/api/offsite").json()["configured"]
    assert shown["where"] == "https://198.51.100.7:9000/copies"
    assert shown["keep"] == {"daily": 2, "weekly": 4, "monthly": 6}
    assert shown["target"]["bucket"] == "copies" and set(shown) == {"target", "where", "keep", "set_at"}  # fmt: skip
    # A second PUT edits the same location and keeps the secrets and password.
    body["settings"]["target"]["bucket"] = "more"
    again = api.put("/api/offsite", json={k: v for k, v in body.items() if k not in S3_SECRETS})
    assert again.status_code == 200 and again.json()["password"] is None
    assert len(locations.list_locations(api.rt.store)) == 1
    assert api.get("/api/offsite").json()["configured"]["where"].endswith("/more")
    assert api.get("/api/storage").json()["rules"]["backup_targets"][0]["keep"]["daily"] == 2
    assert api.delete("/api/offsite").status_code == 422, "the identity is confirmed"
    wrong = api.request("DELETE", "/api/offsite", json={"your_password": "not it"})
    assert wrong.status_code == 403
    assert len(locations.list_locations(api.rt.store)) == 1, "nothing removed without it"
    off = api.request("DELETE", "/api/offsite", json={"your_password": PW})
    assert off.status_code == 200 and off.json()["configured"] is None
    assert locations.list_locations(api.rt.store) == []
    assert locations.rules(api.rt.store).backup_targets == []


def test_new_location_joins_the_backup_targets_unless_told_not_to(api):
    first = add(api).json()
    assert first["created"] is True and first["copies"] == 0
    assert [t.location for t in locations.rules(api.rt.store).backup_targets] == [first["id"]]
    kept = add(api, "Elsewhere", target={**S3, "bucket": "b2"}, backup_target=False).json()
    third = add(api, "Third", target={**S3, "bucket": "b3"}).json()
    ids = [t.location for t in locations.rules(api.rt.store).backup_targets]
    assert ids == [first["id"], third["id"]] and kept["id"] not in ids
    assert locations.rules(api.rt.store).backup_targets[1].keep.daily == 7
    # An edit never changes the rules; a failed test leaves them as they were.
    api.put(
        f"/api/storage/locations/{kept['id']}",
        json={"name": "E", "kind": "s3", "target": S3, "your_password": PW},
    )
    assert [t.location for t in locations.rules(api.rt.store).backup_targets] == ids
    api.node.down = True
    assert add(api, "Down", target={**S3, "bucket": "b4"}).status_code == 409
    assert [t.location for t in locations.rules(api.rt.store).backup_targets] == ids


def test_wrong_own_password_is_said_so_not_called_an_existing_repository(api):
    api.node.exists = True
    r = add(api, secrets={**S3_SECRETS, "password": "not-the-one-123456"})
    assert r.status_code == 409 and r.json()["detail"]["need"] == "password"
    assert r.json()["detail"]["detail"].startswith("The repository password is wrong")
    assert api.get("/api/storage").json()["locations"] == []


def test_kind_cannot_change_and_rules_refuse_a_duplicate(api):
    ident = add(api).json()["id"]
    r = api.put(
        f"/api/storage/locations/{ident}",
        json={"name": "N", "kind": "sftp", "target": {}, "your_password": PW},
    )
    assert r.status_code == 422 and "cannot be changed" in r.json()["detail"]
    twice = {"backup_targets": [{"location": ident}, {"location": ident}], "your_password": PW}
    r = api.put("/api/storage/rules", json=twice)
    assert r.status_code == 422 and "only once" in r.json()["detail"]


def test_a_check_that_fails_after_sign_in_does_not_undo_it(api, monkeypatch):
    ident = add(api, "Chest", "internxt", INTERNXT, {"login": "pw"}).json()["id"]

    async def boom(self, *a, **k):
        raise RuntimeError("no machine")

    monkeypatch.setattr(BackupOps, "check_location", boom)
    r = api.post(
        f"/api/storage/locations/{ident}/sign-in", json={"login": "new", "your_password": PW}
    )
    assert r.status_code == 200 and r.json() == {"id": ident, "ok": False}
    assert api.rt.vault.reveal(locations.get(api.rt.store, ident).secrets["login"]) == "new"


def test_deleting_the_migrated_storage_leaves_adding_possible(api):
    """Regression: DELETE /api/offsite removed the shared password secret but left the
    meta pointing at it, so every later add failed."""
    target = {"kind": "s3", **S3}
    sid = "offsite:password"
    doc = api.rt.vault.seal(sid, "p" * 24, label="old", owner="offsite")
    api.rt.store.put("secret", sid, doc)
    old = {"target": target, "secrets": {"password": sid}, "keep": {"daily": 2}}
    api.rt.store.set_meta("offsite", json.dumps(old))
    for op in locations.migration(api.rt.store):
        api.rt.store.apply(op)
    assert api.rt.store.meta(locations.SHARED) == sid
    assert api.request("DELETE", "/api/offsite", json={"your_password": PW}).status_code == 200
    assert not api.rt.store.meta(locations.SHARED)
    done = add(api)
    assert done.status_code == 200, done.text
    assert done.json()["password"], "a new shared password"


def test_copies_and_bringing_back_ask_a_location(api, monkeypatch):
    first = add(api).json()["id"]
    second = add(api, "Offsite", target={**S3, "bucket": "other"}).json()["id"]
    asked = []

    async def storage_call(self, runner, loc, op, **more):
        asked.append(loc.id)
        return {"copies": [{"workload": "w1", "backup": "b1", "snapshot": "ab" * 32, "time": "2026-12-01T00:00:00+00:00"}]}  # fmt: skip

    monkeypatch.setattr(BackupOps, "storage_call", storage_call)
    assert len(api.get("/api/offsite/copies").json()) == 1
    assert len(api.get(f"/api/offsite/copies?location={second}").json()) == 1
    assert asked == [first, second], "no location means the first backup target"
    missing = api.get("/api/offsite/copies?location=nope")
    assert missing.status_code == 404 and "no longer exists" in missing.json()["detail"]
    unknown = api.post("/api/offsite/fetch", json={"workload": "w1", "snapshot": "ab" * 32, "location": "nope"})  # fmt: skip
    assert unknown.status_code == 404 and "no longer exists" in unknown.json()["detail"]
    workload = api.rt.store.list("workload")[0]["id"]
    sent = []
    original = api.rt.engine.preview

    async def preview(job):
        sent.append(job.steps[0].params)
        return await original(job)

    monkeypatch.setattr(api.rt.engine, "preview", preview)
    body = {"workload": workload, "snapshot": "ab" * 32}
    assert api.post("/api/offsite/fetch", json={**body, "location": second}).status_code == 200
    assert api.post("/api/offsite/fetch", json=body).status_code == 200
    assert sent[0]["location"] == second
    assert "location" not in sent[1], "the default is left to the first target"


def migrated(api):
    """The single storage of an earlier version with its own secrets, turned into a
    location as the update does."""
    target = {"kind": "s3", **S3}
    ids = {}
    for name, value in (("password", "p" * 24), *S3_SECRETS.items()):
        sid = f"offsite:{name}"
        api.rt.store.put("secret", sid, api.rt.vault.seal(sid, value, label="old", owner="offsite"))
        ids[name] = sid
    old = {"target": target, "secrets": ids, "keep": {"daily": 2}}
    api.rt.store.set_meta("offsite", json.dumps(old))
    for op in locations.migration(api.rt.store):
        api.rt.store.apply(op)
    [(loc, _keep)] = locations.targets(api.rt.store)
    return loc, ids


def test_turning_off_the_old_storage_keeps_secrets_another_location_uses(api):
    """Regression: DELETE /api/offsite removed every secret meta `offsite` names, also
    when the location they belong to was no longer the first backup target."""
    loc, ids = migrated(api)
    newer = add(api, "Newer", target={**S3, "bucket": "newer"}).json()["id"]
    order = {"backup_targets": [{"location": newer}, {"location": loc.id}], "your_password": PW}
    assert settled(api, api.put("/api/storage/rules", json=order)).status_code == 200
    off = api.request("DELETE", "/api/offsite", json={"your_password": PW})
    assert off.status_code == 200
    assert [x.id for x in locations.list_locations(api.rt.store)] == [loc.id]
    for name in ("access_key", "secret_key", "password"):
        assert api.rt.vault.reveal(ids[name]), f"{name} is still used by {loc.id}"
    assert api.rt.store.meta(locations.SHARED) == ids["password"]


def test_editing_a_migrated_location_leaves_the_old_secrets_for_older_nodes(api):
    """During a rolling update, nodes of the earlier version still read meta `offsite`
    and the secrets it names: new credentials go next to them, not over them."""
    loc, ids = migrated(api)
    body = {
        "name": loc.name,
        "kind": "s3",
        "target": S3,
        "secrets": {"access_key": "AK-NEW", "secret_key": "SK-NEW"},
        "your_password": PW,
    }
    assert api.put(f"/api/storage/locations/{loc.id}", json=body).status_code == 200
    edited = locations.get(api.rt.store, loc.id)
    assert api.rt.vault.reveal(edited.secrets["access_key"]) == "AK-NEW"
    assert api.rt.vault.reveal(ids["access_key"]) == S3_SECRETS["access_key"]
    assert api.rt.vault.reveal(ids["secret_key"]) == S3_SECRETS["secret_key"]


def test_the_old_api_switches_kind_by_adding_a_first_target(api):
    """PUT /api/offsite once replaced the single storage whatever its kind: a new kind
    becomes a new location in front of the others."""
    first = add(api).json()["id"]
    key = "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----\n"
    sftp = {
        "kind": "sftp",
        "host": "192.0.2.20",
        "user": "backup",
        "path": "/srv/copies",
        "host_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl",
    }
    body = {"settings": {"target": sftp, "keep": {"daily": 3}}, "your_password": PW, "ssh_key": key}
    done = api.put("/api/offsite", json=body)
    assert done.status_code == 200, done.text
    rules = locations.rules(api.rt.store).backup_targets
    assert len(rules) == 2 and rules[1].location == first
    made = locations.get(api.rt.store, rules[0].location)
    assert made.kind == "sftp" and rules[0].keep.daily == 3
    assert locations.get(api.rt.store, first).kind == "s3", "the old location stays"
    assert api.get("/api/offsite").json()["configured"]["target"]["kind"] == "sftp"


def test_nothing_is_made_on_the_storage_before_the_location_is_kept(api, monkeypatch):
    """Regression: joining the rules came after the check. When it failed, the shared
    password was taken back although the check had made a repository with it, and nobody
    had seen that password."""

    async def broken(*_a, **_k):
        raise RuntimeError("the rules could not be written")

    monkeypatch.setattr(locations, "_join", broken)
    r = add(api)
    assert r.status_code == 409
    assert [c["op"] for c in api.node.calls] == [], "no repository was made"
    assert locations.list_locations(api.rt.store) == []
    assert not api.rt.store.meta(locations.SHARED)


def test_internxt_operations_of_the_web_app_wait_for_the_lease(api, monkeypatch):
    """Internxt rotates its token with every call: a test, a sign-in, an edit and the
    list of copies hold the location's lease like the jobs do, fleet-wide. While another
    operation holds it, they answer 409 after a short wait, and reach no machine."""
    import asyncio

    from opstend.api import storage

    ident = add(api, "Chest", "internxt", INTERNXT, {"login": "pw"}).json()["id"]
    assert not locations.lane_taken(api.rt.store, ident), "given back after the add"
    monkeypatch.setattr(storage, "LANE_WAIT", 0.0)

    async def write(command):
        return api.rt.store.apply(command)

    assert asyncio.run(locations.take_lane(api.rt.store, write, ident, "a-job-on-the-leader"))
    api.node.calls.clear()
    edit = {"name": "Chest", "kind": "internxt", "target": INTERNXT, "your_password": PW}
    for answer in (
        api.post(f"/api/storage/locations/{ident}/check"),
        api.post(
            f"/api/storage/locations/{ident}/sign-in", json={"login": "pw", "your_password": PW}
        ),
        api.put(f"/api/storage/locations/{ident}", json=edit | {"secrets": {"login": "pw2"}}),
        api.get(f"/api/offsite/copies?location={ident}"),
    ):
        assert answer.status_code == 409 and "Another operation on Chest" in answer.json()["detail"]
    assert api.node.calls == [], "nothing reached Internxt"


def test_a_sign_in_changes_only_what_it_owns(api, monkeypatch):
    """The sign-in takes long: what was written to the location meanwhile (a test
    result) stays; only the sealed password and remote change."""
    ident = add(api, "Chest", "internxt", INTERNXT, {"login": "pw"}).json()["id"]
    meanwhile = {"ok": True, "at": "2026-12-12T08:00:00+00:00", "reachable_from": ["node-a"]}
    run = api.node.run

    async def slow_sign_in(argv, input_data=b"", check=False, timeout=0):
        if json.loads(input_data)["op"] == "sign-in":
            doc = api.rt.store.get(locations.KIND, ident)
            api.rt.store.put(locations.KIND, ident, doc | {"checked": meanwhile})
        return await run(argv, input_data, check, timeout)

    async def no_test(self, *a, **k):
        raise RuntimeError("no machine")

    monkeypatch.setattr(api.node, "run", slow_sign_in)
    monkeypatch.setattr(BackupOps, "check_location", no_test)
    r = api.post(f"/api/storage/locations/{ident}/sign-in", json={"login": "new", "your_password": PW})  # fmt: skip
    assert r.status_code == 200, r.text
    after = locations.get(api.rt.store, ident)
    assert after.checked == meanwhile, "the test result written meanwhile stays"
    assert api.rt.vault.reveal(after.secrets["login"]) == "new"
    assert api.rt.vault.reveal(after.secrets["remote"]) == REMOTE


def test_a_location_being_added_is_no_push_target_during_its_check(api, monkeypatch):
    """N1: the new location is in the rules while it is checked, but the reconciler and
    the placement of backups leave it out until that check has passed."""
    seen = []
    run = api.node.run

    async def checking(argv, input_data=b"", check=False, timeout=0):
        if json.loads(input_data)["op"] == "check":
            ruled = [t.location for t in locations.rules(api.rt.store).backup_targets]
            ready = [found.id for found, _keep in locations.ready_targets(api.rt.store)]
            seen.append((ruled, ready))
        return await run(argv, input_data, check, timeout)

    monkeypatch.setattr(api.node, "run", checking)
    ident = add(api).json()["id"]
    assert seen == [([ident], [])], "in the rules, not yet a target"
    assert [found.id for found, _keep in locations.ready_targets(api.rt.store)] == [ident]
    assert "pending" not in locations.get(api.rt.store, ident).checked


def damaged_copy(store, ident, key, application, at):
    store.put(
        "backup",
        key,
        {"id": key, "workload_id": application, "state": "complete", "bytes": 5,
         "created_at": at, "outside": {ident: {"state": "copied", "snapshot": key,
                                              "damage": "affected" if key == "k1" else "untouched"}}},
    )  # fmt: skip


def test_a_damaged_storage_offers_a_new_folder_and_says_what_stays_there(api):
    ident = add(api).json()["id"]
    first = next(x for x in api.get("/api/storage").json()["locations"] if x["id"] == ident)
    assert (first["replaced_on"], first["start_new"], first["only_there"]) == (None, None, [])
    refused = api.post(f"/api/storage/locations/{ident}/start-new")
    assert refused.status_code == 409 and "Nothing damaged" in refused.json()["detail"]

    name = api.rt.store.list("workload")[0]["name"]
    app_id = api.rt.store.list("workload")[0]["id"]
    damaged_copy(api.rt.store, ident, "k1", app_id, "2026-12-20T01:00:00+00:00")
    damaged_copy(api.rt.store, ident, "k2", app_id, "2026-12-21T01:00:00+00:00")
    found = next(x for x in api.get("/api/storage").json()["locations"] if x["id"] == ident)
    assert found["start_new"] == {"refused": None}

    before = len(api.node.calls)
    job = api.post(f"/api/storage/locations/{ident}/start-new")
    assert job.status_code == 200, job.text
    assert [s["action"] for s in job.json()["steps"]] == ["storage.start_new"]
    assert "both take room" in job.json()["title"]
    assert len(api.node.calls) == before, "nothing happens before it is approved"

    api.rt.store.put(locations.SUPERSEDED, ident, {"id": ident, "at": "2026-12-29", "by": "x"})
    kept = next(x for x in api.get("/api/storage").json()["locations"] if x["id"] == ident)
    assert kept["replaced_on"] == "2026-12-29" and kept["start_new"] is None
    # The whole copy there has no second one anywhere outside; the affected one is no copy.
    assert kept["only_there"] == [name]
