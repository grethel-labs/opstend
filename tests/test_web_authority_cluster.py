"""Turning the web authority on, and nodes taking certificates of it (#716)."""

from __future__ import annotations

import asyncio
import contextlib
import http.server
import os
import socket
import ssl
import threading
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from opstend import webtls
from opstend.adapters.base import pinned_context
from opstend.cluster import webauthority
from opstend.core import jobs
from opstend.entry import trust
from opstend.secrets import offer, open_sealed


def _node(node_id, address, names, *, replaceable=True, features=True, network=""):
    return {
        "id": node_id,
        "name": node_id,
        "address": address,
        "state": "healthy",
        "features": [webauthority.FEATURE] if features else [],
        "web": {"names": names, "network": network, "replaceable": replaceable},
    }


class _Store:
    def __init__(self, nodes):
        self.nodes = nodes

    def list(self, kind):
        return self.nodes if kind == "node" else []

    def get(self, kind, key):
        return next((n for n in self.list(kind) if n["id"] == key), None)


class _Runtime:
    def my_address(self):
        return self.config.node.address

    def __init__(self, nodes):
        self.store = _Store(nodes)


def test_the_plan_leaves_out_old_nodes_and_certificates_of_ones_own():
    rt = _Runtime(
        [
            _node("node-a1", "10.0.3.7", ["node-a1", "10.0.3.7"], network="10.0.3.7/24"),
            _node("node-b1", "10.0.3.8", ["node-b1"], replaceable=False),
            _node("node-c1", "10.0.3.9", ["node-c1"], features=False),
        ]
    )
    found = webauthority.plan(rt)
    assert list(found["nodes"]) == ["node-a1"]
    assert {n["node"]: n["why"] for n in found["left"]} == {"node-b1": "own", "node-c1": "old"}
    assert "10.0.3.0/24" in found["permitted"]


def test_a_node_never_gets_a_name_another_node_uses():
    rt = _Runtime(
        [
            _node("node-a1", "10.0.3.7", ["node-a1", "10.0.3.7"]),
            # It claims the other one's address and name.
            _node("node-b1", "10.0.3.8", ["node-b1", "10.0.3.7", "node-a1", "127.0.0.1"]),
        ]
    )
    found = webauthority.plan(rt)["nodes"]["node-b1"]
    assert "10.0.3.7" not in found and "node-a1" not in found
    assert "node-b1" in found and "127.0.0.1" in found


def test_short_names_of_letters_only_are_covered_only_when_asked_for():
    rt = _Runtime([_node("n1", "10.0.3.7", ["nas", "10.0.3.7"])])
    assert webauthority.plan(rt)["uncovered"] == ["nas"]
    asked = webauthority.plan(rt, "fleet", ["nas", "bank.example.com"])
    assert asked["uncovered"] == [] and "nas" in asked["permitted"]
    # Only names a node really has can be added.
    assert "bank.example.com" not in asked["permitted"]


class _Web:
    """One node with a real web port, without a cluster around it."""

    def my_address(self):
        return self.config.node.address

    def __init__(self, tmp_path, port_context):
        data = tmp_path / "data"
        data.mkdir()
        own = tmp_path / "tls.crt"
        own.write_bytes((cert := webtls.make(["127.0.0.1", "localhost"]))[0])
        (tmp_path / "tls.key").write_bytes(cert[1])
        port_context.load_cert_chain(own, tmp_path / "tls.key")
        self.context = port_context
        self.web_certificate_file = self.web_certificate = own
        self.identity = SimpleNamespace(path=lambda name: data / name)
        self.config = SimpleNamespace(
            data_dir=data,
            node=SimpleNamespace(id="n1", address="127.0.0.1"),
            listen=SimpleNamespace(web="0.0.0.0:0"),
            cluster=SimpleNamespace(name="home"),
        )
        self.audit = SimpleNamespace(record=lambda *a, **k: None)
        self.docs = {("node", "n1"): _node("n1", "127.0.0.1", ["127.0.0.1", "localhost"])}
        self.store = SimpleNamespace(
            meta=lambda key: None,
            get=lambda kind, key: self.docs.get((kind, key)),
            list=lambda kind: [d for (k, _), d in self.docs.items() if k == kind],
            where=lambda kind, field, value: [
                d for (k, _), d in self.docs.items() if k == kind and d.get(field) == value
            ],
        )
        self.demo = False
        self.jobs: list = []
        self.engine = SimpleNamespace(
            list=lambda target=None: [j for j in self.jobs if target in (None, j.target)]
        )
        self.web_before: list = []
        self.web_retry_at = 0.0
        self.adapters = dict
        self.entry_ctx = lambda: None
        self.raft = SimpleNamespace(voters=["n1"], leader_id="n1")
        self.reloads = True

    async def write(self, op):
        self.docs[op["kind"], op["id"]] = op["data"]

    def reload_web(self):
        own = self.web_certificate_file
        cert = webtls.served(self.config.data_dir, own)
        self.web_certificate = cert or own
        key = cert.with_name("tls.key") if cert else own.with_name("tls.key")
        if self.reloads:
            self.context.load_cert_chain(self.web_certificate, key)


def _later(monkeypatch, days):
    """The renewal looks at a clock that many days ahead."""

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=days)

    monkeypatch.setattr(webauthority, "datetime", Later)


def _ends_in(monkeypatch, days):
    """Authorities made from now on end after that many days."""
    monkeypatch.setattr(webtls, "authority", partial(webtls.authority, days=days))


@contextlib.asynccontextmanager
async def _web_node(tmp_path):
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    rt = _Web(tmp_path, context)

    async def serve(reader, writer):
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=context)
    rt.config.listen.web = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
    async with server:
        yield rt


async def _turn_on(rt, **how):
    step = webauthority.step(rt, how.get("scope", "fleet"), [], how.get("replace", False))
    return await webauthority.Enable(rt).run(step.params, SimpleNamespace(log=lambda m: None))


async def test_turning_it_on_serves_a_certificate_of_the_authority(tmp_path, monkeypatch):
    async with _web_node(tmp_path) as rt:
        first = rt.web_certificate_file.read_bytes()
        assert await _turn_on(rt) == {}
        ca = rt.docs["web_authority", "current"]["ca"].encode()
        assert rt.web_certificate != rt.web_certificate_file
        assert webtls.issued_by(rt.web_certificate.read_bytes(), ca)
        assert rt.web_certificate_file.read_bytes() == first  # the file stays
        key = rt.identity.path("web-ca.key")
        assert key.stat().st_mode & 0o777 == 0o600
        assert (rt.config.data_dir / "web" / "tls.key").stat().st_mode & 0o777 == 0o600
        assert not webauthority.due(rt)

        # Renewal needs nobody, and the authority stays.
        served = rt.web_certificate.read_bytes()
        _later(monkeypatch, 80)
        assert webauthority.due(rt)
        rt.raft.role = None
        assert await webauthority.renew_if_due(rt)
        assert rt.web_certificate.read_bytes() != served
        assert rt.docs["web_authority", "current"]["ca"].encode() == ca

        # Somebody who renews the file gets that one again.
        rt.web_certificate_file.write_bytes(webtls.make(["127.0.0.1"])[0])
        assert webtls.served(rt.config.data_dir, rt.web_certificate_file) is None


async def test_a_node_that_does_not_answer_with_it_keeps_its_certificate(tmp_path):
    async with _web_node(tmp_path) as rt:
        rt.reloads = False  # the web port goes on presenting the old one
        with pytest.raises(jobs.JobError):
            await _turn_on(rt)
        assert rt.web_certificate == rt.web_certificate_file
        assert not (rt.config.data_dir / "web" / "tls.crt").exists()


async def test_a_certificate_of_ones_own_is_never_replaced(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        ca, key = webtls.authority("other", ["127.0.0.0/8"])
        rt.web_certificate_file.write_bytes(webtls.issue(ca, key, ["127.0.0.1"])[0])
        with pytest.raises(RuntimeError):
            await webauthority.adopt(rt)


async def test_a_node_is_signed_only_the_names_written_down_for_it(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        public = ec.generate_private_key(ec.SECP256R1()).public_key()
        pem = public.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        assert webtls.names(webauthority.sign_for(rt, "n1", pem)) == [
            "127.0.0.1", "localhost", "::1",
        ]  # fmt: skip
        with pytest.raises(RuntimeError):
            webauthority.sign_for(rt, "stranger", pem)


async def test_a_node_that_joins_later_takes_a_certificate_by_itself(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        rt.docs["node", "n2"] = _node("n2", "127.0.0.2", ["127.0.0.2", "127.0.0.1"])
        await webauthority.enroll_new(rt)
        doc = rt.docs["web_authority", "current"]
        assert doc["join"] == ["n2"] and "127.0.0.2" in doc["nodes"]["n2"]


async def test_programs_on_the_node_trust_the_certificate_it_presents_now(tmp_path):
    async with _web_node(tmp_path) as rt:
        own = rt.web_certificate_file
        assert (webtls.served(Path(rt.config.data_dir), own) or own) == own
        await _turn_on(rt)
        presented = webtls.served(Path(rt.config.data_dir), own) or own
        assert presented == rt.web_certificate
        port = int(rt.config.listen.web.rpartition(":")[2])
        _, writer = await asyncio.open_connection(
            "127.0.0.1", port, ssl=pinned_context(presented.read_text()), server_hostname="x"
        )
        writer.close()


async def test_the_authority_people_trust_is_kept_while_it_covers_every_node(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        ca = rt.docs["web_authority", "current"]["ca"]
        rt.docs["node", "n2"] = _node("n2", "127.0.0.9", ["127.0.0.9"])
        rt.docs["node", "n2"]["web"]["names"].append("n2.example.org")
        assert webauthority.step(rt, "fleet", [], False).params["new"] is False
        rt.docs["node", "n2"]["address"] = "10.9.9.9"  # outside what it may vouch for
        assert webauthority.step(rt, "fleet", [], False).params["new"] is True
        assert webauthority.step(rt, "fleet", [], True).params["new"] is True
        assert rt.docs["web_authority", "current"]["ca"] == ca


async def test_a_renewed_file_is_replaced_again_and_one_of_ones_own_is_not(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        own = rt.web_certificate_file
        cert, key = webtls.make(["127.0.0.1", "localhost"])
        own.write_bytes(cert)  # `opstend web-certificate --renew`, or a moved controller
        own.with_name("tls.key").write_bytes(key)
        assert webtls.served(rt.config.data_dir, own) is None and webauthority.due(rt)
        ca, ca_key = webtls.authority("other", ["127.0.0.0/8"])
        own.write_bytes(webtls.issue(ca, ca_key, ["127.0.0.1"])[0])
        assert not webauthority.due(rt)


def test_the_entry_checks_a_target_with_our_certificate_against_the_authority():
    ca, key = webtls.authority("home", ["127.0.0.0/8"])
    leaf = webtls.issue(ca, key, ["127.0.0.1"])[0]
    doc = {"ca": ca.decode()}
    store = SimpleNamespace(get=lambda kind, _: doc if kind == "web_authority" else None)
    seen = trust.of_certificate("certificate", trust.one_certificate(leaf.decode()), "127.0.0.1")
    found = trust.ours(store, seen, "127.0.0.1")
    assert found is not None and found.own and found.check == "authority"
    assert found.pem == ca.decode()
    assert trust.ours(store, seen, "127.0.0.2") is None  # the certificate does not name it
    other = trust.one_certificate(webtls.make(["127.0.0.1"])[0].decode())
    assert trust.ours(store, trust.of_certificate("certificate", other, "x"), "127.0.0.1") is None


def test_the_leader_keeps_only_a_report_of_the_right_form():
    kept = webauthority.reported({"names": ["a", 5, "x" * 300], "replaceable": "yes"})
    assert kept is not None and kept["names"] == ["a"] and kept["replaceable"] is False
    assert webauthority.reported(None) is None and webauthority.reported({"names": "a"}) is None


def test_the_network_of_an_address_is_read_from_the_kernels_tables(tmp_path):
    def little(address: str) -> str:
        return socket.inet_aton(address)[::-1].hex().upper()

    rows = [("0.0.0.0", "10.0.3.1", "0.0.0.0"), ("10.0.3.0", "0.0.0.0", "255.255.255.0")]
    (tmp_path / "route").write_text(
        "Iface Destination Gateway Flags RefCnt Use Metric Mask\n"
        + "".join(f"eth0 {little(d)} {little(g)} 1 0 0 0 {little(m)}\n" for d, g, m in rows)
    )
    (tmp_path / "if_inet6").write_text("fd000000000000000000000000000007 02 40 00 80 eth0\n")
    assert webauthority._network("10.0.3.7", tmp_path) == "10.0.3.7/24"
    assert webauthority._network("192.168.1.2", tmp_path) == ""
    assert webauthority._network("fd00::7", tmp_path) == "fd00::7/64"
    assert webauthority._network("node-a1", tmp_path) == ""


async def test_nodes_ask_each_other_over_the_cluster_port(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        rt.raft.voters.append("n2")
        rt.docs["web_authority", "current"]["nodes"]["n2"] = ["127.0.0.2"]
        node = ec.generate_private_key(ec.SECP256R1())
        public = serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        peer = SimpleNamespace(node_id="n2", public_key_pem=node.public_key().public_bytes(*public))
        app = FastAPI()
        webauthority.routes(app, rt, lambda request: peer)
        client = TestClient(app)
        asked = client.post(
            "/cluster/web-certificate/sign",
            json={"public": peer.public_key_pem.decode()},
        )
        assert asked.status_code == 200, asked.text
        assert webtls.names(asked.json()["cert"].encode()) == ["127.0.0.2"]
        sealing, kem = offer()
        asked = client.post("/cluster/web-certificate/key", json={"sealing": sealing})
        assert asked.status_code == 200, asked.text
        assert (
            open_sealed(node, asked.json()["sealed"], kem)
            == rt.identity.path("web-ca.key").read_bytes()
        )
        rt.raft.voters.remove("n2")
        assert client.post("/cluster/web-certificate/key", json={}).status_code == 403
        # Only the leading node tells another to take a certificate.
        asked = client.post("/cluster/web-certificate/adopt", json={"authority": "x"})
        assert asked.status_code == 403


async def test_a_person_can_take_a_node_back_to_its_own_certificate(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        webtls.go_back(rt.config.data_dir)
        assert webtls.served(rt.config.data_dir, rt.web_certificate_file) is None
        rt.docs["web_authority", "current"]["join"] = ["n1"]
        assert not webauthority.due(rt)
        await _turn_on(rt)  # turning it on again takes it back in
        assert webtls.served(rt.config.data_dir, rt.web_certificate_file) is not None


async def test_nothing_is_renewed_before_the_web_app_listens(tmp_path, monkeypatch):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        rt.raft.role = None
        served = rt.web_certificate.read_bytes()
        rt.config.listen.web = "127.0.0.1:1"  # nothing answers there
        _later(monkeypatch, 80)
        assert webauthority.due(rt)
        assert await webauthority.renew_if_due(rt) is False
        assert rt.web_certificate.read_bytes() == served


async def test_a_later_computers_name_is_named_as_uncovered_and_a_new_authority_covers_it(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        rt.docs["node", "n2"] = _node("n2", "127.0.0.2", ["b-2", "127.0.0.2"])
        assert webauthority.overview(rt, "fleet")["uncovered"] == ["b-2"]
        step = webauthority.step(rt, "fleet", [], True)
        assert "b-2" in step.params["permitted"] and step.params["new"] is True
        assert "If more computers will join later" in webauthority.describe(rt, step.params)


async def test_the_longest_renewal_window_does_not_renew_a_fresh_certificate(tmp_path, monkeypatch):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        assert not webauthority.due(rt, within_days=90)
        _later(monkeypatch, 46)
        assert webauthority.due(rt, within_days=90)


async def test_nothing_is_renewed_that_the_authoritys_end_would_cut_as_short(tmp_path, monkeypatch):
    _ends_in(monkeypatch, 35)
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        assert not webauthority.due(rt, within_days=90)
        _later(monkeypatch, 30)
        assert not webauthority.due(rt, within_days=90)


async def test_an_authority_near_its_end_is_said_with_the_job_to_replace_it(tmp_path, monkeypatch):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        assert webauthority.wanted(rt) == []
        assert webauthority.overview(rt, "fleet")["expiring"] is False
    _ends_in(monkeypatch, 100)
    (tmp_path / "b").mkdir()
    async with _web_node(tmp_path / "b") as rt:
        await _turn_on(rt)
        assert webauthority.overview(rt, "fleet")["expiring"] is True
        (item,) = webauthority.wanted(rt)
        assert item["ask"] and item["steps"][0].params["replace"] is True
        # Declined, it stays as a warning without a job.
        rt.docs["job", "j"] = {"state": "rejected", "idempotency_key": item["key"]}
        assert webauthority.wanted(rt)[0]["steps"] == []


async def test_a_node_that_moved_waits_for_a_person_and_says_so(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        rt.config.node.address = rt.docs["node", "n1"]["address"] = "127.0.0.9"
        rt.docs["node", "n1"]["web"]["authority"] = True
        assert not webauthority.due(rt, within_days=90)
        assert webauthority.overview(rt, "fleet")["confirm"] == ["n1"]
        (item,) = webauthority.wanted(rt)
        assert item["ask"] and "127.0.0.9" in item["steps"][0].params["nodes"]["n1"]


async def test_a_pair_that_does_not_fit_is_taken_again(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        (rt.config.data_dir / "web" / "tls.key").write_bytes(webtls.make(["a"])[1])
        assert webauthority.due(rt)


async def test_the_old_key_stays_when_the_new_authority_cannot_be_stored(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        key = rt.identity.path("web-ca.key").read_bytes()

        async def fail(op):
            raise OSError("no quorum")

        rt.write = fail
        with pytest.raises(OSError, match="no quorum"):
            await _turn_on(rt, replace=True)
        assert rt.identity.path("web-ca.key").read_bytes() == key


async def test_a_renewal_that_failed_is_not_tried_again_at_once(tmp_path, monkeypatch):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        rt.raft.role = None
        _later(monkeypatch, 80)
        tried = []

        async def fail(rt):
            tried.append(1)
            raise RuntimeError("no")

        monkeypatch.setattr(webauthority, "adopt", fail)
        with pytest.raises(RuntimeError):
            await webauthority.renew_if_due(rt)
        assert await webauthority.renew_if_due(rt) is False
        assert tried == [1]


@pytest.mark.parametrize("name", ["nobody", "ba-d", "bank.example.com", "\u00e4"])
def test_only_a_short_name_a_computer_has_can_be_asked_for(tmp_path, name):
    rt = SimpleNamespace(store=_Store([_node("n1", "10.0.3.7", ["nas", "ba-d"])]))
    with pytest.raises(HTTPException) as refused:
        webauthority.job(rt, "fleet", [name], False, "admin")
    assert refused.value.status_code == 422


def _published(rt, monkeypatch, fail=()):
    """Two names that lead to this node and check its own certificate."""
    from opstend.entry import service
    from opstend.entry.trust import TargetTrust, of_certificate, one_certificate

    own = one_certificate(rt.web_certificate_file.read_text())
    rt.docs["node", "n1"]["web"]["fingerprint"] = webtls.fingerprint(
        rt.web_certificate_file.read_bytes()
    )
    check = of_certificate("certificate", own, "127.0.0.1")
    check.own = True
    for name in ("one", "two"):
        rt.docs["publication", name] = {
            "hostname": f"{name}.example.org",
            "target": "127.0.0.1:8443",
            "upstream_trust": check.model_dump(mode="json"),
        }
    asked: list = []

    def publications(store):
        return [
            SimpleNamespace(
                id=name,
                state="live",
                protocol="http",
                upstream_https=True,
                target=doc["target"],
                upstream_trust=TargetTrust.model_validate(doc["upstream_trust"]),
            )
            for (kind, name), doc in list(rt.docs.items())
            if kind == "publication"
        ]

    async def run(ctx, action, p):
        if p["publication"] in fail and p["trust"]["check"] == "authority":
            raise service.EntryError("the target shows another certificate")
        asked.append((p["publication"], p["trust"]["check"]))
        doc = rt.docs["publication", p["publication"]]
        rt.docs["publication", p["publication"]] = {**doc, "upstream_trust": p["trust"]}
        return {}

    async def verify(ctx, action, p, result):
        return True

    monkeypatch.setattr(service, "provider", lambda store, adapters: "managed")
    monkeypatch.setattr(service, "publications", publications)
    monkeypatch.setattr(service, "run", run)
    monkeypatch.setattr(service, "verify", verify)
    return asked


async def test_published_names_of_the_web_app_are_switched_with_it(tmp_path, monkeypatch):
    async with _web_node(tmp_path) as rt:
        asked = _published(rt, monkeypatch)
        step = webauthority.step(rt, "fleet", [], False)
        assert step.params["published"] == {"n1": ["one", "two"]}
        assert "one.example.org, two.example.org" in webauthority.describe(rt, step.params)
        assert await _turn_on(rt) == {}
        assert asked == [("one", "authority"), ("two", "authority")]
        # Replacing it: the names that check the old authority are switched again.
        asked.clear()
        await _turn_on(rt, replace=True)
        assert asked == [("one", "authority"), ("two", "authority")]
        ca = rt.docs["web_authority", "current"]["ca"].encode()
        doc = rt.docs["publication", "one"]["upstream_trust"]
        assert doc["fingerprint"] == webtls.fingerprint(ca) and doc["own"]


async def test_a_name_that_cannot_be_switched_takes_the_computer_back(tmp_path, monkeypatch):
    async with _web_node(tmp_path) as rt:
        asked = _published(rt, monkeypatch, fail=("two",))
        with pytest.raises(jobs.JobError):
            await _turn_on(rt)
        assert rt.web_certificate == rt.web_certificate_file
        assert not (rt.config.data_dir / "web" / "tls.crt").exists()
        assert asked == [("one", "authority"), ("one", "certificate")]


@contextlib.contextmanager
def _https(tmp_path, cert, key):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"version": "9"}'
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    (tmp_path / "s.crt").write_bytes(cert)
    (tmp_path / "s.key").write_bytes(key)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(tmp_path / "s.crt", tmp_path / "s.key")
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"https://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.parametrize("which", ["own", "authority"])
def test_the_health_check_takes_either_certificate(tmp_path, which):
    """An update must not be taken back because the web app fell back to its own file,
    or renewed while it was waited for."""
    from opstend.updates import selfupdate

    own, own_key = webtls.make(["127.0.0.1"])
    ca, ca_key = webtls.authority("home", ["127.0.0.0/8"])
    leaf, leaf_key = webtls.issue(ca, ca_key, ["127.0.0.1"])
    (tmp_path / "own.crt").write_bytes(own)
    data = tmp_path / "data"
    (data / "web").mkdir(parents=True)
    (data / "web" / "tls.crt").write_bytes(leaf)
    pair = (own, own_key) if which == "own" else (leaf, leaf_key)
    presented = partial(webtls.presented, data=data)
    with _https(tmp_path, *pair) as url, pytest.MonkeyPatch.context() as patch:
        patch.setattr(webtls, "presented", presented)
        assert selfupdate.healthy(url, 5, tmp_path / "own.crt", "9")


def test_going_back_as_root_leaves_the_files_to_the_service(tmp_path, monkeypatch):
    given: list = []
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "chown", lambda path, uid, gid, **kw: given.append((path, uid)))
    webtls.go_back(tmp_path)
    owner = tmp_path.stat().st_uid
    assert given == [(tmp_path / "web", owner), (tmp_path / webtls.OWN, owner)]


async def test_a_name_to_a_node_that_does_not_lead_is_switched_too(tmp_path, monkeypatch):
    """A person confirmed exactly its certificate, so OpsTend does not know it as its own."""
    async with _web_node(tmp_path) as rt:
        _published(rt, monkeypatch)
        doc = rt.docs["publication", "one"]
        rt.docs["publication", "one"] = {
            **doc,
            "upstream_trust": {**doc["upstream_trust"], "own": False},
        }
        step = webauthority.step(rt, "fleet", [], False)
        assert step.params["published"] == {"n1": ["one", "two"]}


async def test_a_name_still_checking_an_earlier_authority_is_switched_later(tmp_path, monkeypatch):
    async with _web_node(tmp_path) as rt:
        asked = _published(rt, monkeypatch)
        await _turn_on(rt)
        # The replacement does not reach the node: it and its names keep the earlier one.
        rt.reloads = False
        with pytest.raises(jobs.JobError):
            await _turn_on(rt, replace=True)
        rt.reloads = True
        asked.clear()
        step = webauthority.step(rt, "fleet", [], False)
        assert step.params["new"] is False and step.params["published"] == {"n1": ["one", "two"]}
        await _turn_on(rt)
        assert asked == [("one", "authority"), ("two", "authority")]
        assert webauthority.step(rt, "fleet", [], False).params["published"] == {}


async def test_a_node_is_not_moved_to_another_authority_by_itself(tmp_path, monkeypatch):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        rt.reloads = False
        with pytest.raises(jobs.JobError):
            await _turn_on(rt, replace=True)
        rt.reloads = True
        _later(monkeypatch, 80)
        assert not webauthority.due(rt, within_days=90)
        monkeypatch.setattr(webauthority, "datetime", datetime)
        said = webauthority.reported(await webauthority.report(rt))
        assert said["outdated"] is True and said["authority"] is False
        rt.docs["node", "n1"]["web"] = said
        assert webauthority.overview(rt, "fleet")["behind"] == ["n1"]
        (item,) = webauthority.wanted(rt)
        assert item["ask"] and item["key"].startswith("web-authority:behind:")
        # While a job of the authority runs or just ended, the nodes' word is older.
        rt.jobs.append(
            SimpleNamespace(target=webauthority.TARGET, state="running", updated_at=None)
        )
        assert webauthority.wanted(rt) == []


def test_files_that_cannot_be_read_are_left_out(tmp_path, monkeypatch):
    (tmp_path / "tls.crt").write_bytes(b"x")
    real = Path.read_bytes

    def read(self):
        if "data" in self.parts:
            raise PermissionError(13, "denied")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read)
    assert webtls.presented(tmp_path / "tls.crt", tmp_path / "data") == [tmp_path / "tls.crt"]
