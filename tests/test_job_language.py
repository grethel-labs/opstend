"""A job is read in the reader's language, whoever prepared it (#898): every part of it
keeps its template. What a person typed and names stay as they are."""

import ast
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.i18n import catalog, joined, tr
from opstend.runtime import Runtime

SRC = Path(__file__).parents[1] / "src/opstend"
GUEST = {
    "kind": "guest",
    "guest": "pve:home:101",
    "port": 8096,
    "hostname": "media.workshop.example",
}
PUBLICATIONS = {
    "a guest port": GUEST,
    "an administration port with a checked certificate": {
        **GUEST,
        "port": 8006,
        "access": ["10.20.0.0/16"],
        "upstream_https": True,
    },
    "an application": {
        "workload": "kuma",
        "service": "app",
        "port": 3001,
        "hostname": "kuma.workshop.example",
        "paths": [{"path": "/admin", "mode": "blocked"}],
    },
    "a port that is forwarded": {
        **GUEST,
        "hostname": "game.workshop.example",
        "port": 25565,
        "protocol": "udp",
        "public_port": 34197,
        "access": ["198.51.100.0/24"],
    },
}


def _read(prepared_in: str, read_in: str, body: dict) -> dict:
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        c.headers["x-csrf-token"] = c.get("/api/session").json()["csrf"]
        c.put("/api/session/lang", json={"lang": prepared_in})
        made = c.post("/api/publications", json=body)
        assert made.status_code == 200, made.text
        c.put("/api/session/lang", json={"lang": read_in})
        job = c.get(f"/api/jobs/{made.json()['id']}").json()["job"]
    return {
        "title": job["title"],
        "reason": job["reason"],
        "steps": [(s["title"], s["effect"]) for s in job["steps"]],
    }


@pytest.mark.parametrize("body", PUBLICATIONS.values(), ids=PUBLICATIONS.keys())
def test_a_publication_job_reads_the_same_whoever_prepared_it(body):
    for prepared_in, read_in in (("de", "en"), ("en", "de")):
        assert _read(prepared_in, read_in, body) == _read(read_in, read_in, body)


def test_the_parts_of_a_sentence_are_translated_with_it():
    german = catalog("de")
    said = joined([tr("everyone"), tr("not checked")], "; ")
    meta = said.meta()
    assert meta["p"]["first"]["__i18n__"]["t"] in german


def _calls(node: ast.AST, *names: str) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in names


def test_no_translated_text_is_turned_into_a_plain_one():
    """`str(tr(...))` keeps one language for good, and `tr` returns a `str` anyway. So does
    `str(exc)` inside a sentence: `i18n.said` keeps the template of our own messages."""
    # A name that is given once, when the application is made.
    names = {("entry/service.py", "Public entry"), ("api/entry_api.py", "Public entry")}
    found = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        source = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if _calls(node, "str") and any(_calls(a, "tr", "trn") for a in node.args):
                if (rel, "Public entry") not in names or "Public entry" not in (
                    ast.get_source_segment(source, node) or ""
                ):
                    found.append(f"{rel}:{node.lineno}")
            if _calls(node, "tr", "trn"):
                found += [
                    f"{rel}:{k.value.lineno}"
                    for k in node.keywords
                    if any(_calls(x, "str") and _exception(x) for x in ast.walk(k.value))
                ]
    assert not found, found


def _exception(call: ast.AST) -> bool:
    assert isinstance(call, ast.Call)
    return any(isinstance(a, ast.Name) and a.id in ("exc", "again") for a in call.args)
