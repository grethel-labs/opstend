"""Which services belong to the system, and what fills each slot."""

from fastapi.testclient import TestClient

from opstend import i18n
from opstend.api.app import build_app
from opstend.config import Config
from opstend.network import plantuml
from opstend.runtime import Runtime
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
