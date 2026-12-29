"""A target that speaks HTTPS is checked against what a person confirmed (#396)."""

import ipaddress
import json
import socket
import threading

import pytest
from cryptography import x509
from pydantic import ValidationError

from https_target import ADDRESS, HERE, Made, serving
from opstend import i18n, runtime
from opstend.agent import check
from opstend.api import entry_api
from opstend.core.models import Publication
from opstend.entry import service, trust
from opstend.entry.endpoint import Endpoint
from test_entry_api import GUEST, client, finish, names  # noqa: F401
from test_entry_endpoint import guest
from test_entry_service import CATALOG, EDGE, HOME, World, app, entry

OWNED = "/opt/opstend/current/bin/opstend"
PUB = "pub-office-example-org"


@pytest.fixture(autouse=True)
def loopback(monkeypatch, request):
    """The tests' servers listen here, where the command itself never connects."""
    if "tmp_path" in request.fixturenames:
        monkeypatch.setattr(trust, "NETWORKS", (ipaddress.ip_network("127.0.0.0/8"),))


def ask(port: int, **kw) -> trust.Seen:
    return trust.look(trust.Look(address=HERE, port=port, **kw))


# --- what the command finds ----------------------------------------------------------------


def test_a_self_signed_certificate_is_held_as_it_is_and_another_one_is_refused(tmp_path):
    mine, other = (Made("box", [ADDRESS, x509.DNSName("box")]) for _ in range(2))
    with serving(tmp_path, mine) as (port, received):
        found = ask(port).found
        assert (found.check, found.name, found.fingerprint) == (
            "certificate", HERE, mine.fingerprint,
        )  # fmt: skip
        assert ask(port, trust=found).ok is True
        assert not any(received), "nothing is ever sent to the target"
    with serving(tmp_path, other) as (port, _):
        seen = ask(port, trust=found)
        assert seen.ok is False
        assert seen.found.fingerprint == other.fingerprint, "what a person is asked about"


def test_an_authority_the_target_sends_covers_renewed_certificates(tmp_path):
    root = Made("Workshop CA", ca=True)
    first, renewed = (Made("nas", [x509.DNSName("nas.lan")], root) for _ in range(2))
    with serving(tmp_path, first, root) as (port, _):
        found = ask(port).found
    assert (found.check, found.name, found.fingerprint) == (
        "authority",
        "nas.lan",
        root.fingerprint,
    )
    with serving(tmp_path, renewed, root) as (port, _):
        assert ask(port, trust=found).ok is True
    stranger = Made("Workshop CA", ca=True)  # the same name, another key
    with serving(tmp_path, Made("nas", [x509.DNSName("nas.lan")], stranger), stranger) as (port, _):
        assert ask(port, trust=found).ok is False
    with serving(tmp_path, Made("nas", [x509.DNSName("tv.lan")], root), root) as (port, _):
        assert ask(port, trust=found).ok is False, "the authority is right, the name is not"


def test_a_given_authority_must_have_issued_the_certificate(tmp_path):
    root, other = Made("Workshop CA", ca=True), Made("Other CA", ca=True)
    leaf = Made("nas", [x509.DNSName("*.shop.lan")], root)
    with serving(tmp_path, leaf) as (port, _):  # does not send who issued it
        assert ask(port).found.check == "certificate"
        found = ask(port, authority=root.pem).found
        assert (found.check, found.name) == ("authority", "opstend.shop.lan")
        assert ask(port, trust=found).ok is True
        assert ask(port, authority=other.pem).why == "authority"


def test_public_authorities_come_first(tmp_path, monkeypatch):
    import certifi

    root = Made("Public CA", ca=True)
    (tmp_path / "public.pem").write_text(root.pem)
    monkeypatch.setattr(certifi, "where", lambda: str(tmp_path / "public.pem"))
    leaf = Made("www", [ADDRESS, x509.DNSName("www.example.org")], root)
    with serving(tmp_path, leaf, root) as (port, _):
        found = ask(port).found
        assert (found.check, found.name, found.pem) == ("public", "www.example.org", "")
        assert ask(port, trust=found).ok is True


def test_what_cannot_be_checked_is_said(tmp_path):
    with serving(tmp_path, Made("old")) as (port, _):
        assert ask(port).why == "no_name"
    with serving(tmp_path, Made("late", [ADDRESS], days=-1)) as (port, _):
        seen = ask(port)
        assert seen.why == "refused" and "expired" in seen.detail
    assert ask(port).why == "unreachable"
    plain = socket.create_server((HERE, 0))
    threading.Thread(
        target=lambda: plain.accept()[0].sendall(b"HTTP/1.1 400\r\n\r\n"), daemon=True
    ).start()
    assert ask(plain.getsockname()[1]).why == "no_tls"
    plain.close()


@pytest.mark.parametrize(
    "asked",
    [
        {"address": "8.8.8.8", "port": 443},
        {"address": "127.0.0.1", "port": 443},
        {"address": "169.254.169.254", "port": 80},
        {"address": "0.0.0.0", "port": 443},
        {"address": "nas.lan", "port": 443},
        {"address": "::ffff:10.0.0.1", "port": 443},
        {"address": "10.0.0.1", "port": 0},
        {"address": "10.0.0.1", "port": 65536},
        {"address": "10.0.0.1", "port": 443, "file": "/etc/shadow"},
        {"address": "10.0.0.1", "port": 443, "authority": "no certificate"},
        {"address": "10.0.0.1", "port": 443, "trust": {"check": "public", "name": "a b"}},
        {"address": "10.0.0.1", "port": 443, "trust": {"check": "public", "name": "a\n"}},
    ],
)
def test_the_command_refuses_everything_but_a_port_in_a_private_network(asked):
    with pytest.raises(ValidationError):
        trust.Look.model_validate(asked)


def test_the_agent_lets_the_bare_command_through():
    check([OWNED, "entry-certificate"])
    for bad in (
        [OWNED, "entry-certificate", "10.0.0.1"],
        [OWNED, "entry-certificate", "--port", "443"],
        ["/tmp/opstend", "entry-certificate"],
    ):
        with pytest.raises(PermissionError):
            check(bad)


# --- what the entry is given ---------------------------------------------------------------

BOX = Made("box", [x509.DNSName("box")])
NEXT = Made("box", [x509.DNSName("box")])


def held(made: Made, **kw) -> dict:
    found = trust.of_certificate("certificate", made.cert, "box")
    return found.model_copy(update=kw).model_dump(mode="json")


def https_world(known: dict | None, **kw) -> World:
    world = World(entry(), app("media", HOME))
    world.store.put("guest", "pve:home:4242", guest(["192.168.1.60/24"]))
    fields = {"access": [], "certificate": "acme", "max_upload_mb": 1024, "user": "anna", **kw}
    doc = service.document(
        world.store, Endpoint(kind="guest", guest="pve:home:4242", port=8006),
        hostname="office.example.org", upstream_https=True, **fields,
    )  # fmt: skip
    world.pub = {"publication": doc["id"], "document": {**doc, "upstream_trust": known}}
    return world


def transport(world: World) -> dict:
    [route] = [r for r in world.desired().configs["entry"]["apps"]["http"]["servers"]["entry"]
               ["routes"] if "match" in r]  # fmt: skip
    return route["handle"][0]["routes"][-1]["handle"][-1]["transport"]["tls"]


async def test_the_entry_checks_what_was_confirmed():
    world = https_world(held(BOX))
    await service.run(world.ctx, "publication.publish", world.pub)
    tls = transport(world)
    assert "insecure_skip_verify" not in tls
    assert tls["server_name"] == "box"
    assert tls["ca"]["provider"] == "inline" and len(tls["ca"]["trusted_ca_certs"]) == 1
    assert await service.verify(world.ctx, "publication.publish", world.pub, {"before": None})
    assert world.stored(PUB)["status"]["target_ok"] is True
    assert world.hosts.looked[-1][0] == EDGE, "a live name is looked at the way requests take"


async def test_unchecked_stays_a_choice_and_what_was_published_before_goes_on():
    for known in (None, {"check": "none"}):
        world = https_world(known)
        await service.run(world.ctx, "publication.publish", world.pub)
        assert transport(world) == {"insecure_skip_verify": True}


async def test_the_probe_checks_the_target_like_the_entry():
    world = https_world(held(BOX), access=["198.51.100.7/32"])
    await service.run(world.ctx, "publication.publish", world.pub)
    assert await service.verify(world.ctx, "publication.publish", world.pub, {"before": None})
    argv = world.hosts.did("https://box:8006/")[-1]
    assert "-k" not in argv and f"TARGET_CA={BOX.pem}" in argv
    assert "::192.168.1.60:8006" in argv
    assert argv[argv.index("--entrypoint") + 1] == "/bin/sh"
    check(argv)


async def test_what_was_agreed_to_counts_and_not_what_the_target_shows_by_then():
    world = https_world(held(BOX))
    world.hosts.target = {"ok": False, "found": held(NEXT)}  # swapped after the preview
    await service.run(world.ctx, "publication.publish", world.pub)
    assert world.stored(PUB)["upstream_trust"]["fingerprint"] == BOX.fingerprint
    assert transport(world)["ca"]["trusted_ca_certs"] == [trust.TargetTrust(**held(BOX)).der()]


# --- another certificate --------------------------------------------------------------------


async def published(known: dict | None) -> World:
    world = https_world(known)
    await service.run(world.ctx, "publication.publish", world.pub)
    return world


async def test_another_certificate_is_a_finding_and_a_job_for_a_person():
    world = await published(held(BOX))
    world.hosts.target = {"ok": False, "found": held(NEXT)}
    await service.observe(world.ctx, force=True)
    status = world.stored(PUB)["status"]
    assert "another certificate" in status["error"]
    [item] = trust.wanted(world.store, CATALOG)
    assert item["ask"] is True and "Only a person" in item["rule"], "never trusted by itself"
    assert BOX.fingerprint[:23] in item["title"] and NEXT.fingerprint[:23] in item["title"]
    [step] = item["steps"]
    assert step.params["trust"]["fingerprint"] == NEXT.fingerprint
    assert transport(world)["ca"]["trusted_ca_certs"] == [trust.TargetTrust(**held(BOX)).der()]

    # Shown yet another one by the time a person agrees: nothing is changed.
    with pytest.raises(service.EntryError, match="another certificate"):
        await service.run(world.ctx, step.action, step.params)
    world.hosts.target = {"found": held(NEXT)}
    result = await service.run(world.ctx, step.action, step.params)
    assert BOX.fingerprint in result["from"] and NEXT.fingerprint in result["to"]
    assert await service.verify(world.ctx, step.action, step.params, result)
    assert transport(world)["ca"]["trusted_ca_certs"] == [trust.TargetTrust(**held(NEXT)).der()]
    assert trust.wanted(world.store, CATALOG) == []
    await service.undo(world.ctx, step.action, step.params, result)
    assert world.stored(PUB)["upstream_trust"]["fingerprint"] == BOX.fingerprint


async def test_a_declined_certificate_is_not_asked_about_again_but_stays_a_finding():
    world = await published(held(BOX))
    world.hosts.target = {"ok": False, "found": held(NEXT)}
    await service.observe(world.ctx, force=True)
    [item] = trust.wanted(world.store, CATALOG)
    world.store.put("job", "j", {"id": "j", "state": "rejected", "idempotency_key": item["key"]})
    [again] = trust.wanted(world.store, CATALOG)
    assert again["steps"] == [] and "declined" in again["rule"]


async def test_the_confirmations_that_wait_are_found_without_reading_every_job(monkeypatch):
    # #729: a fleet with a long history of jobs must not be read job by job.
    world = await published(held(BOX))
    world.hosts.target = {"ok": False, "found": held(NEXT)}
    await service.observe(world.ctx, force=True)
    every = world.store.list

    def listed(kind):
        assert kind != "job", "every job was read"
        return every(kind)

    monkeypatch.setattr(world.store, "list", listed)
    [item] = trust.wanted(world.store, CATALOG)
    assert item["steps"]


async def test_a_name_published_before_is_asked_about_and_goes_on_meanwhile():
    world = await published(None)
    world.hosts.target = {"found": held(BOX)}
    await service.observe(world.ctx, force=True)
    assert not world.stored(PUB)["status"]["error"]
    [item] = trust.wanted(world.store, CATALOG)
    assert item["ask"] and item["steps"]
    world.hosts.target = {"why": "no_name"}
    await service.observe(world.ctx, force=True)
    [item] = trust.wanted(world.store, CATALOG)
    assert item["steps"] == [] and "names no host" in item["rule"]
    world.hosts.target = {"why": "unreachable"}
    await service.observe(world.ctx, force=True)
    assert trust.wanted(world.store, CATALOG) == []


async def test_opstends_own_new_certificate_is_known_from_its_file(tmp_path):
    file = tmp_path / "tls.crt"
    file.write_text(NEXT.pem)
    world = await published(held(BOX, own=True))
    world.ctx.own_certificate = file
    world.hosts.target = {"ok": False, "found": held(NEXT)}
    monkey = trust.reachable
    trust.reachable = lambda address: True
    try:
        await service.observe(world.ctx, force=True)
        [item] = trust.wanted(world.store, CATALOG)
        assert item["ask"] is False and "rule" not in item, "the policy decides"
        assert "new web certificate" in item["reason"]
        file.write_text(BOX.pem)  # what answers is not what the file holds
        await service.observe(world.ctx, force=True)
        [item] = trust.wanted(world.store, CATALOG)
        assert item["ask"] is True
    finally:
        trust.reachable = monkey


async def test_a_target_outside_the_private_networks_is_not_read():
    world = https_world(None)
    pub = Publication.model_validate(world.pub["document"])
    guest_doc = world.store.get("guest", "pve:home:4242")
    assert guest_doc
    world.store.put("host", HOME, {**world.store.get("host", HOME), "address": "203.0.113.9"})
    pub = pub.model_copy(update={"endpoint": Endpoint(kind="host", host=HOME, port=8443)})
    try:
        seen = await service.read_target(world.ctx, pub)
    except service.EntryError:
        return  # a host with a public address is no target at all
    assert seen.why == "not_private" and not world.hosts.looked


# --- a fleet with a node of an earlier version ------------------------------------------------


def test_no_check_is_stored_while_a_node_would_leave_it_out():
    from opstend.workloads import holdback
    from test_adapter_setting_keys import STORED, rt

    assert trust.FEATURE in runtime.FEATURES
    put = {"op": "put", "kind": "publication", "id": "p", "data": {"upstream_trust": held(BOX)}}
    with pytest.raises(holdback.HeldBack, match="node-b"):
        holdback.hold_back(rt(), put)
    holdback.hold_back(rt(trust.FEATURE), put)
    holdback.hold_back(rt(), {**put, "data": {"upstream_trust": {"check": "none"}}})
    STORED[("publication", "p")] = put["data"]
    try:
        holdback.hold_back(rt(), put)
    finally:
        STORED.clear()


# --- the API ------------------------------------------------------------------------------------


def test_the_preview_says_how_the_target_is_checked(client, monkeypatch):  # noqa: F811
    body = {**GUEST, "access": ["10.20.0.0/16"], "upstream_https": True}
    job = client.post("/api/publications", json=body).json()
    assert "public authorities, for the name target.example.org" in job["steps"][0]["effect"]
    finish(client, client.post("/api/publications", json=body))
    [row] = [p for p in client.get("/api/publications").json() if p["hostname"] == body["hostname"]]
    said = "checked with the public authorities, for the name target.example.org"
    assert row["target_check"] == said
    url = f"/api/publications/{row['id']}/target-certificate"
    assert client.put(url, json={}).status_code == 409, "checked like this already"
    job = finish(client, client.put(url, json={"check": "none"}))
    assert "after not checked" in job["steps"][0]["effect"]
    assert client.put(url, json={"authority": "x"}).status_code == 422

    async def unreadable(*_, **__):
        return trust.Seen(why="no_name")

    monkeypatch.setattr(service, "read_target", unreadable)
    refused = client.put(url, json={"check": "verify"})
    assert refused.status_code == 422 and "choose explicitly" in json.dumps(refused.json())


def test_a_wrong_authority_is_said_the_same_to_every_caller(client):  # noqa: F811
    said = "The authority is one certificate in PEM format."
    body = {**GUEST, "access": ["10.20.0.0/16"], "upstream_https": True}
    wrong = {**body, "upstream_authority": f"not {BOX.pem[:20]}"}
    refused = client.post("/api/publications", json=wrong)
    assert refused.status_code == 422
    assert [e["msg"] for e in refused.json()["detail"]] == [said]
    two = client.post("/api/publications", json={**body, "upstream_authority": BOX.pem + NEXT.pem})
    assert [e["msg"] for e in two.json()["detail"]] == [said]
    protected = {"workload": "kuma", "service": "app", "port": 3001, "groups": ["staff"]}
    protected |= {"hostname": "kuma.workshop.example", "upstream_https": True}
    signed_in = client.post(
        "/api/publications/protected-application",
        json={**protected, "upstream_authority": "x"},
    )
    assert signed_in.status_code == 422
    assert [e["msg"] for e in signed_in.json()["detail"]] == [said]
    # Nothing is checked, so nothing is looked at.
    unused = {**wrong, "upstream_check": "none"}
    finish(client, client.post("/api/publications", json=unused))
    [row] = [p for p in client.get("/api/publications").json() if p["hostname"] == body["hostname"]]
    url = f"/api/publications/{row['id']}/target-certificate"
    changed = client.put(url, json={"authority": "x"})
    assert changed.status_code == 422
    assert [e["msg"] for e in changed.json()["detail"]] == [said]
    token = i18n.current.set("de")
    try:
        with pytest.raises(ValueError) as told:
            entry_api.TargetCheck.model_validate({"authority": "x"})
    finally:
        i18n.current.reset(token)
    assert "Zertifizierungsstelle" in str(told.value)


def test_an_approval_stands_for_the_whole_document_and_no_route_changes_a_waiting_job(client):  # noqa: F811
    from opstend.core.jobs import Job

    body = {**GUEST, "access": ["10.20.0.0/16"], "upstream_https": True}
    made = client.post("/api/publications", json=body).json()
    other = client.post("/api/publications", json={**body, "upstream_check": "none"}).json()
    assert made["fingerprint"] != other["fingerprint"]

    engine = client.rt.engine
    job: Job = engine.get(made["id"])
    assert engine.preview_matches(job)
    document = job.steps[0].params["document"]
    for changed in (
        {"upstream_trust": {**document["upstream_trust"], "name": "someone.example.org"}},
        {"hostname": "other.workshop.example"},
        {"endpoint": {**document["endpoint"], "port": 22}},
    ):
        job.steps[0].params["document"] = {**document, **changed}
        assert not engine.preview_matches(job), "the approval would be refused"
    changing = {
        (method, route.path)
        for route in client.app.routes
        for method in getattr(route, "methods", None) or ()
        if route.path.startswith("/api/jobs/{job_id}") and method not in ("GET", "HEAD")
    }
    assert changing == {
        ("POST", f"/api/jobs/{{job_id}}/{what}")
        for what in (
            "start",
            "approve",
            "reject",
            "end",
            "update-anyway",
            "restart-anyway",
            "start-anyway",
        )
    }, "none of them takes another document"
    # ending is for a running job, updating anyway for a failed one, restarting anyway makes a
    # job of its own and is only for a restart: a waiting job stays as it is
    waiting = client.get(f"/api/jobs/{other['id']}").json()
    end = f"/api/jobs/{other['id']}/end"
    assert client.post(end, json={"fingerprint": other["fingerprint"]}).status_code == 409
    assert client.post(f"/api/jobs/{other['id']}/update-anyway").status_code == 409
    assert client.post(f"/api/jobs/{other['id']}/restart-anyway").status_code == 409
    assert client.post(f"/api/jobs/{other['id']}/start-anyway").status_code == 409
    assert client.get(f"/api/jobs/{other['id']}").json() == waiting


def test_a_target_without_https_has_nothing_to_check(client):  # noqa: F811
    row = next(p for p in client.get("/api/publications").json() if not p["upstream_https"])
    url = f"/api/publications/{row['id']}/target-certificate"
    assert client.put(url, json={"check": "none"}).status_code == 422


def test_the_store_picks_documents_by_a_field_without_reading_the_others():
    from opstend.core.store import Store

    store = Store()
    store.put("job", "a", {"state": "rejected"})
    store.put("job", "b", {"state": "succeeded"})
    store.put("other", "c", {"state": "rejected"})
    assert store.where("job", "state", "rejected") == [{"state": "rejected"}]
    assert store.where("job", "state", "none of these") == []
