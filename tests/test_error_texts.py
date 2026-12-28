"""An exception without a message (`httpx.ConnectTimeout` often has none) left a job step
without an error and the API with a bare 500."""

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend import i18n
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime

ASKED = httpx.Request("GET", "https://registry.example.org/v2/")


@pytest.mark.parametrize(
    ("exc", "told"),
    [
        (
            httpx.ConnectTimeout("", request=ASKED),
            "registry.example.org does not answer (time-out).",
        ),
        (
            httpx.ReadTimeout("timed out", request=ASKED),
            "registry.example.org does not answer (time-out).",
        ),
        (
            httpx.ConnectError("", request=ASKED),
            "registry.example.org does not answer (ConnectError).",
        ),
        (httpx.ConnectTimeout(""), "Nothing answered in time (time-out)."),  # no request is known
        (TimeoutError(), "Nothing answered in time (time-out)."),
        (RuntimeError(), "It failed without saying why (RuntimeError)."),
        (RuntimeError("  "), "It failed without saying why (RuntimeError)."),
    ],
)
def test_an_error_is_never_told_with_nothing(exc, told):
    assert i18n.said(exc) == told


def test_an_error_with_a_message_stays_as_it_is():
    assert i18n.said(ValueError("no such image")) == "no such image"


def test_a_server_that_does_not_answer_is_named_by_the_api(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt), raise_server_exceptions=False) as client:
        client.get("/api/session")

        def silent():
            raise httpx.ConnectTimeout("", request=ASKED)

        monkeypatch.setattr(rt, "fleet", silent)
        answer = client.get("/api/guests", headers={"accept-language": "en"})
    assert answer.status_code == 502, answer.text
    assert answer.json() == {"detail": "registry.example.org does not answer (time-out)."}
