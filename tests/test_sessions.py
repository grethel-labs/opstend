"""Sessions survive a restart of the service (a self-update), and ending them still counts.

What is kept on the node: a hash of each session token, never the token or its CSRF
token, in a file of its own that is not part of the replicated store.
"""

from __future__ import annotations

import sqlite3
import stat

import pytest
from fastapi.testclient import TestClient

from opstend import setup
from opstend.api.app import build_app
from opstend.api.auth import SESSIONS_FILE, Role, Sessions, hash_password
from opstend.config import Config
from opstend.runtime import Runtime

ADMIN_PW = "admin password long"
PW = "a long enough password"


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def test_a_session_is_still_valid_after_a_restart(tmp_path):
    path = tmp_path / SESSIONS_FILE
    clock = Clock()
    before = Sessions(path=path, clock=clock)
    s = before.create("vera", "Vera", Role.OPERATOR, "fr", epoch=3, source="oidc")
    before.close()

    after = Sessions(path=path, clock=clock)  # the service started again
    found = after.get(s.token)
    assert found is not None
    assert (found.user, found.name, found.role, found.lang, found.epoch, found.source) == (
        "vera",
        "Vera",
        Role.OPERATOR,
        "fr",
        3,
        "oidc",
    )
    assert found.csrf == s.csrf  # the web app keeps sending the one it has
    assert found.signed_in_at == s.signed_in_at  # re-confirming stays as strict


def test_only_a_hash_of_the_token_is_kept_and_the_file_is_private(tmp_path):
    path = tmp_path / SESSIONS_FILE
    s = Sessions(path=path).create("vera", "Vera", Role.ADMIN)
    raw = path.read_bytes()
    assert s.token.encode() not in raw
    assert s.csrf.encode() not in raw
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with sqlite3.connect(path) as db:
        (digest,) = db.execute("SELECT digest FROM sessions").fetchone()
    assert digest != s.token and len(digest) == 64


def test_a_guessed_or_altered_token_finds_nothing(tmp_path):
    path = tmp_path / SESSIONS_FILE
    s = Sessions(path=path).create("vera", "Vera", Role.ADMIN)
    after = Sessions(path=path)
    assert after.get(s.token[:-1] + ("A" if s.token[-1] != "A" else "B")) is None
    with sqlite3.connect(path) as db:
        (digest,) = db.execute("SELECT digest FROM sessions").fetchone()
    assert after.get(digest) is None  # the stored hash is not a token


def test_a_signed_out_session_stays_signed_out_after_a_restart(tmp_path):
    path = tmp_path / SESSIONS_FILE
    before = Sessions(path=path)
    s = before.create("vera", "Vera", Role.ADMIN)
    before.drop(s.token)
    assert Sessions(path=path).get(s.token) is None


def test_ending_the_other_sessions_counts_after_a_restart(tmp_path):
    path = tmp_path / SESSIONS_FILE
    before = Sessions(path=path)
    keep = before.create("vera", "Vera", Role.ADMIN)
    other = before.create("vera", "Vera", Role.ADMIN)
    someone = before.create("otto", "Otto", Role.VIEWER)
    before.drop_others("vera", keep.token)
    after = Sessions(path=path)
    assert after.get(keep.token) is not None
    assert after.get(other.token) is None
    assert after.get(someone.token) is not None


def test_an_expired_session_is_not_valid_and_is_removed(tmp_path):
    path = tmp_path / SESSIONS_FILE
    clock = Clock()
    before = Sessions(path=path, clock=clock)
    s = before.create("vera", "Vera", Role.ADMIN)
    clock.now += before.idle_seconds + 1
    assert Sessions(path=path, clock=clock).get(s.token) is None
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM sessions").fetchone() == (0,)


def test_using_a_session_keeps_it_alive_across_a_restart(tmp_path):
    path = tmp_path / SESSIONS_FILE
    clock = Clock()
    before = Sessions(path=path, clock=clock)
    s = before.create("vera", "Vera", Role.ADMIN)
    clock.now += before.idle_seconds - 60
    assert before.get(s.token) is not None
    clock.now += 120  # past the first idle limit, within the renewed one
    assert Sessions(path=path, clock=clock).get(s.token) is not None


def test_a_changed_epoch_and_language_are_kept(tmp_path):
    path = tmp_path / SESSIONS_FILE
    before = Sessions(path=path)
    s = before.create("vera", "Vera", Role.ADMIN, epoch=1)
    s.epoch, s.lang = 2, "it"
    before.save(s)
    found = Sessions(path=path).get(s.token)
    assert found is not None and (found.epoch, found.lang) == (2, "it")


def test_without_a_file_sessions_stay_in_memory(tmp_path):
    sessions = Sessions()
    s = sessions.create("demo", "Demo", Role.ADMIN)
    assert sessions.get(s.token) is s
    assert list(tmp_path.iterdir()) == []


def test_joining_another_cluster_forgets_the_sessions(tmp_path):
    """Account names repeat between installations: a session of this one must not count
    for an account of the cluster it joins."""
    (tmp_path / SESSIONS_FILE).write_text("x")
    staging = tmp_path / setup.STAGING
    (staging / "cluster").mkdir(parents=True)
    (staging / setup.READY).touch()
    assert setup.apply_pending_join(tmp_path)
    assert not (tmp_path / SESSIONS_FILE).exists()


# -- through the API, as the web app uses it ------------------------------------------


@pytest.fixture
def node(tmp_path, monkeypatch):
    """A node whose service can be started again: the same stores, a new process."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    path = tmp_path / SESSIONS_FILE

    def start() -> TestClient:
        return TestClient(build_app(rt, sessions=Sessions(path=path)))

    with TestClient(build_app(rt)):
        rt.store.put(
            "user",
            "boss",
            {"id": "boss", "name": "Boss", "role": "admin", "password": hash_password(ADMIN_PW)},
        )
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        yield rt, start
        rt.demo = True


def signed_in(client: TestClient, name: str = "boss", password: str = ADMIN_PW) -> TestClient:
    r = client.post("/api/session", json={"username": name, "password": password})
    assert r.status_code == 200, r.text
    client.headers["x-csrf-token"] = r.json()["csrf"]
    return client


def again(client: TestClient, started: TestClient) -> TestClient:
    """The same browser, talking to the service after it started again."""
    started.cookies = client.cookies
    started.headers["x-csrf-token"] = client.headers["x-csrf-token"]
    return started


def test_the_web_app_stays_signed_in_across_a_restart(node):
    _, start = node
    browser = signed_in(start())
    browser = again(browser, start())
    assert browser.get("/api/overview").status_code == 200
    assert browser.get("/api/session").json()["user"] == "boss"
    # The CSRF token it already has still counts for changes.
    assert browser.put("/api/session/lang", json={"lang": "en"}).status_code == 200


def test_signing_out_counts_after_a_restart(node):
    _, start = node
    browser = signed_in(start())
    cookies = dict(browser.cookies)
    assert browser.delete("/api/session").status_code == 200
    later = start()
    later.cookies.update(cookies)
    assert later.get("/api/overview").status_code == 401


def test_a_changed_password_ends_the_other_sessions_also_after_a_restart(node):
    _, start = node
    here = signed_in(start())
    there = signed_in(start())
    new = "an even longer password"
    r = here.put("/api/account/password", json={"current": ADMIN_PW, "new": new})
    assert r.status_code == 200
    assert again(here, start()).get("/api/overview").status_code == 200
    assert again(there, start()).get("/api/overview").status_code == 401


def test_a_newer_account_epoch_ends_a_kept_session(node):
    rt, start = node
    browser = signed_in(start())
    # Another node raised the epoch (a second factor, a role change) while this one was down.
    rt.store.put("user", "boss", rt.store.get("user", "boss") | {"epoch": 5})
    assert again(browser, start()).get("/api/overview").status_code == 401
