"""Going back to an earlier version brings back data and software, never more access than
the application has today."""

from __future__ import annotations

from typing import Any

from opstend.workloads import closeoff, uses
from opstend.workloads.backup_ops import restored
from opstend.workloads.backups import Backup
from opstend.workloads.models import Workload


def app(ports: list[dict[str, Any]] | None = None, **changes: Any) -> Workload:
    return Workload.model_validate(
        {
            "id": "notes",
            "name": "Notes",
            "state": "running",
            "host_id": "linux:a",
            "services": [
                {
                    "name": "web",
                    "image": "ghcr.io/acme/notes:2.1",
                    "ports": ports or [{"container": 8080, "exposure": "lan"}],
                }
            ],
            **changes,
        }
    )


def backup_of(w: Workload) -> Backup:
    return Backup(
        id="0123456789ab",
        workload_id=w.id,
        name=w.name,
        host_id="linux:a",
        stored_on="linux:a",
        node_id="a",
        workload=w.model_dump(mode="json"),
    )


def port(w: Workload, container: int = 8080) -> Any:
    return next(p for s in w.services for p in s.ports if p.container == container)


def closed(w: Workload) -> Workload:
    doc = w.model_dump(mode="json")
    closeoff.close(doc)
    return Workload.model_validate(doc)


def test_an_application_that_was_closed_off_stays_closed():
    then = app([{"container": 8080, "exposure": "public", "hostname": "notes.example.org"}])

    back = restored(closed(then), backup_of(then))

    assert str(port(back).exposure) == "internal" and port(back).hostname is None
    assert back.closed_off == closed(then).closed_off


def test_one_that_was_opened_again_is_not_left_without_a_way_to_open_it():
    then = closed(app())

    back = restored(app(), backup_of(then))

    assert str(port(back).exposure) == "lan" and back.closed_off is None


def test_a_port_has_the_exposure_of_today():
    then = app([{"container": 8080, "exposure": "public", "hostname": "notes.example.org"}])

    back = restored(app([{"container": 8080, "exposure": "internal"}]), backup_of(then))

    assert str(port(back).exposure) == "internal" and port(back).hostname is None


def test_a_port_that_is_not_there_today_gets_at_most_what_a_new_installation_would():
    definition = {
        "id": "notes", "name": "Notes", "version": "1.0.0", "description": "n",
        "services": [{"name": "web", "image": "ghcr.io/acme/notes:1",
                      "ports": [{"container": 9000, "exposure": "lan"}]}],
    }  # fmt: skip
    then = app(
        [{"container": 9000, "exposure": "public", "hostname": "old.example.org"},
         {"container": 9001, "exposure": "public", "hostname": "more.example.org"}],
        definition=definition,
    )  # fmt: skip

    back = restored(app(), backup_of(then))
    shut = restored(closed(app()), backup_of(then))

    assert str(port(back, 9000).exposure) == "lan" and port(back, 9000).hostname is None
    assert str(port(back, 9001).exposure) == "internal"
    assert str(port(shut, 9000).exposure) == "internal"
    assert shut.closed_off["web"]["9000/tcp"]["exposure"] == "lan"


def test_what_a_person_allowed_is_what_they_allow_today():
    then = app(
        listen_all=True, opens={"ports": ["8080/tcp"], "out": True}, keep_stopped=False,
        network={"lan": True},
    )  # fmt: skip
    now = app(keep_stopped=True, network={"lan": False})

    back = restored(now, backup_of(then))

    assert back.listen_all is False and back.opens is None
    assert back.keep_stopped is True and back.network.lan is False


def test_the_keys_of_services_are_those_of_today():
    """A key from the backup may have been switched off since: it does not come back."""
    used = [{"slot": "ai-model"}]
    old = uses.Wired(
        slot="ai-model",
        provider="ai",
        url="https://old:1",
        secret_id="old-key",
        address="10.0.0.1",
        port=1,
        key_name="old",
    )
    new = uses.Wired(
        slot="ai-model",
        provider="ai",
        url="https://new:2",
        secret_id="new-key",
        address="10.0.0.2",
        port=2,
        key_name="new",
    )
    then = uses.apply(app(uses=used), [old])

    back = restored(uses.apply(app(uses=used), [new]), backup_of(then))
    none = restored(app(uses=used), backup_of(then))

    assert back.secrets == {"OPSTEND_AI_MODEL_TOKEN": "new-key"} and back.wiring == [new]
    assert none.secrets == {} and none.wiring == []
    assert not [e for e in none.services[0].env if e.name.startswith("OPSTEND_")]


def test_a_service_that_was_renamed_does_not_widen_its_port():
    """The same port under another name has the narrowest exposure it has today."""
    definition = {
        "id": "notes", "name": "Notes", "version": "1.0.0", "description": "n",
        "services": [{"name": "web", "image": "ghcr.io/acme/notes:1",
                      "ports": [{"container": 8080, "exposure": "lan"}]}],
    }  # fmt: skip
    then = app(definition=definition)
    now = app([{"container": 8080, "exposure": "internal"}])
    now.services[0].name = "server"

    back = restored(now, backup_of(then))

    assert str(port(back).exposure) == "internal"


def test_opening_again_ignores_what_the_older_version_does_not_have():
    now = app()
    now.services[0].name = "server"
    doc = restored(closed(now), backup_of(app())).model_dump(mode="json")

    closeoff.reopen(doc)

    assert doc.get("closed_off") is None and [s["name"] for s in doc["services"]] == ["web"]
