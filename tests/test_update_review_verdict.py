"""A review is decided by fixed rules, never by the model alone
(docs/design-autonomous-updates.md, "The review")."""

from dataclasses import replace

import pytest

from opstend.workloads.models import UpdateOptions
from opstend.workloads.reviews.model import Finding
from opstend.workloads.reviews.verdict import Facts, NewFinding, decide, growth

FINE = Facts(trial="ok", checks_ok=True, probes_ok=True)


def kinds(reasons):
    return [r.kind for r in reasons]


@pytest.mark.parametrize(
    ("changes", "options", "state", "reason_kinds"),
    [
        ({}, {}, "passed", []),
        ({"trial": "failed"}, {}, "failed", ["failed_trial"]),
        ({"checks_ok": False}, {}, "failed", ["failed_check"]),
        ({"probes_ok": False}, {}, "failed", ["failed_probe"]),
        ({"probes_ok": False, "probes_explained": True}, {}, "passed", []),
        ({"wider": ["the internet"]}, {}, "waits", ["wider_rights"]),
        ({"wider": ["the internet"]}, {"wider_rights": True}, "passed", []),
        ({"major": True}, {}, "waits", ["major"]),
        ({"major": True}, {"majors": True}, "passed", []),
        ({"manual_steps": ["Run the migration by hand"]}, {}, "waits", ["manual_step"]),
        ({"new_required_settings": ["SECRET_KEY"]}, {}, "waits", ["new_setting"]),
        ({"new_findings": [NewFinding("CVE-1", "high", False)]}, {}, "waits", ["finding"]),
        ({"new_findings": [NewFinding("CVE-1", "critical", False)]}, {}, "waits", ["finding"]),
        ({"new_findings": [NewFinding("CVE-1", "medium", False)]}, {}, "passed", []),
        ({"new_findings": [NewFinding("CVE-1", "low", True)]}, {}, "waits", ["finding"]),
        ({"trial": "none", "no_trial": "A copy needs 36 GB"}, {}, "waits", ["no_trial"]),
        ({"trial": "failed", "wider": ["x"]}, {}, "failed", ["failed_trial"]),
        ({"wider": ["x"], "major": True}, {}, "waits", ["wider_rights", "major"]),
    ],
)
def test_verdict(changes, options, state, reason_kinds):
    got, reasons = decide(replace(FINE, **changes), UpdateOptions(**options))
    assert got == state
    assert kinds(reasons) == reason_kinds
    assert all(r.text for r in reasons)


def test_a_wider_version_taken_over_by_the_switch_still_names_the_growth():
    _, reasons = decide(replace(FINE, wider=["the internet"]), UpdateOptions(wider_rights=True))
    assert not reasons
    notes = growth(replace(FINE, wider=["the internet"]))
    assert isinstance(notes, Finding) and "the internet" in notes.text


def test_the_threshold_can_be_raised():
    facts = replace(FINE, new_findings=[NewFinding("CVE-1", "high", False)])
    assert decide(facts, UpdateOptions(), threshold="critical")[0] == "passed"
