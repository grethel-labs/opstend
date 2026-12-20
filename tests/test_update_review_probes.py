"""Probes of fixed kinds against the copy and the running version
(docs/design-autonomous-updates.md, "Probes")."""

import json

from opstend.adapters.runner import Result
from opstend.workloads.models import Workload
from opstend.workloads.reviews import probes
from opstend.workloads.reviews.probes import ProbeSpec


def app(**more):
    return Workload.model_validate(
        {
            "id": "notes",
            "name": "Notes",
            "services": [
                {"name": "web", "image": "a/notes:2", "ports": [{"container": 8080}]},
                {"name": "db", "image": "postgres:17", "ports": [{"container": 5432}]},
            ],
            "tests": [
                {"service": "web", "port": 8080, "path": "/health"},
                {"service": "db", "command": ["pg_isready"]},
            ],
            **more,
        }
    )


def test_validate_keeps_known_kinds_on_own_ports():
    raw = [
        {"kind": "http", "service": "web", "port": 8080, "path": "/api/items", "status": 200},
        {"kind": "tcp", "service": "db", "port": 5432},
        {"kind": "page", "service": "web", "port": 8080},
        {"kind": "same", "service": "web", "port": 8080, "path": "/api/items"},
        {"kind": "command", "service": "db"},
    ]
    got = probes.validate(raw, app())
    assert [p.kind for p in got] == ["http", "tcp", "page", "same", "command"]


def test_validate_drops_foreign_ports_hosts_and_methods():
    raw = [
        {"kind": "http", "service": "web", "port": 22, "path": "/"},
        {"kind": "http", "service": "evil.example", "port": 80, "path": "/"},
        {"kind": "http", "service": "web", "port": 8080, "path": "/", "method": "POST"},
        {"kind": "http", "service": "web", "port": 8080, "path": "http://evil/"},
        {"kind": "http", "service": "web", "port": 8080, "path": "//evil/x"},
        {"kind": "shell", "service": "web", "command": "rm -rf /"},
        "not a probe",
    ]
    assert probes.validate(raw, app()) == []


def test_validate_drops_a_free_command():
    raw = [
        {"kind": "command", "service": "db", "command": ["psql", "-c", "drop table x"]},
        {"kind": "command", "service": "web"},  # web has no command check
    ]
    assert probes.validate(raw, app()) == []


def test_validate_caps_at_twenty():
    raw = [{"kind": "tcp", "service": "db", "port": 5432}] * 30
    assert len(probes.validate(raw, app())) == probes.MOST == 20


def test_default_probes_without_a_model():
    got = probes.default_probes(app())
    assert [(p.kind, p.service, p.port, p.path) for p in got] == [
        ("page", "web", 8080, "/"),
        ("same", "web", 8080, "/health"),
    ]


class Fake:
    """A backend whose HTTP answers come from a table of URLs."""

    def __init__(self, pages):
        self.pages = pages
        self.asked = []

    async def probe_http(self, runner, network, url, max_time=10, *, image=""):
        self.asked.append((network, url))
        status, body = self.pages.get(url, (404, "not found"))
        return Result([], 0, f"{body}\n{status}", "")

    async def probe_tcp(
        self, runner, network, service, port, max_time=5, *, image="", write_out=None
    ):
        self.asked.append((network, f"tcp://{service}:{port}"))
        return Result([], 0 if (service, port) == ("db", 5432) else 7, "", "")


async def test_page_follows_only_links_inside_the_application():
    html = (
        '<html><title>Notes</title><a href="/a">a</a><a href="b">b</a>'
        '<a href="http://evil.example/">x</a><a href="//evil/">y</a>'
        '<a href="mailto:x@y">m</a></html>'
    )
    fake = Fake({"http://web:8080/": (200, html), "http://web:8080/a": (200, "ok"),
                 "http://web:8080/b": (500, "boom")})  # fmt: skip
    spec = ProbeSpec(kind="page", service="web", port=8080)
    [result] = await probes.run([spec], app(), None, backend=fake)
    assert [u for _, u in fake.asked] == [
        "http://web:8080/",
        "http://web:8080/a",
        "http://web:8080/b",
    ]
    assert result.ok is False and "/b" in result.detail


async def test_page_reads_at_most_ten_links():
    links = "".join(f'<a href="/p{i}">p</a>' for i in range(15))
    pages = {"http://web:8080/": (200, links)}
    pages |= {f"http://web:8080/p{i}": (200, "") for i in range(15)}
    fake = Fake(pages)
    await probes.run([ProbeSpec(kind="page", service="web", port=8080)], app(), None, backend=fake)
    assert len(fake.asked) == 11


async def test_probes_run_inside_the_application_network():
    fake = Fake({"http://web:8080/x": (200, "")})
    specs = [ProbeSpec(kind="http", service="web", port=8080, path="/x"),
             ProbeSpec(kind="tcp", service="db", port=5432)]  # fmt: skip
    got = await probes.run(specs, app(), None, backend=fake)
    assert {n for n, _ in fake.asked} == {"opstend-wl-notes"}
    assert [p.ok for p in got] == [True, True]


async def test_http_expects_status_and_text():
    fake = Fake({"http://web:8080/x": (200, "hello")})
    ok = ProbeSpec(kind="http", service="web", port=8080, path="/x", status=200, text="hell")
    missing = ProbeSpec(kind="http", service="web", port=8080, path="/x", text="bye")
    got = await probes.run([ok, missing], app(), None, backend=fake)
    assert [p.ok for p in got] == [True, False]


def test_same_compares_json_keys_and_titles():
    a = json.dumps({"items": [], "total": 3})
    b = json.dumps({"total": 9, "items": [1]})
    c = json.dumps({"items": []})
    assert probes.shape(200, a) == probes.shape(200, b)
    assert probes.shape(200, a) != probes.shape(200, c)
    assert probes.shape(200, "<title>Notes</title>") == probes.shape(200, "<TITLE> Notes </TITLE>x")
    assert probes.shape(200, "<title>Notes</title>") != probes.shape(500, "<title>Notes</title>")


async def test_compare_runs_on_both_and_marks_differences():
    running = Fake({"http://web:8080/api": (200, json.dumps({"a": 1}))})
    copy = Fake({"http://web:8080/api": (200, json.dumps({"b": 1}))})
    spec = ProbeSpec(kind="same", service="web", port=8080, path="/api")
    before = await probes.run([spec], app(), None, backend=running)
    after = await probes.run([spec], app(id="notes-copy"), None, backend=copy)
    [p] = probes.compare(before, after)
    assert p.ok_running is True and p.ok_copy is False
    assert p.target == "web:8080/api"


async def test_a_probe_follows_a_port_the_new_version_moved():
    # Found live: version 1.1.0 of an adapter moved web from 8081 to 8082; the probes
    # of the running version asked the copy on the old port.
    services = [
        {"name": "web", "image": "a/notes:3", "ports": [{"container": 8082}, {"container": 9090}]},
        {"name": "db", "image": "postgres:17", "ports": [{"container": 5432}]},
    ]
    moved = app(services=services, tests=[{"service": "web", "port": 8082, "path": "/health"}])
    fake = Fake({"http://web:8082/health": (200, "OK")})
    spec = ProbeSpec(kind="same", service="web", port=8080, path="/health")
    [result] = await probes.run([spec], moved, None, backend=fake)
    assert [u for _, u in fake.asked] == ["http://web:8082/health"]
    assert result.ok and result.spec.port == 8080  # reported as the probe that was asked
    assert "8080" in result.detail and "8082" in result.detail  # and the move is shown


async def test_a_probe_does_not_guess_a_port_the_new_version_dropped():
    # Only a port the new version's own HTTP check names counts as the moved one; a
    # metrics port that happens to remain is not the start page.
    services = [
        {"name": "web", "image": "a/notes:3", "ports": [{"container": 9090}]},
        {"name": "db", "image": "postgres:17", "ports": [{"container": 5432}]},
    ]
    gone = app(services=services, tests=[{"service": "db", "command": ["pg_isready"]}])
    fake = Fake({"http://web:9090/": (200, "metrics"), "http://web:8080/": (0, "")})
    [result] = await probes.run([ProbeSpec(kind="page", service="web", port=8080)], gone,
                                None, backend=fake)  # fmt: skip
    assert [u for _, u in fake.asked] == ["http://web:8080/"]
    assert result.ok is False
