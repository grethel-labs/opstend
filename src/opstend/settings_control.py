"""What a change of an administrator's settings moves in rights or control, said in the
job's preview. Every such group is either in `MOVES` or in `NOTHING`."""

from collections.abc import Callable, Iterable

from opstend.i18n import tr


def _any(_setting: str) -> bool:
    return True


def _without_a_person() -> str:
    return tr("This changes what OpsTend does without a person.")


# The group: which of its settings, and the sentence for them.
MOVES: dict[str, tuple[Callable[[str], bool], Callable[[], str]]] = {
    "automation": (lambda s: not s.startswith("automation/window/"), _without_a_person),
    "updates": (_any, _without_a_person),
    "ai": (_any, lambda: tr("This changes what Zorec and other AI programs may do.")),
    "directory": (_any, lambda: tr("This changes who may sign in, and with which rights.")),
    "notifications": (
        lambda s: s.startswith("notifications/approve/") or s == "notifications/app-address",
        lambda: tr("This changes from where a job can be approved."),
    ),
    "controllers": (_any, lambda: tr("This changes where secrets and the cluster's keys are.")),
    "audit": (_any, lambda: tr("This changes what the audit log records or keeps.")),
    "subscriptions": (_any, lambda: tr("This changes whose consent is asked.")),
}

NOTHING = frozenset(
    {
        "backup-targets",
        "builds",
        "catalog",
        "entry",
        "hosts",
        "person",
        "sources",
        "storage",
        "vulnerability",
    }
)


def notes(group: str, settings: Iterable[str]) -> list[str]:
    found = MOVES.get(group)
    return [found[1]()] if found and any(map(found[0], settings)) else []
