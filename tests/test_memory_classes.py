"""The classes of what a host runs, and the parts of its memory."""

from __future__ import annotations

from typing import Any

import pytest

from opstend.memory_guard import classes


def application(ident: str, provides: list[str], environment: str = "production") -> dict[str, Any]:
    return {
        "id": ident,
        "environment": environment,
        "definition": {"provides": provides},
        "services": [{"name": "web"}],
    }


FLEET = classes.known(
    [
        application("notes", []),
        application("vault", ["secrets"]),
        application("model", ["ai-engine"]),
        application("try", [], "sandbox"),
    ],
    [{"sandbox": application("upd-notes-1", [])}],
    [{"name": "ipa01", "labels": {"role": "directory"}}],
)


@pytest.mark.parametrize(
    ("kind", "name", "tags", "expected"),
    [
        ("service", "opstend-agent.service", [], "opstend"),
        ("service", "postfix.service", [], "unknown"),
        ("container", "notes-web", [], "production"),
        ("container", "vault-web", [], "system"),
        ("container", "model-web", [], "production"),
        ("container", "try-web", [], "test"),
        ("container", "upd-notes-1-web", [], "throwaway"),
        ("vm", "upd-server", [], "unknown"),
        ("lxc", "upd-mine", [], "unknown"),
        ("lxc", "upd-notes-1-web", ["opstend", "wl-upd-notes-1"], "throwaway"),
        ("container", "opstend-scan-0123", [], "throwaway"),
        ("container", "somebody-elses", [], "unknown"),
        # The proxies OpsTend puts beside an application: without them it is cut off.
        ("container", "notes-egress", [], "production"),
        ("container", "vault-in-8200", [], "system"),
        ("container", "gone-egress", [], "unknown"),
        ("container", "vault-in-law", [], "unknown"),
        ("vm", "ipa01", [], "system"),
        ("vm", "dir", ["opstend-directory"], "system"),
        ("vm", "desk", ["opstend-vm", "workstation"], "people"),
        ("vm", "mailserver", [], "unknown"),
        ("lxc", "notes-web", ["opstend", "wl-notes"], "production"),
        ("lxc", "gone", ["opstend", "wl-gone"], "unknown"),
        ("lxc", "opstend", ["opstend"], "opstend"),
        ("process", "kvm", [], "unknown"),
    ],
)
def test_class_of(kind: str, name: str, tags: list[str], expected: str) -> None:
    assert classes.class_of({"kind": kind, "name": name, "tags": tags}, FLEET) == expected


def total(found: list[dict[str, Any]] | None) -> int:
    assert found is not None and all(p["mb"] >= 0 for p in found)
    return sum(p["mb"] for p in found)


def test_the_parts_add_up_to_the_host_even_when_memory_is_shared() -> None:
    memory = {"total_mb": 1000, "available_mb": 400, "gtt_used_mb": 200}
    rows = [{"class": "production", "rss_mb": 500}, {"class": "unknown", "rss_mb": 500}]
    found = classes.parts(memory, rows)
    assert total(found) == 1000
    assert {p["key"]: p["mb"] for p in found or []} == {
        "production": 200,
        "unknown": 200,
        "gtt": 200,
        "unassigned": 0,
        "free": 400,
    }


def test_what_no_class_holds_is_shown_as_not_assigned() -> None:
    memory = {"total_mb": 1000, "available_mb": 400, "gtt_used_mb": None}
    found = classes.parts(memory, [{"class": "test", "rss_mb": 100}])
    assert {p["key"]: p["mb"] for p in found or []} == {
        "test": 100,
        "unassigned": 500,
        "free": 400,
    }


def test_without_the_hosts_numbers_there_are_no_parts() -> None:
    assert classes.parts({"total_mb": 1000, "available_mb": None}, []) is None


def test_a_removed_application_leaves_the_list() -> None:
    gone = {**application("gone", [], "sandbox"), "state": "removed"}
    fleet = classes.known([gone], [], [])
    assert fleet.applications == {} and fleet.containers == {}
