"""The demo's application for the tab *Settings and secrets* (docs/design-app-config.md):
one application with every kind of value, its last changes, and one setting that only a
newer version of its adapter brings. Its secrets are sealed like every secret the demo
keeps, so *Reveal* works for the generated one."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from opstend import vulndata
from opstend.core.jobs import Job, JobState, Step, StepState
from opstend.core.store import Store
from opstend.workloads import manager, uses
from opstend.workloads.catalog import Adapter, AdapterStatus, secret_values
from opstend.workloads.models import Use, Wired, WorkloadState

ID = "media-library"
HOST = "linux:host-b"

ADAPTER: dict[str, Any] = {
    "id": ID,
    "name": "Media library",
    "version": "1.3.0",
    "description": "Films and series of the household, with their descriptions.",
    "category": "media",
    "status": AdapterStatus.APPROVED,
    "services": [
        {"name": "app", "image": "docker.io/library/nginx:1.29",
         "ports": [{"container": 8080, "exposure": "lan"}],
         "volumes": [{"name": "data", "path": "/data", "backup": True}]},
        {"name": "db", "image": "docker.io/library/postgres:17",
         "volumes": [{"name": "db", "path": "/var/lib/postgresql/data", "backup": True}]},
    ],
    # The demo fleet runs the vulnerability data service, but no AI model service yet.
    "uses": [{"slot": "vulnerability-data", "service": "app"}, {"slot": "ai-model", "service": "app"}],
    "settings": [
        {"name": "library_name", "label": "Name of the library", "default": "Media",
         "env": "LIBRARY_NAME", "service": "app"},
        {"name": "language", "label": "Language of the descriptions", "type": "select",
         "options": ["de", "en", "fr"], "default": "en", "env": "LIBRARY_LANGUAGE",
         "service": "app"},
        {"name": "max_streams", "label": "Streams at the same time", "type": "number",
         "default": 2, "env": "MAX_STREAMS", "service": "app",
         "help": "More streams need more of the machine."},
        {"name": "guests", "label": "Guests may watch", "type": "boolean", "default": False,
         "env": "GUESTS", "service": "app"},
        {"name": "admin_email", "label": "Address for notices", "required": True,
         "env": "ADMIN_EMAIL", "service": "app"},
        {"name": "tmdb_key", "label": "Key of the film database", "env": "TMDB_API_KEY",
         "service": "app", "subscription": {"service": "tmdb", "field": "api_key"}},
        {"name": "mail_password", "label": "Password of the mail account", "type": "secret",
         "required": True, "env": "SMTP_PASSWORD", "service": "app",
         "help": "The account that sends the notices."},
        {"name": "admin_password", "label": "Password of the first account", "type": "secret",
         "generate": True, "env": "ADMIN_PASSWORD", "service": "app"},
        {"name": "db_password", "label": "Database password", "type": "secret",
         "generate": True, "env": "DB_PASSWORD", "service": "app",
         "also": [{"env": "POSTGRES_PASSWORD", "service": "db"}]},
        {"name": "database_url", "label": "Database address", "type": "secret",
         "env": "DATABASE_URL", "service": "app",
         "template": "postgres://media:{db_password}@db/media"},
        # Only the newer version has it: the tab shows it greyed until the update.
        {"name": "theme", "label": "Colour theme", "type": "select",
         "options": ["light", "dark"], "default": "light", "env": "THEME", "service": "app"},
    ],
    "files": [{"service": "app", "path": "/data/library.ini",
               "content": "[library]\nname = {library_name}\n"}],
    "network": {"egress": "allowlist", "egress_hosts": ["api.themoviedb.org"]},
    "tests": [{"name": "Library answers", "service": "app", "port": 8080}],
}  # fmt: skip


def _advisories(store: Store, vault: Any, now: datetime) -> Wired:
    """Connected to the demo's vulnerability data service as OpsTend connects one: its
    address, and a key of its own sealed like every secret (`workloads.uses`)."""
    settings = vulndata.Settings.model_validate_json(store.meta(vulndata.CONFIG) or "{}")
    parts = urlsplit(settings.address)
    key = manager.new_secret_id(ID, "vulnerability-data-key")
    doc = vault.seal(key, "demo-key-not-real-0000", label="Media library: vulnerability data key",
                     owner=f"workload/{ID}")  # fmt: skip
    doc["updated_at"] = (now - timedelta(days=30)).isoformat()
    store.put("secret", key, doc)
    return Wired(
        slot="vulnerability-data", service="app", url=settings.address,
        provider=settings.workload, address=parts.hostname or "",
        port=parts.port or 443, key_name=f"opstend-{ID}", secret_id=key,
        made_at=(now - timedelta(days=30)).isoformat(),
    )  # fmt: skip


def _held_for_the_fleet(store: Store, vault: Any, now: datetime) -> None:
    """The other demo applications name their secrets but the fixtures keep none; in a
    real fleet every one is stored at installation. Made-up values, so that only the
    media library needs a person."""
    for doc in store.list("workload"):
        if doc["id"] == ID:
            continue
        for env, secret_id in (doc.get("secrets") or {}).items():
            if store.get("secret", secret_id) is not None:
                continue
            label = f"{doc.get('name', doc['id'])}: {env.lower()}"
            sealed = vault.seal(secret_id, f"demo-{env.lower()}-not-real", label=label,
                                owner=f"workload/{doc['id']}")  # fmt: skip
            sealed["updated_at"] = (now - timedelta(days=60)).isoformat()
            store.put("secret", secret_id, sealed)


def load(store: Store, vault: Any, now: datetime | None = None) -> None:
    """Store the adapter (1.3.0), the application installed from 1.2.0, its secrets and
    three changes of its settings."""
    now = now or datetime.now(UTC)
    _held_for_the_fleet(store, vault, now)
    newer = Adapter.model_validate(ADAPTER)
    store.put("adapter", newer.id, newer.model_dump(mode="json"))
    running = newer.model_copy(
        deep=True,
        update={
            "version": "1.2.0",
            "settings": [s for s in newer.settings if s.name != "theme"],
        },
    )
    values = {
        "library_name": "Family films",
        "language": "de",
        "max_streams": "3",
        "admin_email": "anna@example.org",
    }
    # The password of the mail account was typed at installation, and its stored secret
    # was lost since (a restore without it): the tab shows that it needs a person.
    lost = "mail_password"
    # Made up for the demo; the key of the film database is no real one.
    # The key of the film database is the stand-in the demo's lookup finds for the
    # household (`subscriptions.store.read`), so the tab shows it found and unchanged.
    made = secret_values(running, values, {lost: "demo-mail", "tmdb_key": "demo-value"})
    ids = {
        s.name: manager.new_secret_id(ID, s.name) for s in running.settings if s.type == "secret"
    }
    for name in ids:
        if name == lost:
            continue
        # Sealed like every secret the demo keeps (`secretstore.router`): Reveal works.
        doc = vault.seal(
            ids[name], made[name], label=f"Media library: {name}", owner=f"workload/{ID}"
        )
        doc["updated_at"] = (now - timedelta(days=30)).isoformat()
        if name == "tmdb_key":  # taken from the household's entry (`workloads.subscribed`)
            doc["source"] = {"service": "tmdb", "field": "api_key", "holder": "household",
                             "found_in": "openbao-household"}  # fmt: skip
        store.put("secret", ids[name], doc)
    w = running.instantiate(ID, "Media library", values, ids)
    w.subscriptions = {"tmdb": "household"}
    w.uses = [Use(slot="vulnerability-data", service="app"), Use(slot="ai-model", service="app")]
    w = uses.apply(w, [_advisories(store, vault, now)])
    w.host_id, w.state, w.created_by = HOST, WorkloadState.RUNNING, "anna"
    w.has_data = True
    w.tests = [{**t, "ok": True, "detail": "200"} for t in w.tests]
    store.put("workload", w.id, w.model_dump(mode="json"))
    from opstend.demo.fixtures import _containers

    _containers(store, w)
    changes = [
        ("done", JobState.SUCCEEDED, 9, {"library_name": "Family films"}, {}),
        ("back", JobState.ROLLED_BACK, 5, {"max_streams": "8"}, {}),
        ("failed", JobState.FAILED, 2, {"language": "fr"}, {"mail_password": "secret-id"}),
    ]
    for key, state, days, settings, secrets in changes:
        when = now - timedelta(days=days)
        job = Job(
            id=f"demo-{ID}-{key}",
            title="Change the settings of Media library",
            category="deploy",
            target=f"workload/{ID}",
            state=state,
            requested_by="anna",
            approved_by="anna",
            created_at=when,
            updated_at=when + timedelta(minutes=4),
            steps=[
                Step(
                    action="workload.configure",
                    params={"workload": ID, "settings": settings, "secrets": secrets},
                    title="Change the settings of Media library",
                    state={
                        JobState.SUCCEEDED: StepState.DONE,
                        JobState.ROLLED_BACK: StepState.ROLLED_BACK,
                    }.get(state, StepState.FAILED),
                )
            ],
        )
        store.put("job", job.id, job.model_dump(mode="json"))
