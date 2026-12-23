"""The setting for security updates: install at once, known exploited at once (default),
or all in the window; with an optional threshold (severity, EPSS)."""

import json
from datetime import UTC, datetime, time, timedelta

import pytest

from opstend import i18n, notify
from opstend.cluster import wire
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, Job, JobState, Step
from opstend.core.models import Finding, FindingKind, Host, Node, NodeState, Severity, Update
from opstend.core.policy import (
    SECURITY_UPDATES,
    Autonomy,
    Category,
    Governor,
    Policy,
    SecurityTiming,
    SecurityUpdates,
    Verdict,
)
from opstend.core.store import Store
from opstend.core.windows import DAYS, Window
from opstend.selfmanage import security_timing
from opstend.selfmanage.reconciler import Observations, Reconciler
from opstend.selfmanage.security_timing import Rule
from opstend.state import Fleet
from opstend.updates import host_mode, host_security
from opstend.updates import host_way_back as wb
from settings_jobs import settled
from wired import followed

# The steps of a host update with a way back (updates.host_way_back).
WAY_BACK_STEPS = ("host.update_snapshot", "host.update_check", "host.update_keep",
                  "host.update_vote", "host.update_vote_back", "host.update_apps_stop",
                  "host.update_apps_start")  # fmt: skip
# A Tuesday: the window (Mondays 02:00 UTC) is closed.
TUESDAY = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
HOST = "linux:web"


def flaw(cve="CVE-2026-1000", severity=Severity.CRITICAL, kev=False, epss=None, fixed="2"):
    return Finding(
        id=f"{HOST}:{cve}",
        target=HOST,
        kind=FindingKind.VULNERABILITY,
        severity=severity,
        title=f"{cve} in openssl",
        cve=cve,
        package="openssl",
        fixed=fixed,
        kev=kev,
        epss=epss,
    )


def setup(setting=None, patch=Autonomy.AUTO, **policy):
    reg = ActionRegistry()
    for name in ("host.patch", "host.reboot", "workload.update", *WAY_BACK_STEPS):

        async def ok(params, ctx):
            return {}

        reg.register(FunctionAction(name, "x", describe=lambda p, n=name: n, execute=ok))
    store = Store()

    async def write(change):
        # As in a cluster: what the followers receive must be what the leader keeps.
        store.apply(followed(change))

    engine = Engine(store, AuditLog(), reg, writer=write)
    rules = Policy(
        autonomy={**Policy().autonomy, Category.PATCH: patch},
        window=Window(days=["mon"], start=time(2, 0), duration_minutes=60, timezone="UTC"),
        security_updates=setting or SecurityUpdates(),
        **policy,
    )
    return Reconciler(Governor(rules), engine), engine


def pending(*findings, mode="security"):
    update = Update(
        id=f"{HOST}:openssl", target=HOST, kind="package", current="1", available="2", security=True
    )
    return Observations(
        findings=list(findings), updates=[update], update_modes={HOST: mode}, names={HOST: "web"}
    )


async def patch_job(rec, engine, obs, now=TUESDAY):
    incidents = await rec.act(rec.propose(obs, now), now)
    [job] = [j for j in engine.list() if j.idempotency_key == f"patch:{HOST}"]
    [incident] = [i for i in incidents if i.id == f"patch:{HOST}"]
    return job, incident


def runs_now(job):
    return (
        job.state == JobState.SCHEDULED and job.approved_by == "policy" and job.not_before is None
    )


def waits_for_window(job):
    return job.state == JobState.SCHEDULED and job.not_before == datetime(
        2026, 12, 7, 2, 0, tzinfo=UTC
    )


# -- each mode ---------------------------------------------------------------------------


async def test_default_known_exploited_at_once_the_rest_in_the_window():
    rec, engine = setup()
    job, incident = await patch_job(rec, engine, pending(flaw()))
    assert waits_for_window(job) and not job.urgent
    assert "Waits for the window on Mon 02:00 (your setting: known exploited at once, the rest " \
        "in the window)" in job.reason  # fmt: skip
    assert "Waits for the window on Mon 02:00" in incident.detail

    rec, engine = setup()
    job, incident = await patch_job(rec, engine, pending(flaw(kev=True)))
    assert runs_now(job) and job.urgent
    assert "Runs now: fixes CVE-2026-1000 (known exploited)" in job.reason
    assert incident.state == "handling" and "Runs now" in incident.detail


async def test_install_at_once_runs_every_security_update_when_found():
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.AT_ONCE))
    job, _ = await patch_job(rec, engine, pending(flaw(severity=Severity.LOW)))
    assert runs_now(job) and job.urgent
    assert "Runs now: your setting installs every security update at once" in job.reason
    # Also without any finding: a security update is one.
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.AT_ONCE))
    job, _ = await patch_job(rec, engine, pending())
    assert runs_now(job)


async def test_all_in_the_window_keeps_even_known_exploited_fixes_and_says_the_risk():
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.IN_WINDOW))
    job, incident = await patch_job(rec, engine, pending(flaw(kev=True)))
    assert waits_for_window(job) and not job.urgent
    assert (
        "Fixes CVE-2026-1000, which is known to be exploited, and still waits for the window "
        "on Mon 02:00 (your setting: all in the window). Until then the flaw stays open"
    ) in job.reason
    assert "Until then the flaw stays open" in incident.detail
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.IN_WINDOW))
    job, _ = await patch_job(rec, engine, pending(flaw()))
    assert "Waits for the window on Mon 02:00 (your setting: all in the window)" in job.reason


async def test_withdrawing_an_exposed_exploited_application_does_not_depend_on_it():
    rec, _ = setup(SecurityUpdates(timing=SecurityTiming.IN_WINDOW))
    exposed = Finding(id="w", target="workload/notes", kind=FindingKind.VULNERABILITY,
                      severity=Severity.CRITICAL, title="t", cve="CVE-1", kev=True, exposed=True)  # fmt: skip
    obs = Observations(findings=[exposed], public_entries={"notes": ["pub-1"]})
    [p] = rec.propose(obs, TUESDAY)
    assert p.category == Category.QUARANTINE and p.urgent


async def test_inside_the_window_everything_runs_whatever_the_setting():
    monday = datetime(2026, 11, 30, 2, 30, tzinfo=UTC)
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.IN_WINDOW))
    job, _ = await patch_job(rec, engine, pending(flaw(kev=True)), monday)
    assert runs_now(job)


async def test_machines_that_install_all_updates_follow_the_setting_too():
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.AT_ONCE))
    job, _ = await patch_job(rec, engine, pending(mode="all"))
    assert runs_now(job) and job.steps[0].params["security_only"] is False
    rec, engine = setup()
    job, _ = await patch_job(rec, engine, pending(flaw(kev=True), mode="all"))
    assert runs_now(job)


# -- the threshold ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setting", "found", "rule"),
    [
        ({"min_severity": "critical"}, flaw(), "Runs now: fixes a critical flaw, CVE-2026-1000 "
         "(your setting)"),
        ({"min_severity": "critical"}, flaw(severity=Severity.HIGH), None),
        ({"min_severity": "high"}, flaw(severity=Severity.HIGH), "Runs now: fixes a "
         "high-severity flaw, CVE-2026-1000 (your setting)"),
        ({"min_severity": "high"}, flaw(severity=Severity.MEDIUM), None),
        ({"min_epss": 0.1}, flaw(severity=Severity.LOW, epss=0.3), "Runs now: fixes "
         "CVE-2026-1000, which is likely to be exploited soon: EPSS 30.0% (your setting)"),
        ({"min_epss": 0.1}, flaw(severity=Severity.LOW, epss=0.05), None),
        # Without a released fix, an update does not close it.
        ({"min_severity": "high"}, flaw(fixed=None), None),
        # Off by default.
        ({}, flaw(epss=0.9), None),
    ],
)  # fmt: skip
async def test_the_threshold_also_counts_as_at_once(setting, found, rule):
    rec, engine = setup(SecurityUpdates(**setting))
    job, _ = await patch_job(rec, engine, pending(found))
    if rule:
        assert runs_now(job) and rule in job.reason
    else:
        assert waits_for_window(job)


def test_the_threshold_only_matters_for_the_default_mode():
    critical = [flaw()]
    waits = security_timing.judge(
        SecurityUpdates(timing=SecurityTiming.IN_WINDOW, min_severity="high"), critical
    )
    assert (waits.urgent, waits.rule) == (False, Rule.ALL_IN_WINDOW)
    at_once = security_timing.judge(SecurityUpdates(timing=SecurityTiming.AT_ONCE), critical)
    assert (at_once.urgent, at_once.rule) == (True, Rule.ALL_AT_ONCE)


def test_the_setting_is_checked():
    with pytest.raises(ValueError):
        SecurityUpdates(min_epss=1.5)
    with pytest.raises(ValueError):
        SecurityUpdates(min_severity="low")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        SecurityUpdates(timing="soon")  # type: ignore[arg-type]


# -- what stays: autonomy, kill switch, budgets ------------------------------------------


async def test_propose_still_waits_for_a_person_and_says_it_is_urgent_and_why():
    rec, engine = setup(patch=Autonomy.PROPOSE)
    job, incident = await patch_job(rec, engine, pending(flaw(kev=True)))
    assert job.state == JobState.AWAITING_APPROVAL and job.urgent
    assert "Urgent: fixes CVE-2026-1000, which is known to be exploited" in job.reason
    assert "Policy: needs approval." in incident.detail
    [item] = notify.waiting([], engine.list(), "en")
    assert item.urgent and "Urgent: fixes CVE-2026-1000" in item.detail
    [message] = notify.messages([item], notify.Channel(kind="ntfy"))
    assert message["urgent"] and "known to be exploited" in message["message"]


async def test_the_kill_switch_holds_even_install_at_once():
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.AT_ONCE), kill_switch=True)
    job, incident = await patch_job(rec, engine, pending(flaw(kev=True)))
    assert job.state == JobState.AWAITING_APPROVAL and job.approved_by is None
    assert "The kill switch is on." in incident.detail


async def test_a_used_up_budget_stops_it():
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.AT_ONCE))
    for minutes in (50, 35, 20):
        rec.governor.spend(Category.PATCH, HOST, TUESDAY - timedelta(minutes=minutes))
    incidents = await rec.act(rec.propose(pending(flaw()), TUESDAY), TUESDAY)
    assert engine.list() == []
    [incident] = incidents
    assert incident.state == "needs_operator" and "Retry budget used up" in incident.detail
    assert "Urgent: your setting installs every security update at once" in incident.detail


async def test_a_decision_that_waits_for_a_person_neither_runs_nor_spends_the_budget():
    """Seen in the lab: patching was set back to automatic while an urgent update waited
    for approval. The rules judged it "runs now" every round, spent the budget each time
    without starting anything, and called the decision "Runs now". Then the budget was
    used up and the update stayed blocked for an hour after the person rejected it."""
    rec, engine = setup(patch=Autonomy.PROPOSE)
    job, _ = await patch_job(rec, engine, pending(flaw(kev=True)))
    rec.governor.policy.autonomy[Category.PATCH] = Autonomy.AUTO
    for minute in range(0, 60, 20):
        again, incident = await patch_job(
            rec, engine, pending(flaw(kev=True)), TUESDAY + timedelta(minutes=minute)
        )
        assert again.id == job.id and again.state == JobState.AWAITING_APPROVAL
        assert "Urgent: fixes CVE-2026-1000" in again.reason and "Runs now" not in again.reason
        assert incident.state == "waiting"
    assert (
        rec.governor.decide(Category.PATCH, HOST, urgent=True, now=TUESDAY).verdict == Verdict.RUN
    )
    await engine.reject(job.id, "admin")
    later = TUESDAY + timedelta(hours=1)
    await rec.act(rec.propose(pending(flaw(kev=True)), later), later)
    [fresh] = engine.list(open_only=True)
    assert fresh.id != job.id and runs_now(fresh)


async def test_a_job_that_is_due_already_is_not_charged_again_each_round():
    rec, engine = setup()
    job, _ = await patch_job(rec, engine, pending(flaw(kev=True)))
    assert runs_now(job)
    for minute in (1, 2, 3):  # it has not started yet: another automatic job runs first
        again, incident = await patch_job(
            rec, engine, pending(flaw(kev=True)), TUESDAY + timedelta(minutes=minute)
        )
        assert again.id == job.id and incident.state == "handling"
    assert len(rec.governor._history[f"{Category.PATCH}:{HOST}"]) == 1


# -- a waiting job follows a changed setting -----------------------------------------------


async def test_a_job_that_waits_follows_a_changed_setting():
    rec, engine = setup()
    job, _ = await patch_job(rec, engine, pending(flaw()))
    assert waits_for_window(job)
    rec.governor.policy.security_updates = SecurityUpdates(timing=SecurityTiming.AT_ONCE)
    again, _ = await patch_job(rec, engine, pending(flaw()))
    assert again.id == job.id and runs_now(again) and again.urgent
    assert "Runs now: your setting installs every security update at once" in again.reason


async def test_a_flaw_that_becomes_known_exploited_moves_a_waiting_job_forward():
    rec, engine = setup()
    job, _ = await patch_job(rec, engine, pending(flaw()))
    again, _ = await patch_job(rec, engine, pending(flaw(kev=True)))
    assert again.id == job.id and runs_now(again)


async def test_a_job_a_person_approved_keeps_its_time():
    rec, engine = setup(patch=Autonomy.PROPOSE)
    job, _ = await patch_job(rec, engine, pending(flaw()))
    approved = await engine.approve(job.id, "admin", job.fingerprint)
    rec.governor.policy.security_updates = SecurityUpdates(timing=SecurityTiming.AT_ONCE)
    again, _ = await patch_job(rec, engine, pending(flaw()))
    assert again.not_before == approved.not_before and again.approved_by == "admin"


# -- the reboot rule ---------------------------------------------------------------------


def controllers(*, other_down=False):
    return [
        Node(id="n1", name="a", address="x", voter=True, host_id=HOST, state=NodeState.HEALTHY),
        Node(id="n2", name="b", address="x", voter=True, host_id="linux:b",
             state=NodeState.DOWN if other_down else NodeState.HEALTHY),
        Node(id="n3", name="c", address="x", voter=True, host_id="linux:c",
             state=NodeState.HEALTHY),
    ]  # fmt: skip


async def reboot_after_patch(setting, urgent_patch=True, other_down=False, way=None):
    rec, engine = setup(setting)
    steps = [Step(action="host.patch", params={"host": HOST, "security_only": True})]
    if way is not None:  # an update with a way back whose check could not reboot
        steps = wb.steps(HOST, True, way)
    done = await engine.preview(
        Job(title="t", category="patch", target=HOST, urgent=urgent_patch, steps=steps),
        auto_approve=True,
    )
    await engine.run(done.id)
    host = Host(id=HOST, name="web", platform="linux", address="1", needs_reboot=True)
    obs = Observations(hosts=[host], nodes=controllers(other_down=other_down))
    [p] = [p for p in rec.propose(obs, TUESDAY) if p.key == f"reboot:{HOST}"]
    return p


async def test_after_an_update_at_once_the_reboot_follows_at_once_only_with_install_at_once():
    p = await reboot_after_patch(SecurityUpdates(timing=SecurityTiming.AT_ONCE))
    assert p.urgent and "does not wait for the window either" in p.reason
    # Known exploited at once: the update ran at once, the reboot waits for the window.
    p = await reboot_after_patch(SecurityUpdates())
    assert not p.urgent and p.reason == "An installed update takes effect only after a reboot"
    # An update that waited for the window: its reboot waits as before.
    p = await reboot_after_patch(SecurityUpdates(timing=SecurityTiming.AT_ONCE), False)
    assert not p.urgent


async def test_the_reboot_of_a_controller_waits_when_too_few_would_be_left():
    p = await reboot_after_patch(SecurityUpdates(timing=SecurityTiming.AT_ONCE), other_down=True)
    assert not p.urgent
    assert "Rebooting now would leave 1 of 2 needed controllers" in p.reason
    assert security_timing.controllers_short(controllers(other_down=True), HOST) == (1, 2)
    assert security_timing.controllers_short(controllers(), HOST) is None
    assert security_timing.controllers_short(controllers(other_down=True), "linux:x") is None


async def test_the_preview_says_what_happens_with_a_reboot():
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.AT_ONCE))
    job, _ = await patch_job(rec, engine, pending())
    assert "A reboot it needs is proposed at once as well, unless it would leave too few " \
        "controllers to decide" in job.reason  # fmt: skip
    rec, engine = setup()
    job, _ = await patch_job(rec, engine, pending())
    assert job.reason.endswith("A reboot it needs is proposed for the maintenance window")


# -- a policy without the setting ---------------------------------------------------------


def test_a_policy_saved_before_the_setting_keeps_todays_rule():
    before = (
        '{"autonomy": {"patch": "auto"}, "budget": {"max_actions": 3, "per_minutes": 60, '
        '"cooldown_minutes": 10}, "window": {"name": "default", "days": ["sun"], "start": '
        '"02:00:00", "duration_minutes": 180, "timezone": "Europe/Berlin"}, "kill_switch": '
        'false, "require_backup_before_disruptive": true}'
    )
    policy = Policy.model_validate_json(before)
    assert policy.security_updates == SecurityUpdates()
    assert policy.security_updates.timing == "exploited_at_once"
    assert policy.security_updates.min_severity is None and policy.security_updates.min_epss is None


async def test_the_runtime_keeps_the_setting_apart_from_the_policy_earlier_nodes_read():
    from opstend.cluster.consensus import Role
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.raft.role = Role.LEADER

    async def put(command, patience=10.0):
        rt.store.apply(followed(wire.plain(command)))

    rt.write = put  # type: ignore[method-assign]
    # A policy stored by 1.0: today's rule.
    rt.store.apply({"op": "meta", "key": "policy", "value": Policy().model_dump_json(
        exclude={"security_updates"})})  # fmt: skip
    assert rt.policy.security_updates.timing == "exploited_at_once"
    wanted = SecurityUpdates(timing=SecurityTiming.AT_ONCE, min_epss=0.1)
    await rt.save_policy(Policy(security_updates=wanted))
    assert "security_updates" not in (rt.store.meta("policy") or "")
    rt._policy_raw = None  # as another node that reads it
    assert rt.policy.security_updates == wanted


def test_the_api_offers_the_setting_and_takes_a_policy_without_it():
    from fastapi.testclient import TestClient

    from opstend.api.app import build_app
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        got = client.get("/api/policy").json()
        assert got["security_updates"] == {
            "timing": "exploited_at_once", "min_severity": None, "min_epss": None,
        }  # fmt: skip
        got["security_updates"] = {"timing": "in_window", "min_severity": None, "min_epss": None}
        assert settled(client, client.put("/api/policy", json=got)).status_code == 200
        assert client.get("/api/policy").json()["security_updates"]["timing"] == "in_window"
        old = {k: v for k, v in got.items() if k != "security_updates"}
        assert settled(client, client.put("/api/policy", json=old)).status_code == 200
        assert client.get("/api/policy").json()["security_updates"]["timing"] == (
            "exploited_at_once"
        )
        bad = {**got, "security_updates": {"timing": "in_window", "min_epss": 2}}
        assert client.put("/api/policy", json=bad).status_code == 422


# -- application updates that fix an advisory ----------------------------------------------


def test_application_updates_that_fix_an_advisory_follow_the_setting():
    from opstend.workloads.updates import UpdateKind
    from test_app_notes import proposals

    at_once = SecurityUpdates(timing=SecurityTiming.AT_ONCE)
    in_window = SecurityUpdates(timing=SecurityTiming.IN_WINDOW)
    [p] = proposals(UpdateKind.PATCH)
    assert p.security and not p.urgent and p.timing.rule == Rule.REST_IN_WINDOW
    [p] = proposals(UpdateKind.PATCH, setting=at_once)
    assert p.urgent and p.timing.rule == Rule.ALL_AT_ONCE
    [p] = proposals(UpdateKind.PATCH, kev=True, setting=in_window)
    assert not p.urgent and p.timing.rule == Rule.EXPLOITED_WAITS
    [p] = proposals(UpdateKind.PATCH, setting=SecurityUpdates(min_severity="critical"),
                    severity="critical")  # fmt: skip
    assert p.urgent and p.timing.rule == Rule.SEVERITY
    [p] = proposals(UpdateKind.PATCH, setting=SecurityUpdates(min_epss=0.1), epss=0.2)
    assert p.urgent and p.timing.rule == Rule.EPSS
    # A newer major version still always asks; the setting changes only when.
    [p] = proposals(UpdateKind.MAJOR, setting=at_once)
    assert p.ask and p.urgent
    [p] = proposals(UpdateKind.MAJOR, kev=True, setting=in_window)
    assert p.ask and not p.urgent


async def test_an_application_update_runs_now_or_waits_by_the_setting():
    from opstend.workloads.updates import UpdateKind
    from test_app_notes import proposals

    for setting, runs in ((SecurityUpdates(timing=SecurityTiming.AT_ONCE), True),
                          (SecurityUpdates(), False)):  # fmt: skip
        rec, engine = setup(setting)
        found = proposals(UpdateKind.PATCH, setting=setting)
        await rec.act(found, TUESDAY)
        [job] = engine.list()
        assert runs_now(job) is runs and waits_for_window(job) is not runs
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.AT_ONCE))
    await rec.act(proposals(UpdateKind.MAJOR, setting=rec.governor.policy.security_updates),
                  TUESDAY)  # fmt: skip
    [job] = engine.list()
    assert job.state == JobState.AWAITING_APPROVAL and job.urgent
    assert "Urgent: your setting installs every security update at once" in job.reason


# -- where it meets the security updates OpsTend finds from its data and the way back --


def data_fleet(kind, flaw_severity="high", kev=False):
    """A machine whose package manager does not mark security updates: OpsTend marks them
    from its vulnerability data (updates.host_security). Alpine, Arch (complete upgrades
    only, in the mode chosen for security updates) and openSUSE Tumbleweed with snapper."""
    store = Store()
    tags, mode, pending, flaw = {
        "alpine": (["pkg=apk", "security=data"], None, [("libssl3", "3.3.1-r3", "3.3.2-r0",
                   "openssl")], ("openssl", "3.3.1-r3", "3.3.2-r0")),
        "arch": (["pkg=pacman", "security=data"], "security", [("curl", "8.3.0-1", "8.4.0-1",
                 ""), ("glibc", "2.37-2", "2.38-1", "")], ("curl", "8.3.0-1", "8.4.0-1")),
        "tumbleweed": (["pkg=zypper", "security=data", "rollback=snapper"], None,
                       [("openssl-3", "3.1.4-1.1", "3.1.4-2.1", "")],
                       ("openssl-3", "3.1.4-1.1", "3.1.4-2.1")),
    }[kind]  # fmt: skip
    host = Host(id=HOST, name="web", platform="linux", address="10.0.0.1", tags=tags)
    store.put("host", HOST, host.model_dump(mode="json"))
    if mode:
        store.put(host_mode.KIND, HOST, {"id": HOST, "updates": mode})
    for name, current, available, source in pending:
        u = Update(id=f"{HOST}:{name}", target=HOST, kind="package", current=current,
                   available=available, source=source)  # fmt: skip
        store.put("update", u.id, u.model_dump(mode="json"))
    package, installed, fixed = flaw
    found = Finding(id=f"{HOST}:CVE-2026-2000", target=HOST, kind="vulnerability",
                    severity=flaw_severity, title="t", cve="CVE-2026-2000", package=package,
                    installed=installed, fixed=fixed, kev=kev)  # fmt: skip
    store.put("finding", found.id, found.model_dump(mode="json"))
    checked = {HOST: {"at": datetime.now(UTC).isoformat(), "complete": True}}
    store.set_meta(host_security.SCAN, json.dumps({"used": "builtin",
                                                   host_security.CHECKED: checked}))  # fmt: skip
    fleet = Fleet(store)
    return Observations(
        findings=fleet.findings(),
        updates=fleet.updates(),
        update_modes={HOST: host_mode.effective(store, host)},
        way_backs={HOST: wb.find(store, HOST)},
        names={HOST: "web"},
    )


@pytest.mark.parametrize("kind", ["alpine", "arch", "tumbleweed"])
async def test_security_updates_found_from_the_data_follow_the_setting(kind):
    obs = data_fleet(kind)
    assert [u.id for u in obs.updates if u.security] in ([f"{HOST}:libssl3"], [f"{HOST}:curl"],
                                                          [f"{HOST}:openssl-3"])  # fmt: skip
    rec, engine = setup()
    job, _ = await patch_job(rec, engine, obs)
    assert waits_for_window(job) and "known exploited at once, the rest" in job.reason
    patch = next(s for s in job.steps if s.action == "host.patch")
    assert patch.params["security_only"] is True  # Arch: the machine upgrades completely
    if kind == "tumbleweed":  # the way back stays part of the update
        assert [s.action for s in job.steps] == [
            "host.update_snapshot",
            "host.patch",
            "host.update_check",
            "host.update_keep",
        ]
    rec, engine = setup(SecurityUpdates(min_severity="high"))
    job, _ = await patch_job(rec, engine, obs)
    assert runs_now(job) and "Runs now: fixes a high-severity flaw, CVE-2026-2000" in job.reason
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.IN_WINDOW))
    job, _ = await patch_job(rec, engine, data_fleet(kind, kev=True))
    assert waits_for_window(job) and "Until then the flaw stays open" in job.reason
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.AT_ONCE))
    job, _ = await patch_job(rec, engine, obs)
    assert runs_now(job)


async def test_the_preview_of_an_update_with_a_way_back_says_where_its_reboot_happens():
    obs = data_fleet("tumbleweed")
    rec, engine = setup(SecurityUpdates(timing=SecurityTiming.AT_ONCE))
    job, _ = await patch_job(rec, engine, obs)
    assert "A reboot it needs follows within this job, also outside the maintenance window, " \
        "unless it would leave too few controllers" in job.reason  # fmt: skip
    rec, engine = setup()
    job, _ = await patch_job(rec, engine, data_fleet("tumbleweed"))
    assert "when the job runs at once outside the window, the reboot is proposed for the " \
        "window" in job.reason  # fmt: skip


class Rebooting:
    """A machine whose update needs a reboot until it has rebooted (see test_host_way_back)."""

    def __init__(self):
        from test_host_way_back import Machine

        self.m = Machine()

        async def reboot_required():
            return self.m.boot == "boot-1"

        self.m.reboot_required = reboot_required


def window_policy(store, opened, setting):
    now = datetime.now(UTC)
    if opened:  # open for the next hours, whatever the hour
        window = Window(days=list(DAYS), start=time((now.hour - 1) % 24, 0),
                        duration_minutes=180, timezone="UTC")  # fmt: skip
    else:  # three days from now
        window = Window(days=[DAYS[(now.weekday() + 3) % 7]], start=time(2, 0),
                        duration_minutes=60, timezone="UTC")  # fmt: skip
    store.set_meta("policy", Policy(window=window).model_dump_json(exclude={"security_updates"}))
    store.set_meta(SECURITY_UPDATES, setting.model_dump_json())


async def checked_update(setting, *, opened=False, urgent=True, by_person=False):
    from test_host_way_back import engine_for, fleet

    store = fleet(tags=("pkg=zypper", "rollback=snapper"))
    store.delete("guest", "pve:c:101")
    window_policy(store, opened, setting)
    machine = Rebooting().m
    engine = engine_for(store, machine)

    async def write(change):
        store.apply(followed(change))

    engine._writer = write  # the job, with its steps' results, as the followers get it
    job = await engine.preview(
        Job(title="t", category="patch", target="linux:a", urgent=urgent,
            steps=wb.steps("linux:a", True, wb.find(store, "linux:a"))),
        auto_approve=not by_person,
    )  # fmt: skip
    if by_person:
        await engine.approve(job.id, "admin", job.fingerprint)
    done = await engine.run(job.id)
    check = next(s for s in done.steps if s.action == "host.update_check")
    rebooted = ["systemctl", "--no-block", "reboot"] in machine.ran
    return done, check.output, rebooted


async def test_the_reboot_within_a_way_back_check_follows_the_setting():
    # Run at once outside the window: the reboot waits, the update is checked and kept.
    done, out, rebooted = await checked_update(SecurityUpdates())
    assert done.state == JobState.SUCCEEDED and not rebooted and not out["rebooted"]
    assert "the reboot it needs waits for the window" in out["reboot_waits"]
    # The job page shows it under the step, in the reader's language (seen in the lab: it
    # was stored as English text, and the page did not show it at all).
    shown = i18n.localize(done.model_dump(mode="json"), "de")
    [said] = [
        s["output"]["reboot_waits"] for s in shown["steps"] if s["action"] == "host.update_check"
    ]
    meta = out["i18n"]["reboot_waits"]
    assert i18n.translate(meta["t"], "de") != meta["t"]  # it has a German text
    assert said == i18n.render(meta, "de") != out["reboot_waits"]
    done, out, rebooted = await checked_update(SecurityUpdates(timing=SecurityTiming.IN_WINDOW))
    assert not rebooted and out["reboot_waits"]
    # Install at once: it reboots within the check (the reboot itself checks controllers).
    done, out, rebooted = await checked_update(SecurityUpdates(timing=SecurityTiming.AT_ONCE))
    assert done.state == JobState.SUCCEEDED and rebooted and out["rebooted"]
    # In the window, or started by a person, it reboots as before.
    _, _, rebooted = await checked_update(SecurityUpdates(), opened=True)
    assert rebooted
    _, _, rebooted = await checked_update(SecurityUpdates(), urgent=False, by_person=True)
    assert rebooted


async def test_the_reboot_after_a_way_back_update_follows_the_reboot_rule():
    way = wb.Way(wb.SNAPPER)
    p = await reboot_after_patch(SecurityUpdates(timing=SecurityTiming.AT_ONCE), way=way)
    assert p.urgent and "does not wait for the window either" in p.reason
    p = await reboot_after_patch(SecurityUpdates(), way=way)
    assert not p.urgent
    p = await reboot_after_patch(SecurityUpdates(timing=SecurityTiming.AT_ONCE), way=way,
                                 other_down=True)  # fmt: skip
    assert not p.urgent and "Rebooting now would leave 1 of 2 needed controllers" in p.reason
