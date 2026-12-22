"""Probes of fixed kinds against the copy and the running version
(docs/design-autonomous-updates.md, "Probes")."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from opstend.adapters.runner import Result
from opstend.agent import check as agent_check
from opstend.workloads.backends import Unsupported
from opstend.workloads.backends.podman import PodmanBackend
from opstend.workloads.catalog import ControlAction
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


# --- a service that moved from HTTP to HTTPS (#627) ------------------------------------------


@pytest.fixture(scope="module")
def authority():
    """A certificate as the service's action `connection` gives it."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "notes")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


class Https(Fake):
    """A copy whose service answers on HTTPS with a certificate of `trusted`, and whose
    action `connection` prints `said`."""

    def __init__(self, pages, trusted, said):
        super().__init__(pages)
        self.trusted, self.said = trusted, said
        self.removed = []

    def one_off_args(self, w, found, command, name, **kw):
        return ["one-off", w.id, found.name, name, *command]

    async def run(self, argv, **kw):  # the runner of the copy's host
        self.asked.append(("action", " ".join([*argv[1:3], *argv[4:]])))
        return Result(argv, 0 if self.said else 1, self.said, "password=hunter2")

    async def discard(self, runner, names, *, force=False, timeout=None):
        self.removed += names

    async def probe_http(self, runner, network, url, max_time=10, *, image=""):
        self.asked.append((network, url))
        return Result([], 7, "\n000", "curl: (7) Failed to connect")

    async def probe_https(self, runner, network, url, service, ca_pem, max_time=10):
        self.asked.append((network, url))
        if ca_pem != self.trusted:
            return Result([], 60, "\n000", "curl: (60) SSL certificate problem: unable to get")
        status, body = self.pages.get(url, (404, "not found"))
        return Result([], 0, f"{body}\n{status}", "")

    async def probe_tcp(self, runner, network, service, port, max_time=5, **kw):
        self.asked.append((network, f"tcp://{service}:{port}"))
        return Result([], 0 if port == 8444 else 7, "", "")


CONNECTION = ControlAction(
    id="connection", label="Connection", service="web", command=["notes", "connection"]
)
PAGE = ProbeSpec(kind="page", service="web", port=8080)
SAME = ProbeSpec(kind="same", service="web", port=8080, path="/health")


def https_app(*ports, **more):
    services = [
        {"name": "web", "image": "a/notes:3", "ports": [{"container": p} for p in ports]},
        {"name": "db", "image": "postgres:17", "ports": [{"container": 5432}]},
    ]
    tests = [{"service": "web", "port": ports[0], "path": "tcp"}]
    return app(**{"id": "notes-copy", "services": services, "tests": tests, **more})


def said(ca_pem, url="https://notes.lan:8444"):
    return json.dumps({"url": url, "ca_pem": ca_pem})


PAGES = {
    "https://notes.lan:8444/": (200, '<a href="/a">a</a>'),
    "https://notes.lan:8444/a": (200, "a"),
    "https://notes.lan:8444/health": (200, '{"status": "ok"}'),
}


async def on_copy(specs, fake, w, connection=CONNECTION):
    return await probes.run(specs, w, fake, backend=fake, connection=connection)


async def test_probes_follow_a_service_that_moved_to_https(authority):
    fake = Https(PAGES, authority, said(authority))
    tcp = ProbeSpec(kind="tcp", service="web", port=8080)
    got = await on_copy([PAGE, SAME, tcp], fake, https_app(8444))
    assert [r.ok for r in got] == [True, True, True]
    urls = [u for n, u in fake.asked if n == "opstend-wl-notes-copy"]
    assert "https://notes.lan:8444/a" in urls and "https://notes.lan:8444/health" in urls
    assert not any(u.startswith("http://") for u in urls)
    # The report names both changes, on the probe that was asked.
    assert all("8080" in r.detail and "8444" in r.detail and "HTTPS" in r.detail for r in got)
    assert got[1].spec.port == 8080
    # The action ran once, in the copy, and its container is gone.
    assert [u for n, u in fake.asked if n == "action"] == ["notes-copy web notes connection"]
    assert len(fake.removed) == 1


async def test_same_still_compares_the_answer_over_https(authority):
    running = Fake({"http://web:8080/health": (200, '{"status": "ok"}')})
    before = await probes.run([SAME], app(), None, backend=running)
    after = await on_copy([SAME], Https(PAGES, authority, said(authority)), https_app(8444))
    assert probes.compare(before, after)[0].ok_copy is True
    other = {**PAGES, "https://notes.lan:8444/health": (200, '{"error": "x"}')}
    after = await on_copy([SAME], Https(other, authority, said(authority)), https_app(8444))
    assert probes.compare(before, after)[0].ok_copy is False


async def stays_with_a_person(fake, w, connection=CONNECTION):
    got = await on_copy([PAGE, SAME], fake, w, connection)
    assert [r.ok for r in got] == [False, False]
    return got


async def test_two_ports_are_not_guessed_between(authority):
    fake = Https(PAGES, authority, said(authority))
    await stays_with_a_person(fake, https_app(8444, 9090))
    assert not any("https" in u or n == "action" for n, u in fake.asked)


async def test_a_port_that_is_still_there_is_not_left(authority):
    # The old port stays in the definition but no longer answers: that is a failure,
    # not a move.
    fake = Https(PAGES, authority, said(authority))
    await stays_with_a_person(fake, https_app(8444, 8080))
    assert not any("https" in u or n == "action" for n, u in fake.asked)


async def test_a_udp_port_is_not_the_new_port(authority):
    w = https_app(8444)
    services = [s.model_dump(mode="json") for s in w.services]
    services[0]["ports"][0]["protocol"] = "udp"
    fake = Https(PAGES, authority, said(authority))
    await stays_with_a_person(fake, https_app(8444, services=services))
    assert not any("https" in u for _, u in fake.asked)


async def test_https_with_a_foreign_certificate_fails_and_says_so(authority):
    fake = Https(PAGES, "another authority", said(authority))
    got = await stays_with_a_person(fake, https_app(8444))
    assert "8444" in got[0].detail and "SSL certificate problem" in got[0].detail


async def test_without_the_services_own_authority_nothing_is_followed(authority):
    without = Https(PAGES, authority, said(authority))
    await stays_with_a_person(without, https_app(8444), connection=None)
    assert not any("https" in u for _, u in without.asked)
    elsewhere = CONNECTION.model_copy(update={"service": "db"})
    await stays_with_a_person(Https(PAGES, authority, said(authority)), https_app(8444), elsewhere)
    for text in (
        "",
        "no json",
        said("no certificate"),
        said(authority, "http://notes.lan:8444"),
        said(authority, "https://notes.lan:9999"),
        said(authority, "https://a b:8444"),
        said(authority, "https://user:hunter2@notes.lan:8444"),
    ):
        fake = Https(PAGES, authority, text)
        got = await stays_with_a_person(fake, https_app(8444))
        assert not any("https" in u for _, u in fake.asked), text
        assert len(fake.removed) == 1
        assert "hunter2" not in got[0].detail  # what the command printed stays out


async def test_a_runtime_without_https_probes_leaves_it_to_a_person(authority):
    class Lxc(Https):
        def one_off_args(self, *a, **k):
            raise Unsupported("runs inside it")

    await stays_with_a_person(Lxc(PAGES, authority, said(authority)), https_app(8444))


async def test_the_https_probe_checks_the_chain_and_passes_the_agent(authority):
    seen = []

    class Host:
        async def run(self, argv, *, input_data=None, **kw):
            agent_check(argv)
            seen.append((argv, input_data))
            return Result(argv, 0, "ok\n200", "")

    await PodmanBackend().probe_https(
        Host(), "opstend-wl-x", "https://notes.lan:8444/health", "web", authority
    )
    [(argv, given)] = seen
    assert given == authority.encode()
    assert argv[argv.index("--cacert") + 1] == "/dev/stdin"
    assert argv[argv.index("--connect-to") + 1] == "::web:8444"
    assert argv[argv.index("--proto") + 1] == "=https"
    assert argv[-1] == "https://notes.lan:8444/health"
    assert not {"-k", "--insecure", "-L", "--location"} & set(argv)
