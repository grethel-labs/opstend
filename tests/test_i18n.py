"""The central catalogs are complete and consistent, and stored texts follow the reader."""

import ast
import json
import re
import string
from pathlib import Path

import pytest

from opstend import i18n
from opstend.core.jobs import Job, Step
from opstend.i18n import tr

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "src/opstend/locales"


def placeholders(text: str) -> set[str]:
    return {f for _, f, _, _ in string.Formatter().parse(text) if f}


def server_calls(name: str) -> list[list[str]]:
    """The leading text arguments of every call of `name` (tr, trn) in the server code."""
    found = []
    for path in (ROOT / "src/opstend").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == name
            ):
                texts = []
                for arg in node.args:
                    if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                        break
                    texts.append(arg.value)
                if texts:
                    found.append(texts)
    return found


def server_plurals() -> list[tuple[str, str]]:
    """(one, other) of every trn() call."""
    return [(c[0], c[1]) for c in server_calls("trn")]


WEB_TEXT = r'"(?:[^"\\]|\\.)*"'


def web_sources() -> list[str]:
    return [p.read_text() for ext in ("*.tsx", "*.ts") for p in (ROOT / "web/src").rglob(ext)]


def web_plurals() -> list[tuple[str, str]]:
    """(one, other) of every tn() call in the web app."""
    pattern = re.compile(rf"\btn\(\s*({WEB_TEXT}),\s*({WEB_TEXT})")
    return [
        (json.loads(m.group(1)), json.loads(m.group(2)))
        for text in web_sources()
        for m in pattern.finditer(text)
    ]


def server_templates() -> set[str]:
    found = {c[0] for c in server_calls("tr")}
    found.update(t for pair in server_plurals() for t in pair)
    # Texts of the curated application catalog are translated through the same catalogs.
    import yaml

    from opstend.workloads.catalog import texts

    for path in (ROOT / "src/opstend/catalog").glob("*.yaml"):
        found.update(texts(yaml.safe_load(path.read_text())))
    return found


def web_templates() -> set[str]:
    pattern = re.compile(rf"\bt\(\s*({WEB_TEXT})")
    found = {json.loads(m.group(1)) for text in web_sources() for m in pattern.finditer(text)}
    found.update(t for pair in web_plurals() for t in pair)
    return found


def test_every_text_is_translated_in_every_catalog():
    wanted = server_templates() | web_templates()
    assert len(wanted) > 100
    for path in LOCALES.glob("*.json"):
        catalog = json.loads(path.read_text())
        missing = sorted(wanted - catalog.keys())
        assert not missing, f"{path.name} lacks {len(missing)} texts, e.g. {missing[:5]}"


def test_placeholders_match():
    for path in LOCALES.glob("*.json"):
        for en, translated in json.loads(path.read_text()).items():
            assert placeholders(en) == placeholders(translated), (path.name, en)


def test_stored_texts_render_in_the_readers_language():
    job = Job(
        title=tr("Restart {service}", service="Sensors"),
        category="restart",
        target="x",
        steps=[Step(action="a", effect=tr("Shut down {guest}", guest="photos"))],
    )
    data = job.model_dump(mode="json")
    assert data["title"] == "Restart Sensors"
    assert i18n.localize(data, "de")["title"] == i18n.translate("Restart {service}", "de").format(
        service="Sensors"
    )
    assert i18n.localize(data, "de")["steps"][0]["effect"] == i18n.translate(
        "Shut down {guest}", "de"
    ).format(guest="photos")
    assert i18n.localize(data, "en")["title"] == "Restart Sensors"


def test_language_choice():
    assert i18n.pick("de-DE,de;q=0.9") == "de"
    assert i18n.pick("fr-FR") == "fr"
    assert i18n.pick("ja-JP") == "en", "anything else is English"
    assert i18n.pick(None, preferred="de") == "de"
    assert "en" in i18n.languages() and "de" in i18n.languages()


async def test_incident_reasons_are_translated_as_a_whole():
    """Regression (seen in the user guide): English sentences in the German web app."""
    from opstend.selfmanage.reconciler import both

    detail = both(tr("{failures} health checks in a row failed", failures=3), tr("Within policy."))
    german = i18n.localize({"detail": detail}, "de")["detail"]
    assert "health" not in german and "policy" not in german, german


@pytest.mark.parametrize("hour", [12, 2], ids=["by day", "at night"])
def test_the_german_web_app_gets_no_english_texts(hour, monkeypatch):
    """Every API text of the demo that has a German translation must arrive translated,
    whatever time the node thinks it is: the backups of the night make their own texts."""
    import time
    from datetime import UTC, datetime

    from opstend.selfmanage import reconciler

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 30, hour, 0, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(reconciler, "datetime", Clock)

    from fastapi.testclient import TestClient

    from opstend.api.app import build_app
    from opstend.config import Config
    from opstend.runtime import Runtime

    german = json.loads((LOCALES / "de.json").read_text())
    # Whole sentences without parameters, long enough not to be a name or a single word.
    english = {k for k, v in german.items() if k != v and "{" not in k and " " in k and len(k) > 12}

    def strings(value):
        if isinstance(value, dict):
            for item in value.values():
                yield from strings(item)
        elif isinstance(value, list):
            for item in value:
                yield from strings(item)
        elif isinstance(value, str):
            yield value

    paths = [
        "/api/overview",
        "/api/jobs",
        "/api/events",
        "/api/network",
        "/api/security",
        "/api/updates",
        "/api/cluster",
        "/api/hosts",
        "/api/guests",
        "/api/services",
        "/api/catalog",
        "/api/workloads",
        "/api/zorec/status",
        "/api/zorec/settings",
        "/api/proxmox",
        "/api/vpn",
        "/api/onboarding/vpn-plan",
        "/api/policy",
    ]
    rt = Runtime(Config(), demo=True, demo_delay=0.05)
    with TestClient(build_app(rt)) as client:
        client.get("/api/session", headers={"accept-language": "de"})
        time.sleep(6)  # the demo's self-management proposes and runs its first jobs
        found = []
        for path in paths:
            response = client.get(path)
            assert response.status_code == 200, path
            data = response.json()
            # The web app translates these two itself with t(variable).
            if path == "/api/cluster":
                data.pop("roles")
            if path == "/api/zorec/settings":
                data.pop("selection")
            for text in strings(data):
                hits = [e for e in english if text == e or (e.endswith(".") and e in text)]
                found += [f"{path}: {text[:90]}" for _ in hits]
    assert not found, "\n".join(sorted(set(found))[:25])


def test_formatted_times_survive_storing():
    """Regression: a stored "{start:%a %H:%M}" crashed when it was rendered again."""
    from datetime import UTC, datetime

    text = tr(
        "Waits for the window on {start:%a %H:%M}.", start=datetime(2026, 11, 29, 2, 0, tzinfo=UTC)
    )
    stored = json.loads(json.dumps(i18n.capture({"reason": text})))
    assert "02:00" in i18n.render(stored["reason"], "de")


def test_texts_stored_by_earlier_versions_never_break_a_page():
    """Regression (found in the lab): one old job made the whole job list fail."""
    old = {
        "t": "Waits for the window on {start:%a %H:%M}.",
        "p": {"start": "2026-11-29 02:00:00+00:00"},
    }
    assert "02:00" in i18n.render(old, "de") and "02:00" in i18n.render(old, "en")
    node = {
        "t": "{node_name} has not reported since {node_last_seen:%H:%M}",
        "p": {"node_name": "a", "node_last_seen": "2026-11-29T13:05:09.5+00:00"},
    }
    assert i18n.render(node, "en") == "a has not reported since 13:05"
    for broken in (
        {"t": "At {when:%H:%M}", "p": {"when": "soon"}},
        {"t": "Missing {thing}", "p": {}},
        {"t": "Odd {a.b} {0}", "p": {"a": 1}},
    ):
        assert isinstance(i18n.render(broken, "de"), str)
    assert i18n.render({"t": "At {when:%H:%M}", "p": {"when": "soon"}}, "en") == "At soon"


def test_a_text_built_again_from_a_stored_one_keeps_its_times():
    """An incident takes the stored sentence of a finding; its time must stay a time."""
    from datetime import UTC, datetime

    from opstend import i18n

    stored = i18n.tr(
        "down since {since:%Y-%m-%d %H:%M} UTC", since=datetime(2026, 12, 4, 7, 6, tzinfo=UTC)
    )
    again = i18n.I18nStr(str(stored), stored.template, stored.meta()["p"])
    assert i18n.render(again.meta(), "en") == "down since 2026-12-04 07:06 UTC"


def test_a_translated_text_can_be_copied():
    """Seen in the lab: the cluster copies every message it sends (`dataclasses.asdict`),
    and a translated text could not be copied, so nothing reached the followers."""
    import copy

    said = i18n.tr("{count} minutes", count=3)
    for again in (copy.copy(said), copy.deepcopy(said), copy.deepcopy({"m": [said]})["m"][0]):
        assert again == said and isinstance(again, i18n.I18nStr)
        assert again.meta() == said.meta()


def test_a_text_cleared_after_storing_is_not_shown_from_its_old_template():
    """Seen in the lab: after the kill switch went off, a waiting job still said "Paused:
    the kill switch is on." in every language, because its message was cleared to plain
    text while the template of the old message stayed in the job's `i18n` map."""
    job = Job(title=tr("Paused: the kill switch is on."), category="patch", target="t")
    job.message = tr("Paused: the kill switch is on.")
    job.remember_texts("title", "message")
    stored = Job.model_validate(json.loads(json.dumps(job.model_dump(mode="json"))))
    for lang in i18n.languages():
        stored.remember_texts("title", "message")  # saved again as loaded: nothing lost
        shown = i18n.localize(stored.model_dump(mode="json"), lang)
        assert shown["message"] == shown["title"] == i18n.render(job.i18n["title"], lang)
    stored.message = ""
    stored.remember_texts("title", "message")
    for lang in i18n.languages():
        shown = i18n.localize(stored.model_dump(mode="json"), lang)
        assert shown["message"] == ""
        assert shown["title"] == i18n.render(job.i18n["title"], lang)
    stored.message = "Something a person wrote"
    stored.remember_texts("message")
    assert i18n.localize(stored.model_dump(mode="json"), "de")["message"] == stored.message


def test_a_stored_template_cannot_ask_for_huge_widths_or_attributes():
    """A text map in stored data can come from a request (a job's step parameters, for
    example). Rendering it must neither allocate without bound nor reach into objects."""
    wide = {"t": "{a:>99999999}", "p": {"a": "1"}}
    probe = {"t": "{a.__class__}", "p": {"a": "1"}}
    indexed = {"t": "{a[0]}", "p": {"a": "xy"}}
    for lang in i18n.languages():
        assert len(i18n.render(wide, lang)) < 1000
        assert "<class" not in i18n.render(probe, lang)
        assert i18n.render(indexed, lang) != "x"
    nested: dict = {"t": "{a}" * 50, "p": {"a": "x" * 1000}}
    for _ in range(6):
        nested = {"t": "{a}" * 50, "p": {"a": {"__i18n__": nested}}}
    assert len(i18n.render(nested, "en")) <= i18n.LONGEST


def test_only_templates_of_opstend_are_rendered_from_stored_data():
    """A request may store any `i18n` map next to its data: OpsTend renders only texts it
    wrote itself and otherwise shows the stored text as it is."""
    data = {
        "note": "as stored",
        "i18n": {"note": {"t": "{a:>20} by someone", "p": {"a": "1"}}},
    }
    assert i18n.localize(data, "de")["note"] == "as stored"
    known = {"title": "x", "i18n": {"title": {"t": "Restart {service}", "p": {"service": "a"}}}}
    assert i18n.localize(known, "de")["title"] == i18n.translate("Restart {service}", "de").format(
        service="a"
    )


def test_formats_opstend_uses_still_work():
    from datetime import UTC, datetime

    at = datetime(2026, 12, 4, 7, 6, tzinfo=UTC)
    assert i18n.render({"t": "{a:.1f} {b:.1%} {c:%Y-%m-%d %H:%M}", "p": {}}, "en")
    assert tr("{free:.1f}", free=2.25) == "2.2"
    said = tr("down since {since:%Y-%m-%d %H:%M} UTC", since=at)
    assert said == "down since 2026-12-04 07:06 UTC"
