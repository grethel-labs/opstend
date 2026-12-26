"""Turning the web authority on, and nodes taking certificates of it (#716)."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import ssl
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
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
            get=lambda kind, key: self.docs.get((kind, key)),
            list=lambda kind: [d for (k, _), d in self.docs.items() if k == kind],
        )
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


async def test_turning_it_on_serves_a_certificate_of_the_authority(tmp_path):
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
        assert webauthority.due(rt, within_days=1000)
        rt.raft.role = None
        assert await webauthority.renew_if_due(rt, within_days=1000)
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
        assert webtls.answering(own, rt.config.data_dir) == own
        await _turn_on(rt)
        presented = webtls.answering(own, rt.config.data_dir)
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


async def test_nothing_is_renewed_before_the_web_app_listens(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        rt.raft.role = None
        served = rt.web_certificate.read_bytes()
        rt.config.listen.web = "127.0.0.1:1"  # nothing answers there
        assert await webauthority.renew_if_due(rt, within_days=90) is False
        assert rt.web_certificate.read_bytes() == served


async def test_a_later_computers_name_is_named_as_uncovered_and_a_new_authority_covers_it(tmp_path):
    async with _web_node(tmp_path) as rt:
        await _turn_on(rt)
        rt.docs["node", "n2"] = _node("n2", "127.0.0.2", ["b-2", "127.0.0.2"])
        assert webauthority.overview(rt, "fleet")["uncovered"] == ["b-2"]
        step = webauthority.step(rt, "fleet", [], True)
        assert "b-2" in step.params["permitted"] and step.params["new"] is True
        assert "If more computers will join later" in webauthority.describe(rt, step.params)
