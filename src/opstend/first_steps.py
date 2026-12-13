"""The first steps after setup: what a new fleet still needs, from real data.

Each step is `done`, `open` or `failing`, decided by what really happened (a copy that
reached the storage outside, a restore test that passed), never by a setting alone. The
Operations page shows them until they are done or the person hides the card; the guide
"From install to a working fleet" describes the same steps.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from opstend import notify, webpush
from opstend.disaster import copies
from opstend.i18n import tr
from opstend.workloads import outside
from opstend.workloads.backups import KIND as BACKUP
from opstend.zorec.settings import status as zorec_status

if TYPE_CHECKING:
    from opstend.runtime import Runtime

# meta: when a person last chose the automation ("automation") and saved the policy with
# its maintenance window ("window").
REVIEWED = "policy.reviewed"
# meta: the accounts that hid the card.
DISMISSED = "first_steps.dismissed"

ORDER = (
    "hosts",
    "own_backup",
    "offsite",
    "notifications",
    "window",
    "automation",
    "restore_test",
    "zorec",
)
LINKS = {
    "hosts": "/infra/add",
    "own_backup": "/settings?tab=recovery",
    "offsite": "/settings?tab=offsite",
    "notifications": "/settings?tab=notifications",
    "window": "/settings?tab=automation",
    "automation": "/settings?tab=automation",
    "restore_test": "/apps",
    "zorec": "/settings?tab=inference",
}


def reviewed(rt: Runtime) -> dict[str, str]:
    return dict(json.loads(rt.store.meta(REVIEWED) or "{}"))


async def mark_reviewed(rt: Runtime, *parts: str) -> None:
    """A person chose the automation or saved the policy with its window."""
    now = datetime.now(UTC).isoformat()
    value = reviewed(rt) | dict.fromkeys(parts, now)
    await rt.write({"op": "meta", "key": REVIEWED, "value": json.dumps(value)})


def dismissed(rt: Runtime) -> set[str]:
    return set(json.loads(rt.store.meta(DISMISSED) or "[]"))


async def dismiss(rt: Runtime, user: str, hidden: bool) -> None:
    """Hide the card for one account, or show it again."""
    accounts = dismissed(rt)
    changed = (accounts | {user}) if hidden else (accounts - {user})
    if changed != accounts:
        await rt.write({"op": "meta", "key": DISMISSED, "value": json.dumps(sorted(changed))})


def _hosts(rt: Runtime) -> tuple[str, str]:
    hosts = rt.fleet().hosts()
    offline = sorted(h.name for h in hosts if h.health == "critical")
    if offline:
        return "failing", tr("Not reachable: {hosts}", hosts=", ".join(offline))
    return ("done" if len(hosts) > 1 else "open"), ""


def _own_backup(rt: Runtime) -> tuple[str, str]:
    found = copies.overview(rt)
    if not found["kit"]:
        return "open", ""
    if found["stale"]:
        return "failing", tr("OpsTend's own backup is out of date.")
    return ("done" if found["ready"] else "open"), ""


def _offsite(rt: Runtime) -> tuple[str, str]:
    stored = outside.settings(rt.store)
    if not stored:
        return "open", ""
    attempts = [
        (str(found.get("at") or record.get("created_at") or ""), found)
        for record in rt.store.list(BACKUP)
        if (found := outside.copy_of(record, stored["target"]))
    ]
    own = json.loads(rt.store.meta(copies.OUTSIDE) or "{}")
    if own.get("to") == outside.describe(stored["target"]):
        attempts.append((str(own.get("at") or ""), own))
    if not attempts:
        return "open", tr("Waiting for the first copy.")
    # The newest attempt decides: copies that worked once and fail now need a person.
    newest = max(attempts, key=lambda pair: pair[0])[1]
    if newest.get("state") == "copied":
        return "done", ""
    return "failing", str(newest.get("error") or tr("The last copy did not arrive."))


def _notifications(rt: Runtime) -> tuple[str, str]:
    """Done once a message really went out over the channel, or a browser subscribed."""
    if rt.store.list(webpush.KIND):
        return "done", ""
    channel = rt.notification_channel
    if not channel.enabled:
        return "open", ""
    if problem := channel.problem():
        return "failing", problem
    last = notify.delivered_to(rt.store.meta(notify.DELIVERY), channel)
    if last is None:
        return "open", tr("Send a test message.")
    return ("done", "") if last.get("ok") else ("failing", str(last.get("error") or ""))


def _restore_test(rt: Runtime) -> tuple[str, str]:
    tested = [
        record["restore_test"]
        for record in rt.store.list(BACKUP)
        if isinstance(record.get("restore_test"), dict)
    ]
    if not tested:
        return "open", ""
    newest = max(tested, key=lambda test: str(test.get("at") or ""))
    if newest.get("ok"):
        return "done", ""
    return "failing", str(newest.get("detail") or tr("The last restore test failed."))


def _zorec(rt: Runtime) -> tuple[str, str]:
    found = zorec_status(rt.ai)
    if found["mode"] == "model":
        return "done", ""
    # Turned on, but without a model it can use: say why.
    return ("failing", str(found["reason"])) if rt.ai.enabled else ("open", "")


def titles() -> dict[str, str]:
    return {
        "hosts": tr("Add your other hosts"),
        "own_backup": tr("Save OpsTend's own backup"),
        "offsite": tr("Copy backups outside the fleet"),
        "notifications": tr("Get notified when OpsTend needs you"),
        "window": tr("Check the maintenance window"),
        "automation": tr("Choose how much OpsTend does on its own"),
        "restore_test": tr("Test a restore"),
        "zorec": tr("Give Zorec a model"),
    }


def steps(rt: Runtime) -> list[dict[str, Any]]:
    """Every step with its state, why it fails, and the page that does it."""
    chosen = reviewed(rt)
    found = {
        "hosts": _hosts(rt),
        "own_backup": _own_backup(rt),
        "offsite": _offsite(rt),
        "notifications": _notifications(rt),
        "window": ("done" if "window" in chosen else "open", ""),
        "automation": ("done" if "automation" in chosen else "open", ""),
        "restore_test": _restore_test(rt),
        "zorec": _zorec(rt),
    }
    named = titles()
    return [
        {
            "id": name,
            "title": named[name],
            "state": found[name][0],
            "detail": found[name][1],
            "link": LINKS[name],
        }
        for name in ORDER
    ]
