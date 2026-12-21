"""Contract coverage for the official UniFi Network Integration API."""

import json
from pathlib import Path

import httpx
import pytest

from opstend.config import NetworkSourceConfig
from opstend.integrations import from_config
from opstend.network.sources import Action, Problem, SourceError, Unsupported
from opstend.network.sources.unifi_api import UnifiApi

FIXTURE = Path(__file__).parent / "data/network/unifi-api.json"


@pytest.mark.parametrize("private_api", [False, True])
async def test_official_inventory_and_actions(private_api: bool) -> None:
    data = json.loads(FIXTURE.read_text())
    prefix = "/proxy/network/integration/v1/"
    writes: list[tuple[str, dict[str, str]]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "network-key"
        assert not request.headers.get("authorization")
        if request.url.path.startswith("/proxy/network/api/s/default/"):
            assert private_api
            path = request.url.path.removeprefix("/proxy/network/api/s/default/")
            if request.method == "POST":
                writes.append((path, json.loads(request.content)))
            return httpx.Response(200, json={"meta": {"rc": "ok"}, "data": []})
        assert request.url.path.startswith(prefix)
        path = request.url.path.removeprefix(prefix)
        if path.startswith("sites/"):
            _, _, path = path.split("/", 2)
        if request.method == "POST":
            writes.append((path, json.loads(request.content)))
            return httpx.Response(200)
        found = data[path]
        if isinstance(found, list):
            offset = int(request.url.params["offset"])
            return httpx.Response(
                200,
                json={
                    "data": found[offset : offset + 1],
                    "offset": offset,
                    "totalCount": len(found),
                },
            )
        return httpx.Response(200, json=found)

    source = UnifiApi(
        "home",
        "Home",
        "https://192.0.2.1",
        "network-key",
        private_api=private_api,
        transport=httpx.MockTransport(handle),
    )
    try:
        snapshot = await source.snapshot()
        gateway, switch = snapshot.devices
        assert switch.uplink_mac == gateway.mac and switch.ports[0].poe_enabled
        assert snapshot.networks[0].subnet == "192.0.2.0/24"
        assert snapshot.networks[0].vlan == 30
        assert snapshot.clients[0].name == "Printer"
        assert snapshot.firewall[0].src == "zone:Internal"
        assert [(t.name, t.kind, t.a_host, t.up, t.source_id) for t in snapshot.tunnels] == [
            ("Office Berlin", "ipsec", gateway.id, None, "home")
        ]
        assert not snapshot.gaps
        await source.act(Action.DEVICE_RESTART, {"mac": switch.mac}, {})
        await source.act(Action.POE_CYCLE, {"mac": switch.mac}, {"port": 1})
        if not private_api:
            with pytest.raises(Unsupported):
                await source.act(Action.PORT_PROFILE, {"mac": switch.mac}, {})
        if private_api:
            await source.act(Action.DEVICE_UPGRADE, {"mac": switch.mac}, {})
            assert writes.pop() == ("cmd/devmgr", {"cmd": "upgrade", "mac": switch.mac})
        path = f"devices/{data['devices'][1]['id']}"
        assert writes == [
            (f"{path}/actions", {"action": "RESTART"}),
            (f"{path}/interfaces/ports/1/actions", {"action": "POWER_CYCLE"}),
        ]
    finally:
        await source.close()


async def test_official_key_is_refused_without_fallback() -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(401)

    source = UnifiApi(
        "home",
        "Home",
        "https://192.0.2.1:8443",
        "bad",
        unifi_os=False,
        transport=httpx.MockTransport(handle),
    )
    try:
        with pytest.raises(SourceError) as err:
            await source.snapshot()
        assert err.value.problem == Problem.SIGN_IN
        assert [r.url.path for r in requests] == ["/integration/v1/sites"]
    finally:
        await source.close()


async def test_official_config_loads_secret_file(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("network-key\n")
    key.chmod(0o600)
    config = NetworkSourceConfig(
        type="unifi", name="Home", url="https://192.0.2.1", api_key_file=str(key)
    )
    source = from_config(config)
    try:
        assert source.type == "unifi"
    finally:
        await source.close()
    with pytest.raises(ValueError, match="requires an HTTPS"):
        from_config(config.model_copy(update={"url": "http://192.0.2.1"}))


async def test_private_api_key_carries_the_existing_writes() -> None:
    from opstend.adapters.unifi import Unifi

    writes: list[tuple[str, str, dict]] = []
    prefix = "/proxy/network/api/s/default"
    mac = "02:00:00:00:00:11"

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "network-key"
        assert not request.headers.get("cookie")
        assert not request.headers.get("x-csrf-token")
        assert request.url.path.startswith(prefix)
        path = request.url.path.removeprefix(prefix)
        if request.method != "GET":
            writes.append((request.method, path, json.loads(request.content)))
        data = [{"_id": "device", "port_overrides": []}] if path == f"/stat/device/{mac}" else []
        return httpx.Response(200, json={"meta": {"rc": "ok"}, "data": data})

    source = Unifi(
        "https://192.0.2.1", "", "", api_key="network-key", transport=httpx.MockTransport(handle)
    )
    try:
        assert not (await source.snapshot()).gaps
        target = {"mac": mac}
        await source.act(Action.DEVICE_RESTART, target, {})
        await source.act(Action.DEVICE_UPGRADE, target, {})
        await source.act(Action.POE_CYCLE, target, {"port": 1})
        await source.act(Action.CLIENT_BLOCK, target, {"mac": mac})
        profile = {"port": 1, "profile": "iot"}
        result = await source.act(Action.PORT_PROFILE, target, profile)
        await source.undo(Action.PORT_PROFILE, target, profile, result)
        assert [body.get("cmd") for _, _, body in writes] == [
            "restart",
            "upgrade",
            "power-cycle",
            "block-sta",
            None,
            None,
        ]
        assert writes[-2:] == [
            (
                "PUT",
                "/rest/device/device",
                {"port_overrides": [{"port_idx": 1, "portconf_id": "iot"}]},
            ),
            ("PUT", "/rest/device/device", {"port_overrides": []}),
        ]
    finally:
        await source.close()


def test_unifi_legacy_tls_keeps_certificate_verification() -> None:
    import ssl
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    from opstend.adapters.base import pinned_context

    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "legacy UniFi")])
    now = datetime.now(UTC)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
        .decode()
    )
    ordinary = pinned_context(pem)
    legacy = pinned_context(pem, legacy_self_signed=True)
    assert isinstance(ordinary, ssl.SSLContext) and isinstance(legacy, ssl.SSLContext)
    assert legacy.verify_mode == ssl.CERT_REQUIRED
    assert legacy.verify_flags == ordinary.verify_flags & ~ssl.VERIFY_X509_STRICT
    assert legacy.cert_store_stats()["x509"] == 1


def test_the_private_api_details_a_tunnel_the_official_api_also_lists() -> None:
    from opstend.core.models import Tunnel
    from opstend.network.sources.unifi_api import join_tunnels

    official = [
        Tunnel(id="unifi-vpn:uuid-1", name="Office", kind="ipsec", a_host="g", b_host="x", up=None),
        Tunnel(
            id="unifi-vpn:uuid-2", name="Lab", kind="wireguard", a_host="g", b_host="y", up=None
        ),
    ]
    private = [
        Tunnel(id="unifi-vpn:abc", name="Office", kind="ipsec", a_host="g", b_host="198.51.100.4",
               remote="198.51.100.4", up=None)
    ]  # fmt: skip
    assert [(t.id, t.remote) for t in join_tunnels(private, official)] == [
        ("unifi-vpn:abc", "198.51.100.4"),
        ("unifi-vpn:uuid-2", None),
    ]


async def test_a_controller_without_the_tunnel_list_reports_it_as_a_gap() -> None:
    data = json.loads(FIXTURE.read_text())
    del data["vpn/site-to-site-tunnels"]
    prefix = "/proxy/network/integration/v1/"

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(prefix)
        if path.startswith("sites/"):
            _, _, path = path.split("/", 2)
        if path not in data:
            return httpx.Response(404)
        found = data[path]
        if isinstance(found, list):
            offset = int(request.url.params["offset"])
            return httpx.Response(
                200,
                json={"data": found[offset : offset + 1], "offset": offset,
                      "totalCount": len(found)},
            )  # fmt: skip
        return httpx.Response(200, json=found)

    source = UnifiApi("home", "Home", "https://192.0.2.1", "network-key",
                      transport=httpx.MockTransport(handle))  # fmt: skip
    try:
        snapshot = await source.snapshot()
        assert snapshot.tunnels == [] and snapshot.gaps == ["tunnels"]
        assert snapshot.devices  # the rest is read as before
    finally:
        await source.close()


async def test_what_the_controller_offers_for_its_firewall_is_read_from_its_own_api_spec():
    """Whether OpsTend could change UniFi firewall policies: the controller's own OpenAPI
    document says which methods it serves. Read only; nothing is changed."""
    seen: list[tuple[str, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        assert request.headers["X-API-Key"] == "k"
        if request.url.path == "/proxy/network/api-docs/integration.json":
            return httpx.Response(200, json={"info": {"version": "10.1.68"}, "paths": {
                "/v1/sites/{siteId}/firewall/policies": {"get": {}, "post": {}},
                "/v1/sites/{siteId}/firewall/policies/{firewallPolicyId}": {
                    "get": {}, "put": {}, "patch": {}, "delete": {}, "parameters": []},
                "/v1/sites/{siteId}/firewall/zones": {"get": {}},
                "/v1/sites/{siteId}/devices": {"get": {}},
            }})  # fmt: skip
        return httpx.Response(404)

    source = UnifiApi("u", "UniFi", "https://192.0.2.1", "k",
                      transport=httpx.MockTransport(handle))  # fmt: skip
    found = await source.firewall_api()
    assert found == {
        "version": "10.1.68",
        "paths": {
            "/v1/sites/{siteId}/firewall/policies": ["GET", "POST"],
            "/v1/sites/{siteId}/firewall/policies/{firewallPolicyId}": [
                "DELETE", "GET", "PATCH", "PUT"],
            "/v1/sites/{siteId}/firewall/zones": ["GET"],
        },
        "writes_policies": True,
    }  # fmt: skip
    assert all(method == "GET" for method, _ in seen)


async def test_a_controller_without_the_spec_says_so():
    source = UnifiApi("u", "UniFi", "https://192.0.2.1", "k",
                      transport=httpx.MockTransport(lambda r: httpx.Response(404)))  # fmt: skip
    found = await source.firewall_api()
    assert found["writes_policies"] is False and found["paths"] == {}
    assert "404" in found["problem"]
