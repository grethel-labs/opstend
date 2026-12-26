"""Telling a person's phone: what is sent, when, and where."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend import i18n, notify, webpush
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import Job, Step
from opstend.i18n import tr
from opstend.runtime import Runtime
from settings_jobs import settled

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def incident(ident="a", state="needs_operator", title=None, job=None):
    title = title or tr("Needs you.")
    return {
        "id": ident,
        "state": state,
        "title": str(title),
        "detail": "why",
        "job_id": job,
        "i18n": i18n.capture({"title": title}),
    }


def job(ident, state="awaiting_approval", by="system", title="Update Wiki"):
    return Job(id=ident, title=title, category="x", target="y", state=state, requested_by=by)


def test_only_what_waits_for_a_person_counts_and_in_their_language():
    found = notify.waiting(
        [incident(job="j1"), incident("b", state="handling"), incident("c", state="waiting")],
        [job("j1"), job("j2"), job("j3", by="anna"), job("j4", state="running")],
        "de",
    )
    assert [(i.id, i.urgent) for i in found] == [("a", True), ("job:j2", False)]
    assert found[0].title == i18n.translate("Needs you.", "de") and found[1].path == "/jobs/j2"


def items(*ids):
    return [notify.Item(i, f"title {i}", "detail", "/", True) for i in ids]


def test_each_is_sent_once_after_it_lasted_and_again_only_after_it_went_away():
    ready, state = notify.due(items("a"), {}, NOW)
    assert not ready  # it may still sort itself out
    later = NOW + notify.SETTLE
    ready, state = notify.due(items("a", "b"), state, later)
    assert [i.id for i in ready] == ["a"]
    state["a"]["sent"] = True
    ready, state = notify.due(items("a", "b"), state, later + timedelta(minutes=5))
    assert [i.id for i in ready] == ["b"]
    ready, state = notify.due([], state, later + timedelta(minutes=6))
    assert not ready and state == {}
    ready, state = notify.due(items("a"), state, later + timedelta(hours=1))
    assert not ready and state["a"]["sent"] is False


def test_many_at_once_arrive_as_one_message():
    channel = notify.Channel(topic="t", app_url="https://nas:8443/", language="de")
    single = notify.messages(items("a", "b"), channel)
    assert [m["link"] for m in single] == ["https://nas:8443/#/", "https://nas:8443/#/"]
    [many] = notify.messages(items("a", "b", "c", "d"), channel)
    assert (
        many["title"] == i18n.translate("{count} things need you", "de").format(count=4)
        and many["message"].count("•") == 4
    )


async def test_ntfy_gets_json_and_the_token_never_follows_a_redirect():
    seen = []

    def answer(request):
        seen.append(request)
        if "moved" in str(request.url):
            return httpx.Response(301, headers={"location": "https://evil.example/"})
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(answer)
    message = {"title": "\u00dcn\u00efcode", "message": "x", "urgent": True, "link": "https://a/#/"}
    channel = notify.Channel(url="https://ntfy.example/", topic="abc")
    await notify.deliver(channel, message, "tk_secret", transport)
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://ntfy.example"
    assert body == {
        "topic": "abc",
        "title": "\u00dcn\u00efcode",
        "message": "x",
        "priority": 4,
        "click": "https://a/#/",
    }
    assert seen[0].headers["authorization"] == "Bearer tk_secret"
    moved = notify.Channel(url="https://moved.example", topic="abc")
    with pytest.raises(RuntimeError, match="301"):
        await notify.deliver(moved, message, "tk_secret", transport)
    assert len(seen) == 2


def test_addresses_are_checked():
    for bad in ("ftp://x", "https://user:pw@host", "file:///etc/passwd", "nonsense"):
        with pytest.raises(ValueError):
            notify.Channel(url=bad)
    assert notify.Channel(topic="").problem() and not notify.Channel(topic="a").problem()
    with pytest.raises(ValueError):
        notify.Channel(topic="a/../b")


async def test_a_message_that_could_not_be_sent_is_tried_again(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)

    async def write(command):
        rt.store.apply(command)

    rt.write = write
    rt.store.set_meta(notify.CONFIG, notify.Channel(enabled=True, topic="t").model_dump_json())
    rt.store.set_meta("incidents", json.dumps([incident()]))
    sent, broken = [], [True]

    async def deliver(channel, message, token=None, transport=None):
        if broken[0]:
            raise RuntimeError("down")
        sent.append(message["title"])

    monkeypatch.setattr(notify, "deliver", deliver)
    monkeypatch.setattr(notify, "SETTLE", timedelta(0))
    await rt._notify()
    assert not sent
    broken[0] = False
    await rt._notify()
    await rt._notify()
    assert sent == [i18n.translate("Needs you.", "de")]  # once, in the channel's language


def test_the_token_is_stored_encrypted_never_returned_and_stays_with_its_server():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        body = {
            "enabled": True,
            "url": "https://ntfy.example",
            "topic": "abc",
            "token": "tk_s3cr3t",
        }
        asked = client.put("/api/notifications", json=body)
        assert "tk_s3cr3t" not in asked.text and "tk_s3cr3t" not in str(rt.store.dump())
        saved = settled(client, asked)
        assert saved.status_code == 200 and saved.json()["has_token"]
        assert "tk_s3cr3t" not in saved.text and "tk_s3cr3t" not in str(rt.store.dump())
        other = {**body, "token": None, "topic": "other"}
        keep = settled(client, client.put("/api/notifications", json=other))
        assert keep.json()["has_token"]
        moved = client.put(
            "/api/notifications", json={**body, "token": None, "url": "https://else.example"}
        )
        assert not settled(client, moved).json()["has_token"]
        assert client.put("/api/notifications", json={**body, "topic": ""}).status_code == 422
        assert client.put("/api/notifications", json={**body, "tpoic": "x"}).status_code == 422
        assert client.post("/api/notifications/test").json() == {"sent": True}


async def test_offers_whose_reason_is_gone_are_withdrawn():
    """Seen live: "start it on another host" kept waiting long after the host was back,
    and was even sent to the phone.
    """
    from opstend.core.audit import AuditLog
    from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, JobState, Step
    from opstend.core.policy import Category, Governor, Policy
    from opstend.core.store import Store
    from opstend.selfmanage.proposal import Proposal
    from opstend.selfmanage.reconciler import Reconciler

    async def done(params, ctx):
        return {}

    registry = ActionRegistry()
    registry.register(FunctionAction("x.do", "x", describe=lambda p: "x", execute=done))
    engine = Engine(Store(), AuditLog(), registry)
    reconciler = Reconciler(Governor(Policy()), engine)

    def offer(key):
        step = [Step(action="x.do", params={})]
        return Proposal(Category.UPGRADE, key, "t", "r", step, key=key)

    await reconciler.act([offer("stays"), offer("goes")], NOW)
    by_person = await engine.preview(
        Job(title="mine", category="x", target="y", steps=[Step(action="x.do", params={})])
    )
    await reconciler.act([offer("stays")], NOW)
    states = {j.idempotency_key or j.title: j.state for j in engine.list()}
    assert states == {
        "stays": JobState.AWAITING_APPROVAL,
        "goes": JobState.CANCELLED,
        "mine": JobState.AWAITING_APPROVAL,
    }, states
    assert by_person.id


async def test_webhooks_are_signed_as_standard_webhooks_prescribe():
    """The example of the specification (standardwebhooks.com) verifies, and a message
    carries id, time and signature over exactly the bytes sent.
    """
    import base64
    import hashlib
    import hmac

    example = notify.sign(
        "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw",
        b'{"test": 2432232314}',
        now=1614265330,
        msg_id="msg_p5jXN8AQM9LWM0D4loKWxJek",
    )
    assert example["webhook-signature"] == "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="
    seen = []

    def answer(request):
        seen.append(request)
        return httpx.Response(204)

    channel = notify.Channel(kind="webhook", url="https://hooks.example/in")
    message = {"title": "t", "message": "m", "urgent": False, "link": ""}
    await notify.deliver(
        channel,
        message,
        "whsec_" + base64.b64encode(b"k" * 24).decode(),
        httpx.MockTransport(answer),
    )
    sent = seen[0]
    assert "authorization" not in sent.headers  # the secret never travels
    assert sent.headers["content-type"] == "application/json"
    signed = (
        f"{sent.headers['webhook-id']}.{sent.headers['webhook-timestamp']}.".encode() + sent.content
    )
    expected = base64.b64encode(hmac.new(b"k" * 24, signed, hashlib.sha256).digest()).decode()
    assert sent.headers["webhook-signature"] == "v1," + expected
    assert json.loads(sent.content)["type"] == "opstend.attention"
    await notify.deliver(channel, message, None, httpx.MockTransport(answer))
    assert "webhook-signature" not in seen[1].headers


def _review(state, **more):
    from opstend.workloads.reviews.model import Finding, Reason, new_review

    r = new_review(
        "wiki", "minor", "1.2", "1.3", {"web": "ghcr.io/acme/wiki:1.3@sha256:" + "a" * 64}
    )
    r.state = state
    r.updated_at = more.pop("updated_at", NOW.isoformat())
    if state == "waits":
        r.reasons = [Reason(kind="wider_rights", text="It may reach the internet.")]
    if more.pop("grew", False):
        r.at("security").findings.append(
            Finding(text="It may do more than the running version: port 22.", level="attention",
                    growth=True)
        )  # fmt: skip
    for k, v in more.items():
        setattr(r, k, v)
    return r.model_dump(mode="json")


def test_reviews_tell_what_waits_was_taken_over_or_back():
    reviews = [
        _review("waits"),
        _review("taken_over", grew=True, id="wiki:b"),
        _review("taken_back", id="wiki:c"),
        _review("taken_over", id="wiki:old", updated_at=(NOW - timedelta(days=10)).isoformat()),
        _review("running", id="wiki:d"),
    ]
    found = notify.review_items(reviews, {"wiki": "Wiki"}, "en", NOW)
    by = {i.id: i for i in found}
    assert set(by) == {f"review:{reviews[0]['id']}:waits", "review:wiki:b:taken_over",
                       "review:wiki:c:taken_back"}  # fmt: skip
    waits = by[f"review:{reviews[0]['id']}:waits"]
    assert "Wiki" in waits.title and "1.3" in waits.title
    assert "internet" in waits.detail and waits.path == "/apps/wiki"
    # A version taken over by the switch "also when it may do more" says what it may do.
    assert "port 22" in by["review:wiki:b:taken_over"].detail
    assert "port 22" not in by["review:wiki:c:taken_back"].detail


def test_a_scheduled_takeover_is_told_only_when_asked_for():
    planned = [_review("passed", scheduled_for=NOW.isoformat(), job="j1")]
    assert notify.review_items(planned, {"wiki": "Wiki"}, "en", NOW) == []
    [item] = notify.review_items(planned, {"wiki": "Wiki"}, "de", NOW, scheduled=True)
    assert item.id.endswith(":scheduled") and "Wiki" in item.title
    assert notify.Channel().scheduled_updates is False


def test_a_review_that_needs_a_person_is_told_once():
    # The rule also shows it in Operations as something a person must sort out; that
    # incident and the review's own item are one event, and the review's item says more
    # (its reason, the instance page). A failed review the reviews do not tell stays.
    from opstend.workloads.reviews.model import needs_key

    waits, back = _review("waits"), _review("taken_back", id="wiki:c")
    told = notify.review_items([waits, back], {"wiki": "Wiki"}, "en", NOW)
    ops = notify.waiting(
        [incident(needs_key(waits["id"])), incident(needs_key("wiki:c")),
         incident(needs_key("wiki:failed")), incident("other")],
        [job("j1")], "en",
    )  # fmt: skip
    ids = [i.id for i in notify.together(ops, told)]
    assert ids == [needs_key("wiki:failed"), "other", "job:j1",
                   f"review:{waits['id']}:waits", "review:wiki:c:taken_back"]  # fmt: skip


class Sent:
    """A runtime with a channel and two browsers, and what left it."""

    def __init__(self, monkeypatch, store=None):
        self.rt = Runtime(Config(), demo=True, demo_delay=0.0)
        if store is not None:
            self.rt.store = self.rt.engine.store = store
        self.channel: list[str] = []
        self.browsers: list[tuple[str, str]] = []

        async def write(command):
            self.rt.store.apply(command)

        async def deliver(channel, message, token=None, transport=None):
            self.channel.append(f"{message['title']}|{message['message']}|{message['link']}")

        async def send(sub, message, pem, transport=None):
            self.browsers.append((sub.user, message["title"] + "|" + message["body"]))

        self.rt.write = self.rt.engine._writer = write
        monkeypatch.setattr(notify, "deliver", deliver)
        monkeypatch.setattr(webpush, "send", send)
        monkeypatch.setattr(self.rt, "vapid_key", lambda: "key")
        channel = notify.Channel(enabled=True, topic="t", language="en", app_url="https://nas")
        self.rt.store.set_meta(notify.CONFIG, channel.model_dump_json())
        keys = {"p256dh": "p", "auth": "a"}
        for user in ("anna", "ben", "cara"):
            self.rt.store.put("user", user, {"id": user, "lang": "en"})
            found = {"id": user, "user": user, "endpoint": "https://push.example/x", **keys}
            self.rt.store.put(webpush.KIND, user, found | {"origin": "https://nas"})

    async def job(self, title, state, *, by="anna", approved="ben", said="", target="host/a"):
        job = Job(title=title, category="x", target=target, state=state, requested_by=by)
        job.approved_by, job.message = approved, str(said)
        job.i18n = i18n.capture({"message": said}) if said else {}
        self.rt.store.put("job", job.id, job)
        return job


async def test_a_job_that_fails_is_told_once(monkeypatch):
    s = Sent(monkeypatch)
    await s.job("Old failure", "failed")
    await asyncio.sleep(0.01)
    await s.rt._notify()  # the first round: what had failed before is not told
    assert not s.channel
    gone = await s.job("Update Wiki", "rolled_back")
    await s.job("Restart it", "failed", said=tr("A step failed. Nothing was changed."))
    await s.job("Patch hosts", "failed", by="system", approved="policy")
    await s.job("Refused", "rejected")
    await s.job("Withdrawn", "cancelled")
    await s.rt._notify()
    text = " ".join(s.channel)
    assert "“Update Wiki” did not work. The previous state is back." in text
    assert f"https://nas/#/jobs/{gone.id}" in text
    assert "“Restart it” did not work. Nothing was changed." in text
    assert "“Patch hosts” did not work. Please look at it." in text
    assert len(s.channel) == 3 and "Old failure" not in text and "Refused" not in text
    assert {user for user, _ in s.browsers} == {"anna", "ben"}, "not cara, who had no part in it"
    assert "Patch hosts" not in " ".join(m for _, m in s.browsers)
    await s.rt._notify()
    after = Sent(monkeypatch, s.rt.store)  # a restart, or another leader
    await after.rt._notify()
    assert len(s.channel) == 3 and not after.channel and not after.browsers


async def test_an_incident_about_the_same_target_names_the_failed_job(monkeypatch):
    s = Sent(monkeypatch)
    monkeypatch.setattr(notify, "SETTLE", timedelta(seconds=0.05))
    await s.rt._notify()
    await s.job("Update Wiki", "failed", target="workload/wiki")
    found = incident() | {"target": "workload/wiki"}
    s.rt.store.set_meta("incidents", json.dumps([found]))
    await s.rt._notify()
    assert not s.channel, "the job waits for the incident that names it"
    await asyncio.sleep(0.06)
    await s.rt._notify()
    await s.rt._notify()
    [only] = s.channel
    assert "Needs you." in only and "“Update Wiki” did not work." in only
    assert any("Update Wiki" in message for user, message in s.browsers if user == "cara")


async def test_an_incident_already_told_does_not_hold_the_job_back(monkeypatch):
    s = Sent(monkeypatch)
    monkeypatch.setattr(notify, "SETTLE", timedelta(0))
    s.rt.store.set_meta("incidents", json.dumps([incident() | {"target": "workload/wiki"}]))
    await s.rt._notify()
    await s.job("Update Wiki", "failed", target="workload/wiki")
    await s.rt._notify()
    assert len(s.channel) == 2 and "Update Wiki" in s.channel[1]


def _enabled_firewall(unseen: list[str]) -> Step:
    watch = {"seconds": 120, "dropped": 3, "came_from": [], "unseen": unseen}
    return Step(
        action="proxmox.firewall",
        state="done",
        params={"cluster": "home"},
        output={"guard": "confirmed", "watch": watch, "where": {"kind": "cluster"}},
    )


async def test_a_firewall_turned_on_is_told_once_to_whoever_approved_it(monkeypatch):
    s = Sent(monkeypatch)
    await s.rt._notify()
    on = await s.job("Firewall", "succeeded", target="proxmox/home")
    on.steps = [_enabled_firewall(["10.80.0.0/16", "192.168.7.0/24"])]
    s.rt.store.put("job", on.id, on)
    await s.job("Update Wiki", "succeeded")  # other jobs stay silent when they work
    other = await s.job("A rule", "succeeded", target="proxmox/home")
    other.steps = [Step(action="proxmox.firewall", state="done", output={"where": {}})]
    s.rt.store.put("job", other.id, other)
    await s.rt._notify()
    [told] = s.channel
    assert "home" in told and f"https://nas/#/jobs/{on.id}" in told
    assert "10.80.0.0/16, 192.168.7.0/24" in told and "SSH" in told
    assert [user for user, _ in s.browsers] == ["ben"]
    await s.rt._notify()
    assert len(s.channel) == 1


async def test_a_firewall_every_network_already_reached_asks_for_nothing(monkeypatch):
    s = Sent(monkeypatch)
    await s.rt._notify()
    on = await s.job("Firewall", "succeeded")
    on.steps = [_enabled_firewall([])]
    s.rt.store.put("job", on.id, on)
    await s.rt._notify()
    [told] = s.channel
    assert "SSH" not in told and "every network" in told


async def test_old_and_silent_jobs_are_not_even_read(monkeypatch):
    s = Sent(monkeypatch)
    s.rt.store.set_meta(notify.JOBS_SINCE, (datetime.now(UTC) - timedelta(days=90)).isoformat())
    silent = await s.job("Update Wiki", "succeeded")
    silent.steps = [Step(action="workload.update", state="done")]
    old = await s.job("Firewall", "succeeded")
    old.steps = [_enabled_firewall([])]
    old.updated_at = datetime.now(UTC) - notify.RECENT - timedelta(hours=1)
    failed = await s.job("Old failure", "failed")
    failed.updated_at = old.updated_at
    for found in (silent, old, failed):
        s.rt.store.put("job", found.id, found)
    asked, real = [], s.rt._ended_since

    def looking(since, *states, **kwargs):
        found = real(since, *states, **kwargs)
        asked.append((states, [j.title for j in found]))
        return found

    monkeypatch.setattr(s.rt, "_ended_since", looking)
    await s.rt._notify()
    assert {states for states, _ in asked} == {("failed", "rolled_back"), ("succeeded",)}
    read = {title for _, titles in asked for title in titles}
    assert not {"Update Wiki", "Firewall", "Old failure"} & read
