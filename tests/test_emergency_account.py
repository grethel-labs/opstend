"""The one local emergency account: marked, protected, and recoverable by root."""

import argparse
import asyncio
import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opstend import accounts, cli, i18n
from opstend.api import account
from opstend.api.app import build_app
from opstend.api.auth import check_password, hash_password
from opstend.cluster.consensus import NotLeader
from opstend.config import Config
from opstend.core.store import Store
from opstend.runtime import Runtime
from wired import followed

ADMIN_PW = "admin password long"
PW = "a long enough password"


REMOVE_REFUSAL = (
    "This is the emergency account, the way back in when everything else fails. "
    "It cannot be removed. Choose another account as the emergency account first."
)


def doc(user_id, role="admin", **more):
    return {"id": user_id, "name": user_id.title(), "role": role, "password": "x", **more}


# What an installation of release 1.0.0 holds. The first administrator is written by the
# setup (no creation time, no mark); accounts added later have a creation time; a person
# from an identity provider has its own source. The shape is the same up to this release.
def store_of_release_1_0_0() -> Store:
    store = Store()
    store.put("user", "anna", {**doc("anna"), "lang": "de"})
    store.put("user", "bert", doc("bert", "admin", created_at="2026-02-01T10:00:00+00:00"))
    store.put("user", "carl", doc("carl", "operator", created_at="2026-01-01T10:00:00+00:00"))
    store.put(
        "user",
        "oidc-1",
        {"id": "oidc-1", "role": "admin", "source": "oidc", "created_at": "2025-01-01"},
    )
    return store


# --- who is the emergency account ------------------------------------------------------


def test_the_oldest_local_administrator_is_chosen_not_one_from_an_identity_provider():
    users = store_of_release_1_0_0().list("user")
    assert accounts.candidate(users)["id"] == "anna"  # no creation time: the setup account
    # Without the setup account (removed long ago) the oldest administrator that remains.
    assert accounts.candidate([u for u in users if u["id"] != "anna"])["id"] == "bert"
    assert accounts.candidate([doc("o", "operator"), doc("v", "viewer")]) is None
    assert accounts.candidate([{"id": "x", "role": "admin", "source": "oidc"}]) is None


def test_a_mark_only_counts_on_a_local_administrator():
    assert accounts.is_emergency(doc("a", emergency=True))
    assert not accounts.is_emergency(doc("a"))
    assert not accounts.is_emergency(doc("a", "operator", emergency=True))
    assert not accounts.is_emergency({**doc("a", emergency=True), "source": "oidc"})


@pytest.fixture
def node(tmp_path):
    """A runtime whose writes go through the real transport before they are applied, and
    a second store that gets the same changes as a follower does."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.data_dir = tmp_path
    follower = Store()
    sent: list[dict] = []

    async def write(command, patience=10.0):
        there = followed(command)  # as the other nodes get it, in every language
        sent.append(there)
        rt.store.apply(there)
        follower.apply(there)

    rt.write = write
    rt.follower, rt.sent = follower, sent
    return rt


async def test_an_installation_without_the_mark_gets_it_on_the_oldest_administrator(node):
    node.store.restore(store_of_release_1_0_0().dump())
    node.follower.restore(store_of_release_1_0_0().dump())
    assert await accounts.ensure(node) == 1
    assert [u["id"] for u in node.store.list("user") if u.get("emergency")] == ["anna"]
    assert accounts.emergency(node.follower)["id"] == "anna"
    assert any(e["action"] == "account.emergency" for e in node.audit.entries())
    # Nothing else about the accounts changed.
    assert node.store.get("user", "anna") == {**doc("anna"), "lang": "de", "emergency": True}
    assert node.store.get("user", "bert") == store_of_release_1_0_0().get("user", "bert")
    node.sent.clear()
    assert await accounts.ensure(node) == 0 and not node.sent  # once is enough


async def test_a_store_of_this_release_with_the_mark_is_left_alone(node):
    node.store.put("user", "anna", doc("anna", emergency=True))
    node.store.put("user", "bert", doc("bert", created_at="2020-01-01"))
    assert await accounts.ensure(node) == 0 and not node.sent


async def test_the_mark_comes_back_when_an_older_node_removed_the_account(node):
    node.store.put("user", "bert", doc("bert", created_at="2026-02-01"))
    node.store.put("user", "cora", doc("cora", created_at="2026-03-01"))
    assert await accounts.ensure(node) == 1
    assert accounts.emergency(node.store)["id"] == "bert"
    node.store.delete("user", "bert")  # an older node allows it
    assert await accounts.ensure(node) == 1
    assert accounts.emergency(node.store)["id"] == "cora"


async def test_two_marks_become_one_and_a_mark_on_a_demoted_account_is_dropped(node):
    node.store.put("user", "bert", doc("bert", created_at="2026-02-01", emergency=True))
    node.store.put("user", "cora", doc("cora", created_at="2026-03-01", emergency=True))
    node.store.put("user", "dora", doc("dora", "viewer", emergency=True))
    assert await accounts.ensure(node) == 2
    assert [u["id"] for u in node.store.list("user") if u.get("emergency")] == ["bert"]


async def test_nothing_is_marked_without_a_local_administrator_or_a_fresh_store(node):
    assert await accounts.ensure(node) == 0
    node.store.put("user", "oidc-1", {"id": "oidc-1", "role": "admin", "source": "oidc"})
    assert await accounts.ensure(node) == 0 and not node.sent


async def test_a_change_under_way_is_not_undone(node, monkeypatch):
    """A hand-over writes the new holder first: for a moment two accounts hold the mark."""
    node.store.put("user", "bert", doc("bert", created_at="2026-02-01", emergency=True))
    node.store.put("user", "cora", doc("cora", created_at="2026-03-01", emergency=True))

    async def finish(_):
        node.store.put("user", "bert", doc("bert", created_at="2026-02-01"))  # handed over

    monkeypatch.setattr(asyncio, "sleep", finish)
    assert await accounts.ensure(node, settle=1.0) == 0
    assert accounts.emergency(node.store)["id"] == "cora"


def test_an_older_node_reads_the_record_and_writes_it_back_with_the_mark():
    """What release 1.0.0 does with a user document: it reads the keys it knows and
    stores the rest again when it changes the document."""
    record = {**doc("anna"), "emergency": True, "lang": "de", "epoch": 3}
    there = followed({"op": "put", "kind": "user", "id": "anna", "data": record})["data"]
    store = Store()
    store.put("user", "anna", there)
    old = store.get("user", "anna")
    # 1.0.0 `shown()` and sign-in only look at these keys.
    old_view = {k: old.get(k) for k in ("id", "name", "role", "created_at")}
    assert old_view == {"id": "anna", "name": "Anna", "role": "admin", "created_at": None}
    assert old["role"] == "admin" and old.get("source") != "oidc"  # `another_admin`
    # `set_lang` of 1.0.0: `{**user, "lang": ...}`.
    changed = followed({"op": "put", "kind": "user", "id": "anna", "data": {**old, "lang": "fr"}})
    store.apply(changed)
    assert store.get("user", "anna")["emergency"] is True


# --- setup and the users page ------------------------------------------------------------


def test_the_first_administrator_of_a_setup_is_the_emergency_account(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        monkeypatch.setattr(rt, "fresh", lambda: True)
        r = client.post("/api/setup", json={"username": "Admin", "password": ADMIN_PW, "code": ""})
        assert r.status_code == 200, r.text
        assert rt.store.get("user", "admin")["emergency"] is True
        assert accounts.emergency(rt.store)["id"] == "admin"


@pytest.fixture
def web(monkeypatch, tmp_path):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.data_dir = tmp_path
    app = build_app(rt)
    with TestClient(app) as boot:
        rt.store.put(
            "user",
            "boss",
            {
                **doc("boss"),
                "name": "Boss",
                "password": hash_password(ADMIN_PW),
                "emergency": True,
                "lang": "en",
            },
        )
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        rt.app = app
        rt.portal = boot.portal  # work outside a request runs on the node's own loop (#457)
        yield rt
        rt.demo = True


def sign_in(rt, name, password, address="10.2.0.1"):
    client = TestClient(rt.app, client=(address, 4000))
    r = client.post("/api/session", json={"username": name, "password": password})
    assert r.status_code == 200, r.text
    client.headers["x-csrf-token"] = r.json()["csrf"]
    return client


def add(boss, name, role="admin"):
    r = boss.post(
        "/api/users",
        json={"username": name, "password": PW, "role": role, "your_password": ADMIN_PW},
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_the_account_list_says_which_one_is_the_emergency_account(web):
    boss = sign_in(web, "boss", ADMIN_PW)
    add(boss, "cora")
    marks = {u["id"]: u["emergency"] for u in boss.get("/api/users").json()}
    assert marks == {"boss": True, "cora": False}


def test_more_local_accounts_stay_possible_and_new_ones_are_not_the_emergency_account(web):
    boss = sign_in(web, "boss", ADMIN_PW)
    assert add(boss, "cora")["emergency"] is False
    assert add(boss, "dan", "viewer")["emergency"] is False
    assert accounts.emergency(web.store)["id"] == "boss"


def test_the_emergency_account_cannot_be_removed_even_by_another_administrator(web):
    boss = sign_in(web, "boss", ADMIN_PW)
    add(boss, "cora")
    web.store.put("user", "cora", {**web.store.get("user", "cora"), "password": hash_password(PW)})
    cora = sign_in(web, "cora", PW, "10.2.0.2")
    r = cora.post("/api/users/boss/remove", json={"your_password": PW})
    assert r.status_code == 409 and "emergency account" in r.json()["detail"]
    assert web.store.get("user", "boss")
    # The reason is translated for a reader of another language.
    for code, word in (
        ("de", "Notfallkonto"),
        ("es", "emergencia"),
        ("fr", "secours"),
        ("it", "emergenza"),
    ):
        assert word in i18n.localize(i18n.tr(REMOVE_REFUSAL), code)


def test_the_emergency_account_cannot_be_demoted(web):
    boss = sign_in(web, "boss", ADMIN_PW)
    add(boss, "cora")
    r = boss.put("/api/users/boss", json={"role": "viewer", "your_password": ADMIN_PW})
    assert r.status_code == 409 and "emergency account" in r.json()["detail"]
    assert web.store.get("user", "boss")["role"] == "admin"
    # A new password or a changed second factor for it is allowed: only its role is fixed.
    ok = boss.put("/api/users/boss", json={"role": "admin", "your_password": ADMIN_PW})
    assert ok.status_code == 200


def test_an_ordinary_account_can_still_be_removed_and_demoted(web):
    boss = sign_in(web, "boss", ADMIN_PW)
    add(boss, "cora")
    assert boss.put(
        "/api/users/cora", json={"role": "viewer", "your_password": ADMIN_PW}
    ).is_success
    assert boss.post("/api/users/cora/remove", json={"your_password": ADMIN_PW}).is_success


def test_the_mark_can_be_handed_to_another_local_administrator(web):
    boss = sign_in(web, "boss", ADMIN_PW)
    add(boss, "cora")
    r = boss.put("/api/users/cora", json={"emergency": True, "your_password": ADMIN_PW})
    assert r.status_code == 200 and r.json()["emergency"] is True
    assert [u["id"] for u in web.store.list("user") if u.get("emergency")] == ["cora"]
    assert boss.put(
        "/api/users/boss", json={"role": "viewer", "your_password": ADMIN_PW}
    ).is_success
    # Nobody holds it any longer: the old account can be removed (by another one).
    entry = [e for e in web.audit.entries() if e["detail"].get("emergency_from")]
    assert entry and entry[-1]["detail"]["emergency_from"] == "boss"


def test_the_mark_cannot_be_handed_to_someone_who_cannot_be_the_emergency_account(web):
    boss = sign_in(web, "boss", ADMIN_PW)
    add(boss, "vera", "viewer")
    web.store.put(
        "user", "oidc-9", {"id": "oidc-9", "name": "O", "role": "admin", "source": "oidc"}
    )
    for target, body in (
        ("vera", {"emergency": True}),
        ("oidc-9", {"emergency": True}),
        ("boss", {"emergency": False}),
    ):
        r = boss.put(f"/api/users/{target}", json={**body, "your_password": ADMIN_PW})
        assert r.status_code == 409, (target, r.text)
    # Not by promoting and marking in the same breath to a role that cannot hold it either.
    assert (
        boss.put(
            "/api/users/vera",
            json={"emergency": True, "role": "operator", "your_password": ADMIN_PW},
        ).status_code
        == 409
    )
    assert accounts.emergency(web.store)["id"] == "boss"


def test_handing_over_needs_the_acting_administrators_password(web):
    boss = sign_in(web, "boss", ADMIN_PW)
    add(boss, "cora")
    r = boss.put("/api/users/cora", json={"emergency": True, "your_password": "wrong password!!"})
    assert r.status_code in (401, 403)
    assert accounts.emergency(web.store)["id"] == "boss"


# --- `opstend emergency-reset`: the service's side ---------------------------------------

NEW_PASSWORD = "n3w-pass-word-xyz"


def ask(node, user=None, password=NEW_PASSWORD, *, age=0.0, raw=None, request_id="r1"):
    """What `opstend emergency-reset` leaves for the service."""
    folder = node.data_dir / "requests"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / account.RESET
    path.write_text(
        raw
        if raw is not None
        else json.dumps({"id": request_id, "user": user, "password_hash": hash_password(password)})
    )
    if age:
        os.utime(path, (time.time() - age, time.time() - age))
    return path


def answered(node):
    return json.loads((node.data_dir / "requests" / account.RESET_ANSWER).read_text())


def with_accounts(node):
    node.store.put("user", "anna", {**doc("anna", emergency=True), "password": hash_password(PW)})
    node.store.put("user", "bert", doc("bert", created_at="2026-02-01"))
    node.store.put("user", "carl", doc("carl", "operator", created_at="2026-02-01"))
    node.store.put("user", "oidc-1", {"id": "oidc-1", "role": "admin", "source": "oidc"})
    node.follower.restore(node.store.dump())
    node.sent.clear()


async def test_the_request_is_carried_out_once_and_the_emergency_account_gets_the_password(node):
    with_accounts(node)
    path = ask(node)
    await account.apply_local_requests(node)
    assert not path.exists() and not list((node.data_dir / "requests").glob("*.taken"))
    assert answered(node) == {
        "id": "r1",
        "status": "done",
        "user": "anna",
        "second_factor_removed": False,
    }
    for store in (node.store, node.follower):  # and the other nodes
        user = store.get("user", "anna")
        assert check_password(NEW_PASSWORD, user["password"])
        assert not check_password(PW, user["password"])
        assert user["emergency"] is True and user["epoch"] == 1
    assert node.store.get("user", "bert")["password"] == "x"  # no one else is touched
    await account.apply_local_requests(node)  # nothing is waiting: nothing happens
    assert len(node.sent) == 1


async def test_it_turns_the_second_factor_off_and_removes_its_key(node):
    with_accounts(node)
    node.store.put(
        "user", "anna", {**node.store.get("user", "anna"), "second_factor": {"secret_id": "s1"}}
    )
    node.store.put("secret", "s1", {"sealed": "x"})
    ask(node)
    await account.apply_local_requests(node)
    assert "second_factor" not in node.store.get("user", "anna")
    assert node.store.get("secret", "s1") is None
    assert answered(node)["second_factor_removed"] is True


def test_a_session_of_the_account_ends_on_every_node(web):
    boss = sign_in(web, "boss", ADMIN_PW)
    assert boss.get("/api/users").status_code == 200
    ask(web, password="brand-new-password")
    web.portal.call(lambda: account.apply_local_requests(web))
    assert boss.get("/api/users").status_code == 401
    assert sign_in(web, "boss", "brand-new-password").get("/api/users").status_code == 200
    refused = TestClient(web.app, client=("10.2.0.9", 1)).post(
        "/api/session", json={"username": "boss", "password": ADMIN_PW}
    )
    assert refused.status_code == 401


async def test_a_named_local_administrator_can_be_reset_too(node):
    with_accounts(node)
    ask(node, "Bert")
    await account.apply_local_requests(node)
    assert answered(node)["user"] == "bert"
    assert check_password(NEW_PASSWORD, node.store.get("user", "bert")["password"])
    assert node.store.get("user", "anna")["password"] != "x"  # the emergency account is as it was


@pytest.mark.parametrize(
    ("user", "status", "who"),
    [
        ("nobody", "unknown", ""),
        ("carl", "not_local_admin", "carl"),  # an operator
        ("oidc-1", "not_local_admin", "oidc-1"),  # from an identity provider
    ],
)
async def test_other_accounts_are_refused_and_nothing_changes(node, user, status, who):
    with_accounts(node)
    before = node.store.dump()
    ask(node, user)
    await account.apply_local_requests(node)
    assert answered(node)["status"] == status and answered(node)["user"] == who
    assert node.store.dump() == before and not node.sent
    assert not (node.data_dir / "requests" / account.RESET).exists()


async def test_without_any_local_administrator_there_is_nothing_to_reset(node):
    node.store.put("user", "oidc-1", {"id": "oidc-1", "role": "admin", "source": "oidc"})
    ask(node)
    await account.apply_local_requests(node)
    assert answered(node)["status"] == "unknown"


async def test_a_node_without_a_vote_refuses(node, monkeypatch):
    with_accounts(node)
    monkeypatch.setattr(Runtime, "restricted", property(lambda self: True))
    ask(node)
    await account.apply_local_requests(node)
    assert answered(node)["status"] == "restricted" and not node.sent
    assert node.store.get("user", "anna")["password"] != "x"
    assert check_password(PW, node.store.get("user", "anna")["password"])


async def test_a_node_cut_off_from_the_cluster_changes_nothing_and_says_so(node):
    with_accounts(node)

    async def refuse(command, patience=10.0):
        raise NotLeader(None)

    node.write = refuse
    ask(node)
    await account.apply_local_requests(node)
    assert answered(node)["status"] == "no_majority"
    assert check_password(PW, node.store.get("user", "anna")["password"])
    assert not (node.data_dir / "requests" / f"{account.RESET}.taken").exists()


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[]",
        json.dumps({"id": "r1", "user": None}),
        json.dumps({"id": "r1", "user": None, "password_hash": "plain text password!"}),
        json.dumps(
            {"id": "r1", "user": 5, "password_hash": "scrypt$" + "0" * 32 + "$" + "0" * 128}
        ),
    ],
)
async def test_a_request_that_is_not_understood_is_dropped(node, raw):
    with_accounts(node)
    ask(node, raw=raw)
    await account.apply_local_requests(node)
    assert answered(node)["status"] == "invalid" and not node.sent
    assert not (node.data_dir / "requests" / account.RESET).exists()


async def test_an_old_request_is_not_carried_out(node):
    """Nobody waits for it any more: it must not change a password later."""
    with_accounts(node)
    ask(node, age=account.RESET_FRESH_SECONDS + 60)
    await account.apply_local_requests(node)
    assert answered(node)["status"] == "expired" and not node.sent


async def test_the_audit_entry_names_what_happened_and_holds_no_secret(node):
    with_accounts(node)
    ask(node)
    await account.apply_local_requests(node)
    entries = [e for e in node.audit.entries() if e["action"] == "account.emergency_reset"]
    assert len(entries) == 1
    assert entries[0]["actor"] == "root on this machine" and entries[0]["target"] == "user/anna"
    everything = json.dumps(node.audit.entries()) + json.dumps(answered(node))
    assert NEW_PASSWORD not in everything and "scrypt$" not in everything


async def test_the_written_data_is_plain_and_the_same_in_every_language(node):
    with_accounts(node)
    ask(node)
    await account.apply_local_requests(node)
    assert node.sent and all(isinstance(c["data"]["emergency"], bool) for c in node.sent)
    assert node.store.get("user", "anna") == node.follower.get("user", "anna")


# --- `opstend emergency-reset`: the command ----------------------------------------------


@pytest.fixture
def terminal(monkeypatch, tmp_path, node):
    """The command as root in a terminal, with the data directory of `node`."""
    config = tmp_path / "opstend.yaml"
    config.write_text(f"data_dir: {node.data_dir}\n")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(cli, "_on_terminal", lambda: True)
    shown: list[str] = []
    monkeypatch.setattr(cli, "_show_secret", shown.append)
    monkeypatch.setattr(cli, "RESET_WAIT", 1.0)
    monkeypatch.setattr(cli, "RESET_TAKEN_WAIT", 1.0)
    monkeypatch.setattr(os, "chown", lambda *a, **k: None)
    return argparse.Namespace(user=None, confirm="reset", config=str(config), shown=shown)


async def serve_meanwhile(node, args):
    """Run the command while the service looks for requests every 50 ms."""
    run = asyncio.create_task(asyncio.to_thread(cli._emergency_reset, args))
    while not run.done():
        await account.apply_local_requests(node)
        await asyncio.sleep(0.05)
    return await run


async def test_the_command_prints_the_password_once_and_it_works(node, terminal, capsys, caplog):
    with_accounts(node)
    node.store.put(
        "user", "anna", {**node.store.get("user", "anna"), "second_factor": {"secret_id": "s1"}}
    )
    assert await serve_meanwhile(node, terminal) == 0
    out = capsys.readouterr().out
    # The password goes to the terminal device alone, once; the output stream has none of it.
    assert len(terminal.shown) == 1
    password = terminal.shown[0].strip()
    assert len(password) == 23 and password.count("-") == 3
    assert password not in out
    assert check_password(password, node.store.get("user", "anna")["password"])
    assert "anna" in out and "second factor" in out and "sessions" in out
    # Nowhere else: not in a file, not in the log, not in the audit log.
    assert password not in caplog.text
    assert password not in json.dumps(node.audit.entries())
    for path in Path(node.data_dir).rglob("*"):
        if path.is_file():
            assert password not in path.read_text(errors="ignore"), path
    assert not (node.data_dir / "requests" / account.RESET).exists()
    assert not (node.data_dir / "requests" / account.RESET_ANSWER).exists()


async def test_every_run_makes_another_password(node, terminal, capsys):
    with_accounts(node)
    found = []
    for _ in range(2):
        assert await serve_meanwhile(node, terminal) == 0
        found.append(terminal.shown[-1].strip())
    assert found[0] != found[1] and all(len(p) >= 12 for p in found)
    assert set("".join(found).replace("-", "")) <= set(accounts.SAFE_LETTERS)


async def test_the_command_says_in_the_language_of_the_terminal(
    node, terminal, capsys, monkeypatch
):
    with_accounts(node)
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    assert await serve_meanwhile(node, terminal) == 0
    assert "Fertig. Das neue Passwort von anna lautet:" in capsys.readouterr().out


async def test_a_reset_that_is_refused_prints_no_password(node, terminal, capsys, monkeypatch):
    with_accounts(node)
    monkeypatch.setattr(Runtime, "restricted", property(lambda self: True))
    assert await serve_meanwhile(node, terminal) == 1
    out = capsys.readouterr().out
    assert "no vote" in out and "Nothing was changed" in out
    assert terminal.shown == []


async def test_the_command_needs_the_typed_word(node, terminal, capsys, monkeypatch):
    with_accounts(node)
    terminal.confirm = ""
    monkeypatch.setattr("builtins.input", lambda prompt="": "yes")
    assert cli._emergency_reset(terminal) == 1
    assert "Nothing was changed" in capsys.readouterr().out
    assert not (node.data_dir / "requests").exists()
    monkeypatch.setattr("builtins.input", lambda prompt="": (_ for _ in ()).throw(EOFError()))
    assert cli._emergency_reset(terminal) == 1 and not (node.data_dir / "requests").exists()


async def test_the_typed_word_is_accepted_at_the_prompt(node, terminal, monkeypatch):
    with_accounts(node)
    terminal.confirm = ""
    monkeypatch.setattr("builtins.input", lambda prompt="": " Reset ")
    assert await serve_meanwhile(node, terminal) == 0


def test_the_command_refuses_without_root_and_without_a_terminal(
    terminal, monkeypatch, capsys, node
):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert cli._emergency_reset(terminal) == 1
    assert "sudo" in capsys.readouterr().err
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(cli, "_on_terminal", lambda: False)
    assert cli._emergency_reset(terminal) == 1
    assert "terminal" in capsys.readouterr().err
    assert not (node.data_dir / "requests").exists()


def test_without_a_running_service_the_request_is_withdrawn(terminal, capsys, node):
    assert cli._emergency_reset(terminal) == 1
    assert "did not answer" in capsys.readouterr().out
    folder = node.data_dir / "requests"
    assert not [p for p in folder.iterdir()], "a request that waits could be carried out later"


def test_the_command_is_listed_and_documented():
    parser = cli.build_parser()
    args = parser.parse_args(["emergency-reset", "--user", "Bert"])
    assert args.command == "emergency-reset" and args.user == "Bert" and args.confirm == ""


def test_the_password_is_written_to_the_terminal_device_not_to_the_output(monkeypatch):
    """`_show_secret` opens the terminal itself: output that is redirected never has it."""
    calls = []
    monkeypatch.setattr(os, "open", lambda path, flags: calls.append(("open", path)) or 99)
    monkeypatch.setattr(os, "write", lambda fd, data: calls.append(("write", fd, data)))
    monkeypatch.setattr(os, "close", lambda fd: calls.append(("close", fd)))
    cli._show_secret("secret-text")
    assert calls == [("open", "/dev/tty"), ("write", 99, b"secret-text"), ("close", 99)]


async def test_a_request_is_answered_on_a_node_that_knows_no_leader(node, monkeypatch):
    """A cut-off node has no leader. The command must be told so, not wait for nobody."""
    with_accounts(node)
    monkeypatch.setattr(node, "identity", object())  # not the demo
    node.raft.leader_id = None
    node.write = refuse_writes
    ran = asyncio.Event()
    real = account.apply_local_requests

    async def seen(rt):
        ran.set()
        await real(rt)

    monkeypatch.setattr(account, "apply_local_requests", seen)
    ask(node)
    task = asyncio.create_task(
        node._loop(node._local_requests, 60.0, leader_only=False, without_leader=True)
    )
    try:
        await asyncio.wait_for(ran.wait(), 5)
        for _ in range(100):
            if (node.data_dir / "requests" / account.RESET_ANSWER).exists():
                break
            await asyncio.sleep(0.05)
    finally:
        task.cancel()
    assert answered(node)["status"] == "no_majority"
    assert check_password(PW, node.store.get("user", "anna")["password"])


async def refuse_writes(command, patience=10.0):
    raise NotLeader(None)


async def test_without_a_leader_a_second_factor_request_waits(node, monkeypatch):
    with_accounts(node)
    node.store.put(
        "user", "anna", {**node.store.get("user", "anna"), "second_factor": {"secret_id": "s"}}
    )
    monkeypatch.setattr(node, "identity", object())
    node.raft.leader_id = None
    path = node.data_dir / "requests" / account.REQUEST
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("anna\n")
    await account.apply_local_requests(node)
    assert path.exists() and node.store.get("user", "anna")["second_factor"]
    node.raft.leader_id = "node-a"
    await account.apply_local_requests(node)
    assert not path.exists() and "second_factor" not in node.store.get("user", "anna")


async def test_other_background_work_still_waits_for_a_leader(node, monkeypatch):
    monkeypatch.setattr(node, "identity", object())
    node.raft.leader_id = None
    ran = []

    async def work():
        ran.append(1)

    task = asyncio.create_task(node._loop(work, 0.05, leader_only=False))
    await asyncio.sleep(0.3)
    task.cancel()
    assert ran == []
