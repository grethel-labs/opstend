"""The public entry against the real things: Caddy itself and an ACME certificate
authority (Pebble, Let's Encrypt's own test server).

What runs here is OpsTend's own code path - the generated configuration, the steps of
publishing, withdrawing and their way back, the checks from the entry - with one thing
replaced: commands that OpsTend runs inside the entry's container run with the Caddy
binary directly, and its ports are unprivileged ones. Containers, the host firewall and
the VPN are not part of this test.

Needs the binaries named by the environment (the CI job downloads pinned releases):

    CADDY=/path/caddy PEBBLE=/path/pebble PEBBLE_CHALLTESTSRV=/path/pebble-challtestsrv \\
        uv run pytest -m entry -n 0 tests/integration/test_entry_caddy.py
"""

import asyncio
import base64
import dataclasses
import datetime
import hashlib
import json
import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from https_target import ADDRESS, Made, serving
from opstend.adapters.runner import Result, Runner
from opstend.core.models import Host, Platform
from opstend.core.store import Store
from opstend.entry import caddy, hostside, image, service, trust
from opstend.entry.endpoint import PathRule
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import Workload, WorkloadState

pytestmark = pytest.mark.entry

CADDY = os.environ.get("CADDY", "")
PEBBLE = os.environ.get("PEBBLE", "")
CHALLTESTSRV = os.environ.get("PEBBLE_CHALLTESTSRV", "")
CURL = shutil.which("curl") or "curl"
CATALOG = load_builtin()
WEBSOCKET = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
EDGE, HOME = "linux:edge", "linux:home"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_for(port: int, seconds: float = 20.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        with socket.socket() as s:
            s.settimeout(0.5)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    raise TimeoutError(f"nothing listens on {port}")


def own_authority(folder: Path) -> Path:
    """A certificate for Pebble's own HTTPS address, and the root that signed it."""
    now = datetime.datetime.now(datetime.UTC)

    def cert(subject, issuer, public, signer, ca, names=()):
        b = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(public)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=not ca,
                    key_cert_sign=ca,
                    crl_sign=ca,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()),
                critical=False,
            )
        )
        if names:
            b = b.add_extension(x509.SubjectAlternativeName(list(names)), critical=False)
        return b.sign(signer, hashes.SHA256())

    import ipaddress

    root_key, leaf_key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test directory root")])
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    root = cert(root_name, root_name, root_key.public_key(), root_key, True)
    leaf = cert(
        leaf_name, root_name, leaf_key.public_key(), root_key, False,
        [x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")],
    )  # fmt: skip
    pem = serialization.Encoding.PEM
    (folder / "root.pem").write_bytes(root.public_bytes(pem))
    (folder / "leaf.pem").write_bytes(leaf.public_bytes(pem))
    (folder / "leaf.key").write_bytes(
        leaf_key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return folder / "root.pem"


class Application(BaseHTTPRequestHandler):
    """What is published: answers plainly, slowly, with a header of its own, and
    speaks WebSocket.
    """

    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def answer(self, body: bytes, *headers: tuple[str, str]) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Upgrade", "").lower() == "websocket":
            key = self.headers["Sec-WebSocket-Key"] + WEBSOCKET
            self.send_response(101, "Switching Protocols")
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            accept = base64.b64encode(hashlib.sha1(key.encode()).digest()).decode()  # noqa: S324
            self.send_header("Sec-WebSocket-Accept", accept)
            self.end_headers()
            self.wfile.write(b"\x81\x02hi")
            self.wfile.flush()
            self.close_connection = True
            try:
                while self.rfile.read(1):  # until the other side goes
                    pass
            except OSError:
                pass
            return
        if self.path == "/who":
            said = f"user={self.headers.get('X-Authentik-Username')}"
            return self.answer(said.encode())
        if self.path == "/slow":
            time.sleep(2)
        seen = (
            f"{self.path} host={self.headers.get('Host')} for={self.headers.get('X-Forwarded-For')}"
        )
        own = (("X-Frame-Options", "DENY"),) if self.path == "/own" else ()
        self.answer(seen.encode(), *own)

    def do_POST(self):
        left = int(self.headers.get("Content-Length", 0))
        while left > 0:
            left -= len(self.rfile.read(min(left, 65536)))
        self.answer(b"taken")


class SignIn(BaseHTTPRequestHandler):
    """An identity service as the entry asks it (contract C2): a person with the cookie
    may pass and is named in a header; anyone else is sent to its sign-in page."""

    protocol_version = "HTTP/1.1"
    asked: list[tuple[str, str, str, int]] = []  # method, path, forwarded uri, body bytes

    def log_message(self, *_):
        pass

    def answer(self, status: int, body: bytes, *headers: tuple[str, str]) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        length = int(self.headers.get("Content-Length") or 0)
        SignIn.asked.append(
            (self.command, self.path, self.headers.get("X-Forwarded-Uri", ""), length)
        )
        if self.path.startswith("/outpost.goauthentik.io/start"):
            return self.answer(200, b"the sign-in page")
        if "signed-in=anna" in self.headers.get("Cookie", ""):
            return self.answer(200, b"", ("X-Authentik-Username", "anna"))
        return self.answer(302, b"", ("Location", "/outpost.goauthentik.io/start"))


class Local(Runner):
    """The entry's host, without a container: what OpsTend would run inside Caddy's
    container runs with the binary, and what it would ask from a container in the
    entry's network is asked from here.
    """

    def __init__(self, lab: "Lab"):
        super().__init__()
        self.lab = lab
        self.rules: dict[str, str] = {}
        self.host = ""

    def on(self, host_id: str) -> "Local":
        self.host = host_id
        return self

    async def run(self, argv, input_data=None, check=True, timeout=None, **_):
        lab = self.lab
        if argv[-1] == "entry-apply":
            self.rules[self.host] = input_data.decode()
            return Result(list(argv), 0, "ok", "")
        if argv[-1] == "entry-requests":
            # What the root command does on the entry's host, on the log Caddy writes here.
            asked = hostside.Counting.model_validate_json(input_data)
            return Result(list(argv), 0, json.dumps(hostside.count(asked, str(lab.folder))), "")
        if argv[:3] == ["podman", "exec", "-i"]:
            real = [CADDY, *argv[5:]]
        elif (
            argv[:2] == ["podman", "run"]
            and "--connect-to" not in argv
            and argv[-1].startswith(("http://", "https://"))
        ):
            # The target asked directly, from the entry's network: here, from this host.
            real = [CURL, *argv[argv.index("curl") + 1 :]]  # what follows the probe image
        elif argv[:2] == ["podman", "run"] and "--connect-to" not in argv:
            # The check of an image of one's own: what would run in a container of it.
            real = [CADDY, *argv[argv.index("caddy") + 1 :]]
        elif argv[:2] == ["podman", "run"]:
            inside = argv[argv.index("curl") + 1 :]  # what follows the probe image
            there = f"127.0.0.1:{lab.https}"
            real = [CURL, *(a.replace(f"server:{caddy.HTTPS_PORT}", there) for a in inside)]
        elif argv[:2] == ["podman", "logs"]:
            return Result(list(argv), 0, lab.log.read_text()[-200_000:], "")
        else:
            return Result(list(argv), 0, "", "")
        done = await asyncio.to_thread(
            subprocess.run, real, input=input_data, capture_output=True, timeout=60, env=lab.env
        )
        return Result(list(argv), done.returncode, done.stdout.decode(), done.stderr.decode())


class Lab:
    def __init__(self, folder: Path):
        self.folder = folder
        self.http, self.https = free_port(), free_port()
        self.acme, self.manage, self.dns, self.dns_manage = (free_port() for _ in range(4))
        self.root = own_authority(folder)
        self.log = folder / "caddy.log"
        self.access = folder / "access.log"
        self.trusted = folder / "trusted.pem"
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(folder),
            "XDG_DATA_HOME": str(folder / "data"),
            "XDG_CONFIG_HOME": str(folder / "config"),
        }
        self.processes: list[subprocess.Popen] = []
        self.caddy: subprocess.Popen | None = None
        self.app = ThreadingHTTPServer(("127.0.0.1", 0), Application)
        threading.Thread(target=self.app.serve_forever, daemon=True).start()
        self.sign_in = ThreadingHTTPServer(("127.0.0.1", 0), SignIn)
        threading.Thread(target=self.sign_in.serve_forever, daemon=True).start()
        self.hosts = Local(self)
        self.store = Store()
        for host_id in (EDGE, HOME):
            host = Host(id=host_id, name=host_id[6:], platform=Platform.LINUX, address="127.0.0.1")
            self.store.put("host", host_id, host.model_dump(mode="json"))
        entry = CATALOG["caddy"].instantiate(
            "entry", "Public entry",
            {"acme_directory": f"https://127.0.0.1:{self.acme}/dir", 
             "acme_root": self.root.read_text(), "public_addresses": "127.0.0.1"}, {},
        )  # fmt: skip
        entry.host_id, entry.state = EDGE, WorkloadState.RUNNING
        self.store.put("workload", "entry", entry.model_dump(mode="json"))
        app = CATALOG["whoami"].instantiate("media", "Media", {}, {})
        app.host_id, app.state = HOME, WorkloadState.RUNNING
        app.services[0].ports[0].container = self.app.server_address[1]
        app.services[0].ports[0].exposure = "public"
        self.store.put("workload", "media", app.model_dump(mode="json"))

        async def write(command):
            return self.store.apply(command)

        async def resolver(name):
            return ["127.0.0.1"], []

        self.ctx = service.Ctx(
            store=self.store, write=write, runner=self.hosts.on, adapters=lambda: CATALOG,
            probe_image="curl", wait=40, resolver=resolver,
        )  # fmt: skip

    # --- the processes -------------------------------------------------------------

    def spawn(self, argv: list[str], env: dict[str, str], log: Path) -> subprocess.Popen:
        process = subprocess.Popen(argv, env=env, stdout=log.open("ab"), stderr=subprocess.STDOUT)
        self.processes.append(process)
        return process

    def start_authority(self) -> None:
        self.spawn(
            [CHALLTESTSRV, "-defaultIPv4", "127.0.0.1", "-defaultIPv6", "", "-dnsserver",
             f"127.0.0.1:{self.dns}", "-http01", "", "-https01", "", "-tlsalpn01", "", "-doh", "",
             "-management", f"127.0.0.1:{self.dns_manage}"],
            self.env, self.folder / "dns.log",
        )  # fmt: skip
        config = self.folder / "pebble.json"
        config.write_text(json.dumps({"pebble": {
            "listenAddress": f"127.0.0.1:{self.acme}",
            "managementListenAddress": f"127.0.0.1:{self.manage}",
            "certificate": str(self.folder / "leaf.pem"),
            "privateKey": str(self.folder / "leaf.key"),
            "httpPort": self.http, "tlsPort": self.https,
            "ocspResponderURL": "", "externalAccountBindingRequired": False,
        }}))  # fmt: skip
        self.spawn(
            [PEBBLE, "-config", str(config), "-dnsserver", f"127.0.0.1:{self.dns}"],
            {**self.env, "PEBBLE_VA_NOSLEEP": "1", "PEBBLE_WFE_NONCEREJECT": "0"},
            self.folder / "pebble.log",
        )
        wait_for(self.acme)
        wait_for(self.manage)
        # What a browser would have to trust: the root Pebble made for this run.
        issued_by = httpx.get(
            f"https://127.0.0.1:{self.manage}/roots/0", verify=str(self.root)
        ).text
        self.trusted.write_text(issued_by)

    def start_caddy(self) -> None:
        """Like the container: the generated configuration for no name, and `--resume`."""
        first = self.folder / "opstend.json"
        first.write_text(caddy.text(caddy.config([], self.options())))
        self.caddy = self.spawn(
            [CADDY, "run", "--config", str(first), "--resume"], self.env, self.log
        )
        wait_for(self.https)

    def stop_caddy(self) -> None:
        assert self.caddy is not None
        self.caddy.terminate()
        self.caddy.wait(20)

    def stop(self) -> None:
        for process in self.processes:
            if process.poll() is None:
                process.terminate()
        for process in self.processes:
            process.wait(20)
        self.app.shutdown()
        self.sign_in.shutdown()

    def options(self) -> caddy.Options:
        w = Workload.model_validate(self.store.get("workload", "entry"))
        return dataclasses.replace(
            real_options(w), http_port=self.http, https_port=self.https,
            access_log=str(self.access),
        )  # fmt: skip

    # --- looking from outside ------------------------------------------------------

    def curl(self, name: str, path: str = "/", *more: str, trust: Path | None = None):
        """(status, headers, body, HTTP version) as someone on the internet gets it."""
        out = subprocess.run(
            [CURL, "-sS", "--max-time", "20", "--cacert", str(trust or self.trusted),
             "--resolve", f"{name}:{self.https}:127.0.0.1", "-D", "-", "-w",
             "\n%{http_code} %{http_version}", *more, f"https://{name}:{self.https}{path}"],
            capture_output=True, text=True, env=self.env,
        )  # fmt: skip
        if out.returncode != 0:
            return 0, {}, out.stderr.strip(), ""
        head, _, rest = out.stdout.partition("\n\n")  # text mode: one kind of line end
        body, _, last = rest.rpartition("\n")
        headers = {
            k.strip().lower(): v.strip()
            for k, _, v in (line.partition(":") for line in head.splitlines()[1:])
        }
        code, version = last.split()
        return int(code), headers, body, version

    def new(self, hostname: str, **kw) -> dict:
        w = Workload.model_validate(self.store.get("workload", "media"))
        fields = {"access": [], "certificate": "acme", "max_upload_mb": 1024, "user": "anna"}
        doc = service.document(
            self.store, w, service="web", port=w.services[0].ports[0].container,
            hostname=hostname, **{**fields, **kw},
        )  # fmt: skip
        return {"publication": doc["id"], "document": doc}

    async def publish(self, hostname: str, **kw) -> tuple[dict, dict]:
        p = self.new(hostname, **kw)
        result = await service.run(self.ctx, "publication.publish", p)
        assert await service.verify(self.ctx, "publication.publish", p, result)
        return p, result

    def stored(self, hostname: str) -> dict | None:
        return next((d for d in self.store.list("publication") if d["hostname"] == hostname), None)


real_options = service.options_of


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    missing = [n for n, v in (("CADDY", CADDY), ("PEBBLE", PEBBLE),
                              ("PEBBLE_CHALLTESTSRV", CHALLTESTSRV)) if not v]  # fmt: skip
    if missing or shutil.which("curl") is None:
        pytest.skip(f"needs curl and the binaries named by {', '.join(missing) or 'the job'}")
    lab = Lab(tmp_path_factory.mktemp("entry"))
    patch = pytest.MonkeyPatch()
    # The two things that differ from the container: where the files are, which ports.
    patch.setattr(caddy, "ACME_ROOTS", str(lab.root))
    patch.setattr(service, "options_of", lambda entry: lab.options())
    try:
        lab.start_authority()
        lab.start_caddy()
        yield lab
    finally:
        lab.stop()
        patch.undo()
        if os.environ.get("ENTRY_LOGS"):
            print(lab.log.read_text()[-6000:])


# --- the tests, in the order a name lives ------------------------------------------------


async def test_caddy_accepts_the_generated_configuration_and_refuses_a_broken_one(lab):
    entry = service.entries(lab.store, CATALOG)[0]
    await service._load(lab.ctx, entry, service.desired(lab.store, CATALOG).configs["entry"])
    broken = caddy.config([caddy.Route("a.test.example", "127.0.0.1:1")], lab.options())
    broken["apps"]["http"]["servers"]["entry"]["no_such_field"] = True
    with pytest.raises(service.EntryError) as refused:
        await service._load(lab.ctx, entry, broken)
    assert "refused the new configuration" in str(refused.value)
    assert "no_such_field" in str(refused.value), "Caddy's own reason is passed on"


async def test_the_admin_interface_is_not_on_the_network(lab):
    with socket.socket() as s:
        s.settimeout(2)
        assert s.connect_ex(("127.0.0.1", 2019)) != 0, "Caddy's usual admin port stays closed"
    assert Path("/tmp/caddy-admin.sock").is_socket()


async def test_a_name_gets_its_certificate_from_the_acme_authority_and_reaches_the_application(lab):
    await lab.publish("media.test.example")
    code, headers, body, version = lab.curl("media.test.example", "/hello")
    assert code == 200, body
    assert body.startswith("/hello host=media.test.example") and "for=127.0.0.1" in body
    assert version == "2", "HTTP/2 towards the browser"
    assert "alt-svc" not in headers, "no HTTP/3 is offered"
    # The checks OpsTend makes from the entry read the same certificate.
    seen = lab.stored("media.test.example")["status"]
    assert seen["serving"] and seen["dns_ok"] and seen["requests"] >= 1
    assert "Pebble" in seen["certificate_issuer"]
    until = datetime.datetime.fromisoformat(seen["certificate_until"])
    assert until > datetime.datetime.now(datetime.UTC)
    assert lab.hosts.rules[EDGE] and lab.hosts.rules[HOME], "both hosts got their rules first"


async def test_plain_http_only_redirects(lab):
    out = subprocess.run(
        [CURL, "-sS", "-o", "/dev/null", "-w", "%{http_code} %{redirect_url}", "-H",
         "Host: media.test.example", f"http://127.0.0.1:{lab.http}/x"],
        capture_output=True, text=True,
    )  # fmt: skip
    code, _, where = out.stdout.partition(" ")
    to = urlsplit(where)
    assert code == "308" and (to.scheme, to.hostname, to.path) == (
        "https",
        "media.test.example",
        "/x",
    ), out.stdout


async def test_security_headers_are_set_unless_the_application_sets_its_own(lab):
    _, headers, _, _ = lab.curl("media.test.example")
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert headers["x-frame-options"] == "SAMEORIGIN"
    _, own, _, _ = lab.curl("media.test.example", "/own")
    assert own["x-frame-options"] == "DENY"


async def test_hsts_comes_only_after_the_certificate_was_seen_working(lab):
    p = lab.new("later.test.example")
    result = await service.run(lab.ctx, "publication.publish", p)
    # Served, but nobody has looked at the certificate yet: no promise to browsers.
    assert (await service._serving(lab.ctx, "later.test.example", True, 60))[0]
    assert "strict-transport-security" not in lab.curl("later.test.example")[1]
    assert not lab.stored("later.test.example")["hsts"]
    # The job's check sees it working, and loads the header as part of the same job.
    assert await service.verify(lab.ctx, "publication.publish", p, result)
    assert lab.stored("later.test.example")["hsts"]
    assert not service.stale(lab.store, CATALOG)
    assert lab.curl("later.test.example")[1]["strict-transport-security"] == caddy.HSTS
    assert lab.curl("media.test.example")[1]["strict-transport-security"] == caddy.HSTS


async def test_a_name_that_is_not_public_gets_a_certificate_from_caddys_own_authority(lab):
    await lab.publish("inside.test.example", certificate="internal")
    assert lab.curl("inside.test.example")[0] == 0, "nobody trusts that authority by itself"
    installed = Path("/usr/local/share/ca-certificates").glob("Caddy_Local_Authority*")
    assert not list(installed), "and Caddy did not try to make this machine trust it"
    own_root = lab.folder / "data/caddy/pki/authorities/local/root.crt"
    code, headers, _, _ = lab.curl("inside.test.example", trust=own_root)
    assert code == 200 and "strict-transport-security" not in headers
    seen = lab.stored("inside.test.example")
    assert service.CADDY_ISSUER in seen["status"]["certificate_issuer"] and not seen["hsts"]


async def test_a_limited_name_refuses_addresses_outside_its_ranges(lab):
    await lab.publish("office.test.example", access=["10.9.9.0/24"])
    code, _, body, _ = lab.curl("office.test.example")
    assert code == 403 and body == caddy.DENIED_TEXT, "nothing of the application"
    p = {"publication": lab.stored("office.test.example")["id"]}
    await service.run(lab.ctx, "publication.remove", p)
    await lab.publish("office.test.example", access=["127.0.0.0/8"])
    assert lab.curl("office.test.example")[0] == 200


async def test_an_upload_larger_than_allowed_is_refused(lab):
    await lab.publish("small.test.example", max_upload_mb=1)
    big = lab.folder / "big.bin"
    big.write_bytes(b"x" * (2 * 1024 * 1024))
    assert lab.curl("small.test.example", "/", "--data-binary", f"@{big}")[0] == 413
    assert lab.curl("small.test.example", "/", "--data-binary", "little")[2] == "taken"


WEBSOCKET_ASK = (
    b"GET /live HTTP/1.1\r\nHost: media.test.example\r\nUpgrade: websocket\r\n"
    b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
    b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n"
)


def websocket(lab) -> ssl.SSLSocket:
    """An open WebSocket to the published application, after its first message."""
    context = ssl.create_default_context(cafile=str(lab.trusted))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    raw = socket.create_connection(("127.0.0.1", lab.https), timeout=10)
    tls = context.wrap_socket(raw, server_hostname="media.test.example")
    tls.sendall(WEBSOCKET_ASK)
    got = b""
    while not got.endswith(b"\x81\x02hi"):
        part = tls.recv(4096)
        assert part, got
        got += part
    assert got.startswith(b"HTTP/1.1 101") and b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" in got
    return tls


async def test_websockets_pass(lab):
    websocket(lab).close()


def guarded_config(lab, sign_in: int, application: int) -> dict:
    guard = caddy.Guard(
        dial=f"127.0.0.1:{sign_in}",
        path="/outpost.goauthentik.io/auth/caddy",
        prefix="/outpost.goauthentik.io/",
        copy_headers=("X-Authentik-Username",),
    )
    routes = [
        caddy.Route("media.test.example", f"127.0.0.1:{application}", guard=guard),
        caddy.Route("inside.test.example", f"127.0.0.1:{application}", certificate="internal"),
    ]
    return caddy.config(routes, lab.options())


async def test_a_guarded_name_asks_the_identity_service_before_the_application(lab):
    entry = service.entries(lab.store, CATALOG)[0]
    sign_in, application = lab.sign_in.server_address[1], lab.app.server_address[1]
    await service._load(lab.ctx, entry, guarded_config(lab, sign_in, application))
    try:
        SignIn.asked.clear()
        # Not signed in: the identity service's answer, nothing of the application.
        code, headers, body, _ = lab.curl("media.test.example", "/secret?x=1")
        assert code == 302 and headers["location"] == "/outpost.goauthentik.io/start", body
        # As Caddy's own forward_auth: the query stays, the address is in a header.
        assert SignIn.asked == [("GET", "/outpost.goauthentik.io/auth/caddy?x=1", "/secret?x=1", 0)]
        # Its own paths reach it.
        assert lab.curl("media.test.example", "/outpost.goauthentik.io/start")[2] == (
            "the sign-in page"
        )
        # Signed in: the application, told who it is; a name a client sends is not taken.
        code, _, body, _ = lab.curl(
            "media.test.example", "/who", "-H", "Cookie: signed-in=anna",
            "-H", "X-Authentik-Username: admin",
        )  # fmt: skip
        assert (code, body) == (200, "user=anna")
        code, _, body, _ = lab.curl(
            "media.test.example", "/who", "-H", "X-Authentik-Username: admin"
        )
        assert code == 302 and "user=" not in body
        # An upload is checked without its body, and then reaches the application whole.
        SignIn.asked.clear()
        code, _, body, _ = lab.curl(
            "media.test.example", "/", "-H", "Cookie: signed-in=anna", "--data-binary", "x" * 5000
        )
        assert (code, body) == (200, "taken") and SignIn.asked[0][0] == "GET"
        assert SignIn.asked[0][3] == 0, "the body never goes to the identity service"
        # A WebSocket passes once the identity service said yes.
        context = ssl.create_default_context(cafile=str(lab.trusted))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        raw = socket.create_connection(("127.0.0.1", lab.https), timeout=10)
        tls = context.wrap_socket(raw, server_hostname="media.test.example")
        tls.sendall(WEBSOCKET_ASK.replace(b"\r\n\r\n", b"\r\nCookie: signed-in=anna\r\n\r\n"))
        got = b""
        while not got.endswith(b"\x81\x02hi"):
            part = tls.recv(4096)
            assert part, got
            got += part
        tls.close()
        assert got.startswith(b"HTTP/1.1 101")
        # The identity service does not answer: 503 and never the application.
        await service._load(lab.ctx, entry, guarded_config(lab, free_port(), application))
        code, _, body, _ = lab.curl("media.test.example", "/who", "-H", "Cookie: signed-in=anna")
        assert (code, body) == (503, caddy.NO_SIGN_IN_TEXT)
        assert lab.curl("media.test.example", "/outpost.goauthentik.io/start")[0] == 503
        # The application does not answer: its own failure, not a sign-in problem.
        await service._load(lab.ctx, entry, guarded_config(lab, sign_in, free_port()))
        code, _, body, _ = lab.curl("media.test.example", "/", "-H", "Cookie: signed-in=anna")
        assert code == 502 and caddy.NO_SIGN_IN_TEXT.strip() not in body
    finally:
        await service.sync(lab.ctx)
    assert lab.curl("media.test.example", "/who")[2] == "user=None", "unguarded again"


def spelled(lab, name: str, path: str) -> tuple[int, bytes]:
    """A request whose path goes out exactly as written: curl would tidy it."""
    context = ssl.create_default_context(cafile=str(lab.trusted))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    with (
        socket.create_connection(("127.0.0.1", lab.https), timeout=10) as raw,
        context.wrap_socket(raw, server_hostname=name) as tls,
    ):
        tls.sendall(f"GET {path} HTTP/1.1\r\nHost: {name}\r\nConnection: close\r\n\r\n".encode())
        got = b""
        while part := tls.recv(65536):
            got += part
    return int(got.split()[1]), got.partition(b"\r\n\r\n")[2]


async def test_a_target_is_checked_against_what_was_confirmed(lab, tmp_path, monkeypatch):
    """What `trust.look` offers passes in Caddy, and what it refuses Caddy refuses too."""
    import ipaddress

    monkeypatch.setattr(trust, "NETWORKS", (ipaddress.ip_network("127.0.0.0/8"),))
    entry = service.entries(lab.store, CATALOG)[0]
    port = free_port()
    box = [x509.DNSName("box.lan")]
    root, stranger = Made("Workshop CA", ca=True), Made("Workshop CA", ca=True)

    async def answers(known: trust.TargetTrust | None) -> int:
        route = caddy.Route(
            "media.test.example", f"127.0.0.1:{port}", upstream_tls=True, trust=known
        )
        await service._load(lab.ctx, entry, caddy.config([route], lab.options()))
        return lab.curl("media.test.example")[0]

    def seen(**kw) -> trust.Seen:
        return trust.look(trust.Look(address="127.0.0.1", port=port, **kw))

    try:
        for first, renewed, other in (
            # Self-signed, by address and by name: every other certificate is another one.
            ([Made("a", [ADDRESS])], None, [Made("a", [ADDRESS])]),
            ([Made("b", box)], None, [Made("b", box)]),
            # An authority of one's own: renewed passes, another authority of the same name
            # and another name of the same authority do not.
            ([Made("c", box, root), root], [Made("c", box, root), root],
             [Made("c", box, stranger), stranger]),
            ([Made("d", box, root), root], [Made("d", box, root)],
             [Made("d", [x509.DNSName("tv.lan")], root), root]),
        ):  # fmt: skip
            with serving(tmp_path, *first, port=port):
                known = seen().found
                assert known is not None and await answers(known) == 200
            if renewed:
                with serving(tmp_path, *renewed, port=port):
                    assert seen(trust=known).ok is True and await answers(known) == 200
            with serving(tmp_path, *other, port=port) as (_, received):
                assert seen(trust=known).ok is False and await answers(known) == 502
                assert not any(received), "no request reached what answered instead"
                assert await answers(None) == 200, "unchecked, as before"
    finally:
        await service.sync(lab.ctx)


async def test_a_blocked_path_is_closed_however_it_is_spelled(lab):
    name = "vault.test.example"
    p, _ = await lab.publish(name, path_rules=[PathRule(path="/admin")])
    try:
        for path in (
            "/admin", "/admin/", "/ADMIN", "/Admin/users", "//admin", "///admin//users", "/./admin",
            "/x/../admin", "/admin/../admin", "/admin/../api", "/%61dmin", "/%2Fadmin", "/admin%2F",
            "/admin%2Fusers", "/%2e/admin", "/x/%2e%2e/admin", "/admin?x=1", "/admin;x=1",
            "/admin%3Bx", "/admin%00", "/admin%20", "/admin%5Cusers", "/%5Cadmin", "/admin%252F",
            # As applications read it that drop path parameters or take "\\" for "/".
            "/x/..;/admin", "/;x/admin", "/;/admin", "/x%5C..%5Cadmin", "/.;/admin", "/;a/;b/admin",
            "/x/..;a=1/admin/users", "/x/y/..;/..;/ADMIN", "/x/%2e%2e%3B/admin", "/x%2F..%3Bv/admin",
            f"https://{name}/admin",
        ):  # fmt: skip
            code, body = spelled(lab, name, path)
            assert (code, body.decode()) == (403, caddy.BLOCKED_TEXT), path
        # What is beside it reaches the application as it was sent.
        for path in ("/", "/administrator", "/api/admin", "/api/x?next=/admin", "/x%2Fy",
                     "/api;v=1/users", "/files/admin-list;x", "/x;y/administrator",
                     "/api;v=1/admin", "/x/..;/administrator"):  # fmt: skip
            code, body = spelled(lab, name, path)
            assert code == 200 and body.decode().startswith(f"{path} host={name}"), path
    finally:
        await service.run(lab.ctx, "publication.remove", {"publication": p["publication"]})


async def test_a_path_with_sign_in_asks_there_and_leaves_the_rest_open(lab):
    entry = service.entries(lab.store, CATALOG)[0]
    guard = caddy.Guard(
        dial=f"127.0.0.1:{lab.sign_in.server_address[1]}",
        path="/outpost.goauthentik.io/auth/caddy",
        prefix="/outpost.goauthentik.io/",
        copy_headers=("X-Authentik-Username",),
    )
    name = "media.test.example"
    route = caddy.Route(name, f"127.0.0.1:{lab.app.server_address[1]}", guard=guard,
                        sign_in_paths=("/admin", "/who"))  # fmt: skip
    await service._load(lab.ctx, entry, caddy.config([route], lab.options()))
    try:
        for path in ("/admin", "//admin", "/%61dmin", "/x/../ADMIN/users", "/x/..;/admin",
                     "/;/admin", "/x%5C..%5Cadmin"):  # fmt: skip
            assert spelled(lab, name, path)[0] == 302, path
        assert lab.curl(name, "/api")[0] == 200
        assert lab.curl(name, "/outpost.goauthentik.io/start")[2] == "the sign-in page"
        code, _, body, _ = lab.curl(name, "/who", "-H", "Cookie: signed-in=anna")
        assert (code, body) == (200, "user=anna")
        # No sign-in service: closed there, and on the rest no client names itself.
        nobody = dataclasses.replace(
            route, guard=dataclasses.replace(guard, dial=""), sign_in_paths=("/admin",)
        )
        await service._load(lab.ctx, entry, caddy.config([nobody], lab.options()))
        assert spelled(lab, name, "/admin")[0] == spelled(lab, name, "/x/..;/admin")[0] == 503
        code, _, body, _ = lab.curl(name, "/who", "-H", "X-Authentik-Username: admin")
        assert (code, body) == (200, "user=None")
    finally:
        await service.sync(lab.ctx)


async def test_a_blocked_path_of_two_segments_is_closed_however_it_is_spelled(lab):
    name = "deep.test.example"
    p, _ = await lab.publish(name, path_rules=[PathRule(path="/a/b")])
    try:
        for path in (
            "/a/b",
            "/a;x/b",
            "/a/x/..;/b",
            "/a/;x/b;y/c",
            "/x/..;/a/b",
            "/a%5Cx%5C..%5Cb",
        ):
            assert spelled(lab, name, path)[0] == 403, path
        for path in ("/a", "/b", "/a/c/b", "/a;x/c", "/b/..;/a", "/x/a/b"):
            code, body = spelled(lab, name, path)
            assert code == 200 and body.decode().startswith(f"{path} host={name}"), path
    finally:
        await service.run(lab.ctx, "publication.remove", {"publication": p["publication"]})


async def test_a_request_in_flight_survives_loading_a_new_configuration(lab):
    result: list = []
    slow = threading.Thread(target=lambda: result.append(lab.curl("media.test.example", "/slow")))
    slow.start()
    await asyncio.sleep(0.5)
    await lab.publish("second.test.example", certificate="internal")
    # While Caddy changes its configuration, the port never stops answering.
    assert lab.curl("media.test.example")[0] == 200
    await asyncio.to_thread(slow.join, 30)
    assert result and result[0][0] == 200 and result[0][2].startswith("/slow"), result


async def test_requests_are_logged_and_counted_per_name_whatever_a_stranger_sends(lab):
    before = lab.stored("media.test.example")["status"]["requests"]
    for _ in range(3):
        assert lab.curl("media.test.example")[0] == 200
    # A name spelled with a port is the same name; nothing is kept per spelling.
    lab.curl("media.test.example", "/", "-H", "Host: media.test.example:1")
    lab.curl("media.test.example", "/", "-H", "Host: MEDIA.test.example")
    await asyncio.sleep(0.3)  # Caddy writes its log a moment after it answers
    await service.observe(lab.ctx, force=True)
    assert lab.stored("media.test.example")["status"]["requests"] >= before + 5
    assert lab.stored("inside.test.example")["status"]["requests"] >= 1
    again = lab.stored("media.test.example")["status"]["requests"]
    await service.observe(lab.ctx, force=True)
    assert lab.stored("media.test.example")["status"]["requests"] <= again + 1, "the probe only"
    lines = [json.loads(line) for line in lab.access.read_text().splitlines()]
    assert any(
        line["request"]["host"].startswith("media.test.example") and line["status"] == 200
        for line in lines
    )
    assert all("ts" in line and "duration" in line for line in lines)


async def test_a_name_nobody_published_gets_nothing_of_any_application(lab):
    code, _, why, _ = lab.curl("other.test.example")
    assert code == 0 and "alert" in why.lower(), "no certificate, no connection"
    # Asked for by address, or with a name that does not match the connection:
    wrong = lab.curl("media.test.example", "/", "-H", "Host: inside.test.example")
    assert wrong[0] in (421, 403) and "host=" not in wrong[2]
    entry = service.entries(lab.store, CATALOG)[0]
    assert not (await service.probe(lab.ctx, entry, "other.test.example")).serving


async def test_withdrawing_stops_the_name_and_the_way_back_serves_it_again(lab):
    p = {"publication": lab.stored("media.test.example")["id"]}
    open_before = websocket(lab)
    result = await service.run(lab.ctx, "publication.withdraw", p)
    assert await service.verify(lab.ctx, "publication.withdraw", p, result)
    assert lab.curl("media.test.example")[0] == 0, "the name is gone for everyone"
    # Also for who was connected: an open WebSocket ends with the withdrawal.
    open_before.settimeout(10)
    try:
        open_before.recv(4096)  # the end of the stream, or a frame that closes it
        ended = True
    except (ConnectionError, ssl.SSLError):
        ended = True
    except TimeoutError:
        ended = False
    open_before.close()
    assert ended, "still connected ten seconds after the withdrawal"
    assert lab.curl("inside.test.example", trust=lab.folder
                    / "data/caddy/pki/authorities/local/root.crt")[0] == 200  # fmt: skip
    await service.undo(lab.ctx, "publication.withdraw", p, result)
    assert lab.curl("media.test.example")[0] == 200, "with the certificate it already had"


async def test_a_name_the_authority_refuses_is_taken_back_with_its_reason(lab):
    # The authority cannot look the name up: no certificate.
    httpx.post(f"http://127.0.0.1:{lab.dns_manage}/set-servfail",
               json={"host": "broken.test.example"})  # fmt: skip
    lab.ctx.wait = 8
    try:
        p = lab.new("broken.test.example")
        result = await service.run(lab.ctx, "publication.publish", p)
        with pytest.raises(service.EntryError) as failed:
            await service.verify(lab.ctx, "publication.publish", p, result)
    finally:
        lab.ctx.wait = 40
    assert "was taken back" in str(failed.value)
    assert "broken.test.example" in str(failed.value)
    assert lab.stored("broken.test.example") is None
    assert lab.curl("media.test.example")[0] == 200, "the others never noticed"


async def test_a_configuration_that_cannot_be_loaded_leaves_the_one_in_use(lab):
    entry = service.entries(lab.store, CATALOG)[0]
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen()
    try:
        options = dataclasses.replace(lab.options(), https_port=taken.getsockname()[1])
        cannot = caddy.config([caddy.Route("z.test.example", "127.0.0.1:1")], options)
        with pytest.raises(service.EntryError) as failed:
            await service._load(lab.ctx, entry, cannot)
    finally:
        taken.close()
    assert "could not load the new configuration" in str(failed.value)
    assert lab.curl("media.test.example")[0] == 200


async def test_after_a_restart_caddy_serves_what_was_loaded_last(lab):
    lab.stop_caddy()
    assert lab.curl("media.test.example")[0] == 0
    lab.start_caddy()
    for _ in range(50):
        if lab.curl("media.test.example")[0] == 200:
            break
        await asyncio.sleep(0.2)
    assert lab.curl("media.test.example")[0] == 200, "names and certificates are kept"
    assert not service.stale(lab.store, CATALOG)


async def test_real_caddy_passes_the_checks_of_an_image_and_names_what_it_refuses(lab):
    """What OpsTend asks of an image of one's own, answered by the real Caddy: its
    version, and the configuration of this entry - every name, both kinds of
    certificate, limits and the log - without the one file only the entry has.
    """
    entry = service.entries(lab.store, CATALOG)[0]
    own = "registry.test.example/ops/caddy@sha256:" + "c4" * 32
    version = await service.check_image(lab.ctx, entry, own)
    assert version.startswith("2.") and service.versions(lab.store) == {"entry": version}
    config = service.desired(lab.store, CATALOG).configs["entry"]
    assert "trusted_roots_pem_files" in json.dumps(config), "this entry has an authority of its own"
    unknown = json.loads(json.dumps(config))
    unknown["apps"]["http"]["servers"]["entry"]["a_field_of_a_later_caddy"] = True
    with pytest.raises(image.Refused) as refused:
        await image.check(lab.hosts, entry, own, unknown, CATALOG["caddy"])
    assert "refuses the configuration OpsTend writes" in str(refused.value)
    assert "a_field_of_a_later_caddy" in str(refused.value), "Caddy's own reason is passed on"
    assert lab.curl("media.test.example")[0] == 200, "the running entry was not touched"
