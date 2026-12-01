"""`/metrics` in the Prometheus text format, for monitoring systems."""

import re

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime

SAMPLE = re.compile(
    r'^[a-zA-Z_:][a-zA-Z0-9_:]*(\{([a-zA-Z_][a-zA-Z0-9_]*="([^"\\\n]|\\["\\n])*",?)*\})? '
    r"-?[0-9.eE+-]+$"
)


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        yield c


def test_every_line_follows_the_text_format_and_each_family_is_declared(client):
    token = client.post("/api/tokens", json={"name": "prom", "role": "viewer", "days": 1}).json()
    answer = TestClient(client.app).get(
        "/metrics", headers={"authorization": f"Bearer {token['token']}"}
    )
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/plain; version=0.0.4")
    declared, seen = set(), set()
    for line in answer.text.splitlines():
        if line.startswith("# TYPE "):
            name, kind = line.split()[2:4]
            assert kind in ("gauge", "counter") and name not in declared
            assert kind != "counter" or name.endswith("_total")
            declared.add(name)
        elif not line.startswith("# HELP "):
            assert SAMPLE.match(line), line
            seen.add(re.split(r"[{ ]", line, maxsplit=1)[0])
    assert seen <= declared
    text = answer.text
    assert 'opstend_node_is_leader{node="' in text
    assert re.search(
        r'^opstend_host_healthy\{host="[^"]+",site="[^"]+",platform="(linux|proxmox)"\} [01]$',
        text,
        re.M,
    )
    assert re.search(r'^opstend_findings\{severity="critical"\} \d+$', text, re.M)


def test_it_needs_an_api_token_or_a_session():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        assert c.get("/metrics", headers={"authorization": "Bearer ot_x_y"}).status_code == 401


def test_label_values_are_escaped():
    from opstend.metrics import Exposition

    out = Exposition()
    out.family("x", "gauge", "h", [({"name": 'a"b\\c\nd'}, 1)])
    assert out.lines[-1] == 'x{name="a\\"b\\\\c\\nd"} 1'
    assert SAMPLE.match(out.lines[-1])


def test_numbers_keep_all_their_digits():
    from opstend.metrics import Exposition

    out = Exposition()
    out.family("t", "gauge", "h", [({}, 1796030000.123), ({}, 1796030001), ({}, 0.25)])
    assert out.lines[-3:] == ["t 1796030000.123", "t 1796030001", "t 0.25"]


def test_prometheus_s_own_checker_accepts_it(client, tmp_path):
    """CI sets PROMTOOL; it found a wrong counter and rounded timestamps."""
    import os
    import subprocess

    promtool = os.environ.get("PROMTOOL")
    if not promtool:
        pytest.skip("promtool is not here; CI runs it")
    text = client.get("/metrics").text
    done = subprocess.run(
        [promtool, "check", "metrics"], input=text, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stdout + done.stderr
