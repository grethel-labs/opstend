"""The steps of a review without a model (docs/design-autonomous-updates.md, "The review")."""

import pytest

from opstend.builder.trial import Outcome
from opstend.core.models import Finding as Seen
from opstend.workloads.models import UpdateOptions, UpdatePolicy, Workload
from opstend.workloads.reviews import steps
from opstend.workloads.reviews.model import new_review
from opstend.workloads.reviews.probes import ProbeRun
from opstend.workloads.upstream import AppNotes, Offered, Release

NEW = "ghcr.io/acme/notes:2.3.0@sha256:" + "b" * 64


def app():
    return Workload.model_validate(
        {
            "id": "notes",
            "name": "Notes",
            "services": [{"name": "web", "image": "ghcr.io/acme/notes:2.2.3",
                          "ports": [{"container": 8080}]}],
            "tests": [{"service": "web", "port": 8080, "path": "/health"}],
        }
    )  # fmt: skip


def notes(body):
    return AppNotes(
        id="notes",
        offered=[
            Offered(service="web", candidate=NEW,
                    releases=[Release(tag="v2.3.0", url="https://x", body=body)])
        ],
    )  # fmt: skip


def finding(fid, severity="high", kev=False):
    return Seen(id=f"workload/notes:{fid}", target="workload/notes", kind="vulnerability",
                severity=severity, title=fid, kev=kev)  # fmt: skip


class Tools(steps.Tools):
    current = None  # a plain attribute here: what a draft would adapt

    def __init__(self, **over):
        self.tried, self.ran = [], []
        self.outcome = over.pop("outcome", Outcome(ok=True))
        self.no_trial = over.pop("no_trial", "")
        self.copy_ok = over.pop("copy_ok", True)
        self.wider = over.pop("wider", [])
        self.new = over.pop("new", [])
        self.now = over.pop("now", [])
        self.notes = over.pop("notes", None)
        self.moved_images = over.pop("moved", [])
        self.from_source = over.pop("rebuilt", False)
        self.ran_from_source = over.pop("ran_from_source", {})
        self.current = over.pop("current", None)

    async def adapt(self, adapter, key):
        raise AssertionError("nothing to adapt here")

    async def try_copy(self, specs):
        self.tried.append(specs)
        runs = [ProbeRun(s, self.copy_ok, "" if self.copy_ok else "Answered 500", (200,))
                for s in specs]  # fmt: skip
        basis = "b" * 64 if self.ran_from_source else ""
        return steps.TrialResult(self.outcome, self.no_trial, runs, self.ran_from_source, basis)

    async def probe_running(self, specs):
        self.ran.append(specs)
        return [ProbeRun(s, True, "", (200,)) for s in specs]

    def widens(self):
        return self.wider

    async def scan_new(self):
        return self.new

    def findings_now(self):
        return self.now

    async def moved(self):
        return self.moved_images

    def rebuilt(self):
        return self.from_source


def review(kind="minor"):
    return new_review("notes", kind, "2.2.3", "2.3.0", {"web": NEW})


async def run_all(tools, kind="minor", options=None):
    r = review(kind)
    ctx = steps.Context(review=r, workload=app(), options=options or UpdateOptions(), tools=tools)
    await steps.run_from(ctx, 1)
    return r


def kinds(r):
    return [x.kind for x in r.reasons]


async def test_found_names_the_exact_images():
    r = await run_all(Tools())
    found = r.at("found")
    assert found.state == "ok" and any(NEW in f.text for f in found.findings)


async def test_a_clean_update_passes_with_its_probes():
    tools = Tools()
    r = await run_all(tools)
    assert r.state == "passed", r.reasons
    assert [s.state for s in r.steps] == ["ok", "ok", "ok", "ok", "skipped", "ok"]
    assert tools.ran == tools.tried and tools.tried[0]
    assert all(p.ok_running and p.ok_copy for p in r.probes)


async def test_without_a_model_the_report_says_nothing_was_read_by_a_model():
    r = await run_all(Tools(notes=notes("Fixed a typo")))
    assert r.model is None
    assert any("no model" in f.text.lower() for f in r.at("notes").findings)


async def test_marks_of_a_newer_version_wait_without_a_model():
    r = await run_all(Tools(notes=notes("Breaking: the API moved\nMigrate the database by hand")))
    assert r.state == "waits" and kinds(r) == ["manual_step", "manual_step"]
    assert r.at("notes").state == "attention"
    assert not any(x.marked for x in r.reasons)  # the switch is for fixes only


FIXES = pytest.mark.parametrize("kind", ["patch", "rebuild"])


@FIXES
async def test_a_marked_fix_waits_and_the_report_says_by_which_choice(kind):
    r = await run_all(Tools(notes=notes("Breaking: the API moved")), kind=kind)
    assert r.state == "waits" and kinds(r) == ["manual_step"]
    assert r.at("notes").state == "attention" and not r.despite_marks
    said = " ".join(f.text for f in r.at("notes").findings)
    assert "the rule lets marked fixes wait" in said
    assert [x.marked for x in r.reasons] == [True]  # the switch would lift it


@FIXES
async def test_with_the_switch_marks_of_a_fix_only_draw_attention(kind):
    r = await run_all(Tools(notes=notes("Breaking: the API moved")), kind=kind,
                      options=UpdateOptions(marked_fixes=True))  # fmt: skip
    assert r.state == "passed" and r.at("notes").state == "attention"
    assert r.despite_marks  # its takeover needs the switch to stay on
    texts = [f.text for f in r.at("notes").findings]
    assert "Breaking: the API moved" in texts
    assert "the rule takes marked fixes over" in " ".join(texts)


@FIXES
async def test_a_fix_without_marks_rests_on_no_choice(kind):
    for options in (UpdateOptions(), UpdateOptions(marked_fixes=True)):
        r = await run_all(Tools(notes=notes("Fixed a typo")), kind=kind, options=options)
        assert r.state == "passed" and not r.despite_marks
        assert "marked fixes" not in " ".join(f.text for f in r.at("notes").findings)


async def test_the_switch_for_fixes_changes_nothing_for_newer_versions():
    r = await run_all(Tools(notes=notes("Breaking: the API moved")),
                      options=UpdateOptions(marked_fixes=True))  # fmt: skip
    assert r.state == "waits" and kinds(r) == ["manual_step"] and not r.despite_marks


async def test_a_failed_trial_fails_the_review_and_skips_the_rest():
    tools = Tools(outcome=Outcome(ok=False, error="1 check failed"))
    r = await run_all(tools)
    assert r.state == "failed" and kinds(r) == ["failed_trial"]
    assert r.at("function").state == "failed"
    assert r.at("security").state == "skipped" and r.at("adapter").state == "skipped"


async def test_a_probe_that_fails_only_on_the_copy_fails_the_review():
    r = await run_all(Tools(copy_ok=False))
    assert r.state == "failed" and kinds(r) == ["failed_probe"]


async def test_no_trial_possible_waits():
    r = await run_all(Tools(outcome=Outcome(ok=True), no_trial="A copy needs 36 GB"))
    assert r.state == "waits" and kinds(r) == ["no_trial"]


async def test_wider_rights_are_listed_and_wait():
    r = await run_all(Tools(wider=["May reach the internet"]), kind="adapter")
    assert r.state == "waits" and kinds(r) == ["wider_rights"]
    assert any("internet" in f.text for f in r.at("security").findings)


async def test_wider_rights_with_the_switch_pass_and_still_name_the_growth():
    r = await run_all(Tools(wider=["May reach the internet"]), kind="adapter",
                      options=UpdateOptions(wider_rights=True))  # fmt: skip
    assert r.state == "passed"
    assert any("internet" in f.text for f in r.at("security").findings)


async def test_only_new_serious_findings_wait():
    tools = Tools(now=[finding("CVE-1")], new=[finding("CVE-1"), finding("CVE-2", "medium")])
    assert (await run_all(tools)).state == "passed"
    tools = Tools(now=[], new=[finding("CVE-3", "high")])
    r = await run_all(tools)
    assert r.state == "waits" and kinds(r) == ["finding"] and "CVE-3" in r.reasons[0].text


async def test_a_scan_that_could_not_run_is_said_not_concluded():
    class NoScan(Tools):
        async def scan_new(self):
            return None

    r = await run_all(NoScan())
    assert r.state == "passed"
    assert r.at("security").state == "attention"


async def test_a_major_version_waits_without_its_switch():
    assert kinds(await run_all(Tools(), kind="major")) == ["major"]
    assert (
        await run_all(Tools(), kind="major", options=UpdateOptions(majors=True))
    ).state == "passed"


async def test_a_tag_that_moved_fails_the_found_step():
    r = await run_all(Tools(moved=["web 2.3.0"]))
    assert r.state == "failed" and kinds(r) == ["moved"]


async def test_a_step_run_again_does_not_repeat_its_reasons():
    tools = Tools(wider=["May reach the internet"])
    r = review("adapter")
    ctx = steps.Context(review=r, workload=app(), options=UpdateOptions(), tools=tools)
    await steps.run_from(ctx, 1)
    await steps.run_from(ctx, 4)  # after a change of leader, from the security step
    assert kinds(r) == ["wider_rights"]


async def test_images_built_again_for_the_takeover_wait_for_a_person():
    # The takeover would build them from source again: their bytes may differ from the
    # ones tried, so the rule cannot take over exactly what it reviewed.
    r = await run_all(Tools(rebuilt=True), kind="adapter",
                      options=UpdateOptions(wider_rights=True, majors=True))  # fmt: skip
    assert r.state == "waits" and kinds(r) == ["rebuilt"]
    assert r.at("security").state == "attention"


TRIED = {"web": "sha256:" + "d" * 64}


async def _from_source(updates, **tools):
    r = review("adapter")
    ctx = steps.Context(
        review=r, workload=app().model_copy(update={"updates": UpdatePolicy(updates)}),
        options=UpdateOptions(wider_rights=True, majors=True),
        tools=Tools(rebuilt=True, **tools),
    )  # fmt: skip
    await steps.run_from(ctx, 1)
    return r


async def test_under_autonomous_the_images_the_trial_ran_need_no_person():
    r = await _from_source("autonomous", ran_from_source=TRIED)
    assert r.state == "passed", r.reasons
    assert r.tried == TRIED and r.basis == "b" * 64


@pytest.mark.parametrize("updates", ["automatic", "ask", "off"])
async def test_every_other_rule_leaves_images_built_from_source_to_a_person(updates):
    r = await _from_source(updates, ran_from_source=TRIED)
    assert r.state == "waits" and "rebuilt" in kinds(r)


async def test_a_trial_that_failed_binds_the_takeover_to_nothing():
    r = await _from_source("autonomous", ran_from_source=TRIED, outcome=Outcome(ok=False))
    assert not r.tried and not r.basis and r.state != "passed"


# --- notes that were not read in full (#618) ------------------------------------------------


def unread(**more):
    release = Release(
        tag="v2.3.0", url="https://x", body="Fixed a typo", cut=more.pop("cut", False)
    )
    return AppNotes(
        id="notes",
        offered=[Offered(service="web", candidate=NEW, releases=[release], **more)],
    )


@pytest.mark.parametrize("kind", ["patch", "minor"])
@pytest.mark.parametrize(
    ("more", "said"),
    [({"cut": True}, "v2.3.0"), ({"more": 3}, "3 releases"), ({"gap": True}, "older releases")],
)
async def test_notes_not_read_in_full_wait_and_name_what_is_missing(kind, more, said):
    for options in (UpdateOptions(), UpdateOptions(marked_fixes=True)):
        r = await run_all(Tools(notes=unread(**more)), kind=kind, options=options)
        assert r.state == "waits" and kinds(r) == ["other"]
        assert said in r.reasons[0].text and "web" in r.reasons[0].text
        assert r.at("notes").state == "attention"


async def test_without_any_notes_the_report_says_so_and_does_not_wait():
    for found in (None, AppNotes(id="notes"), notes("")):
        r = await run_all(Tools(notes=found))
        assert r.state == "passed" and r.at("notes").state == "ok"
        assert any("No release notes were found for web" in f.text for f in r.at("notes").findings)
    r = await run_all(Tools(notes=notes("Fixed a typo")))
    assert not any("No release notes" in f.text for f in r.at("notes").findings)
