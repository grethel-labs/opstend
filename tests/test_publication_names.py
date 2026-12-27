"""Names of the public entry in the Directory's zone (#575): the publication enters them,
the round of `directory_dns` keeps them, and only OpsTend's own records are ever changed."""

import asyncio

import pytest

from opstend import directory_dns
from opstend.core.jobs import Job, JobError, JobState, Step
from opstend.entry import preflight
from opstend.entry import service as entry_service
from opstend.entry.endpoint import Endpoint
from test_directory_dns import ZONE, fleet, run_job, trust, workload  # noqa: F401 - fixtures
from test_entry_service import entry

HOST = "linux:cn-0001"
NAME = f"media.{ZONE}"
ENTRY = "10.10.1.3"


async def put(rt, kind, id, data):
    await rt.write({"op": "put", "kind": kind, "id": id, "data": data})


@pytest.fixture
async def public(fleet, monkeypatch):  # noqa: F811
    """The fleet with a public entry on its host and an application to publish."""
    rt, ipa = fleet
    door = entry(host_id=HOST, public_addresses="")
    await put(rt, "workload", door["id"], door)
    shared = [{"container": 80, "exposure": "lan"}, {"container": 8096, "exposure": "lan"}]
    app = workload("tv", "Television", shared,
                   address="10.10.1.60/24")  # fmt: skip
    await put(rt, "workload", "tv", app)

    async def unresolved(_name):
        return [], []

    monkeypatch.setattr(preflight, "resolve", unresolved)
    return rt, ipa, directory_dns.Published(rt)


def publication(rt, hostname=NAME) -> dict:
    return entry_service.document(
        rt.store, Endpoint(kind="workload", workload="tv", service="web", port=80), hostname=hostname,
        access=[], certificate="internal", max_upload_mb=1, user="admin",
    )  # fmt: skip


async def live(rt, hostname=NAME) -> dict:
    doc = publication(rt, hostname)
    await put(rt, "publication", doc["id"], doc)
    return doc


async def gone(rt, doc):
    await rt.write({"op": "delete", "kind": "publication", "id": doc["id"]})


async def round_of(rt):
    """The names job of the fleet, if it has something to do; returns its preview."""
    proposals = directory_dns.wanted(rt)
    if not proposals:
        return ""
    done, previewed = await run_job(rt, proposals[0]["steps"])
    assert done.state == JobState.SUCCEEDED, done.steps[0].error
    return previewed.steps[0].effect


async def test_a_publication_enters_its_name_and_takes_it_back(public):
    rt, ipa, names = public
    await round_of(rt)
    assert (await names.look(NAME)).records is None
    await names.hold(NAME)
    assert ipa.records["media"] == [ENTRY]
    doc = await live(rt)
    assert directory_dns.wanted(rt) == []  # the round keeps it
    await gone(rt, doc)
    await names.let_go(NAME)
    assert "media" not in ipa.records
    assert directory_dns.wanted(rt) == []


async def test_names_outside_the_zone_are_left_to_a_person(public):
    _, _, names = public
    for name in (ZONE, "media.example.org", "xfleet.test"):
        assert await names.look(name) is None


async def test_a_record_of_somebody_else_is_named_and_never_changed(public):
    _, ipa, names = public
    assert (await names.look(NAME)).records is None
    ipa.records["media"] = ["10.9.9.9"]  # entered by a person between check and job
    with pytest.raises(JobError, match=r"10\.9\.9\.9"):
        await names.hold(NAME)
    await names.let_go(NAME)
    assert ipa.records["media"] == ["10.9.9.9"]
    assert (await names.planned(NAME))["stays"] == ["10.9.9.9"]  # the preview says so


async def test_the_preview_says_whether_the_name_leads_to_the_entry_yet(public):
    _, _, names = public
    first = await names.planned(NAME)
    assert (first["new"], first["points"]) == (True, False)
    await names.hold(NAME)
    held = await names.planned(NAME)
    assert (held["new"], held["points"]) == (False, True)


async def test_the_preview_says_what_becomes_of_the_record(public):
    rt, ipa, names = public
    await round_of(rt)
    await names.hold(NAME)
    await live(rt)
    assert (await names.leaving(NAME, "pub-media-fleet-test"))["after"] == "removed"
    shared = f"television.{ZONE}"
    await names.hold(shared)
    await live(rt, shared)
    assert await names.leaving(shared, f"pub-television-{ZONE.replace('.', '-')}") == {
        "name": shared,
        "after": "back",
        "host": "cn-0001",
    }
    ipa.records["media"] = ["10.9.9.9"]  # changed by a person
    assert (await names.leaving(NAME, "pub-media-fleet-test"))["after"] == "left"
    assert await names.leaving("media.example.org", "x") is None


async def test_an_application_in_a_vm_is_named_by_the_server_it_is_reached_on(public):
    rt, _, names = public
    await put(rt, "host", "linux:server", {"id": "linux:server", "name": "server",
                                          "platform": "linux", "address": "10.10.1.70"})  # fmt: skip
    app = workload("vm-app", "Notes", [{"container": 8080, "exposure": "lan"}])
    app |= {"host_id": "libvirt:inner", "guest": {"forwarded": {"way": "host",
                                                               "host": "linux:server"}}}  # fmt: skip
    await put(rt, "workload", "vm-app", app)
    await put(rt, "host", "libvirt:inner", {"id": "libvirt:inner", "name": "inner",
                                            "platform": "linux", "address": "192.168.122.5"})  # fmt: skip
    await round_of(rt)
    name = f"notes.{ZONE}"
    said = await names.planned(name)
    assert (said["before"], said["ports"]) == ("server", [8080])
    await names.hold(name)
    doc = await live(rt, name)
    assert await names.leaving(name, doc["id"]) == {"name": name, "after": "back", "host": "server"}


async def test_a_right_record_by_hand_stays_the_persons(public):
    rt, ipa, names = public
    ipa.records["media"] = [ENTRY]
    await names.hold(NAME)
    doc = await live(rt)
    await gone(rt, doc)
    await names.let_go(NAME)
    await round_of(rt)
    assert ipa.records["media"] == [ENTRY]


async def test_a_job_cut_off_before_the_name_is_live_leaves_no_record(public):
    rt, ipa, names = public
    await names.hold(NAME)  # and OpsTend stops before the publication is stored
    await round_of(rt)
    assert "media" not in ipa.records


async def test_the_round_never_runs_beside_a_publication(public):
    rt, _, _ = public
    doc = publication(rt)
    step = Step(action="publication.publish", params={"publication": doc["id"], "document": doc})
    job = type("J", (), {"target": "publication/x", "steps": [step]})()
    assert directory_dns.TARGET in rt._touches(job)


async def test_a_round_that_waited_leaves_a_name_published_meanwhile(public):
    """A round is looked at when it is made and runs later: in between, a publication job
    may have entered a name, or taken one back."""
    rt, ipa, names = public
    await round_of(rt)
    await put(rt, "host", "linux:new", {"id": "linux:new", "name": "newbox",
                                       "platform": "linux", "address": "10.10.1.61"})  # fmt: skip
    steps = directory_dns.wanted(rt)[0]["steps"]  # made before the publication
    job = await rt.engine.preview(
        Job(
            title="t",
            category="system",
            target=directory_dns.TARGET,
            steps=steps,
            requested_by="opstend",
        )
    )
    await rt.engine.approve(job.id, "admin", job.fingerprint)
    await names.hold(NAME)
    await live(rt)
    await rt.dispatch()
    async with asyncio.timeout(5):
        while rt.engine.get(job.id).state != JobState.SUCCEEDED:
            await asyncio.sleep(0.01)
    assert ipa.records["media"] == [ENTRY]
    assert ipa.records["newbox"] == ["10.10.1.61"]


async def test_the_name_follows_the_entry(public):
    rt, ipa, names = public
    await names.hold(NAME)
    await live(rt)
    host = rt.store.get("host", HOST)
    await put(rt, "host", HOST, {**host, "address": "10.10.1.9"})
    await round_of(rt)
    assert ipa.records["media"] == ["10.10.1.9"]


async def test_a_publication_wins_over_a_fleet_name_until_it_is_removed(public):
    rt, ipa, names = public
    await round_of(rt)
    assert ipa.records["television"] == ["10.10.1.60"]
    name = f"television.{ZONE}"
    said = await names.planned(name)
    assert said == {
        "name": name, "address": ENTRY, "before": "cn-0001", "ports": [8096],
        "new": False, "points": False,
    }  # fmt: skip
    await names.hold(name)
    assert ipa.records["television"] == [ENTRY]
    doc = await live(rt, name)
    await round_of(rt)
    assert ipa.records["television"] == [ENTRY]
    await gone(rt, doc)
    await names.let_go(name)
    assert ipa.records["television"] == ["10.10.1.60"]


async def test_an_older_publication_only_gets_a_name_that_has_none(public):
    rt, ipa, _ = public
    await round_of(rt)
    for name in (NAME, f"hand.{ZONE}", f"six.{ZONE}", f"a.wild.{ZONE}", f"television.{ZONE}"):
        await live(rt, name)
    ipa.records["hand"] = ["10.9.9.9"]
    ipa.records["six"] = []  # a record of another kind: an AAAA or a CNAME
    ipa.records["*.wild"] = ["10.9.9.8"]
    said = await round_of(rt)
    assert "media" in said  # the job names what it sets
    assert ipa.records["media"] == [ENTRY]
    assert ipa.records["hand"] == ["10.9.9.9"] and ipa.records["six"] == []
    assert "a.wild" not in ipa.records
    assert ipa.records["television"] == ["10.10.1.60"]  # no approved job moved it
    assert directory_dns.wanted(rt) == []


async def test_a_directory_that_is_away(public):
    rt, ipa, names = public
    await names.hold(NAME)
    doc = await live(rt)
    await gone(rt, doc)
    ipa.fail, ipa.fail_on = lambda: TimeoutError(), None
    await names.let_go(NAME)  # withdrawing still works
    kept = await names.look(f"other.{ZONE}")
    assert kept.error and "account-password" not in kept.error
    with pytest.raises(JobError) as refused:
        await names.hold(f"other.{ZONE}")
    assert "account-password" not in str(refused.value)
    ipa.fail = None
    await round_of(rt)
    assert "media" not in ipa.records


async def test_a_publication_job_that_fails_takes_its_record_back(public, monkeypatch):
    rt, ipa, _ = public
    ctx = rt.entry_ctx()
    ctx.live = False
    doc = publication(rt)
    params = {"publication": doc["id"], "document": doc}

    async def broken(*_a, **_k):
        assert ipa.records["media"] == [ENTRY]  # entered before the entry is loaded
        raise entry_service.EntryError("no certificate")

    monkeypatch.setattr(entry_service, "sync", broken)
    with pytest.raises(entry_service.EntryError):
        await entry_service.run(ctx, "publication.publish", params)
    assert "media" not in ipa.records


def forwarded(rt, hostname=NAME) -> dict:
    return entry_service.document(
        rt.store, Endpoint(kind="workload", workload="tv", service="web", port=80),
        hostname=hostname, access=["10.0.0.0/8"], certificate="internal", max_upload_mb=1,
        user="admin", protocol="tcp", public_port=2222,
    )  # fmt: skip


async def test_a_connection_lost_between_the_two_writes_keeps_the_name(public):
    """The new record is added before the old one goes. If neither the job nor its way back
    reaches the Directory again, the next round sets what the fleet wants."""
    rt, ipa, names = public
    await round_of(rt)
    name = f"television.{ZONE}"
    ipa.fail, ipa.fail_on = lambda: TimeoutError(), "dnsrecord_del"
    with pytest.raises(JobError):
        await names.hold(name)
    assert "10.10.1.60" in ipa.records["television"]
    ipa.fail = None
    await round_of(rt)
    assert ipa.records["television"] == ["10.10.1.60"]
    assert directory_dns.wanted(rt) == []


async def test_a_name_that_could_not_be_entered_leads_where_it_did(public):
    rt, ipa, names = public
    await round_of(rt)
    calls = []

    def once():
        calls.append(1)
        ipa.fail = None
        return TimeoutError()

    ipa.fail, ipa.fail_on = once, "dnsrecord_del"
    with pytest.raises(JobError):
        await names.hold(f"television.{ZONE}")
    assert calls and ipa.records["television"] == ["10.10.1.60"]
    assert directory_dns.wanted(rt) == []


async def test_an_older_publication_whose_job_fails_leaves_the_name_as_before(public, monkeypatch):
    rt, ipa, _ = public
    await round_of(rt)
    ctx = rt.entry_ctx()
    ctx.live = False
    doc = await live(rt, f"television.{ZONE}")

    async def broken(*_a, **_k):
        raise entry_service.EntryError("no certificate")

    monkeypatch.setattr(entry_service, "sync", broken)
    with pytest.raises(entry_service.EntryError):
        await entry_service.run(
            ctx, "publication.publish", {"publication": doc["id"], "document": doc}
        )
    assert ipa.records["television"] == ["10.10.1.60"]
    assert directory_dns.wanted(rt) == []


async def test_a_record_a_person_pointed_at_the_entry_is_theirs(public):
    rt, ipa, names = public
    await round_of(rt)
    ipa.records["television"] = [ENTRY]  # by hand
    assert await names.hold(f"television.{ZONE}") is None
    await round_of(rt)
    assert ipa.records["television"] == [ENTRY]


@pytest.mark.parametrize("away", [False, True])
async def test_a_forwarded_port_does_not_depend_on_its_record(public, monkeypatch, away):
    rt, ipa, _ = public
    ctx = rt.entry_ctx()
    ctx.live = False
    doc = forwarded(rt)
    if away:
        ipa.fail = lambda: TimeoutError()
    else:
        ipa.records["media"] = ["10.9.9.9"]

    async def synced(*_a, **_k):
        return {}

    monkeypatch.setattr(entry_service, "sync", synced)
    monkeypatch.setattr(entry_service, "plan_problem", lambda *_a: None)
    out = await entry_service.run(
        ctx, "publication.publish", {"publication": doc["id"], "document": doc}
    )
    assert "Directory" in out["note"]
    assert rt.store.get("publication", doc["id"])["state"] == "live"
    if not away:
        found = await check(preflight.Kept(ENTRY, ["10.9.9.9"]))
        assert not found["dns"].ok and not found["dns"].blocking


async def test_a_name_two_publications_use_stays(public):
    rt, _, names = public
    await names.hold(NAME)
    web = await live(rt)
    other = forwarded(rt)
    await put(rt, "publication", other["id"], other)
    assert other["id"] != web["id"]
    assert (await names.leaving(NAME, web["id"]))["after"] == "shared"


async def check(kept, certificate="internal", resolved=()):
    async def resolver(_name):
        return list(resolved), []

    async def prober(_address, _port):
        return True

    door = preflight.Entry(name="cn-0001", address=ENTRY)
    found = await preflight.run(NAME, certificate=certificate, entry=door, taken={}, kept=kept,
                                resolver=resolver, prober=prober)  # fmt: skip
    return {c.id: c for c in found}


async def test_the_check_says_what_happens_to_the_name():
    new = await check(preflight.Kept(ENTRY), certificate="acme")
    assert new["dns"].ok and "enters" in new["dns"].text
    assert not new["dns-public"].blocking and not new["dns-public"].ok
    theirs = await check(preflight.Kept(ENTRY, ["10.9.9.9"]))
    assert not theirs["dns"].ok and not theirs["dns"].blocking and "10.9.9.9" in theirs["dns"].text
    public = await check(preflight.Kept(ENTRY, ["10.9.9.9"]), certificate="acme")
    assert public["dns"].blocking
    # In front of the network: a router or a shared address. Nobody can tell, so it warns.
    router = await check(preflight.Kept(ENTRY, ["93.184.216.34"]), certificate="acme")
    assert not router["dns"].ok and not router["dns"].blocking
    assert (await check(preflight.Kept(ENTRY, [ENTRY])))["dns"].ok
    assert not (await check(preflight.Kept(ENTRY, [])))["dns"].ok
    taken = (await check(preflight.Kept(ENTRY, ["10.9.9.9"], reserved=True)))["dns"]
    assert not taken.ok and not taken.blocking
    away = preflight.Kept(ENTRY, error="It did not answer.")
    silent = await check(away)
    assert not silent["dns"].ok and not silent["dns"].blocking
    assert not silent["dns-directory"].blocking
    assert (await check(away, certificate="acme"))["dns"].blocking
    assert (await check(away, resolved=[ENTRY]))["dns"].ok  # right already: as before


@pytest.mark.parametrize("certificate", ["internal", "acme"])
async def test_a_publication_beside_a_record_of_somebody_else(public, monkeypatch, certificate):
    """With the entry's own certificate it goes live as before the update, and the record
    stays. A public certificate needs the name to lead to the entry: refused."""
    rt, ipa, _ = public
    ctx = rt.entry_ctx()
    ctx.live = False
    ipa.records["media"] = ["10.9.9.9"]
    doc = publication(rt) | {"certificate": certificate}
    params = {"publication": doc["id"], "document": doc}

    async def synced(*_a, **_k):
        return {}

    monkeypatch.setattr(entry_service, "sync", synced)
    if certificate == "acme":
        with pytest.raises(JobError, match=r"10\.9\.9\.9"):
            await entry_service.run(ctx, "publication.publish", params)
        assert rt.store.get("publication", doc["id"]) is None
    else:
        out = await entry_service.run(ctx, "publication.publish", params)
        assert "10.9.9.9" in out["note"]
        assert rt.store.get("publication", doc["id"])["state"] == "live"
    assert "media" not in await round_of(rt)  # no job says it would set the name
    assert ipa.records["media"] == ["10.9.9.9"]


async def test_a_record_removed_later_is_entered_by_a_round(public):
    rt, ipa, names = public
    await round_of(rt)
    ipa.records["media"] = ["10.9.9.9"]
    with pytest.raises(JobError):
        await names.hold(NAME)
    await live(rt)
    await names.free(NAME)  # still theirs
    assert directory_dns.wanted(rt) == []
    del ipa.records["media"]  # as the check advised
    await names.free(NAME)
    await round_of(rt)
    assert ipa.records["media"] == [ENTRY]


async def test_the_round_enters_a_name_published_while_the_directory_was_away(public, monkeypatch):
    rt, ipa, _ = public
    await round_of(rt)
    ctx = rt.entry_ctx()
    ctx.live = False
    doc = publication(rt)

    async def synced(*_a, **_k):
        return {}

    monkeypatch.setattr(entry_service, "sync", synced)
    ipa.fail = lambda: TimeoutError()
    out = await entry_service.run(
        ctx, "publication.publish", {"publication": doc["id"], "document": doc}
    )
    assert out["note"] and "media" not in ipa.records
    ipa.fail = None
    await round_of(rt)
    assert ipa.records["media"] == [ENTRY]


async def test_an_entry_known_only_by_its_public_address(public):
    rt, _, _ = public
    host = rt.store.get("host", HOST)
    await put(rt, "host", HOST, {**host, "address": "203.0.113.20"})
    assert entry_service.record_address(rt.store, dict(rt.adapters()))[0] == "203.0.113.20"


async def test_a_resolver_that_does_not_answer_is_not_a_missing_name(monkeypatch):
    async def silent(_name):
        await asyncio.sleep(60)

    monkeypatch.setattr(preflight, "RESOLVE_SECONDS", 0.05)
    door = preflight.Entry(name="door", address=ENTRY, public=[], running=True, tunnel=False)
    async with asyncio.timeout(2):
        found = await preflight.run(NAME, certificate="acme", entry=door, taken={}, resolver=silent)
    said = next(c for c in found if c.id == "dns")
    assert (said.ok, said.blocking) == (False, True)
    assert "did not answer" in said.text
