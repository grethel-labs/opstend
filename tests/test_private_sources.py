"""Private repositories and forges of your own: the token stays on the host that fetches."""

import datetime
import io
import json
import ssl
import tarfile
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from opstend.adapters.runner import Result
from opstend.builder import built, forges, hostside, image
from opstend.builder.sources import SourceError, source_repository
from opstend.core.store import Store
from opstend.forge import Repository
from opstend.workloads.plan import OPSTEND

COMMIT = "a" * 40
TOKEN = "tok-SECRET-0123456789abcdef"
CONTAINERFILE = 'FROM docker.io/library/alpine:3.22\nCMD ["true"]\n'


# --- addresses -------------------------------------------------------------------------


def test_a_forge_of_your_own_has_its_own_kind_and_addresses():
    gitea = Repository.parse("https://git.example.org:3000/acme/notes.git")
    assert (gitea.host, gitea.path, gitea.kind) == ("git.example.org:3000", "acme/notes", "gitea")
    assert gitea.archive(COMMIT) == (
        f"https://git.example.org:3000/api/v1/repos/acme/notes/archive/{COMMIT}.tar.gz"
    )
    assert gitea.header("T") == ("Authorization", "token T")
    lab = Repository.parse("https://git.example.org/group/sub/notes", "gitlab")
    assert lab.api == "https://git.example.org/api/v4/projects/group%2Fsub%2Fnotes/repository"
    assert lab.header("T") == ("PRIVATE-TOKEN", "T")
    hub = Repository.parse("https://github.com/acme/notes")
    assert hub.archive(COMMIT).startswith("https://codeload.github.com/")
    assert hub.archive(COMMIT, private=True) == (
        f"https://api.github.com/repos/acme/notes/tarball/{COMMIT}"
    )
    assert hub.header("T") == ("Authorization", "Bearer T")


@pytest.mark.parametrize(
    "address",
    [
        "http://git.example.org/acme/notes",
        "https://github.com/acme/notes/extra",
        "https://codeberg.org/a/b/c",
        "https://user@git.example.org/acme/notes",
        "https://git.example.org/acme/../notes",
        "https://git.example.org/acme",
    ],
)
def test_other_addresses_are_refused(address):
    with pytest.raises(ValueError):
        Repository.parse(address)


def test_a_known_kind_cannot_be_given_to_a_known_host():
    with pytest.raises(ValueError):
        Repository.parse("https://github.com/acme/notes", "gitlab")


def test_the_leader_reads_no_file_of_a_forge_of_your_own():
    with pytest.raises(SourceError):
        source_repository("https://git.example.org/acme/notes")


# --- registered forges -------------------------------------------------------------------


def test_only_a_named_forge_is_built_from(tmp_path):
    store = Store(tmp_path / "s.db")
    with pytest.raises(ValueError, match="not a known forge yet"):
        forges.resolve(store, "https://git.example.org/acme/notes")
    assert forges.resolve(store, "https://github.com/acme/notes")[1] is None
    store.apply(
        {
            "op": "put",
            "kind": forges.KIND,
            "id": "git.example.org",
            "data": {
                "host": "git.example.org",
                "kind": "gitlab",
                "ca_pem": "",
                "secret": "s1",
                "label": "",
            },
        }
    )
    repo, source = forges.resolve(store, "https://git.example.org/g/s/notes")
    assert repo.kind == "gitlab" and source.secret == "s1"


class Writes:
    def __init__(self, store):
        self.store = store
        self.log = []

    async def __call__(self, command):
        self.log.append(command)
        self.store.apply(command)


class Vault:
    def __init__(self):
        self.sealed = {}
        self.discarded = []

    def seal(self, secret_id, value, label, owner):
        self.sealed[secret_id] = value
        return {
            "id": secret_id,
            "label": label,
            "owner": owner,
            "held": "openbao",
            "path": f"services/{owner}/{secret_id}",
        }

    def reveal(self, secret_id):
        return self.sealed[secret_id]

    def discard(self, secret_id):
        self.discarded.append(secret_id)


def fake_rt(tmp_path):
    store = Store(tmp_path / "s.db")
    write = Writes(store)
    audit = SimpleNamespace(events=[], record=lambda *a, **k: None)
    return SimpleNamespace(store=store, write=write, vault=Vault(), audit=audit, demo=False)


async def test_a_token_goes_to_the_vault_and_nowhere_else(tmp_path):
    rt = fake_rt(tmp_path)
    body = forges.Registration(host="Git.Example.org:3000", kind="gitea", token=TOKEN)
    source = await forges.register(rt, body, "admin")
    assert source.host == "git.example.org:3000" and source.secret == "source-git-example-org-3000"
    assert rt.vault.sealed[source.secret] == TOKEN
    stored = json.dumps([c for c in rt.write.log])
    assert TOKEN not in stored and TOKEN not in json.dumps(forges.listing(rt.store))
    assert forges.listing(rt.store)[0]["token"] is True
    assert rt.store.get("secret", source.secret)["path"] == (
        "services/source/git.example.org-3000/source-git-example-org-3000"
    )
    assert await forges.forget(rt, "git.example.org:3000", "admin")
    assert rt.vault.discarded == [source.secret] and not forges.listing(rt.store)


async def test_a_forge_needs_a_valid_address_and_kind(tmp_path):
    rt = fake_rt(tmp_path)
    for host, kind in (("not a host", "gitea"), ("git.example.org", "svn")):
        with pytest.raises(ValueError):
            await forges.register(rt, forges.Registration(host=host, kind=kind), "admin")


# --- the fetch on the host: a real TLS forge ------------------------------------------------


def make_certificate():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "forge.test")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    return (
        cert.public_bytes(serialization.Encoding.PEM).decode(),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode(),
    )


def tarball(files):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(f"notes/{name}")
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return data.getvalue()


@pytest.fixture
def forge(tmp_path):
    """A forge over TLS with its own certificate: needs the right token; a second server
    plays the host an archive is handed to."""
    cert, key = make_certificate()
    (tmp_path / "c.pem").write_text(cert)
    (tmp_path / "k.pem").write_text(key)
    seen: list[tuple[str, str | None]] = []
    body = tarball({"Containerfile": CONTAINERFILE.encode()})

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append(
                (f"{self.server.server_port}{self.path}", self.headers.get("Authorization"))
            )
            if self.path.startswith("/handed"):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
            elif self.headers.get("Authorization") != f"token {TOKEN}":
                self.send_response(401)
                self.end_headers()
            elif "missing" in self.path:
                self.send_response(404)
                self.end_headers()
            elif "redirect" in self.path:
                self.send_response(302)
                self.send_header("Location", f"https://localhost:{other.server_port}/handed")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

    servers = []
    for _ in range(2):
        server = HTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
    main, other = servers
    yield SimpleNamespace(port=main.server_port, ca=cert, seen=seen, tmp=tmp_path)
    for server in servers:
        server.shutdown()


def fetch_request(forge, repo="acme/notes"):
    return {
        "build": "b1",
        "repository": f"https://localhost:{forge.port}/{repo}",
        "commit": COMMIT,
        "kind": "gitea",
        "ca": forge.ca,
    }


def test_the_token_goes_to_the_forge_only_and_the_source_lands_in_its_folder(forge):
    hostside.fetch(fetch_request(forge), str(forge.tmp / "root"), token=TOKEN)
    assert forge.seen[0][1] == f"token {TOKEN}"
    assert (forge.tmp / "root/b1/src/Containerfile").read_text() == CONTAINERFILE
    assert hostside.read({"build": "b1", "path": "Containerfile"}, str(forge.tmp / "root")) == {
        "text": CONTAINERFILE
    }


def test_a_redirect_never_carries_the_token_along(forge):
    hostside.fetch(fetch_request(forge, "redirect/notes"), str(forge.tmp / "root"), token=TOKEN)
    handed = [h for p, h in forge.seen if "/handed" in p]
    assert handed == [None]


@pytest.mark.parametrize(
    ("token", "repo", "why"),
    [("wrong", "acme/notes", "token"), (TOKEN, "missing/notes", "missing")],
)
def test_a_refusal_says_why_and_never_the_token(forge, token, repo, why):
    with pytest.raises(hostside.Refused) as caught:
        hostside.fetch(fetch_request(forge, repo), str(forge.tmp / "root"), token=token)
    assert str(caught.value) == why and token not in str(caught.value)


def test_a_certificate_that_is_not_trusted_is_named(forge):
    request = {k: v for k, v in fetch_request(forge).items() if k != "ca"}
    with pytest.raises(hostside.Refused) as caught:
        hostside.fetch(request, str(forge.tmp / "root"), token=TOKEN)
    assert str(caught.value) == "certificate"


def test_the_command_reads_the_token_from_the_second_line(forge, monkeypatch, capsys):
    request = {"action": "fetch", **fetch_request(forge)}
    stdin = SimpleNamespace(
        buffer=io.BytesIO(json.dumps(request).encode() + b"\n" + TOKEN.encode())
    )
    monkeypatch.setattr("sys.stdin", stdin)
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr(hostside, "BUILDS", str(forge.tmp / "r2"))
    monkeypatch.setattr(hostside, "drop_former_builds", lambda: None)
    monkeypatch.setattr(
        hostside, "fetch", lambda r, token="": {"bytes": 1} if token == TOKEN else {}
    )
    assert hostside.cli_source() == 0
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err


def test_a_refused_fetch_prints_no_token(forge, monkeypatch, capsys):
    request = {"action": "fetch", **fetch_request(forge)}
    stdin = SimpleNamespace(buffer=io.BytesIO(json.dumps(request).encode() + b"\nwrong"))
    monkeypatch.setattr("sys.stdin", stdin)
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr(hostside, "drop_former_builds", lambda: None)
    original = hostside.fetch
    monkeypatch.setattr(
        hostside, "fetch", lambda r, token="": original(r, str(forge.tmp / "r3"), token=token)
    )
    assert hostside.cli_source() == 1
    out = capsys.readouterr()
    assert out.err.strip() == "build-source: token" and "wrong" not in out.err


# --- how a node gets the token --------------------------------------------------------------


class Node:
    """A runner of another node: it can read OpenBao itself."""

    reads_secrets = True

    def __init__(self, refuse=False):
        self.calls = []
        self.refuse = refuse

    async def run_with_secret(self, argv, path, timeout=900, input_data=None):
        if self.refuse:
            raise ConnectionRefusedError("OpenBao: out of reach")
        self.calls.append(("secret", argv, path, input_data))
        return Result(argv, 0, "{}", "")

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        self.calls.append(("run", argv, None, input_data))
        return Result(argv, 0, "{}", "")


def rt_with_token(tmp_path, held="openbao"):
    rt = fake_rt(tmp_path)
    rt.store.apply({"op": "put", "kind": "node", "id": "n2", "data": {"id": "n2", "host_id": "h2"}})
    doc = {
        "id": "s1",
        "owner": "source/git.example.org",
        "held": held,
        "path": "services/source/git.example.org/s1",
    }
    rt.store.apply({"op": "put", "kind": "secret", "id": "s1", "data": doc})
    rt.vault.sealed["s1"] = TOKEN
    return rt


async def test_the_node_reads_the_token_itself_with_a_grant_for_one_fetch(tmp_path, monkeypatch):
    from opstend import secretstore

    rt = rt_with_token(tmp_path)
    monkeypatch.setattr(secretstore, "nodes_ready", lambda rt: True)
    during = []

    async def keep(rt):
        during.append(sorted(g["area"] for g in rt.store.list(secretstore.GRANT)))

    monkeypatch.setattr(secretstore, "keep_nodes", keep)
    node = Node()
    source = forges.Source("git.example.org", "gitea", "", "s1")
    await forges.fetch(rt, node, "h2", '{"action":"fetch"}', source)
    kind, _argv, path, data = node.calls[0]
    assert (kind, path) == ("secret", "services/source/git.example.org/s1")
    assert data == b'{"action":"fetch"}\n' and TOKEN.encode() not in data
    assert during == [["services/source/git.example.org/"], []]  # given, then taken away
    assert not rt.store.list(secretstore.GRANT)


async def test_the_grant_goes_also_when_the_fetch_fails(tmp_path, monkeypatch):
    from opstend import secretstore

    rt = rt_with_token(tmp_path)
    monkeypatch.setattr(secretstore, "nodes_ready", lambda rt: True)

    async def keep(rt):
        return None

    monkeypatch.setattr(secretstore, "keep_nodes", keep)

    class Broken(Node):
        async def run_with_secret(self, *a, **k):
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await forges.fetch(
            rt, Broken(), "h2", "{}", forges.Source("git.example.org", "gitea", "", "s1")
        )
    assert not rt.store.list(secretstore.GRANT)


async def test_the_leader_passes_the_token_on_when_the_node_cannot_reach_openbao(
    tmp_path, monkeypatch
):
    from opstend import secretstore

    rt = rt_with_token(tmp_path)
    monkeypatch.setattr(secretstore, "nodes_ready", lambda rt: True)

    async def keep(rt):
        return None

    monkeypatch.setattr(secretstore, "keep_nodes", keep)
    node = Node(refuse=True)
    await forges.fetch(rt, node, "h2", "{}", forges.Source("git.example.org", "gitea", "", "s1"))
    assert node.calls == [("run", [OPSTEND, "build-source"], None, b"{}\n" + TOKEN.encode())]


async def test_a_token_sealed_in_the_state_is_passed_by_the_leader(tmp_path):
    rt = rt_with_token(tmp_path, held="")
    node = Node()
    await forges.fetch(rt, node, "h2", "{}", forges.Source("git.example.org", "gitea", "", "s1"))
    assert node.calls[0][3] == b"{}\n" + TOKEN.encode()


async def test_a_public_forge_of_your_own_needs_no_token(tmp_path):
    rt = fake_rt(tmp_path)
    node = Node()
    await forges.fetch(rt, node, "h2", "{}", forges.Source("git.example.org", "gitea"))
    assert node.calls[0][3] == b"{}\n"


# --- the build ---------------------------------------------------------------------------------


class Host:
    def __init__(self, token_refused=False):
        self.calls = []
        self.inputs = []
        self.token_refused = token_refused

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        self.calls.append(list(argv))
        self.inputs.append(input_data)
        text = " ".join(argv)
        out, code = "", 0
        if argv[:2] == ["podman", "inspect"] and "SandboxKey" in text:
            out = "/run/netns/netns-12345678"
        elif argv[:2] == [OPSTEND, "build-source"]:
            action = json.loads(input_data.split(b"\n")[0])["action"]
            out = json.dumps({"text": CONTAINERFILE} if action == "read" else {"sha256": "e" * 64})
        elif argv[:3] == ["podman", "image", "inspect"] and "Digest" in text:
            out = "sha256:" + "f" * 64
        elif argv[:3] == ["podman", "image", "inspect"] and "{{.Id}}" in text:
            out = "c" * 64
        return Result(list(argv), code, out, "")


def private_request(**extra):
    return image.Request(
        build_id="b1",
        repository="https://git.example.org/acme/notes",
        commit=COMMIT,
        image=image.image_name("notes", "web", COMMIT, "v1"),
        forge=forges.Source("git.example.org", "gitea", "CA", "s1"),
        **extra,
    )


def test_a_request_to_the_host_names_the_forge_and_never_a_token():
    body = json.loads(image.source_request("fetch", private_request()))
    assert body == {
        "action": "fetch",
        "build": "b1",
        "repository": "https://git.example.org/acme/notes",
        "commit": COMMIT,
        "kind": "gitea",
        "ca": "CA",
    }
    hub = replace(
        private_request(),
        repository="https://github.com/acme/notes",
        forge=forges.Source("github.com", "github", "", "s2"),
    )
    assert json.loads(image.source_request("fetch", hub))["kind"] == "github"


async def test_a_private_build_reads_its_containerfile_on_the_host_that_fetched(tmp_path):
    host = Host()
    seen = []

    async def fetch_source(runner, host_id, body, source):
        seen.append((host_id, json.loads(body)["action"], source.secret))
        return await runner.run([OPSTEND, "build-source"], input_data=body.encode() + b"\n")

    outcome = await image.build(host, private_request(), None, "linux:a", fetch_source=fetch_source)
    assert seen == [("linux:a", "fetch", "s1")]
    reads = [
        i
        for c, i in zip(host.calls, host.inputs, strict=True)
        if c[:2] == [OPSTEND, "build-source"]
    ]
    assert [json.loads(r.split(b"\n")[0])["action"] for r in reads] == ["fetch", "read", "remove"]
    assert TOKEN not in json.dumps(host.calls)
    assert outcome.error != "This host cannot read a private repository."


async def test_a_private_build_without_a_way_to_read_it_says_so():
    outcome = await image.build(Host(), private_request(), None, "linux:a")
    assert outcome.error == "This host cannot read a private repository."


@pytest.mark.parametrize(
    ("word", "needle"),
    [
        ("token", "refused the access token: it is wrong, expired or revoked"),
        ("missing", "no such repository or commit for this token"),
        ("certificate", "certificate of git.example.org is not trusted"),
        ("forge 500", "could not be reached"),
    ],
)
async def test_a_refused_fetch_ends_the_build_with_a_sentence(word, needle):
    host = Host()

    async def fetch_source(runner, host_id, body, source):
        return Result([], 1, "", f"build-source: {word}\n")

    outcome = await image.build(host, private_request(), None, "linux:a", fetch_source=fetch_source)
    assert not outcome.ok and needle in outcome.error
    assert TOKEN not in outcome.error


async def test_the_leader_does_not_read_the_containerfile_of_a_private_repository(tmp_path):
    store = Store(tmp_path / "s.db")
    called = []

    async def fetch_file(*args):
        called.append(args)
        return CONTAINERFILE

    built_with = []

    async def build(runner, req, text, host_id):
        built_with.append(text)
        return image.Outcome(error="stop")

    images = built.Images(
        store=store, write=Writes(store), runner=lambda h: Host(), node_of=lambda h: None,
        pull=None, fetch_file=fetch_file, build=build,
    )  # fmt: skip
    await images.build(private_request(), "linux:a")
    assert called == [] and built_with == [None]
    await images.build(replace(private_request(), forge=None), "linux:a")
    assert len(called) == 1 and built_with[-1] == CONTAINERFILE


async def test_a_forge_that_is_not_named_stops_before_the_build():
    store = SimpleNamespace(get=lambda *a: None)
    with pytest.raises(ValueError, match="not a known forge yet"):
        forges.resolve(store, "https://git.example.org/acme/notes")
