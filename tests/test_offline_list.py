"""Which pages can be read without a connection is decided address by address in the web
app's service worker (`web/public/sw.js`). Every address the API answers is on that list or
named here with the reason it is not: a new one cannot be missing without anyone noticing."""

import re
from pathlib import Path

from opstend.api import browser_cache
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime

# Not stored for offline reading; a path stands for itself only.
OUTSIDE = {
    "secrets, keys and tokens": [
        "/api/secrets", "/api/secrets/access", "/api/secrets/applications", "/api/secrets/apps",
        "/api/secrets/apps/{}/values", "/api/data-key", "/api/tokens", "/api/tokens/settings",
        "/api/ai-keys", "/api/ai-keys/publication", "/api/approval-links/{}", "/api/identity/oidc",
        "/api/integrations", "/api/cluster/web-proof", "/api/core/move", "/api/core/move/proof",
    ],
    "logs": [
        "/api/events", "/api/audit/archive", "/api/adapter-builds", "/api/adapter-builds/{}",
        "/api/onboarding/tasks/{}", "/api/jobs/{}/panel-result",
        "/api/workloads/{}/access-diagnostics", "/api/diagnose/jobs/{}",
        "/api/diagnose/objects/{}",
    ],
    "the session, people and what they entered": [
        "/api/account/security", "/api/users", "/api/people/mine", "/api/people/sign-ins",
        "/api/push", "/api/notifications", "/api/subscriptions", "/api/subscriptions/mine",
        "/api/subscriptions/vault", "/api/directory", "/api/directory/vm",
        "/api/directory/groups/{}", "/api/settings/index", "/api/settings/changes/{}",
        "/api/zorec/settings", "/api/zorec/selection", "/api/workloads/{}/config",
        "/api/workloads/{}/config/export", "/api/workloads/{}/emergency",
        "/api/publications/sign-in-source",
    ],
    "places of copies and sources, with what signs in to them": [
        "/api/storage", "/api/offsite", "/api/offsite/copies", "/api/build-sources",
        "/api/network/sources/{}/firewall-api", "/api/network/sources/{}/firewall/policies",
    ],
    "asked of the outside world, or an application's own data": [
        "/api/catalog/look", "/api/catalog/discovery", "/api/catalog/discovery/repository",
        "/api/catalog/discovery/source", "/api/model-table/inspect", "/api/docs/search",
        "/api/workloads/{}/egress-probe", "/api/workloads/{}/panel",
        "/api/workloads/{}/panel/data/{}", "/api/disaster/copy", "/api/stream",
        "/api/jobs/{}/end",
    ],
}  # fmt: skip


def kept_patterns() -> list[re.Pattern[str]]:
    script = (Path(__file__).parents[1] / "web/public/sw.js").read_text()
    listed = script.split("const KEPT = [\n", 1)[1].split("\n];", 1)[0]
    return [re.compile(line.strip().removeprefix("/").removesuffix("/,")) for line in
            listed.splitlines()]  # fmt: skip


def test_every_address_is_stored_or_named_as_not():
    paths = build_app(Runtime(Config(), demo=True)).openapi()["paths"]
    reads = {
        re.sub(r"\{[^}]*\}", "{}", path)
        for path, methods in paths.items()
        if "get" in methods and path.startswith("/api/") and path != "/api/session"
    }
    patterns = kept_patterns()
    kept = {path for path in reads if any(p.search(path.replace("{}", "x")) for p in patterns)}
    outside = {path for paths_ in OUTSIDE.values() for path in paths_}
    assert not kept & outside, "stored, though named as not stored"
    assert not reads - kept - outside, "neither stored nor named as not stored"
    assert not outside - reads - {"/api/stream"}, "named, but not an address any more"
    for needed in ("/api/overview", "/api/workloads/{}/backups", "/api/workloads/{}/recovery"):
        assert needed in kept


def test_the_server_knows_the_same_list():
    assert [p.pattern for p in kept_patterns()] == browser_cache.OFFLINE
