"""E-mail, Web Push and approving through a link from a notification."""

import json
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from opstend import approval_links, notify, settings_change, webpush
from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.config import Config
from opstend.core.jobs import FunctionAction, Job, JobState, Step
from opstend.runtime import Runtime
from settings_jobs import settled

PW = "a long enough password"


@pytest.fixture
def cluster(monkeypatch):
    """Accounts checked as on a real system: boss (admin), otto (operator), vera (viewer)."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)

    async def done(params, ctx):
        return {}

    rt.engine.registry.register(FunctionAction("x.do", "x", describe=lambda p: "x", execute=done))
    app = build_app(rt)
    with TestClient(app) as boot:
        for user, role in (("boss", "admin"), ("otto", "operator"), ("vera", "viewer")):
            rt.store.put(
                "user", user,
                {"id": user, "name": user.title(), "role": role, "password": hash_password(PW)},
            )  # fmt: skip
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(settings_change, "old_nodes", lambda *_a, **_k: [])
        monkeypatch.setattr(rt, "fresh", lambda: False)
        boot.rt = rt  # type: ignore[attr-defined]
        yield app, rt, boot.portal  # writes go through the node's own loop (#457)
        rt.demo = True


def signed_in(app, name, address="10.2.0.1"):
    client = TestClient(app, client=(address, 4000))
    r = client.post("/api/session", json={"username": name, "password": PW})
    assert r.status_code == 200, r.text
    client.headers["x-csrf-token"] = r.json()["csrf"]
    return client


async def waiting(rt, action="x.do"):
    job = Job(title="Update Wiki", category="x", target="y", requested_by="system",
              steps=[Step(action=action, params={})])  # fmt: skip
    job = await rt.engine.preview(job)
    assert job.state == JobState.AWAITING_APPROVAL, job.state
    return job


def links_on(app, approve_as="otto"):
    boss = signed_in(app, "boss")
    body = {"enabled": True, "kind": "webhook", "url": "https://hooks.example/x",
            "app_url": "https://opstend.example", "approve_links": True, "approve_as": approve_as}  # fmt: skip
    return boss, settled(boss, boss.put("/api/notifications", json=body))


def test_a_link_shows_the_change_and_approves_it_once_as_its_account(cluster):
    app, rt, portal = cluster
    _, saved = links_on(app)
    assert saved.status_code == 200, saved.text
    job = portal.call(lambda: waiting(rt))
    token = approval_links.make(rt.approval_key(), job.id, job.fingerprint, "otto")
    phone = TestClient(app, client=("10.9.9.9", 4000))  # no session, no CSRF header
    shown = phone.get(f"/api/approval-links/{token}")
    assert shown.status_code == 200, shown.text
    assert shown.json()["job"]["title"] == "Update Wiki" and shown.json()["as"] == "Otto"
    assert rt.engine.get(job.id).state == JobState.AWAITING_APPROVAL  # looking decides nothing
    decided = phone.post(f"/api/approval-links/{token}", json={"decision": "approve"})
    assert decided.status_code == 200, decided.text
    assert rt.engine.get(job.id).approved_by == "otto"
    again = phone.post(f"/api/approval-links/{token}", json={"decision": "approve"})
    assert again.status_code == 403


def test_links_that_must_not_work(cluster):
    app, rt, portal = cluster
    links_on(app)
    job = portal.call(lambda: waiting(rt))
    key = rt.approval_key()
    phone = TestClient(app, client=("10.9.9.8", 4000))

    def status(token, decision="approve"):
        return phone.post(f"/api/approval-links/{token}", json={"decision": decision}).status_code

    good = approval_links.make(key, job.id, job.fingerprint, "otto")
    assert status(good[:-3] + "AAA") == 403  # signature
    assert status(approval_links.make("another-key", job.id, job.fingerprint, "otto")) == 403
    old = approval_links.make(key, job.id, job.fingerprint, "otto", now=time.time() - 5 * 3600)
    assert status(old) == 403  # expired
    assert status(approval_links.make(key, job.id, job.fingerprint, "vera")) == 403  # a viewer
    assert status(approval_links.make(key, job.id, job.fingerprint, "gone")) == 403
    assert status(approval_links.make(key, job.id, "other-facts", "otto")) == 409
    assert status(approval_links.make(key, "nope", job.fingerprint, "otto")) == 403
    assert rt.engine.get(job.id).state == JobState.AWAITING_APPROVAL
    # Turning the feature off ends every link sent so far.
    boss = signed_in(app, "boss")
    channel = boss.get("/api/notifications").json()
    channel.pop("has_token")
    off = settled(boss, boss.put("/api/notifications", json={**channel, "approve_links": False}))
    assert off.status_code == 200, off.text
    assert phone.get(f"/api/approval-links/{good}").status_code == 403
    assert status(good) == 403


def test_what_needs_an_administrator_is_never_approved_through_a_link(cluster, monkeypatch):
    app, rt, portal = cluster
    links_on(app, approve_as="boss")
    from opstend import actions

    monkeypatch.setattr(actions, "ADMIN_ONLY", actions.ADMIN_ONLY | {"x.do"})
    job = portal.call(lambda: waiting(rt))
    assert not rt.linkable(job)
    assert not notify.waiting([], [job], "en", rt.linkable)[0].job  # no link is made
    token = approval_links.make(rt.approval_key(), job.id, job.fingerprint, "boss")
    phone = TestClient(app, client=("10.9.9.7", 4000))
    assert phone.get(f"/api/approval-links/{token}").status_code == 403


def test_links_approve_only_as_someone_who_may(cluster):
    app, _, _ = cluster
    _, saved = links_on(app, approve_as="vera")
    assert saved.status_code == 422
    _, saved = links_on(app, approve_as="nobody")
    assert saved.status_code == 422


def test_the_message_carries_a_working_link_and_mail_and_push_go_out(cluster, monkeypatch):
    app, rt, portal = cluster
    links_on(app)
    boss = signed_in(app, "boss")
    channel = {**boss.get("/api/notifications").json()}
    channel.pop("has_token")
    mail = {**channel, "kind": "email", "smtp_host": "mail.example", "mail_from": "ops@example.org",
            "mail_to": "ada@example.org, bob@example.org", "smtp_user": "ops", "token": "pw"}  # fmt: skip
    assert settled(boss, boss.put("/api/notifications", json=mail)).status_code == 200
    job = portal.call(lambda: waiting(rt))
    sent, pushed = [], []

    async def deliver(channel, message, token=None, transport=None):
        sent.append((notify.letter(channel, message), token))

    async def send(sub, message, pem, transport=None):
        pushed.append((sub.user, message))

    monkeypatch.setattr(notify, "deliver", deliver)
    monkeypatch.setattr(webpush, "send", send)
    monkeypatch.setattr(notify, "SETTLE", timedelta(0))
    # otto subscribed in a browser
    otto = signed_in(app, "otto", "10.2.0.2")
    key = otto.get("/api/push").json()["key"]
    assert len(webpush.unb64(key)) == 65
    browser = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc",
               "keys": {"p256dh": webpush.b64(b"\x04" + b"1" * 64), "auth": webpush.b64(b"2" * 16)}}  # fmt: skip
    assert otto.post("/api/push/subscriptions", json=browser).status_code == 200
    portal.call(rt._notify)
    letter, password = sent[0]
    assert password == "pw" and letter["To"] == "ada@example.org, bob@example.org"
    text = "\n".join(m.get_content() for m, _ in sent)
    tokens = [w.split("/#/approve/")[1] for w in text.split() if "/#/approve/" in w]
    token = next(t for t in tokens if json.loads(webpush.unb64(t.split(".")[0]))["j"] == job.id)
    phone = TestClient(app, client=("10.9.9.6", 4000))
    assert phone.get(f"/api/approval-links/{token}").json()["as"] == "Otto"
    # In the browser: with links that approve as otto, back to where otto subscribed.
    assert {user for user, _ in pushed} == {"otto"}
    text = " ".join(m["url"] + " " + m["body"] for _, m in pushed)
    assert "http://testserver/#/" in text
    pushed = [w.split("/#/approve/")[1] for w in text.split() if "/#/approve/" in w]
    assert pushed and all(json.loads(webpush.unb64(t.split(".")[0]))["u"] == "otto" for t in pushed)
    # Sent once.
    counts = len(sent), len(pushed)
    portal.call(rt._notify)
    assert len(sent) == counts[0]


def test_push_is_for_people_in_the_web_app_and_only_to_push_services(cluster):
    app, _rt, _ = cluster
    otto = signed_in(app, "otto", "10.2.0.3")
    keys = {"p256dh": webpush.b64(b"\x04" + b"1" * 64), "auth": webpush.b64(b"2" * 16)}
    for bad in ("http://fcm.googleapis.com/x", "https://10.0.0.1/x", "https://router.lan/x",
                "https://localhost/x", "https://push.example:8443/x"):  # fmt: skip
        assert (
            otto.post("/api/push/subscriptions", json={"endpoint": bad, "keys": keys}).status_code
            == 422
        ), bad
    short = {"p256dh": webpush.b64(b"\x04"), "auth": webpush.b64(b"2")}
    assert (
        otto.post(
            "/api/push/subscriptions", json={"endpoint": "https://push.example/x", "keys": short}
        ).status_code
        == 422
    )
    ok = {"endpoint": "https://updates.push.services.mozilla.com/wpush/v2/x", "keys": keys}
    assert otto.post("/api/push/subscriptions", json=ok).status_code == 200
    assert otto.get("/api/push").json()["endpoints"] == [ok["endpoint"]]
    assert otto.post("/api/push/unsubscribe", json=ok).status_code == 200
    assert otto.get("/api/push").json()["endpoints"] == []


def test_an_email_is_plain_standard_mail():
    channel = notify.Channel(kind="email", smtp_host="m.example", mail_from="ops@example.org",
                             mail_to="ada@example.org", language="en")  # fmt: skip
    message = {"title": "Restart Kuma?", "message": "It stopped.", "urgent": True,
               "link": "https://o.example/#/jobs/1", "approve": "https://o.example/#/approve/t"}  # fmt: skip
    letter = notify.letter(channel, message)
    assert letter["Subject"] == "[OpsTend] Restart Kuma?"
    assert letter["Auto-Submitted"] == "auto-generated" and letter["Message-ID"].endswith(
        "@example.org>"
    )
    assert letter["Date"] and letter.get_content_type() == "text/plain"
    body = letter.get_content()
    assert "https://o.example/#/approve/t" in body and "https://o.example/#/jobs/1" in body
    assert notify.Channel(kind="email").problem() != ""
    with pytest.raises(ValueError):
        notify.Channel(kind="email", mail_to="not an address")


async def test_mail_goes_through_starttls_with_login(monkeypatch):
    calls = []

    class Server:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            calls.append(("quit",))

        def starttls(self, context):
            calls.append(("starttls", context.check_hostname))

        def login(self, user, password):
            calls.append(("login", user, password))

        def send_message(self, letter):
            calls.append(("send", letter["To"]))

    monkeypatch.setattr(notify.smtplib, "SMTP", Server)
    channel = notify.Channel(kind="email", smtp_host="m.example", mail_from="o@example.org",
                             mail_to="a@example.org", smtp_user="o")  # fmt: skip
    message = {"title": "t", "message": "m", "urgent": False, "link": "", "approve": ""}
    await notify.mail(channel, message, "secret")
    assert calls == [("connect", "m.example", 587), ("starttls", True), ("login", "o", "secret"),
                     ("send", "a@example.org"), ("quit",)]  # fmt: skip
