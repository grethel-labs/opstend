"""The second factor at sign-in."""

import base64

import pytest
from fastapi.testclient import TestClient

from opstend import second_factor
from opstend.api import account
from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.config import Config
from opstend.runtime import Runtime

PASSWORD = "correct horse battery"


@pytest.mark.parametrize(
    ("at", "expected"),
    [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")],
)
def test_codes_match_the_standard(at, expected):
    """The SHA-1 test vectors of RFC 6238, shortened to six digits."""
    key = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
    assert second_factor.code_at(key, at // 30) == expected


def test_a_code_works_once_and_only_around_its_time():
    key = second_factor.new_key()
    now = 1_800_000_000.0
    step = int(now // 30)
    code = second_factor.code_at(key, step)
    assert second_factor.matching_step(key, code, now) == step
    assert second_factor.matching_step(key, f"{code[:3]} {code[3:]}", now + 30) == step
    assert second_factor.matching_step(key, code, now + 90) is None
    assert second_factor.matching_step(key, code, now, used_step=step) is None
    earlier = second_factor.code_at(key, step - 1)
    assert second_factor.matching_step(key, earlier, now, used_step=step) is None
    for bad in ("", "12345", "abcdef", code + "0"):
        assert second_factor.matching_step(key, bad, now) is None


def test_recovery_codes_work_once_however_they_are_typed():
    codes, stored = second_factor.new_recovery_codes()
    assert len(set(codes)) == 10 and not any(c in str(stored) for c in codes)
    left = second_factor.use_recovery_code(codes[3].upper().replace("-", " "), stored)
    assert left is not None and len(left["hashes"]) == 9
    assert second_factor.use_recovery_code(codes[3], left) is None
    assert second_factor.use_recovery_code("aaaa-aaaa-aaaa", left) is None


def test_the_key_is_offered_as_a_qr_code():
    uri = second_factor.uri("ABC", "admin", "Zu Hause")
    assert uri.startswith("otpauth://totp/OpsTend%20%28Zu%20Hause%29%3Aadmin?secret=ABC")
    assert second_factor.qr_svg(uri).startswith("data:image/svg+xml")


# --- through the API, with a real account ------------------------------------------------


@pytest.fixture
def client(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        # A real account, checked like on a real system.
        rt.store.put(
            "user",
            "anna",
            {"id": "anna", "name": "Anna", "role": "admin", "password": hash_password(PASSWORD)},
        )
        monkeypatch.setattr(rt, "demo", False)
        clock = [1_800_000_000.0]
        monkeypatch.setattr(account.time, "time", lambda: clock[0])
        c.rt, c.clock = rt, clock
        yield c
        rt.demo = True


def sign_in(client, code="", address="10.0.0.1"):
    client.cookies.clear()
    client.headers.pop("x-csrf-token", None)
    client._transport.client = (address, 5000)
    r = client.post("/api/session", json={"username": "anna", "password": PASSWORD, "code": code})
    if r.status_code == 200:
        client.headers["x-csrf-token"] = r.json()["csrf"]
    return r


def code(client, key):
    client.clock[0] += 30  # every use needs a newer code
    return second_factor.code_at(key, int(client.clock[0] // 30))


def turn_on(client):
    assert sign_in(client).status_code == 200
    wrong = client.post("/api/account/second-factor", json={"password": "not my password!!"})
    assert wrong.status_code == 403
    made = client.post("/api/account/second-factor", json={"password": PASSWORD}).json()
    assert made["qr"].startswith("data:image/svg+xml") and made["key"] in made["uri"]
    bad = client.post("/api/account/second-factor/confirm", json={"code": "000000"})
    assert bad.status_code == 422
    assert not client.get("/api/account/security").json()["second_factor"]
    done = client.post(
        "/api/account/second-factor/confirm", json={"code": code(client, made["key"])}
    )
    assert done.status_code == 200, done.text
    return made["key"], done.json()["recovery_codes"]


def test_signing_in_asks_for_the_code_once_it_is_set_up(client):
    key, recovery = turn_on(client)
    stored = str(client.rt.store.dump())
    assert key not in stored and not any(c in stored for c in recovery)
    asked = sign_in(client)
    assert asked.status_code == 401 and asked.json()["second_factor"] is True
    assert "opstend_session" not in asked.cookies
    assert sign_in(client, "123123").status_code == 401
    fresh = code(client, key)
    assert sign_in(client, fresh).status_code == 200
    assert sign_in(client, fresh).status_code == 401, "a code works once"
    assert sign_in(client, recovery[0]).status_code == 200
    assert sign_in(client, recovery[0]).status_code == 401
    assert client.get("/api/session").json()["user"] is None


def test_a_wrong_password_never_reveals_whether_a_second_factor_exists(client):
    turn_on(client)
    client.cookies.clear()
    client.headers.pop("x-csrf-token", None)
    r = client.post("/api/session", json={"username": "anna", "password": "wrong wrong wrong"})
    assert r.status_code == 401 and "second_factor" not in r.json()


def test_guessing_codes_is_stopped_for_the_person_whatever_the_address(client):
    key, _ = turn_on(client)
    results = [sign_in(client, "111111", f"10.9.{i}.1").status_code for i in range(14)]
    assert 429 in results and 200 not in results
    assert sign_in(client, code(client, key), "10.99.0.1").status_code == 429


def test_turning_it_off_needs_password_and_code(client):
    key, _ = turn_on(client)
    body = {"password": PASSWORD, "code": "000000"}
    assert client.post("/api/account/second-factor/off", json=body).status_code == 422
    body = {"password": "nope nope nope!", "code": code(client, key)}
    assert client.post("/api/account/second-factor/off", json=body).status_code == 403
    renewed = client.post(
        "/api/account/second-factor/recovery-codes",
        json={"password": PASSWORD, "code": code(client, key)},
    )
    assert len(renewed.json()["recovery_codes"]) == 10
    body = {"password": PASSWORD, "code": renewed.json()["recovery_codes"][0]}
    assert client.post("/api/account/second-factor/off", json=body).status_code == 200
    assert sign_in(client).status_code == 200
    assert not [d for d in client.rt.store.list("secret") if "second-factor" in str(d)]


def test_api_tokens_cannot_change_how_a_person_signs_in(client):
    sign_in(client)
    token = client.post("/api/tokens", json={"name": "ci", "role": "admin", "days": 1}).json()
    client.cookies.clear()
    headers = {"authorization": f"Bearer {token['token']}"}
    r = client.post("/api/account/second-factor", json={"password": PASSWORD}, headers=headers)
    assert r.status_code == 403


async def test_root_on_a_node_can_turn_it_off(tmp_path):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.data_dir = tmp_path

    async def write(command):
        rt.store.apply(command)

    rt.write = write
    rt.store.put("user", "anna", {"id": "anna", "second_factor": {"secret_id": "s"}})
    folder = rt.data_dir / "requests"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / account.REQUEST).write_text("Anna\n")
    await account.apply_local_requests(rt)
    assert "second_factor" not in rt.store.get("user", "anna")
    assert not (folder / account.REQUEST).exists()
    await account.apply_local_requests(rt)  # nothing waiting is fine
