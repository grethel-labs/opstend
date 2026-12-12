"""The recent activity on the dashboard: one entry per Zorec answer, not one per tool
call (several a second while Zorec works). The full log keeps each call."""

from opstend import i18n
from opstend.ai_tools.server import audit_with
from opstend.api.auth import Role, Session
from opstend.core.audit import AuditLog, condensed


def zorec_calls(log: AuditLog, answer: str, tools: list[str], user: str = "zorec:vera") -> None:
    note = audit_with(log.record, answer=answer)
    s = Session("", user, "Vera", Role.OPERATOR, "", 0, ai=True)
    for name in tools:
        note(s, name, {"id": "x"}, name != "broken")


def test_the_tool_calls_of_one_answer_are_one_entry():
    log = AuditLog()
    log.record("vera", "session.login", "user")
    zorec_calls(log, "a1", ["list_jobs", "get_system", "list_jobs", "get_job"])
    zorec_calls(log, "a2", ["list_hosts", "broken"])
    log.record("opstend", "job.succeeded", "workload/notes")
    shown = condensed(log.entries(limit=200), 8)
    assert [e["action"] for e in shown] == [
        "job.succeeded",
        "ai.tools",
        "ai.tools",
        "session.login",
    ]
    second, first = shown[1], shown[2]
    assert first["detail"]["count"] == 4 and first["outcome"] == "ok"
    assert first["detail"]["title"] == "Zorec used 4 tools"
    assert first["target"] == "list_jobs, get_system, get_job"
    assert second["detail"]["count"] == 2 and second["outcome"] == "failed"
    # The full log keeps every call.
    assert sum(e["action"] == "ai.tool" for e in log.entries(limit=200)) == 6


def test_one_tool_and_other_languages():
    log = AuditLog()
    zorec_calls(log, "a1", ["list_jobs"])
    token = i18n.current.set("de")
    try:
        (entry,) = condensed(log.entries(), 8)
    finally:
        i18n.current.reset(token)
    assert entry["detail"]["title"] == i18n.translate("Zorec used {count} tool", "de").format(
        count=1
    )


def test_calls_of_another_ai_program_are_grouped_while_they_follow_each_other():
    log = AuditLog()
    note = audit_with(log.record)
    s = Session("", "api:helper", "helper", Role.VIEWER, "", 0, ai=True)
    for name in ("a", "b", "c"):
        note(s, name, {}, True)
    log.record("vera", "session.login", "user")
    note(s, "d", {}, True)
    shown = condensed(log.entries(), 8)
    assert [e["detail"].get("count") for e in shown] == [1, None, 3]
    assert shown[2]["detail"]["title"] == "An AI program used 3 tools"


def test_at_most_limit_entries_and_a_group_is_complete():
    log = AuditLog()
    for n in range(5):
        log.record("vera", f"x.{n}", "t")
    zorec_calls(log, "a1", ["one", "two", "three"])
    shown = condensed(log.entries(), 3)
    assert len(shown) == 3 and shown[0]["detail"]["count"] == 3
