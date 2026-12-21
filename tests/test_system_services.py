"""Which services belong to the system, and what fills each slot."""

import json

import pytest
from fastapi.testclient import TestClient

from opstend import i18n, secretstore, system_services, vulndata
from opstend.api.app import build_app
from opstend.config import Config
from opstend.network import plantuml
from opstend.runtime import Runtime
from opstend.secrets import HELD_OUTSIDE
from opstend.security import fleet
from opstend.system_services import Slot


def test_every_slot_is_shown_with_its_provider_and_unbuilt_ones_say_so():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as web:
        web.get("/api/session")
        slots = {s["slot"]: s for s in web.get("/api/system-services").json()}
        assert set(slots) == set(Slot)
        # OpenBao, run by OpsTend, holds the secrets: there is no built-in twin.
        assert slots["secrets"]["provider"] == "managed"
        assert slots["secrets"]["applications"][0]["id"] == "openbao"
        assert slots["storage"]["provider"] == "planned", "not built must not look built"
        assert slots["ai-model"]["provider"] == "none"
        push = slots["notifications"]
        assert push["provider"] == "managed" and push["applications"][0]["id"] == "push"

        roles = {w["id"]: w["role"] for w in web.get("/api/workloads").json()}
        assert roles["push"] == "system" and roles["kuma"] == "app"


def test_the_map_colours_system_services_and_applications_apart():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as web:
        web.get("/api/session")
        source = web.get("/api/network/topology?layers=physical,network").json()["source"]
        assert plantuml.FILL["system"] in source and plantuml.FILL["app"] in source


def test_trouble_keeps_its_signal_colour():
    assert len({plantuml.FILL[k] for k in ("ok", "warning", "critical", "system", "app")}) == 5
    dark = plantuml.FILL_DARK
    assert len({dark[k] for k in ("ok", "warning", "critical", "system", "app")}) == 5


def test_slot_names_follow_the_readers_language_and_core_services_are_system():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as web:
        web.get("/api/session", headers={"accept-language": "de"})
        german = web.get("/api/system-services", headers={"accept-language": "de"}).json()
        titles = {s["slot"]: s["title"] for s in german}
        assert titles["secrets"] == i18n.translate("Secrets", "de")
        assert titles["storage"] == i18n.translate("Shared storage", "de")
        source = web.get(
            "/api/network/topology?layers=physical,network", headers={"accept-language": "de"}
        ).json()["source"]
        zorec = next(line for line in source.split("\n") if 'rectangle "zorec' in line)
        assert plantuml.FILL["system"] in zorec and i18n.translate("System service", "de") in zorec


# -- every configuration says what really fills the slot --------------------------------


@pytest.fixture
def rt():
    runtime = Runtime(Config(), demo=True, demo_delay=0.0)
    # The secrets these tests count are their own (the demo keeps those of Media library).
    for doc in runtime.store.list("secret"):
        runtime.store.delete("secret", doc["id"])
    return runtime


def slot(rt, name):
    return next(s for s in system_services.overview(rt) if s["slot"] == name)


def install(rt, adapter, wid, host="linux:host-b", state="running"):
    """An application OpsTend runs, from a curated adapter."""
    found = rt.adapters()[adapter]
    required = [s for s in found.settings if s.required and s.default is None]
    values = {s.name: "x" for s in required if s.type != "secret"}
    secrets = {s.name: f"{wid}-{s.name}" for s in found.settings if s.type == "secret"}
    w = found.instantiate(wid, wid, values, secrets)
    w.host_id, w.state = host, state
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    return w


def in_use(found):
    return {a["id"]: a["in_use"] for a in found["applications"]}


def test_secrets_built_in(rt):
    rt.store.set_meta(
        secretstore.CONFIG, secretstore.Settings(provider="builtin").model_dump_json()
    )
    found = slot(rt, "secrets")
    assert found["provider"] == "builtin" and "encrypted in the cluster" in found["detail"]
    assert found["link"] == "/settings?tab=secrets"


def test_secrets_in_openbao_run_by_opstend_name_its_host_and_the_way_in(rt):
    install(rt, "openbao", "openbao-1", host="linux:nuc-c")
    settings = {"provider": "managed", "address": "https://10.20.10.13:8200",
                "workload": "openbao-1", "active": True}  # fmt: skip
    rt.store.set_meta("secrets.provider", json.dumps(settings))
    found = slot(rt, "secrets")
    assert found["provider"] == "managed"
    assert "OpenBao" in found["detail"] and "nuc-c" in found["detail"]
    assert "built-in store" in found["detail"], "OpsTend's own way in stays built in"
    assert in_use(found)["openbao-1"] is True


def test_secrets_in_your_own_openbao_or_vault(rt):
    settings = {"provider": "external", "address": "https://vault.example:8200", "active": True}
    rt.store.set_meta("secrets.provider", json.dumps(settings))
    found = slot(rt, "secrets")
    assert found["provider"] == "external" and "vault.example" in found["detail"]
    assert "built-in store" in found["detail"]


def test_openbao_preparing_does_not_count_as_the_active_secrets_provider(rt):
    install(rt, "openbao", "openbao-1", host="linux:nuc-c")
    settings = {"provider": "managed", "address": "https://10.20.10.13:8200",
                "workload": "openbao-1", "active": False}  # fmt: skip
    rt.store.set_meta("secrets.provider", json.dumps(settings))
    found = slot(rt, "secrets")
    assert found["provider"] == "none" and "being set up" in found["detail"]
    assert in_use(found)["openbao-1"] is False


def test_secrets_half_moved_say_how_many_are_left(rt):
    settings = {"provider": "external", "address": "https://vault.example:8200", "active": True}
    rt.store.set_meta("secrets.provider", json.dumps(settings))
    for n, held in enumerate([HELD_OUTSIDE, HELD_OUTSIDE, None]):
        doc = {"id": f"s{n}", "owner": "workload/kuma", "held": held}
        rt.store.put("secret", f"s{n}", doc)
    assert "1 of 3" in slot(rt, "secrets")["detail"]


def test_identity_own_accounts_only(rt):
    found = slot(rt, "identity")
    assert found["provider"] == "builtin" and "own accounts" in found["detail"]


def test_identity_through_an_oidc_provider_keeps_own_accounts_for_emergencies(rt):
    oidc = {"enabled": True, "issuer": "https://login.example/realms/home",
            "client_id": "opstend", "admins": ["ops"], "label": "Keycloak"}  # fmt: skip
    rt.store.set_meta("identity.oidc", json.dumps(oidc))
    found = slot(rt, "identity")
    assert found["provider"] == "external"
    assert "Keycloak" in found["detail"] and "login.example" in found["detail"]
    assert "own accounts stay" in found["detail"], "the emergency way in"


def test_identity_provider_that_opstend_runs_is_managed_and_listed(rt):
    # Any application OpsTend runs may be the provider; here one that publishes 8200.
    install(rt, "openbao", "sso", host="linux:pi-sensor")
    oidc = {"enabled": True, "issuer": "https://10.20.30.21:8200/realms/home",
            "client_id": "opstend", "admins": ["ops"]}  # fmt: skip
    rt.store.set_meta("identity.oidc", json.dumps(oidc))
    found = slot(rt, "identity")
    assert found["provider"] == "managed" and in_use(found) == {"sso": True}
    # Another port on the same host is not that application.
    oidc["issuer"] = "https://10.20.30.21:9443"
    rt.store.set_meta("identity.oidc", json.dumps(oidc))
    assert slot(rt, "identity")["provider"] == "external"


def test_backups_without_a_copy_outside_the_fleet_say_so(rt):
    from opstend.workloads import locations as loc

    rt.store.set_meta(loc.RULES, json.dumps({"backup": {"targets": []}}))
    found = slot(rt, "backups")
    assert found["provider"] == "builtin" and "another host" in found["detail"]
    assert "No copy outside the fleet" in found["detail"]
    assert found["link"] == "/settings?tab=storage"


def test_backups_slot_lists_every_target(rt):
    from opstend.workloads import locations as loc

    made = [
        ("a", "Cellar NAS", "webdav", {"url": "https://nas.example.com/dav", "path": "/b"}),
        ("b", "Offsite box", "sftp", {"host": "192.0.2.7", "user": "u", "path": "/srv"}),
    ]
    for ident, name, kind, target in made:
        found = loc.Location(id=ident, name=name, kind=kind, target=target)
        rt.store.put(loc.KIND, ident, found.model_dump(mode="json"))
    wanted = [{"location": ident, "keep": {}} for ident, *_ in made]
    rt.store.set_meta(loc.RULES, json.dumps({"backup": {"targets": wanted}}))
    found = slot(rt, "backups")
    assert "A copy goes outside the fleet, encrypted, to Cellar NAS (webdav)." in found["detail"]
    assert "A copy goes outside the fleet, encrypted, to Offsite box (sftp)." in found["detail"]
    assert "No copy outside" not in found["detail"]
    assert found["link"] == "/settings?tab=storage"


def test_backups_with_a_single_host_stay_on_it(rt):
    for n in rt.store.list("node"):
        if n["host_id"] != "linux:host-b":
            rt.store.delete("node", n["id"])
    assert "same host" in slot(rt, "backups")["detail"]


def notify(rt, **channel):
    rt.store.set_meta("notifications", json.dumps({"enabled": True, **channel}))


def test_email_is_not_shown_as_ntfy(rt):
    # The address of ntfy stays in the settings after switching to e-mail.
    notify(rt, kind="email", url="https://ntfy.sh", smtp_host="mail.example",
           mail_from="a@mail.example", mail_to="b@mail.example")  # fmt: skip
    found = slot(rt, "notifications")
    assert found["provider"] == "external"
    assert "mail.example" in found["detail"] and "ntfy" not in found["detail"]
    assert "E-mail" in found["detail"]


def test_ntfy_and_webhooks_name_their_server(rt):
    notify(rt, kind="ntfy", url="https://ntfy.example", topic="alerts")
    found = slot(rt, "notifications")
    assert "ntfy" in found["detail"] and "ntfy.example" in found["detail"]
    assert "alerts" not in found["detail"], "the topic is as good as a password on ntfy.sh"
    notify(rt, kind="webhook", url="https://hooks.example/in")
    assert "webhook" in slot(rt, "notifications")["detail"].lower()


def test_ntfy_run_by_opstend_is_managed_also_through_its_public_name(rt):
    notify(rt, kind="ntfy", url="https://push.workshop.example", topic="alerts")
    found = slot(rt, "notifications")
    assert found["provider"] == "managed" and in_use(found) == {"push": True}


def test_an_incomplete_channel_sends_nothing(rt):
    notify(rt, kind="ntfy", url="https://ntfy.example", topic="")
    found = slot(rt, "notifications")
    # The demo runs an ntfy server that offers the slot: installed, but not used.
    assert found["provider"] == "managed" and in_use(found) == {"push": False}
    assert "Nothing is sent" in found["detail"]


def test_web_push_alone_counts(rt):
    rt.store.put("push_subscription", "b1", {"id": "b1", "user": "admin"})
    found = slot(rt, "notifications")
    assert "Browsers" in found["detail"] and "1" in found["detail"]


def ai(rt, active, fallback=None, providers=()):
    settings = {"enabled": True, "providers": list(providers), "active": active,
                "fallback": fallback, "capabilities": {"answer": True, "external": True}}  # fmt: skip
    rt.store.set_meta("zorec", json.dumps(settings))


def provider(pid, url, model):
    return {"id": pid, "label": pid, "kind": "openai", "url": url, "model": model}


def test_ai_model_none(rt):
    found = slot(rt, "ai-model")
    assert found["provider"] == "none"


def test_ai_model_external_names_where_it_runs(rt):
    ai(rt, "cloud", providers=[provider("cloud", "https://api.example/v1", "big")])
    found = slot(rt, "ai-model")
    assert found["provider"] == "external"
    assert "big" in found["detail"] and "api.example" in found["detail"]


def test_ai_model_service_run_by_opstend(rt):
    install(rt, "inference", "inference", host="linux:host-b")
    ai(rt, "inference", providers=[provider("inference", "https://10.20.10.12:9444/v1", "q")])
    rt.store.set_meta("model-service.managed", json.dumps(
        {"workload": "inference", "provider": "inference", "model": "q"}))  # fmt: skip
    found = slot(rt, "ai-model")
    assert found["provider"] == "managed" and "host-b" in found["detail"]
    assert in_use(found) == {"inference": True}


def test_an_installed_model_service_zorec_does_not_use_is_listed_as_unused(rt):
    install(rt, "inference", "inference", host="linux:host-b")
    install(rt, "inference-gateway-remote", "gateway", host="linux:nuc-c")
    ai(rt, "cloud", fallback="gw", providers=[
        provider("cloud", "https://api.example/v1", "big"),
        provider("gw", "https://10.20.10.13:9445/v1", "codex:default")])  # fmt: skip
    found = slot(rt, "ai-model")
    assert found["provider"] == "external"
    assert in_use(found) == {"inference": False, "gateway": True}, "the fallback is in use"
    assert "codex:default" in found["detail"]


def test_vulnerability_data_run_by_opstend_lists_it_and_says_when_it_is_down(rt):
    install(rt, "advisories", "advisories", host="linux:nuc-c")
    settings = {"provider": "managed", "address": "https://10.20.10.13:8444",
                "workload": "advisories"}  # fmt: skip
    rt.store.set_meta("vulnerability-data.provider", json.dumps(settings))
    found = slot(rt, "vulnerability-data")
    assert found["provider"] == "managed" and in_use(found) == {"advisories": True}
    assert "nuc-c" in found["detail"] and "not running" not in found["detail"]
    install(rt, "advisories", "advisories", host="linux:nuc-c", state="stopped")
    found = slot(rt, "vulnerability-data")
    assert "not running" in found["detail"]
    assert found["applications"][0]["state"] == "stopped"


def test_vulnerability_data_says_when_a_connected_service_stopped_answering(rt):
    rt.store.set_meta(
        vulndata.CONFIG,
        vulndata.Settings(
            provider="external", address="https://advisories.example"
        ).model_dump_json(),
    )
    rt.store.set_meta(
        fleet.STATE,
        json.dumps({"unreachable_since": "2026-12-06T09:00:00+00:00", "problem": "No connection"}),
    )
    found = slot(rt, "vulnerability-data")
    assert found["provider"] == "external"
    assert (
        "Vulnerability data unavailable since 2026-12-06 09:00 UTC: No connection"
        in found["detail"]
    )


def test_installed_advisories_are_not_the_provider_until_connected(rt):
    install(rt, "advisories", "advisories")
    rt.store.set_meta(
        vulndata.CONFIG,
        vulndata.Settings(
            provider="none", chosen=True, since="2026-12-06T09:00:00+00:00"
        ).model_dump_json(),
    )
    found = slot(rt, "vulnerability-data")
    assert found["provider"] == "none" and in_use(found)["advisories"] is False
    assert "Unavailable since 2026-12-06 09:00 UTC" in found["detail"]


def node(rt, nid, address, external=True):
    labels = {"external": "yes"} if external else {}
    doc = {"id": nid, "name": nid, "address": address, "state": "healthy", "labels": labels}
    rt.store.put("node", nid, doc)


def vpn(rt, peers):
    doc = {"id": "site", "subnet": "10.31.0.0/24", "hub_node": "node-nuc-c",
           "vip": "10.20.10.250/24", "endpoint": "10.20.10.250:51820", "public_key": "k",
           "peers": peers}  # fmt: skip
    rt.store.put("vpn", "site", doc)


def test_remote_access_not_set_up(rt):
    for n in rt.store.list("node"):
        rt.store.put("node", n["id"], {**n, "labels": {}})
    assert slot(rt, "remote-access")["provider"] == "none"


def test_remote_access_through_opstends_wireguard_counts_its_hosts(rt):
    node(rt, "far", "10.31.0.2")
    vpn(rt, [{"name": "far", "public_key": "p", "address": "10.31.0.2",
              "direction": "peer_dials", "node_id": "far"}])  # fmt: skip
    found = slot(rt, "remote-access")
    assert found["provider"] == "builtin" and "nuc-c" in found["detail"]
    assert "own" not in found["detail"]


def test_remote_access_through_your_own_vpn(rt):
    node(rt, "far", "100.64.0.7")
    found = slot(rt, "remote-access")
    assert found["provider"] == "external" and "yourself" in found["detail"]


def test_remote_access_both_ways_says_both(rt):
    node(rt, "far", "10.31.0.2")
    node(rt, "tailnet", "100.64.0.7")
    vpn(rt, [{"name": "far", "public_key": "p", "address": "10.31.0.2",
              "direction": "peer_dials", "node_id": "far"}])  # fmt: skip
    found = slot(rt, "remote-access")
    assert found["provider"] == "builtin" and "of your own" in found["detail"]


def test_public_entry_lists_its_caddy_as_in_use(rt):
    found = slot(rt, "public-entry")
    assert found["provider"] == "managed" and in_use(found) == {"entry": True}


def test_an_application_whose_adapter_is_gone_still_counts_by_what_it_was_installed_from(rt):
    w = install(rt, "advisories", "mirror")
    doc = {**w.model_dump(mode="json"), "adapter": "advisories-old"}
    rt.store.put("workload", w.id, doc)
    found = slot(rt, "vulnerability-data")
    assert "mirror" in in_use(found)


def test_every_slot_text_is_in_every_language(rt):
    # Every configuration above uses only translated texts (tests/test_i18n.py checks the
    # catalogs); here the page itself is read in each language.
    ai(rt, "cloud", providers=[provider("cloud", "https://api.example/v1", "big")])
    notify(rt, kind="email", smtp_host="mail.example", mail_from="a@mail.example",
           mail_to="b@mail.example")  # fmt: skip
    with TestClient(build_app(rt)) as web:
        for lang in ("de", "es", "fr", "it"):
            web.get("/api/session", headers={"accept-language": lang})
            shown = web.get("/api/system-services", headers={"accept-language": lang}).json()
            english = {s["slot"]: s["detail"] for s in system_services.overview(rt)}
            for s in shown:
                if s["slot"] not in ("time",):
                    assert s["detail"] != english[s["slot"]] or not english[s["slot"]], (lang, s)


def test_container_host_preparation_failure_is_shown_by_both_default_services(rt):
    from opstend.core.jobs import Job, Step
    from opstend.workloads.hostprep import PackageFailure
    from opstend.workloads.prep_diagnostics import message

    error = message(PackageFailure.REPOSITORY_ACCESS, "cn-test")
    rt.store.set_meta(
        secretstore.CONFIG, secretstore.Settings(provider="managed").model_dump_json()
    )
    rt.store.set_meta(vulndata.CONFIG, vulndata.Settings().model_dump_json())
    for target, key in [(secretstore.TARGET, None), (vulndata.TARGET, vulndata.INSTALL_KEY)]:
        job = Job(
            title="Set up service",
            category="system",
            target=target,
            idempotency_key=key,
            state="failed",
            steps=[
                Step(
                    action="workload.deploy",
                    state="failed",
                    error=error,
                    i18n=i18n.capture({"error": error}),
                )
            ],
        )
        rt.store.put("job", job.id, job)
    for name in ("secrets", "vulnerability-data"):
        assert error in slot(rt, name)["detail"]

    retry = Job(
        title="Retry service setup",
        category="system",
        target=vulndata.TARGET,
        idempotency_key=vulndata.INSTALL_KEY,
        state="awaiting_approval",
    )
    rt.store.put("job", retry.id, retry)
    detail = slot(rt, "vulnerability-data")["detail"]
    assert error in detail and "waits for your approval" in detail


def test_the_password_manager_slot_counts_as_used_once_opstend_reads_from_it(rt):
    assert slot(rt, "password-manager")["provider"] == "none"

    install(rt, "vaultwarden", "safe")
    found = slot(rt, "password-manager")
    assert found["provider"] == "managed" and in_use(found) == {"safe": False}
    assert "does not read" not in found["detail"] and "nothing uses it yet" in found["detail"]

    pinned = {"organisation": "OpsTend", "organisation_id": "made-up"}
    rt.store.apply({"op": "meta", "key": "subscriptions_vault", "value": json.dumps(pinned)})
    found = slot(rt, "password-manager")
    assert found["provider"] == "managed" and in_use(found) == {"safe": True}
    assert "OpsTend" in found["detail"] and "safe" in found["detail"]
