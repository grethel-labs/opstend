"""The recorder of the online demo: it writes the keys the web app looks answers up by
(web/src/demo/online.ts), and records in-process from a fresh demo.
"""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def recorder():
    spec = importlib.util.spec_from_file_location("online_demo", ROOT / "scripts/online_demo.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# What key() in web/src/demo/online.ts makes of each path (computed there).
KEYS = [
    (
        "/api/network/topology?layers=physical,access&clients=true&dark=false",
        "/api/network/topology?clients=true&dark=false&layers=access%2Cphysical",
    ),
    ("/api/hosts/linux%3Aedge-01", "/api/hosts/linux:edge-01"),
    (
        "/api/model-service/choices?host=pve%3Ahome%3Anode%3Anuc-a",
        "/api/model-service/choices?host=pve%3Ahome%3Anode%3Anuc-a",
    ),
    ("/x?b=1&a=2&layers=z,y&a=1", "/x?a=2&a=1&b=1&layers=y%2Cz"),
    ("/x?q=a b*~!(')%C3%A4", "/x?q=a+b*%7E%21%28%27%29%C3%A4"),
    ("/api/events?limit=200", "/api/events?limit=200"),
]


@pytest.mark.parametrize(("path", "expected"), KEYS)
def test_keys_are_those_the_web_app_looks_up(recorder, path, expected):
    assert recorder.key(path) == expected


def test_write_keys_name_what_is_asked_for(recorder):
    assert recorder.write_key("POST", "/api/workloads/w/actions", {"action": "stop"}) == (
        "POST /api/workloads/w/actions stop"
    )
    steps = {"steps": [{"action": "network.device_upgrade"}]}
    assert recorder.write_key("POST", "/api/jobs", steps) == "POST /api/jobs network.device_upgrade"
    assert recorder.write_key("POST", "/api/network/insights/i/fix", None) == (
        "POST /api/network/insights/i/fix"
    )


def test_a_language_is_recorded_from_its_own_demo(recorder, tmp_path):
    recorder.LANGUAGES = ("de",)
    assert recorder.main([str(tmp_path)]) == 0
    recording = json.loads((tmp_path / "de.json").read_text())
    assert recording["catalog"]["Applications"] == "Anwendungen"
    assert recording["get"]["/api/session"]["body"]["lang"] == "de"
    assert recording["get"]["/api/overview"]["status"] == 200
    assert any(k.startswith("POST /api/guests/") for k in recording["write"])
