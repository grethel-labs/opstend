"""Application updates: what counts as newer, trying it on a copy, and going back."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.builder import trial
from opstend.config import Config
from opstend.core import inflight
from opstend.core.jobs import NOTE, TookBack, Untouched
from opstend.core.models import NodeState
from opstend.core.policy import Category
from opstend.core.store import Store
from opstend.deploy.spec import EnvVar
from opstend.runtime import Runtime
from opstend.selfmanage import app_updates as planner
from opstend.workloads import copying, updates
from opstend.workloads.plan import podman_plan
from opstend.workloads.registry import RegistryError, image_parts
from opstend.workloads.update_ops import UpdateOps
from opstend.workloads.updates import AppUpdates, Failure, ImageUpdate, newer
from settings_jobs import settled
from test_backups import Machine, app, at, cluster, puller, sides

D = "sha256:" + "a" * 64
OLD = "sha256:" + "b" * 64


@pytest.mark.parametrize(
    ("tag", "tags", "level", "expected"),
    [
        (
            "2.2.3",
            ["2.2.5", "2.3.0", "3.0.1", "2.9", "2.4.0-alpine"],
            "minor",
            [("minor", "2.3.0"), ("major", "3.0.1")],
        ),
        ("2.2.3", ["2.2.5", "2.3.0"], "patch", [("patch", "2.2.5"), ("major", "2.3.0")]),
        # Beyond the adapter's level: offered, but only for a person to choose.
        ("0.1.0", ["0.2.0", "0.3.0", "0.3.0-vulkan"], "patch", [("major", "0.3.0")]),
        ("2.2.3", ["2.2.5", "2.2.4"], "minor", [("patch", "2.2.5")]),
        ("2.1", ["2.0", "2.1", "2.10", "2.2"], "minor", [("minor", "2.10")]),
        ("17-alpine", ["17.5-alpine", "18-alpine", "18"], "minor", [("major", "18-alpine")]),
        ("v1.11", ["1.12", "v1.12", "v1.13-rc1"], "minor", [("minor", "v1.12")]),
        ("1.2.3", ["20250101.1.1", "1.2.3", "1.2.2", "latest"], "major", []),
        ("2.2.3", ["2.2.5"], "none", []),
        ("latest", ["2.0.0"], "minor", []),
    ],
)
def test_only_tags_of_the_same_shape_count_as_newer(tag, tags, level, expected):
    assert [(k.value, t) for k, t in newer(tag, tags, level)] == expected


class Registry:
    def __init__(self, tags, digest=D, broken=()):
        self.known, self.latest, self.broken = tags, digest, broken

    async def tags(self, image):
        if any(b in image for b in self.broken):
            raise RegistryError("the registry did not answer")
        return self.known.get(image.split(":")[0].rsplit("/", 1)[-1], [])

    async def digest(self, image):
        return self.latest


class Host:
    def __init__(self, digests):
        self.digests = digests

    async def run(self, argv, **_):
        return Result(argv, 0, "".join(f"docker.io/x@{d}\n" for d in self.digests), "")


async def test_a_rebuilt_tag_is_found_by_its_digest():
    w = app()
    registry = Registry({"notes": ["2.1", "2.2"]}, broken=("postgres",))
    found = await updates.find(w, "minor", registry, Host([OLD]))
    assert [(i.service, i.kind, i.candidate) for i in found.items] == [
        ("web", "minor", f"ghcr.io/acme/notes:2.2@{D}")
    ]
    assert "db: the registry did not answer" in found.error
    same = await updates.find(w, "minor", Registry({}), Host([D, OLD]))
    assert not same.items
    rebuilt = await updates.find(w, "minor", Registry({}), Host([OLD]))
    assert [(i.service, i.kind) for i in rebuilt.items] == [("db", "rebuild"), ("web", "rebuild")]
    # A rebuild names the new image too: the tag that runs, at the digest it points to now.
    assert rebuilt.items[1].candidate == f"ghcr.io/acme/notes:2.1@{D}"
    unknown = await updates.find(w, "minor", Registry({}), Host([]))
    assert not unknown.items  # without knowing what runs, nothing is claimed


async def test_an_image_pinned_by_digest_keeps_its_version():
    """Regression: `name:tag@digest` lost its tag, so the update check saw no version."""
    image = f"ghcr.io/grethel-labs/inference:0.1.0@{D}"
    assert image_parts(image) == ("ghcr.io", "grethel-labs/inference", f":0.1.0@{D}")
    assert image_parts(f"ghcr.io/a/b@{D}") == ("ghcr.io", "a/b", f"@{D}")
    assert updates.reference(image) == ("ghcr.io/grethel-labs/inference", "0.1.0")
    assert updates.reference(f"ghcr.io/a/b@{D}") == ("ghcr.io/a/b", "")
    assert updates.pinned(image) and not updates.pinned("ghcr.io/a/b:1")
    w = app()
    w.services[1].image = f"ghcr.io/acme/notes:2.1@{D}"
    found = await updates.find(w, "minor", Registry({"notes": ["2.1", "2.2"]}), Host([OLD]))
    assert [(i.service, i.kind, i.candidate) for i in found.items if i.service == "web"] == [
        ("web", "minor", f"ghcr.io/acme/notes:2.2@{D}")
    ]
    # Pinned: a tag that moved is no reason to replace the image that was chosen.
    same = await updates.find(w, "minor", Registry({}), Host([OLD]))
    assert [(i.service, i.kind) for i in same.items] == [("db", "rebuild")]
    # Pulling stays by digest.
    commands = [" ".join(c.argv) for c in podman_plan(w, "10.0.0.1", [])]
    assert f"podman pull --quiet ghcr.io/acme/notes:2.1@{D}" in commands


async def test_the_registry_is_asked_by_tag_also_for_a_pinned_image():
    import httpx

    from opstend.workloads.registry import Registry as Real

    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, headers={"docker-content-digest": D})

    async def public(host: str) -> bool:
        return True

    registry = Real(httpx.MockTransport(answer), public)
    assert await registry.digest(f"ghcr.io/acme/notes:2.1@{OLD}") == D
    assert asked == ["/v2/acme/notes/manifests/2.1"]
    with pytest.raises(RegistryError):
        await registry.digest(f"ghcr.io/acme/notes@{OLD}")


def test_an_update_may_change_the_version_and_nothing_else():
    w = app(pins={"web": f"ghcr.io/acme/notes@{OLD}", "db": f"docker.io/library/postgres@{OLD}"})
    new = updates.updated(w, {"web": "ghcr.io/acme/notes:2.2"})
    assert new.services[1].image == "ghcr.io/acme/notes:2.2"
    assert "web" not in new.pins and "db" in new.pins and "web" in w.pins
    for bad in (
        {"web": "docker.io/attacker/notes:2.2"},
        {"web": f"ghcr.io/acme/notes@{D}"},
        {"web": "ghcr.io/acme/notes:2.2 --privileged"},
        {"nope": "ghcr.io/acme/notes:2.2"},
    ):
        with pytest.raises(ValueError):
            updates.updated(w, bad)


def test_pinned_images_are_what_runs():
    w = app(pins={"db": f"docker.io/library/postgres@{OLD}"})
    commands = [" ".join(c.argv) for c in podman_plan(w, "10.0.0.1", [])]
    assert f"podman pull --quiet docker.io/library/postgres@{OLD}" in commands
    # Services with volumes are created first and started after their data follows them.
    assert any(
        c.endswith(f"docker.io/library/postgres@{OLD}") and c.startswith("podman create ")
        for c in commands
    )
    assert any(
        c.endswith("ghcr.io/acme/notes:2.1") and c.startswith("podman create ") for c in commands
    )


# --- deciding -------------------------------------------------------------------------


def news(kind="patch", failed=False, current="ghcr.io/acme/notes:2.1"):
    item = ImageUpdate(
        service="web", current=current, candidate="ghcr.io/acme/notes:2.2", kind=kind
    )
    found = AppUpdates(id="notes", items=[item])
    if failed:
        found.failed[f"web {item.candidate}"] = Failure(reason="boom")
    return found.model_dump(mode="json")


def planned(found, **changes):
    docs = [app(**changes).model_dump(mode="json")]
    return [(p.category, p.ask, bool(p.steps)) for p in planner.propose(docs, [found], str)]


def test_fixes_follow_the_patch_rule_and_newer_versions_the_upgrade_rule():
    assert planned(news("patch")) == [(Category.PATCH, False, True)]
    assert planned(news("rebuild")) == [(Category.PATCH, False, True)]
    assert planned(news("minor")) == [(Category.UPGRADE, False, True)]
    assert planned(news("patch"), updates="ask") == [(Category.UPGRADE, True, True)]
    assert planned(news("patch"), updates="off") == []
    assert planned(news("major")) == []
    assert planned(news("patch"), environment="sandbox") == []
    assert planned(news("patch", current="ghcr.io/acme/notes:2.0")) == []  # no longer true


def test_what_did_not_work_is_not_tried_again_but_needs_a_person():
    assert planned(news("patch", failed=True)) == [(Category.UPGRADE, False, False)]
    # A person chose the major version and saw it fail; it is not a standing problem.
    assert planned(news("major", failed=True)) == []


def test_what_could_not_be_tried_is_tried_again_a_few_times_then_a_person_is_asked():
    """Nothing is known against the version: another node was away while its data was copied."""
    found = news("patch")
    key = f"web {found['items'][0]['candidate']}"
    for count in range(1, updates.TRIES):
        found["interrupted"] = {key: {"reason": "b was away.", "count": count}}
        assert planned(found) == [(Category.PATCH, False, True)]
    found["interrupted"][key]["count"] = updates.TRIES
    assert planned(found) == [(Category.UPGRADE, False, False)]
    docs = [app().model_dump(mode="json")]
    [asked] = planner.propose(docs, [found], str)
    assert asked.title == "The update of notes could not be tried"
    assert asked.reason.startswith("b was away. Nothing was changed")
    assert "tried it 3 times" in asked.reason and "under Versions" in asked.reason
    assert planned(found, updates="off") == []


def test_updates_stored_before_interruptions_were_counted_still_load():
    old = news("patch", failed=True)
    del old["interrupted"]
    kept = AppUpdates.model_validate(old)
    assert kept.interrupted == {} and kept.failed and kept.held("web x") is None


# --- carrying out -----------------------------------------------------------------------


class Updating(Machine):
    """A host on which one image can be made to fail its checks, in or outside a sandbox."""

    def __init__(self, log, name, bad="", bad_live=""):
        super().__init__(log, name)
        self.bad, self.bad_live = bad, bad_live
        self.images: dict[str, str] = {}

    async def run(self, argv, **kw):
        if argv[:3] == ["podman", "image", "exists"]:  # here only once it was downloaded
            there = any("podman pull" in x and x.endswith(argv[3]) for x in self.log)
            return Result(argv, 0 if there else 1, "", "")
        if argv[:2] in (["podman", "run"], ["podman", "create"]) and "--name" in argv:
            self.images[argv[argv.index("--name") + 1]] = argv[-1]
        if "--rm" in argv:
            network = argv[argv.index("--network") + 1]
            sandbox = "vfy-" in network or "upd-" in network
            bad = self.bad if sandbox else self.bad_live
            prefix = network.removeprefix("opstend-wl-")
            broken = bad and any(n.startswith(prefix) and i == bad for n, i in self.images.items())
            self.log.append(f"{self.name}: check {network}")
            return Result(argv, 0, f"x\n{'500' if broken else '200'}", "")
        if argv[:2] == ["podman", "inspect"] and "ImageDigest" in argv[3]:
            return Result(argv, 0, OLD + "\n", "")
        return await super().run(argv, **kw)


NEW = "ghcr.io/acme/notes:2.2"


def setup(monkeypatch, **machine):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store = cluster(
        ("a", "home", NodeState.HEALTHY, False), ("b", "home", NodeState.HEALTHY, False)
    )
    store.put("workload", "notes", app())
    store.put("app_update", "notes", news("minor"))
    source, storage = sides(log)
    source.runner = Updating(log, "a", **machine)
    from test_backups import operations

    base = operations(log, store, source, storage, puller(log))
    ops = UpdateOps(
        **{
            k: getattr(base, k)
            for k in ("store", "write", "vault", "pull", "side", "restore_checks")
        }
    )
    return log, store, ops


async def test_a_new_version_is_tried_on_a_copy_before_anything_changes(monkeypatch):
    log, store, ops = setup(monkeypatch, bad=NEW)
    with pytest.raises(RuntimeError, match="nothing was changed"):
        await ops.update("notes", {"web": NEW})
    after = store.get("workload", "notes")
    assert after["state"] == "running" and after["services"][1]["image"].endswith(":2.1")
    assert not any("rm -f --time 10 --depend notes-web" in x for x in log)
    failed = store.get("app_update", "notes")["failed"]
    assert list(failed) == [f"web {NEW}"]


@pytest.mark.parametrize(
    "lost_at", [1, 2, 3, 5, 6], ids=["copying", "stopped", "sandbox", "last-copy", "last-stopped"]
)
async def test_a_node_that_stays_away_says_nothing_about_the_version(monkeypatch, lost_at):
    """Seen on two nodes (#848): the node that keeps the backups restarted meanwhile."""
    log, store, ops = setup(monkeypatch)
    pull, count = ops.pull, []

    async def lost(*args):
        count.append(1)
        if len(count) == lost_at:
            raise copying.Interrupted("The data could not be copied from b to a.")
        return await pull(*args)

    ops.pull = lost
    before = store.get("workload", "notes")
    with pytest.raises(Untouched) as told:
        await ops.update("notes", {"web": NEW})
    assert str(told.value).startswith("The data could not be copied from b to a. ")
    assert "nothing was changed" in str(told.value)
    assert "says nothing about the new version" in str(told.value)
    after = store.get("workload", "notes")
    assert after["state"] == "running" and {**after, "pins": {}} == {**before, "pins": {}}
    assert ops.side("linux:a")[0].runner.up
    assert not any("rm -f --time 10 --depend notes-web" in x for x in log)
    known = store.get("app_update", "notes")
    assert not known["failed"], "the version is not to blame"
    assert known["interrupted"][f"web {NEW}"]["count"] == 1
    assert known["interrupted"][f"web {NEW}"]["reason"].startswith("The data could not")


async def test_a_version_that_could_not_be_tried_is_counted_until_something_is_known(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    pull = ops.pull

    async def lost(*_args):
        raise copying.Interrupted("b stayed away.")

    def known():
        return AppUpdates.model_validate(store.get("app_update", "notes"))

    ops.pull = lost
    for count in range(1, updates.TRIES + 1):
        assert known().held(f"web {NEW}") is None
        with pytest.raises(Untouched):
            await ops.update("notes", {"web": NEW})
        assert known().interrupted[f"web {NEW}"].count == count
    assert known().held(f"web {NEW}")
    assert not known().due()
    ops.pull = pull  # a person starts it again
    await ops.update("notes", {"web": NEW})
    assert not known().interrupted


@pytest.mark.parametrize("way", ["image", "adapter", "autonomous", "autonomous adapter"])
async def test_a_node_that_stays_away_for_days_does_not_make_updates_without_end(monkeypatch, way):
    """What self-management starts, over and over, while the trial never takes place."""
    from opstend.core.jobs import Step
    from opstend.workloads.redefine import AdapterUpdate

    _log, store, ops = setup(monkeypatch)
    found = news("patch")
    store.put("app_update", "notes", found)
    images = {"web": found["items"][0]["candidate"]}
    offered, adapters = "", []
    if "adapter" in way:
        offered = "2.0.0"
        offer = AdapterUpdate(current="1.0.0", version=offered, images=images, fixes_only=True)
        step = Step(action="workload.update", params={"workload": "notes"})
        adapters = [{"workload": "notes", "offer": offer, "steps": [step], "curated": True}]
    docs = [
        app(updates="autonomous" if "autonomous" in way else "automatic").model_dump(mode="json")
    ]
    started = 0
    for _day in range(20):
        [proposed] = planner.propose(
            docs, [store.get("app_update", "notes")], str, adapters, reviews=[], reviews_ok=True
        )
        if not proposed.steps:
            break
        started += 1
        await ops.interrupted("notes", images, "b stayed away.", offered)
    assert started == updates.TRIES
    assert proposed.reason.startswith("b stayed away.")


async def test_a_version_that_did_not_work_is_no_longer_one_that_could_not_be_tried(monkeypatch):
    _log, store, ops = setup(monkeypatch, bad=NEW)
    await ops.interrupted("notes", {"web": NEW}, "b stayed away.")
    with pytest.raises(RuntimeError, match="did not work on a copy"):
        await ops.update("notes", {"web": NEW})
    after = store.get("app_update", "notes")
    assert after["failed"] and not after["interrupted"]


async def test_a_good_version_is_switched_with_nothing_written_in_between(monkeypatch):
    log, store, ops = setup(monkeypatch)
    result = await ops.update("notes", {"web": NEW})
    after = store.get("workload", "notes")
    assert after["state"] == "running" and after["services"][1]["image"] == NEW
    assert after["pins"]["web"] == f"ghcr.io/acme/notes@{OLD}"  # what the host reports now
    assert "Updated: web 2.2." in after["message"]
    assert not store.get("app_update", "notes")["items"]
    kept = [d for d in store.list("backup")]
    assert [d["id"] for d in kept] == [result["backup"]]
    # After the last backup the old version is never started again.
    final = max(i for i, x in enumerate(log) if x == "copy is the second pass")
    switch = at(log, "podman rm -f --time 10 --depend notes-web")
    assert final < switch
    assert not any("podman start notes-" in x for x in log[final:switch])


async def test_after_a_change_the_checks_say_how_they_went(monkeypatch):
    """Seen live: after new settings the AI gateway showed its checks as 0/1, because the
    checks of the new definition were stored without having run."""
    _log, store, ops = setup(monkeypatch)
    from opstend.workloads.models import Workload

    current = ops.running("notes")
    assert current.tests
    target = current.model_copy(deep=True)
    target.settings = {**target.settings, "note": "changed"}
    await ops.configure(current, target)
    after = store.get("workload", "notes")
    assert after["message"] == "The new settings are in use."
    assert after["tests"] and all(t.get("ok") is True for t in after["tests"]), after["tests"]
    await ops.update("notes", {"web": NEW})
    assert all(t.get("ok") is True for t in store.get("workload", "notes")["tests"])
    assert Workload.model_validate(store.get("workload", "notes")).state == "running"


async def test_a_version_that_fails_for_real_goes_back_with_its_data(monkeypatch):
    log, store, ops = setup(monkeypatch, bad_live=NEW)
    with pytest.raises(TookBack, match="old version again"):
        await ops.update("notes", {"web": NEW})
    after = store.get("workload", "notes")
    assert after["state"] == "running" and after["services"][1]["image"].endswith(":2.1")
    # Exactly the images from before, by digest.
    assert after["pins"]["web"] == f"ghcr.io/acme/notes@{OLD}"
    final = max(store.list("backup"), key=lambda d: d["created_at"])
    restored = [i for i, x in enumerate(log) if f"copy backup:notes/{final['id']}/" in x]
    assert restored and restored[-1] > at(log, "podman rm -f --time 10 --depend notes-web")
    assert store.get("app_update", "notes")["failed"]


def ending(monkeypatch, ops, when):
    """A person ends the job at the state change `when`, once."""
    commands = inflight.Commands()
    real = ops._state
    done: list[bool] = []

    async def state(workload_id, new, *args):
        await real(workload_id, new, *args)
        if str(new) == when and not done:
            done.append(True)
            commands.stop = True
            raise asyncio.CancelledError

    monkeypatch.setattr(ops, "_state", state)
    return commands


@pytest.mark.parametrize("at_switch", [False, True])
async def test_an_ended_update_leaves_the_old_version_running(monkeypatch, at_switch):
    """Ended with the application stopped for the last copy, or half way switched over."""
    log, store, ops = setup(monkeypatch)
    if at_switch:
        commands = inflight.Commands()
        real = trial.observe
        done: list[bool] = []

        async def observe(*args, **kwargs):
            if store.get("workload", "notes")["state"] == "updating" and not done:
                done.append(True)
                commands.stop = True
                raise asyncio.CancelledError
            return await real(*args, **kwargs)

        monkeypatch.setattr(trial, "observe", observe)
    else:
        commands = ending(monkeypatch, ops, "updating")
    token = inflight.CURRENT.set(commands)
    try:
        with pytest.raises(asyncio.CancelledError):
            await ops.update("notes", {"web": NEW})
    finally:
        inflight.CURRENT.reset(token)
    after = store.get("workload", "notes")
    assert after["state"] == "running" and after["services"][1]["image"].endswith(":2.1")
    final = max(i for i, x in enumerate(log) if x == "copy is the second pass")
    assert any("podman start notes-" in x or "--name notes-web" in x for x in log[final:])


def stop_it(store, ops):
    """Stopped by a person: its containers exist and do not run."""
    doc = store.get("workload", "notes")
    store.put("workload", "notes", {**doc, "state": "stopped", "keep_stopped": True})
    ops.side("linux:a")[0].runner.up = False


def started(log):
    """What started one of the application's own containers (its copies have other names)."""
    return [
        x
        for x in log
        if "podman start notes-" in x or ("podman run" in x and "--name notes-" in x and "-d" in x)
    ]


async def test_a_stopped_application_is_updated_and_stays_stopped(monkeypatch):
    """Seen live: the update refused a stopped AI engine, so it was started for it, beside
    a test that had the same model in memory."""
    log, store, ops = setup(monkeypatch)
    stop_it(store, ops)
    result = await ops.update("notes", {"web": NEW})
    after = store.get("workload", "notes")
    assert after["state"] == "stopped" and after["keep_stopped"] is True
    assert after["services"][1]["image"] == NEW
    assert after["message"] == "Updated: web 2.2. It was stopped and stays stopped."
    assert started(log) == []
    # Created again from the new image, not to be started by a restart of the machine.
    made = [x for x in log if "podman create" in x and "--name notes-web" in x]
    assert made and all("--restart=no" in x for x in made)
    assert result["tried"] is True and any("vfy-" in x for x in log), "still tried on a copy"
    assert [d["id"] for d in store.list("backup")] == [result["backup"]]
    assert not store.get("app_update", "notes")["items"]


async def test_a_stopped_application_whose_copy_fails_is_left_alone(monkeypatch):
    log, store, ops = setup(monkeypatch, bad=NEW)
    stop_it(store, ops)
    with pytest.raises(RuntimeError, match="nothing was changed"):
        await ops.update("notes", {"web": NEW})
    after = store.get("workload", "notes")
    assert after["state"] == "stopped" and after["services"][1]["image"].endswith(":2.1")
    assert started(log) == [] and not any("--depend notes-web" in x for x in log)


async def test_a_stopped_application_that_cannot_be_made_again_goes_back_stopped(monkeypatch):
    log, store, ops = setup(monkeypatch)
    stop_it(store, ops)
    runner = ops.side("linux:a")[0].runner
    run = runner.run

    async def no_room(argv, **kw):
        if argv[:2] == ["podman", "create"] and "notes-web" in argv and argv[-1] != runner.old:
            raise RuntimeError("no space left")
        return await run(argv, **kw)

    runner.old = f"ghcr.io/acme/notes@{OLD}"
    monkeypatch.setattr(runner, "run", no_room)
    with pytest.raises(RuntimeError, match="stays stopped"):
        await ops.update("notes", {"web": NEW})
    after = store.get("workload", "notes")
    assert after["state"] == "stopped" and after["services"][1]["image"].endswith(":2.1")
    assert started(log) == []


def test_the_preview_says_that_it_stays_stopped_and_goes_stale_when_it_starts():
    from opstend.actions import FACTS, descriptions

    store = Store()
    store.put("workload", "notes", app())
    step = {"workload": "notes", "images": {"web": NEW}}
    describe, facts = descriptions(store)["workload.update"][1], FACTS["workload.update"]
    running = describe(step)
    before = facts(step, store)
    store.put("workload", "notes", app(state="stopped"))
    assert "stays stopped" not in running
    assert describe(step) == f"{running}. It is stopped and stays stopped"
    assert facts(step, store) != before


class LosesItsData(Updating):
    """The new version comes up and answers, but its data is not its own to write (#579:
    Podman gave the container another user range)."""

    async def run(self, argv, **kw):
        from opstend.workloads.manager import WRITE_CHECK

        if "--rm" in argv and any(WRITE_CHECK in a for a in argv) and NEW in argv:
            self.log.append(f"{self.name}: write check failed")
            return Result(argv, 1, "/cache\n", "")
        return await super().run(argv, **kw)


async def test_an_update_whose_data_cannot_be_written_goes_back(monkeypatch):
    log, store, ops = setup(monkeypatch)
    ops.side("linux:a")[0].runner = LosesItsData(log, "a")
    with pytest.raises(RuntimeError, match="old version again"):
        await ops.update("notes", {"web": NEW})
    assert "a: write check failed" in log
    after = store.get("workload", "notes")
    assert after["state"] == "running" and after["services"][1]["image"].endswith(":2.1")
    assert "cannot write its data in /cache" in str(store.get("app_update", "notes")["failed"])
    # The data follows each container made again: the new one and, going back, the old one.
    switch = at(log, "podman rm -f --time 10 --depend notes-web")
    follows = [x for x in log[switch:] if x.endswith("opstend volume-owner")]
    assert len(follows) >= 8, follows  # db and web, noted and followed, there and back


async def test_data_that_cannot_be_written_fails_before_any_setting_is_applied(monkeypatch):
    """The write check comes first: an unwritable volume fails with its own sentence, not
    as a setting that could not be applied."""
    from opstend.workloads import apply_settings

    log, store, ops = setup(monkeypatch)
    ops.side("linux:a")[0].runner = LosesItsData(log, "a")
    applied = []

    async def apply_all(w, runner, vault):
        applied.append(w.services[1].image)

    monkeypatch.setattr(apply_settings, "apply_all", apply_all)
    with pytest.raises(RuntimeError, match="old version again"):
        await ops.update("notes", {"web": NEW})
    assert "a: write check failed" in log
    assert NEW not in applied, "no setting applied to the version that cannot write"
    assert "cannot write its data in /cache" in str(store.get("app_update", "notes")["failed"])


async def test_an_image_without_a_shell_is_not_failed_by_the_write_check():
    from opstend.workloads import manager

    seen = []

    class NoShell:
        async def run(self, argv, **kw):
            seen.append(argv)
            if "--rm" in argv:
                return Result(argv, 127, "", 'executable file "sh" not found')
            return Result(argv, 0, "", "")

    await manager.data_writable(app(), NoShell())
    checks = [a for a in seen if "--rm" in a]
    assert len(checks) == 2  # one per service with a volume of its own
    db = next(a for a in checks if "/var/lib/postgresql/data" in a)
    assert "--user=0:0" in db and "--volumes-from" in db and "notes-db" in db
    names = [a[a.index("--name") + 1] for a in checks]
    removed = [a[-1] for a in seen if a[:4] == ["podman", "rm", "-f", "--ignore"]]
    assert removed == names, "no check container stays behind"


# --- through the API (demo) ---------------------------------------------------------------


def test_only_offered_versions_can_be_installed():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        listed = client.get("/api/app-updates").json()
        assert {a["workload"] for a in listed} == {
            "kuma",
            "media-library",  # a newer version of its adapter (demo of the tab Settings)
            "mqtt-broker",
            "push",
            "speech",
            "speech-lab",
        }
        offered = client.get("/api/workloads/kuma/updates").json()["items"][0]
        refused = client.post(
            "/api/workloads/kuma/actions",
            json={"action": "update", "images": {"app": "docker.io/evil/kuma:2"}},
        )
        assert refused.status_code == 409
        ok = client.post(
            "/api/workloads/kuma/actions",
            json={"action": "update", "images": {offered["service"]: offered["candidate"]}},
        )
        assert ok.status_code == 200 and "copy of its data" in ok.json()["title"]
        r = client.put("/api/workloads/kuma/update-policy", json={"updates": "off"})
        settled(client, r)
        assert client.get("/api/workloads/kuma/updates").json()["policy"] == "off"


# --- settings and commands ---------------------------------------------------------------


def adapter_with_settings():
    from opstend.workloads.catalog import Adapter

    return Adapter.model_validate(
        {
            "id": "notes",
            "name": "Notes",
            "version": "1",
            "description": "x",
            "services": [{"name": "db", "image": "postgres:17"}, {"name": "web", "image": "a/b:1"}],
            "settings": [
                {
                    "name": "signups",
                    "label": "Sign-ups",
                    "type": "boolean",
                    "default": False,
                    "env": "SIGNUPS",
                    "service": "web",
                },
                {"name": "title", "label": "Title", "env": "TITLE", "service": "web"},
                {
                    "name": "mode",
                    "label": "Mode",
                    "type": "select",
                    "options": ["a", "b"],
                    "default": "a",
                },
                {
                    "name": "db_password",
                    "label": "DB",
                    "type": "secret",
                    "generate": True,
                    "env": "POSTGRES_PASSWORD",
                    "service": "db",
                },
                {
                    "name": "mail_password",
                    "label": "Mail",
                    "type": "secret",
                    "env": "MAIL_PASSWORD",
                    "service": "web",
                },
                {
                    "name": "mail_url",
                    "label": "Mail URL",
                    "type": "secret",
                    "template": "smtp://{title}:{mail_password}@mail",
                    "env": "MAIL_URL",
                    "service": "web",
                },
            ],
            "files": [{"service": "web", "path": "/c.ini", "content": "title={title} {x}"}],
        }
    )


def test_only_what_a_person_set_can_be_changed():
    from opstend.workloads import configure

    adapter = adapter_with_settings()
    w = adapter.instantiate("notes", "N", {}, {"db_password": "s-db"})
    # What stays the same is not a change.
    assert configure.changed_settings(w, adapter, {"signups": True, "mode": "a"}, {}) == (
        {"signups": "true"},
        [],
    )
    for values, secrets in (
        ({}, {"db_password": "x"}),  # generated: the data was created with it
        ({}, {"mail_url": "x"}),  # composed
        ({"nope": 1}, {}),
        ({"mail_password": "in the clear"}, {}),
        ({"mode": "c"}, {}),
    ):
        with pytest.raises(ValueError):
            configure.changed_settings(w, adapter, values, secrets)
    plain, names = configure.changed_settings(w, adapter, {"title": "New"}, {"mail_password": "pw"})
    assert names == ["mail_password"]
    assert [s.name for s in configure.recomposed(adapter, {"title"})] == ["mail_url"]
    new = configure.reconfigured(
        w, adapter, plain, {"mail_password": "s-mail", "mail_url": "s-url"}
    )
    web = {e.name: e for e in new.services[1].env}
    assert web["TITLE"].value == "New" and web["MAIL_PASSWORD"].secret
    assert new.secrets["POSTGRES_PASSWORD"] == "s-db" and new.secrets["MAIL_URL"] == "s-url"
    assert new.files[0]["content"] == "title=New {x}" and w.settings.get("title") is None


def test_a_command_runs_beside_the_service_with_the_same_walls():
    from opstend.workloads.plan import one_off_args

    w = app(
        secrets={"DB_PASSWORD": "s1"},
        pins={"web": f"ghcr.io/acme/notes@{OLD}"},
        network={"egress": "none"},
    )
    w.services[1].env = [EnvVar(name="DB_PASSWORD", secret=True)]
    argv = one_off_args(w, w.services[1], ["/bin/tool", "re index", "--all"], "notes-action-1")
    text = " ".join(argv)
    assert argv[:3] == ["podman", "run", "--rm"]
    assert "--userns=container:notes-web" in argv and "--volumes-from" in argv
    assert argv[argv.index("--network") + 1] == "opstend-wl-notes"
    assert "--cap-drop=ALL" in argv and "--security-opt=no-new-privileges" in argv
    assert "--secret opstend-notes-db_password,type=env,target=DB_PASSWORD" in text
    assert argv[-3:] == [f"ghcr.io/acme/notes@{OLD}", "re index", "--all"]
    assert '--entrypoint=["/bin/tool"]' in argv
    for forbidden in ("--publish", "--detach", "--restart", "--userns=auto", "--privileged"):
        assert not any(a.startswith(forbidden) for a in argv), forbidden
    assert "--volume" not in argv


async def test_a_commands_output_hides_secrets_and_the_container_never_stays(monkeypatch):
    log, store, ops = setup(monkeypatch)
    from opstend.workloads.update_ops import UpdateOps as Ops

    doc = store.get("workload", "notes") | {"secrets": {"TOKEN": "s-token"}}
    store.put("workload", "notes", doc)
    ops.vault.reveal = lambda _id: "hunter2"
    runner = ops.side("linux:a")[0].runner
    original = runner.run

    async def run(argv, **kw):
        if argv[:3] == ["podman", "run", "--rm"] and "--userns=container:notes-web" in argv:
            runner.log.append("a: one-off")
            return Result(argv, 0, "token is hunter2\n", "")
        return await original(argv, **kw)

    runner.run = run
    out = await Ops.run_command(ops, "notes", ["tool"], "web")
    assert out == "token is [secret]"
    assert any("podman rm -f --ignore notes-action-" in x for x in log)


# --- exact images ---------------------------------------------------------------------------
# Regression: an update wrote `name:tag` and pulled whatever the tag pointed to then, not
# what the preview showed; an image named by its digest (every system service's) lost it.

MOVED = "sha256:" + "c" * 64


def test_a_new_version_keeps_its_digest():
    pinned = app()
    pinned.services[1].image = f"ghcr.io/acme/notes:2.1@{OLD}"
    new = updates.updated(pinned, {"web": f"ghcr.io/acme/notes:2.2@{D}"})
    assert new.services[1].image == f"ghcr.io/acme/notes:2.2@{D}" and "web" not in new.pins
    with pytest.raises(ValueError, match="not named by its digest"):
        updates.updated(pinned, {"web": "ghcr.io/acme/notes:2.2"})
    # Named by its tag alone: it keeps the tag, and exactly the approved image runs.
    plain = updates.updated(app(pins={"web": f"ghcr.io/acme/notes@{OLD}"}),
                            {"web": f"ghcr.io/acme/notes:2.2@{D}"})  # fmt: skip
    assert plain.services[1].image == "ghcr.io/acme/notes:2.2"
    assert plain.pins["web"] == f"ghcr.io/acme/notes@{D}"
    commands = [" ".join(c.argv) for c in podman_plan(plain, "10.0.0.1", [])]
    assert f"podman pull --quiet ghcr.io/acme/notes@{D}" in commands
    with pytest.raises(ValueError, match="not a digest"):
        updates.updated(app(), {"web": "ghcr.io/acme/notes:2.2@sha256:short"})


async def test_the_update_pulls_what_was_approved_and_refuses_a_tag_that_moved(monkeypatch):
    log, store, ops = setup(monkeypatch)
    ops.registry = Registry({}, digest=MOVED)
    before = store.get("workload", "notes")
    with pytest.raises(RuntimeError, match=r"preview is out of date: web 2\.2"):
        await ops.update("notes", {"web": f"{NEW}@{D}"})
    assert store.get("workload", "notes") == before and not store.list("backup")
    assert not any("podman" in x for x in log), "nothing was pulled or changed"

    ops.registry = Registry({}, digest=D)
    await ops.update("notes", {"web": f"{NEW}@{D}"})
    after = store.get("workload", "notes")
    assert after["services"][1]["image"] == NEW, "a workload named by tag keeps its tag"
    # Tried on the copy and switched with exactly the approved bytes.
    pulls = [x for x in log if "podman pull" in x and "notes" in x]
    assert pulls and all(x.endswith(f"ghcr.io/acme/notes@{D}") for x in pulls)


def test_the_preview_names_the_digest_and_a_tag_that_moved_makes_it_stale():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        offered = client.get("/api/workloads/kuma/updates").json()["items"][0]
        assert offered["candidate"].endswith("@sha256:" + "2" * 64)
        job = client.post(
            "/api/workloads/kuma/actions",
            json={"action": "update", "images": {offered["service"]: offered["candidate"]}},
        ).json()
        step = job["steps"][0]
        assert step["params"]["images"] == {offered["service"]: offered["candidate"]}
        assert "2 (sha256:222222222222)" in step["effect"]
        # The registry check finds the tag at another digest before anyone approved.
        doc = rt.store.get("app_update", "kuma")
        doc["items"][0]["candidate"] = offered["candidate"].split("@")[0] + "@" + MOVED
        rt.store.put("app_update", "kuma", doc)
        late = client.post(f"/api/jobs/{job['id']}/approve",
                           json={"fingerprint": job["fingerprint"]})  # fmt: skip
        assert late.status_code == 409 and "changed after the preview" in late.text
        assert client.get(f"/api/jobs/{job['id']}").json()["job"]["state"] == "cancelled"


def test_a_failed_check_is_named_with_what_it_said():
    from opstend.workloads.manager import checks_failed

    text = checks_failed(
        [
            {
                "name": "The API port accepts connections",
                "ok": False,
                "detail": "curl: (7) refused",
            },
            {"name": "The outbound proxy answers", "ok": False, "detail": ""},
        ]
    )
    assert text == (
        "Failed checks: The API port accepts connections: curl: (7) refused; "
        "The outbound proxy answers"
    )


# --- a review only tries (workloads.reviews) ------------------------------------------


async def test_a_review_tries_the_copy_and_changes_nothing(monkeypatch):
    log, store, ops = setup(monkeypatch)
    seen = []

    async def inspect(copy, runner):
        seen.append(copy.id)
        return ["probed"]

    before = store.get("workload", "notes")
    tried = await ops.update("notes", {"web": NEW}, only_try=True, inspect=inspect)
    assert tried["outcome"].ok and tried["no_trial"] == ""
    assert tried["outcome"].inspected == ["probed"]
    assert seen and seen[0] != "notes"
    # Only the exact digests of what runs are recorded, as before any update.
    after = store.get("workload", "notes")
    assert {**after, "pins": {}} == {**before, "pins": {}}
    assert not any("rm -f --time 10 --depend notes-web" in x for x in log)
    assert not store.list("backup")  # the copy's backup is gone again


async def test_a_review_that_fails_on_the_copy_reports_and_marks_nothing(monkeypatch):
    _log, store, ops = setup(monkeypatch, bad=NEW)
    tried = await ops.update("notes", {"web": NEW}, only_try=True)
    assert not tried["outcome"].ok
    assert not store.get("app_update", "notes")["failed"]
    assert store.get("workload", "notes")["state"] == "running"


async def test_something_in_the_place_of_the_check_file_is_named_as_such():
    """Seen in the lab: a folder where the check file goes made the check fail, and the
    sentence blamed the owners of the files."""
    from opstend.workloads import manager

    class Taken:
        async def run(self, argv, **kw):
            if "--rm" in argv:
                return Result(argv, 1, "taken /cache\n", "")
            return Result(argv, 0, "", "")

    with pytest.raises(RuntimeError) as failed:
        await manager.data_writable(app(), Taken())
    said = str(failed.value)
    assert "in the place of the check file .opstend-write-check" in said and "/cache" in said
    assert "belong to users" not in said


def test_the_write_check_tells_a_taken_name_from_unwritable_data(tmp_path):
    """The script itself, run by a shell: a folder in the place of the check file is
    "taken", a folder that cannot be written is just named."""
    import subprocess

    from opstend.workloads.manager import _WRITE_SCRIPT, WRITE_CHECK

    ok, taken = tmp_path / "ok", tmp_path / "taken"
    ok.mkdir()
    (taken / WRITE_CHECK).mkdir(parents=True)
    run = subprocess.run(["sh", "-c", _WRITE_SCRIPT, "sh", str(ok), str(taken)],  # noqa: S607
                         capture_output=True, text=True, check=False)  # fmt: skip
    assert run.returncode == 1 and run.stdout.strip() == f"taken {taken}"
    assert not (ok / WRITE_CHECK).exists(), "the check file is removed again"


@pytest.mark.parametrize("stopped", [False, True])
async def test_the_update_says_that_its_backup_stayed_on_the_same_machine(monkeypatch, stopped):
    """(#856) The second host is away: the update goes on and says where the backup is."""
    _log, store, ops = setup(monkeypatch)
    store.put("node", "node-b", {**store.get("node", "node-b"), "state": "down"})
    if stopped:
        stop_it(store, ops)
    result = await ops.update("notes", {"web": NEW})
    assert "because no other host can take it right now" in str(result[NOTE])


async def test_a_command_of_an_application_in_a_proxmox_container_runs_inside_it(monkeypatch):
    _log, _store, ops = setup(monkeypatch)
    from opstend.workloads import update_ops

    asked: list[tuple] = []

    class Containers:
        async def run_one_off(self, runner, name, argv, *, timeout, **given):
            asked.append((name, argv, given) if given else (name, argv))
            return Result(argv, 0, "done\n", "")

    monkeypatch.setattr(update_ops, "backend_for", lambda _w: Containers())
    assert await update_ops.UpdateOps.run_command(ops, "notes", ["tool"], "web") == "done"
    assert asked == [("notes-web", ["tool"])]
    asked.clear()
    answer = await update_ops.UpdateOps.exchange(
        ops, "notes", ["tool"], "web", b"{}", {"OPSTEND_PREVIEW": "1"}, 5
    )
    assert answer == (0, "done\n")
    given = {"stdin": b"{}", "mode": "panel", "env": {"OPSTEND_PREVIEW": "1"}}
    assert asked == [("notes-web", ["tool"], given)]


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("invalid request: env, mode", "not available yet"),
        ("notes-web is not running", "is not running right now"),
        ("the disk is full", "the disk is full"),
    ],
)
async def test_a_panel_in_a_proxmox_container_says_why_it_cannot_answer(
    monkeypatch, said, expected
):
    _log, _store, ops = setup(monkeypatch)
    from opstend.workloads import update_ops
    from opstend.workloads.backends.proxmox_lxc import LxcError

    class Containers:
        async def run_one_off(self, runner, name, argv, **_given):
            raise LxcError(said)

    monkeypatch.setattr(update_ops, "backend_for", lambda _w: Containers())
    with pytest.raises(RuntimeError, match=expected):
        await update_ops.UpdateOps.exchange(ops, "notes", ["tool"], "web", b"{}", {}, 5)
