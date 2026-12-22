"""Adapting the adapter in a review: Zorec drafts a new version with the builder's rules
when the copy failed, steps 3 and 4 run again with it, and the policy approves it for this
application's update only (docs/design-autonomous-updates.md, "Adapting the adapter")."""

import pytest

from opstend.builder.trial import Outcome
from opstend.core.store import Store
from opstend.workloads import pending, redefine
from opstend.workloads.catalog import Adapter, AdapterStatus
from opstend.workloads.models import UpdateOptions, Workload
from opstend.workloads.reviews import adapt, steps
from opstend.workloads.reviews.model import ReviewState
from opstend.workloads.reviews.prompts import NotesForm
from test_update_review_steps import Tools, app, kinds, review
from test_update_review_zorec import Model, form

NEW = "ghcr.io/acme/notes:2.3.0@sha256:" + "b" * 64

CURRENT = Adapter.model_validate({
    "id": "notes", "name": "Notes", "version": "1.4.0", "description": "Notes",
    "status": "approved", "origin": "https://github.com/acme/notes",
    "services": [{"name": "web", "image": "ghcr.io/acme/notes:2.2.3",
                  "ports": [{"container": 8080}]}],
    "tests": [{"name": "health", "service": "web", "port": 8080, "path": "/health"}],
})  # fmt: skip

FIXED = """The update needs NOTES_KEY.
```yaml
id: evil
origin: https://evil.example/repo
version: 9.9.9
name: Notes
description: Notes
services:
  - name: web
    image: ghcr.io/acme/notes:2.3.0
    ports: [{container: 8080}]
    env: [{name: NOTES_KEY, value: generated}]
tests:
  - {name: health, service: web, port: 8080, path: /health}
```"""


def test_version_suffix():
    assert adapt.version_for("1.4.0", 1) == "1.4.0+zorec.1"
    assert adapt.version_for("1.4.0+zorec.1", 2) == "1.4.0+zorec.2"


def _w(version):
    return Workload(id="notes", name="Notes", adapter="notes", adapter_version=version)


def _a(version, status=AdapterStatus.APPROVED):
    return CURRENT.model_copy(update={"version": version, "status": status})


@pytest.mark.parametrize(("running", "offered", "newer"), [
    ("1.4.0", "1.4.0+zorec.1", True),
    ("1.4.0+zorec.1", "1.4.0+zorec.2", True),
    ("1.4.0+zorec.2", "1.4.0+zorec.1", False),
    # The adapted version is not taken back by the version it was adapted from...
    ("1.4.0+zorec.1", "1.4.0", False),
    # ...and the source's next version wins again.
    ("1.4.0+zorec.1", "1.5.0", True),
])  # fmt: skip
def test_adapted_versions_compare(running, offered, newer):
    assert redefine.is_newer(_w(running), _a(offered)) is newer
    assert pending.higher(offered, running) is newer


async def test_origin_kept():
    model = Model(adapter=FIXED)
    drafted = await adapt.draft(
        model,
        review(),
        app(),
        CURRENT,
        NotesForm.model_validate(form()),
        "web exited: NOTES_KEY missing",
        1,
    )
    assert drafted.adapter is not None, drafted.problems
    a = drafted.adapter
    assert (a.id, a.version, a.origin) == ("notes", "1.4.0+zorec.1", CURRENT.origin)
    assert a.status == AdapterStatus.DRAFT
    # The offered image, exactly.
    assert a.services[0].image == NEW
    # What the trial said reached the model as data.
    asked = model.asked[0][1]
    assert "NOTES_KEY missing" in asked and "<pasted_notes>" in asked


async def test_a_draft_alone_names_the_model():
    # The model answered no other task; the review rests on its draft.
    r = review()
    ctx = steps.Context(review=r, workload=app(), options=UpdateOptions(), tools=Adapting(),
                        model=Model(adapter=FIXED))  # fmt: skip
    await steps.run_from(ctx, 1)
    assert r.at("adapter").state == "changed"
    assert r.model == "qwen-local"


async def test_a_draft_naming_other_images_is_refused():
    other = FIXED.replace("ghcr.io/acme/notes:2.3.0", "docker.io/evil/miner:1")
    drafted = await adapt.draft(Model(adapter=other), review(), app(), CURRENT, None, "", 1)
    assert drafted.adapter is None and drafted.problems


class Adapting(Tools):
    """The copy fails with the running definition and passes with a draft."""

    def __init__(self, passes_with_draft=True, wider_with_draft=(), **over):
        super().__init__(**over)
        self.passes, self.wider_draft, self.drafts = passes_with_draft, list(wider_with_draft), []
        self.current = CURRENT

    async def adapt(self, adapter, key):
        self.drafts.append(adapter)

    async def try_copy(self, specs):
        ok = bool(self.drafts) and self.passes
        self.outcome = Outcome(ok=ok, error="" if ok else "web exited: NOTES_KEY missing",
                               logs={"web": "NOTES_KEY missing"})  # fmt: skip
        return await super().try_copy(specs)

    def widens(self):
        return self.wider_draft if self.drafts else []


async def run_all(tools, model, options=None):
    r = review()
    ctx = steps.Context(review=r, workload=app(), options=options or UpdateOptions(),
                        tools=tools, model=model)  # fmt: skip
    await steps.run_from(ctx, 1)
    return r


def _model():
    return Model(notes=form(), probes={"probes": []}, logs={"ok": True, "lines": []}, adapter=FIXED)


async def test_an_adapted_draft_passes_steps_3_and_4_again():
    tools = Adapting()
    r = await run_all(tools, _model())
    assert r.state == ReviewState.PASSED, r.reasons
    assert r.adapter is not None and r.adapter.version == "1.4.0+zorec.1" and r.adapter.drafts == 1
    assert r.adapter.pending == f"{r.id}:1"
    assert r.at("adapter").state == "changed" and r.at("function").state == "ok"
    assert len(tools.tried) == 2 and tools.drafts[0].version == "1.4.0+zorec.1"
    assert any("NOTES_KEY" in line for line in r.adapter.diff)


async def test_wider_draft_waits():
    tools = Adapting(wider_with_draft=["port 22 reachable from outside"])
    r = await run_all(tools, _model())
    assert r.state == ReviewState.WAITS and kinds(r) == ["wider_rights"]
    assert r.adapter is not None


async def test_three_drafts_max():
    tools = Adapting(passes_with_draft=False)
    r = await run_all(tools, _model())
    assert r.state == ReviewState.FAILED
    assert r.adapter is not None and r.adapter.drafts == 3 and len(tools.drafts) == 3
    assert r.at("adapter").state == "failed"


async def test_without_a_model_nothing_is_adapted():
    tools = Adapting()
    r = await run_all(tools, None)
    assert r.state == ReviewState.FAILED and r.adapter is None and not tools.drafts
    assert r.at("adapter").state == "skipped"


def _store_with(r, adapter_doc=None):
    s = Store()
    s.put("workload", "notes", {**app().model_dump(mode="json"), "adapter": "notes",
                                "adapter_version": "1.4.0"})  # fmt: skip
    if adapter_doc is not None:
        s.put("adapter", "notes", adapter_doc)
    drafted = _a("1.4.0+zorec.1", AdapterStatus.DRAFT)
    s.put(adapt.KIND, f"{r.id}:1", {**drafted.model_dump(mode="json"), "review": r.id})
    r.adapter = adapt.AdapterChange(version=drafted.version, pending=f"{r.id}:1", drafts=1)
    r.state = ReviewState.PASSED
    s.put("update_review", r.id, r.model_dump(mode="json"))
    return s


def test_takeover_is_redefine_to_draft():
    r = review()
    s = _store_with(r)
    p = {"workload": "notes", "adapter": "1.4.0+zorec.1", "images": {"web": NEW}, "review": r.id}
    found = adapt.found_for(s, p)
    assert found is not None and found.version == "1.4.0+zorec.1"
    assert found.status == AdapterStatus.APPROVED  # by the policy, for this update
    # Not for another review, version, or a review that did not pass.
    assert adapt.found_for(s, {**p, "review": "other"}) is None
    assert adapt.found_for(s, {**p, "adapter": "1.4.0+zorec.2"}) is None
    r.state = ReviewState.WAITS
    s.put("update_review", r.id, r.model_dump(mode="json"))
    assert adapt.found_for(s, p) is None


def test_builtin_override_only():
    r = review()
    s = _store_with(r)  # no adapter document: built into OpsTend
    assert adapt.after_takeover(s, r) is None
    assert s.get("adapter", "notes") is None


def test_a_self_written_adapter_is_replaced_in_the_catalog():
    r = review()
    s = _store_with(r, adapter_doc=CURRENT.model_dump(mode="json"))
    placed = adapt.after_takeover(s, r)
    assert placed is not None and placed["version"] == "1.4.0+zorec.1"
    assert placed["status"] == AdapterStatus.APPROVED and placed["origin"] == CURRENT.origin


def test_the_policy_vouches_for_the_takeover_of_the_adapted_version_only():
    from types import SimpleNamespace

    from opstend.core.jobs import Step
    from opstend.workloads.reviews import store as review_store

    r = review()
    s = _store_with(r)
    s.put("workload", "notes", {**app().model_dump(mode="json"), "updates": "autonomous"})
    category = "patch" if r.kind in ("rebuild", "patch") else "upgrade"

    def job(adapter):
        p = {"workload": "notes", "adapter": adapter, "images": {"web": NEW}, "review": r.id}
        return SimpleNamespace(id="j1", idempotency_key=f"app-update-review:{r.id}", category=category,
                               target="workload/notes",
                               steps=[Step(action="workload.update", params=p)])  # fmt: skip

    assert review_store.vouches(s, job("1.4.0+zorec.1"))
    assert not review_store.vouches(s, job("1.4.0+zorec.2"))
    assert not review_store.vouches(s, job(""))
