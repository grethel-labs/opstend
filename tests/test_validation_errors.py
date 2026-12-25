"""A request that does not fit is refused without repeating what it carried.

Bodies hold passwords, private keys and tokens. A refusal names the fields and why they
do not fit, never their values: an answer can end up in proxy logs, in a browser's
developer tools and in what a model is shown.
"""

import json
import re

import pytest
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from opstend.api import validation
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime

MARKER = "MARKER-7f3a-secret"


@pytest.fixture(scope="module")
def admin():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    app = build_app(rt)
    with TestClient(app) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        yield app, client


def fields(route: APIRoute) -> list[str]:
    """The names a body of this route may hold (its top level)."""
    field = route.body_field
    if field is None:
        return []
    schema = field.field_info.annotation
    found = getattr(schema, "model_fields", None)
    if found is not None and len(route.dependant.body_params) == 1:
        return [f.alias or name for name, f in found.items()]
    return [p.alias for p in route.dependant.body_params]


def unfit(route: APIRoute, body: object) -> bool:
    """Whether this body is refused before the route runs: only such bodies are sent."""
    field = route.body_field
    assert field is not None
    _, errors = field.validate(body, {}, loc=("body",))
    return bool(errors)


def bodies(names: list[str]) -> list[object]:
    return [
        [dict.fromkeys(names, MARKER)],  # not an object at all
        {name: {"value": MARKER} for name in names},  # objects where text is expected
        {name: [MARKER] for name in names},  # lists where text is expected
        dict.fromkeys(names, MARKER),  # text where numbers or choices are expected
    ]


def writes(app):
    for route in app.routes:
        if isinstance(route, APIRoute) and route.body_field is not None:
            for method in sorted(route.methods & {"POST", "PUT", "PATCH"}):
                yield method, route


def test_a_refused_body_is_never_repeated_in_the_answer(admin):
    app, client = admin
    leaked, refused = [], 0
    for method, route in writes(app):
        url = re.sub(r"\{[^}]+\}", "x", route.path)
        for body in bodies(fields(route)):
            if not unfit(route, body):
                continue
            r = client.request(method, url, json=body)
            if r.status_code != 422:
                continue
            refused += 1
            if MARKER in r.text:
                leaked.append(f"{method} {route.path}: {r.text[:120]}")
    assert refused > 300, "the test reached too few routes"
    assert not leaked, "\n".join(leaked)


def test_one_handler_answers_for_every_refused_body(admin):
    app, client = admin
    assert app.exception_handlers.get(RequestValidationError) is not None
    r = client.post(
        "/api/onboarding/linux",
        json={"password": MARKER, "private_key": MARKER, "port": "not a number"},
    )
    assert r.status_code == 422 and MARKER not in r.text
    detail = r.json()["detail"]
    assert detail and all(set(e) == {"loc", "type", "msg"} for e in detail)
    assert any(e["loc"][-1] == "port" for e in detail)


def test_the_setup_from_a_copy_names_only_fields(admin):
    _, client = admin
    r = client.post("/api/setup/outside/copies", json={"password": MARKER, "target": MARKER})
    assert r.status_code == 422 and MARKER not in r.text
    assert "target" in json.dumps(r.json()["detail"])


def test_no_other_module_registers_a_handler_for_refused_bodies():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "src" / "opstend"
    found = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if "exception_handler(RequestValidationError" in p.read_text()
        or "add_exception_handler(RequestValidationError" in p.read_text()
    ]
    assert found == ["api/validation.py"], found


def test_a_check_that_quotes_the_refused_value_does_not_repeat_it():
    from opstend.api.validation import errors

    found = errors(
        [
            {
                "loc": ("body", "address"),
                "type": "value_error",
                "input": MARKER,
                "msg": f"Value error, Expected 4 octets in '{MARKER}'",
            },
            {
                "loc": ("body", "port"),
                "type": "value_error",
                "input": {"a": ["xy"]},
                "msg": "Value error, 'xy' is not a port",
            },
        ]
    )
    assert MARKER not in str(found) and "'xy'" not in str(found)
    assert found[0]["msg"] == "Expected 4 octets in '…'"
    assert set(found[0]) == {"loc", "type", "msg"}


CLOSED = (
    "only OpsTend reads this area (subscription credentials, the secrets of services such as "
    "its own sign-in to Vaultwarden); no node is given it. Give the node an area of your own "
    "under opstend/ instead, or let the application that needs it run on that node."
)


# "services" stands in the sentence itself: taking out what was sent must not reach it.
@pytest.mark.parametrize("area", ["services/", "services", "Services//advisories"])
def test_a_closed_area_is_refused_with_the_sentence_alone(admin, area):
    _app, client = admin
    r = client.post("/api/secrets/grants", json={"node": "n1", "area": area})
    assert r.status_code == 422
    assert [e["msg"] for e in r.json()["detail"]] == [CLOSED]


def test_the_sentence_of_a_closed_area_is_told_in_the_readers_language(admin):
    app, _client = admin
    reader = TestClient(app)  # a sign-in of its own: the language is the session's
    csrf = reader.get("/api/session", headers={"accept-language": "de"}).json()["csrf"]
    r = reader.post(
        "/api/secrets/grants",
        json={"node": "n1", "area": "services/"},
        headers={"x-csrf-token": csrf},
    )
    (msg,) = [e["msg"] for e in r.json()["detail"]]
    assert msg.startswith("Diesen Bereich liest nur OpsTend")


def test_no_refusal_of_our_own_checks_starts_with_pydantics_words():
    found = [{"loc": ("body", "password"), "type": "value_error",
              "msg": "Value error, passwords need at least 12 characters", "input": "x"}]  # fmt: skip
    assert validation.errors(found)[0]["msg"] == "passwords need at least 12 characters"


AREA_SENTENCE = (
    "An area is one to five names separated by slashes, for example shared/backup/. Each "
    "name starts with a lowercase letter or a digit, has at most 41 characters, and uses only "
    "lowercase letters, digits, dots, hyphens and underscores."
)


@pytest.mark.parametrize("area", ["Shared/Backup/", "/shared", "shared//backup", "a b", ""])
def test_a_malformed_area_says_what_an_area_looks_like(admin, area):
    _app, client = admin
    r = client.post("/api/secrets/grants", json={"node": "n1", "area": area})
    assert r.status_code == 422
    assert [e["msg"] for e in r.json()["detail"]] == [AREA_SENTENCE]


@pytest.mark.parametrize(
    ("body", "sentence"),
    [
        ({"reason": "x" * 201}, "The reason may have at most 200 characters."),
        ({"access": "all"}, "Choose whether the node may only read, or read and change."),
        ({"node": "x" * 101}, "Choose a node from the list."),
    ],
)
def test_the_other_fields_of_a_grant_answer_in_sentences(admin, body, sentence):
    _app, client = admin
    r = client.post("/api/secrets/grants", json={"node": "n1", "area": "shared/", **body})
    assert r.status_code == 422
    assert [e["msg"] for e in r.json()["detail"]] == [sentence]


def test_the_sentence_of_a_malformed_area_is_told_in_the_readers_language(admin):
    app, _client = admin
    reader = TestClient(app)
    csrf = reader.get("/api/session", headers={"accept-language": "de"}).json()["csrf"]
    r = reader.post(
        "/api/secrets/grants",
        json={"node": "n1", "area": "A"},
        headers={"x-csrf-token": csrf},
    )
    (msg,) = [e["msg"] for e in r.json()["detail"]]
    assert msg.startswith("Ein Bereich besteht")
