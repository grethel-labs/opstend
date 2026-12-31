import json
from datetime import UTC, datetime

import pytest

from opstend.adapters.runner import Result, Runner
from opstend.agent_rules import check
from opstend.core.models import Host, HostDevice, Platform, Resources, Usage
from opstend.secrets import DataKey, open_sealed, seal_for
from opstend.workloads.backends.podman import PodmanBackend
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import (
    Connection,
    DeviceKind,
    DeviceRequest,
    Egress,
    Environment,
    NetworkPolicy,
    promote,
    sandbox_from,
)
from opstend.workloads.plan import (
    candidates,
    container_names,
    isolation_summary,
    match_devices,
    parse_udev,
    podman_plan,
    removal_plan,
)

CATALOG = load_builtin()


def host(i, mem=16384, devices=(), arch="amd64", platform=Platform.LINUX):
    return Host(
        id=f"linux:h{i}",
        name=f"h{i}",
        platform=platform,
        address=f"10.0.0.{i}",
        capacity=Resources(cpu_cores=8, memory_mb=mem),
        usage=Usage(memory_mb=1000),
        tags=[f"arch={arch}"],
        devices=list(devices),
    )


def test_catalog_adapters_instantiate():
    assert {"jellyfin", "vaultwarden", "paperless", "whoami"} <= set(CATALOG)
    w = CATALOG["vaultwarden"].instantiate(
        "vault", "Safe", {"signups": True}, {"admin_token": "s1"}
    )
    env = {e.name: e for e in w.services[0].env}
    assert env["SIGNUPS_ALLOWED"].value == "true" and env["ADMIN_TOKEN"].secret
    assert w.secrets == {"ADMIN_TOKEN": "s1"}
    with pytest.raises(ValueError):
        CATALOG["vaultwarden"].instantiate("vault", "Safe", {}, {})
    with pytest.raises(ValueError):  # without a password nobody could sign in
        CATALOG["mosquitto"].instantiate("mqtt", "MQTT", {}, {})
    mq = CATALOG["mosquitto"].instantiate("mqtt", "MQTT", {}, {"password": "s2"})
    assert mq.secrets == {"MQTT_PASSWORD": "s2"}
    assert "allow_anonymous false" in mq.files[0]["content"]


def test_vaultwarden_signs_in_through_the_identity_service_only_when_asked():
    plain = CATALOG["vaultwarden"].instantiate("vault", "Safe", {}, {"admin_token": "s1"})
    env = {e.name: e for e in plain.services[0].env}
    assert env["SSO_ENABLED"].value == "false" and env["SIGNUPS_ALLOWED"].value == "false"
    w = CATALOG["vaultwarden"].instantiate(
        "vault",
        "Safe",
        {
            "domain": "https://vault.example.org",
            "sso": True,
            "sso_authority": "https://auth.example.org/application/o/opstend-client-vault",
            "sso_client_id": "abc",
        },
        {"admin_token": "s1", "sso_client_secret": "s3"},
    )
    env = {e.name: e for e in w.services[0].env}
    assert env["SSO_ENABLED"].value == "true" and env["SSO_ONLY"].value == "true"
    assert env["SSO_SIGNUPS_ALLOWED"].value == "true" and env["SIGNUPS_ALLOWED"].value == "false"
    assert env["SSO_AUTH_ONLY_NOT_SESSION"].value == "true"
    assert env["SSO_CLIENT_SECRET"].secret and "s3" not in str(env["SSO_CLIENT_ID"])
    assert w.secrets["SSO_CLIENT_SECRET"] == "s3"
    assert "@sha256:" in w.services[0].image  # pinned by digest


def test_internal_workload_gets_internal_network_and_ingress_forwarder():
    w = CATALOG["vaultwarden"].instantiate("vault", "Safe", {}, {"admin_token": "s1"})
    plan = podman_plan(w, "10.0.0.5", [])
    argvs = [c.argv for c in plan]
    assert [
        "podman",
        "network",
        "create",
        "--label",
        "opstend.workload=vault",
        "--internal",
        "opstend-wl-vault",
    ] in argvs
    # A service with volumes is created, given its data, then started (#579).
    run = next(a for a in argvs if a[:2] == ["podman", "create"] and "vault-app" in a)
    assert "--cap-drop=ALL" in run and "--userns=auto" in run and "--publish" not in run
    assert any("ADMIN_TOKEN" in x for x in run)
    forwarder = next(a for a in argvs if "vault-in-80" in a)
    assert "10.0.0.5:80:80/tcp" in forwarder
    config = next(step for step in plan if step.creates == "opstend-vault-in-80-config")
    assert "server app app:80" in config.stdin_text
    assert any(arg.startswith(f"{config.creates},type=mount,") for arg in forwarder)
    secret = next(c for c in plan if c.stdin_secret)
    assert secret.stdin_secret == "s1" and "s1" not in " ".join(secret.argv)


def test_allowlist_egress_uses_proxy_and_internet_egress_publishes_directly():
    w = CATALOG["jellyfin"].instantiate("media", "Media", {}, {})
    plan = podman_plan(w, "10.0.0.5", [])
    proxy_cfg = next(c for c in plan if c.stdin_text and "dstdomain" in c.stdin_text)
    acl = next(x for x in proxy_cfg.stdin_text.splitlines() if x.startswith("acl allowed "))
    # Exactly the hosts the adapter names, each a whole entry of the proxy's list.
    assert acl.split()[3:] == [
        "api.themoviedb.org",
        "image.tmdb.org",
        "musicbrainz.org",
        "repo.jellyfin.org",
    ]
    server = next(c.argv for c in plan if "media-server" in c.argv and c.argv[1] == "create")
    assert "HTTPS_PROXY=http://egress:3128" in server
    kuma = CATALOG["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})
    run = next(c.argv for c in podman_plan(kuma, "10.0.0.5", []) if "kuma-app" in c.argv)
    assert "10.0.0.5:3001:3001/tcp" in run
    create = next(
        c.argv for c in podman_plan(kuma, "10.0.0.5", []) if c.argv[1:3] == ["network", "create"]
    )
    assert "isolate=true" in create and "--internal" not in create


def test_connections_use_dedicated_link_networks():
    w = CATALOG["whoami"].instantiate("web", "Web", {}, {})
    w.connections = [
        Connection(to_workload="mqtt", to_service="broker", port=1883, reason="metrics")
    ]
    argvs = [c.argv for c in podman_plan(w, "10.0.0.5", [])]
    assert [
        "podman",
        "network",
        "create",
        "--internal",
        "--label",
        "opstend.workload=web",
        "opstend-link-web-mqtt",
    ] in argvs
    assert [
        "podman",
        "network",
        "connect",
        "--alias",
        "mqtt-broker",
        "opstend-link-web-mqtt",
        "mqtt-broker",
    ] in argvs
    assert "isolation" not in str(removal_plan(w))
    assert any("opstend-link-web-mqtt" in c.argv for c in removal_plan(w))


def test_devices_are_matched_and_required_ones_block_placement():
    gpu = HostDevice(
        id="/dev/dri/renderD128", kind="gpu", name="Intel UHD", path="/dev/dri/renderD128"
    )
    stick = HostDevice(
        id="usb:10c4:ea60",
        kind="usb",
        name="Zigbee",
        path="/dev/bus/usb/001/004",
        vendor="10c4",
        product="ea60",
    )
    chosen, missing = match_devices(
        [DeviceRequest(kind=DeviceKind.USB, selector="10c4:ea60")], [gpu, stick], "ha"
    )
    assert chosen == [stick] and not missing
    w = CATALOG["home-assistant"].instantiate("ha", "HA", {}, {})
    w.devices = [DeviceRequest(kind=DeviceKind.USB, selector="10c4:ea60")]
    ranked = candidates(
        w,
        [host(1), host(2, devices=[stick]), host(3, arch="riscv64")],
        [],
        {},
        architectures=["amd64", "arm64"],
    )
    assert ranked[0].host_id == "linux:h2" and ranked[0].fits
    rejected = {c.host_id: c.reasons for c in ranked if not c.fits}
    assert "linux:h1" in rejected and any("riscv64" in r for r in rejected["linux:h3"])
    run = next(c.argv for c in podman_plan(w, "10.0.0.5", [stick]) if "ha-core" in c.argv)
    assert "/dev/bus/usb/001/004:/dev/bus/usb/001/004:rwm" in run


def test_udev_parsing():
    text = (
        "P: /devices/pci0000:00/0000:00:02.0/drm/renderD128\nE: DEVNAME=/dev/dri/renderD128\n"
        "E: SUBSYSTEM=drm\n\n"
        "P: /devices/usb1/1-2\nE: DEVNAME=/dev/bus/usb/001/004\nE: SUBSYSTEM=usb\n"
        "E: DEVTYPE=usb_device\nE: ID_VENDOR_ID=10c4\nE: ID_MODEL_ID=ea60\n"
        "E: ID_VENDOR_FROM_DATABASE=Silicon Labs\nE: ID_MODEL_FROM_DATABASE=CP210x UART Bridge\n"
        "E: ID_USB_INTERFACES=:ff0000:\n\n"
        "P: /devices/.../ttyUSB0\nE: DEVNAME=/dev/ttyUSB0\nE: SUBSYSTEM=tty\n"
    )
    kinds = {d.kind: d for d in parse_udev(text)}
    assert set(kinds) == {"gpu", "usb", "serial"}
    assert kinds["usb"].name == "Silicon Labs CP210x UART Bridge"


def test_sandbox_and_promotion():
    w = CATALOG["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})
    sbx = sandbox_from(w, hours=2)
    assert sbx.environment == Environment.SANDBOX and sbx.network.egress == Egress.NONE
    assert sbx.id == "kuma-sbx" and sbx.expires_at > datetime.now(UTC)
    assert any("Sandbox" in line["text"] for line in isolation_summary(sbx))
    prod = promote(sbx)
    assert prod.id == "kuma" and prod.environment == Environment.PRODUCTION


def test_network_policy_validates_hosts():
    NetworkPolicy(egress=Egress.ALLOWLIST, egress_hosts=["api.example.org", "*.cdn.example.org"])
    with pytest.raises(ValueError):
        NetworkPolicy(egress=Egress.ALLOWLIST, egress_hosts=["http://evil/"])


async def test_https_probe_is_accepted_by_the_agent_and_only_returns_status():
    class Probe(Runner):
        async def run(self, argv, **kwargs):
            check(argv[0], argv[1:])
            assert "--pull=never" in argv and "--head" in argv
            assert argv[-1] == "https://auth.example.org/"
            assert argv[argv.index("--output") + 1] == "/dev/null"
            via_proxy = "--proxy" in argv
            assert argv[argv.index("--noproxy") + 1] == ("" if via_proxy else "*")
            return (
                Result(argv, 0, "302 200", "diagnostic output")
                if via_proxy
                else Result(argv, 6, "000 000", "diagnostic output")
            )

    backend = PodmanBackend()
    direct = await backend.probe_https_egress(
        Probe(), "opstend-wl-tabletop", "auth.example.org", proxy=False
    )
    via_proxy = await backend.probe_https_egress(
        Probe(), "opstend-wl-tabletop", "auth.example.org", proxy=True
    )
    assert direct == {"exit_code": 6, "http_status": None, "proxy_status": None}
    assert via_proxy == {"exit_code": 0, "http_status": 302, "proxy_status": 200}


def test_data_key_and_sealed_transport():
    key = DataKey.generate()
    sealed = key.encrypt("hunter2", "secret:a")
    assert key.decrypt(sealed, "secret:a") == "hunter2"
    with pytest.raises(Exception):  # noqa: B017 - bound to the id
        key.decrypt(sealed, "secret:b")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    node = ec.generate_private_key(ec.SECP256R1())
    pem = node.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    assert open_sealed(node, seal_for(pem, key.key)) == key.key


def test_hosts_with_a_runtime_profile_get_a_container_profile_that_lets_gosu_work(tmp_path):
    """Regression: on Debian 13 every image using gosu (Postgres, MariaDB) hung forever."""
    from opstend.workloads import hostprep

    apparmor, enabled = tmp_path / "apparmor.d", tmp_path / "enabled"
    apparmor.mkdir()
    config = tmp_path / "containers.conf.d" / "50.conf"
    loaded: list[list[str]] = []
    args = (apparmor, enabled, config, loaded.append, lambda _label: True)
    # No AppArmor, or no runtime profile: nothing changes on the host.
    assert "unchanged" in hostprep.ensure_confinement(*args)
    enabled.write_text("Y\n")
    assert "unchanged" in hostprep.ensure_confinement(*args) and not config.exists()
    (apparmor / "crun").write_text("profile crun flags=(unconfined) {}")
    assert "installed" in hostprep.ensure_confinement(*args)
    assert "present" in hostprep.ensure_confinement(*args)
    profile = (apparmor / "opstend-containers").read_text()
    assert "signal (send,receive) peer=crun//&opstend-containers," in profile
    assert "signal (send,receive) peer=opstend-containers//&runc," in profile
    assert "deny mount," in profile and "peer=unconfined,\n  signal (send" in profile
    assert 'apparmor_profile = "opstend-containers"' in config.read_text()
    assert config.parent.stat().st_mode & 0o777 == 0o755
    assert loaded[-1][0] == "apparmor_parser"

    def broken(_argv):
        raise OSError("no parser")

    # A host that cannot load it keeps Podman's default instead of failing to start anything.
    assert "stays" in hostprep.ensure_confinement(apparmor, enabled, config, broken)
    assert not config.exists() and not (apparmor / "opstend-containers").exists()


def test_the_container_profile_names_its_abi_so_unix_sockets_work_on_new_kernels(tmp_path):
    """Regression: on Debian 13 with a 7.0 kernel (Proxmox VE), the parser compiles a profile
    without an ABI against the features Debian pins, and the kernel then refused every
    AF_UNIX socket: Python's asyncio (socketpair) died at start, so the copy of the
    vulnerability data service never ran. Naming ABI 4.0 lets "network," cover them."""
    from opstend.workloads import hostprep

    apparmor, enabled = tmp_path / "apparmor.d", tmp_path / "enabled"
    (apparmor / "abi").mkdir(parents=True)
    enabled.write_text("Y\n")
    (apparmor / "crun").write_text("profile crun flags=(unconfined) {}")
    config = tmp_path / "containers.conf.d" / "50.conf"
    args = (apparmor, enabled, config, lambda _argv: None, lambda _label: True)
    # A parser older than 4.0 knows no such ABI and would refuse the profile: none named.
    hostprep.ensure_confinement(*args)
    old = (apparmor / "opstend-containers").read_text()
    assert "abi <" not in old and "  network,\n  unix,\n  capability," in old
    (apparmor / "abi" / "4.0").write_text("")
    assert "installed" in hostprep.ensure_confinement(*args)
    profile = (apparmor / "opstend-containers").read_text()
    assert profile.index("abi <abi/4.0>,") < profile.index("#include <tunables/global>")
    # ABI 4.0 mediates POSIX message queues too; they stay allowed as before.
    assert "  network,\n  unix,\n  mqueue,\n  capability," in profile


def test_mosquitto_makes_its_password_file_at_start_and_keeps_it_in_memory():
    """Regression: the broker refused every client, there was no way to sign in."""
    w = CATALOG["mosquitto"].instantiate("mqtt", "MQTT", {}, {"password": "s2"})
    run = next(c.argv for c in podman_plan(w, "10.0.0.5", []) if "mqtt-broker" in c.argv)
    assert "--read-only" in run and any(a.startswith("--tmpfs=/tmp") for a in run)
    assert any("opstend-mqtt-mqtt_password,type=env,target=MQTT_PASSWORD" in a for a in run)
    start = run[-1]
    assert "mosquitto_passwd -b -c /tmp/passwords" in start and "s2" not in " ".join(run)
    assert "password_file /tmp/passwords" in w.files[0]["content"]


def _broker_start(lib) -> str:
    start = CATALOG["mosquitto"].services[0].command[-1]
    steps = start.replace("mosquitto_passwd", "true").replace("chown", "true")
    return steps.replace("/tmp/passwords", str(lib / "passwords")).replace("/lib/", f"{lib}/")


@pytest.mark.parametrize("loaders", [["x86_64"], ["aarch64"], [], ["x86_64", "aarch64"]])
def test_mosquitto_starts_through_the_one_loader_of_its_image(tmp_path, loaders):
    """Started by its path, Ubuntu 26.04's host profile applies inside the container (#734)."""
    import subprocess

    for arch in loaders:
        loader = tmp_path / f"ld-musl-{arch}.so.1"
        loader.write_text('#!/bin/sh\necho "$0 $*"\n')
        loader.chmod(0o755)
    env = {"MQTT_USER": "u", "MQTT_PASSWORD": "p", "PATH": "/usr/bin:/bin"}
    done = subprocess.run(
        ["/bin/sh", "-c", _broker_start(tmp_path)], env=env, capture_output=True, text=True
    )
    if len(loaders) != 1:
        assert done.returncode == 1 and "MQTT broker not started" in done.stderr
        return
    assert done.stdout.split() == [
        str(tmp_path / f"ld-musl-{loaders[0]}.so.1"),
        "/usr/sbin/mosquitto",
        "-c",
        "/mosquitto/config/mosquitto.conf",
    ]


def test_a_reason_reads_as_sentences() -> None:
    from opstend.api.workloads import sentences

    assert (
        sentences(["Full internet access.", "Own network"]) == "Full internet access. Own network."
    )


def test_a_generated_secret_is_shown_to_an_administrator_and_recorded():
    from fastapi.testclient import TestClient

    from opstend.api.app import build_app
    from opstend.config import Config
    from opstend.runtime import Runtime
    from opstend.workloads.catalog import load_builtin

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    found = load_builtin()["inference-gateway-remote"]
    ids = {"admin_password": "gw-admin", "api_key": "gw-key"}
    w = found.instantiate("gateway", found.name, {"names": "10.0.0.5"}, ids)
    w.host_id, w.state = "linux:nuc-c", "running"
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    for sid, value in (("gw-admin", "a" * 40), ("gw-key", "k" * 48)):
        rt.store.put(
            "secret", sid, rt.vault.inside(sid, value, label=sid, owner="workload/gateway")
        )
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        shown = web.post("/api/workloads/gateway/secrets/admin_password/reveal")
        assert shown.status_code == 200 and shown.json()["value"] == "a" * 40
        assert shown.headers["cache-control"] == "no-store"
        # Only a secret OpsTend generated, of a setting the adapter has.
        assert web.post("/api/workloads/gateway/secrets/names/reveal").status_code == 404
        assert web.post("/api/workloads/gateway/secrets/nothing/reveal").status_code == 404
        assert web.post("/api/workloads/gateway/secrets/secret_key/reveal").status_code == 404
        # Never with an API token.
        token = web.post("/api/tokens", json={"name": "t", "role": "admin"})
        assert token.status_code == 201
        web.cookies.clear()
        refused = web.post(
            "/api/workloads/gateway/secrets/admin_password/reveal",
            headers={"Authorization": f"Bearer {token.json()['token']}"},
        )
        assert refused.status_code == 403
    events = [e for e in rt.audit.entries() if e["action"] == "workload.secret.reveal"]
    assert events and events[-1]["detail"] == {"setting": "admin_password"}


def test_a_failed_command_says_the_reason_it_gave_even_when_a_warning_follows():
    from opstend.workloads.update_ops import _said_error

    reason = "no model is loaded " + "x" * 700 + " or reachable, sign in first"
    out = json.dumps({"result": "failed", "error": reason})
    assert _said_error(out) == reason, "from its start, not cut off by what followed"
    assert _said_error(json.dumps({"error": {"message": "refused"}})) == "refused"
    assert _said_error("plain text") == ""
    assert _said_error("{not json") == ""
    assert _said_error(json.dumps({"result": "ok"})) == ""


def test_podman_s_note_about_the_tmpfs_is_not_part_of_a_command_s_output():
    from opstend.workloads.update_ops import _TMPFS_NOTE

    note = (
        'time="2026-12-04T12:25:19Z" level=warning msg="Unable to match volume /tmp from '
        'container 39067f2470f5a1a0af3822927d0f66cbf3e1ae388438677cef3a6505811434d9 for volumes-from"\n'
    )
    assert _TMPFS_NOTE.sub("", note + "real problem\n") == "real problem\n"
    other = 'time="x" level=warning msg="something else"\n'
    assert _TMPFS_NOTE.sub("", other) == other


# --- a host chosen by a person gets the same checks as one OpsTend picks ---------------


def _broker(wid: str, name: str, host_id: str | None):
    from opstend.workloads import manager
    from opstend.workloads.models import WorkloadState

    adapter = CATALOG["mosquitto"]
    w = adapter.instantiate(wid, name, {}, manager.secret_placeholders(adapter))
    w.host_id, w.state = host_id, WorkloadState.RUNNING
    return w


def test_a_chosen_host_whose_port_is_taken_is_refused_with_the_port_and_the_application():
    from opstend.workloads import manager

    adapter = CATALOG["mosquitto"]
    running = _broker("broker", "Sensor broker", "linux:h1")
    wanted = _broker("broker-2", "Second broker", None)
    hosts = [host(1), host(2)]
    picked = manager.preview(wanted, adapter, hosts, [running])
    assert picked["host"] == "linux:h2", "OpsTend avoids the host itself"

    wanted.host_id = "linux:h1"
    chosen = manager.preview(wanted, adapter, hosts, [running])
    assert chosen["host"] is None, "a chosen host is not taken despite the port"
    problem = chosen["problems"][0]
    assert "port 1883 is used by Sensor broker" in problem and "h1" in problem
    assert "Choose another host" in problem and "fixed address" in problem

    # With a fixed address of its own the application has its own ports there.
    wanted.address = "10.0.0.50/24"
    assert manager.preview(wanted, adapter, hosts, [running])["host"] == "linux:h1"


@pytest.mark.parametrize(
    ("chosen", "change"),
    [
        (host(1, mem=1024), "memory"),
        (host(1, arch="riscv64"), "architecture"),
        (host(1, platform=Platform.PROXMOX), "platform"),
        (host(1), "device"),
    ],
)
def test_a_chosen_host_gets_every_check_an_automatic_choice_gets(chosen, change):
    from opstend.workloads import manager

    adapter = CATALOG["home-assistant"]
    w = adapter.instantiate("ha", "Home Assistant", {}, manager.secret_placeholders(adapter))
    if change == "device":
        w.devices = [DeviceRequest(kind=DeviceKind.USB, selector="10c4:ea60")]
    w.host_id = chosen.id
    result = manager.preview(w, adapter, [chosen, host(2, mem=65536)], [])
    reasons = next(c["reasons"] for c in result["candidates"] if c["host_id"] == chosen.id)
    assert reasons, f"{change}: the automatic check refuses this host"
    assert result["host"] is None, f"{change}: the chosen host is refused as well"
    assert all(r in result["problems"][0] for r in reasons)
    assert "Choose another host" in result["problems"][0]
    assert "fixed address" not in result["problems"][0], "only ports are solved by an address"


def test_a_chosen_host_that_fits_is_kept_and_an_unknown_one_is_refused():
    from opstend.workloads import manager

    adapter = CATALOG["mosquitto"]
    w = _broker("broker", "Broker", "linux:h1")
    hosts = [host(1, mem=4096), host(2, mem=65536)]
    assert manager.preview(w, adapter, hosts, [])["host"] == "linux:h1", "not the best, but fits"
    w.host_id = "linux:gone"
    result = manager.preview(w, adapter, hosts, [])
    assert result["host"] is None and "Choose another host" in result["problems"][0]


# --- secrets on old and new Podman -----------------------------------------------------------
class SecretHost:
    """A host's Podman and its secrets, as Podman 4.9.3 (Ubuntu 24.04) or 5 answers.

    4.9.3 deletes first when `secret create --replace` is given, and fails with
    "no secret data with ID" when there is nothing to delete; 5 creates it.
    """

    def __init__(self, podman: str, existing=()):
        self.podman, self.calls = podman, []
        self.secrets = {name: "old" for name in existing}
        self.mounts: list[tuple[str, str]] = []  # what a running container was given

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        from opstend.adapters.runner import Result

        self.calls.append(list(argv))
        if argv[:3] == ["podman", "secret", "inspect"]:
            return Result(argv, 0 if argv[-1] in self.secrets else 1, "", "")
        if argv[:3] == ["podman", "secret", "rm"]:
            if argv[3] not in self.secrets:
                return Result(argv, 1, "", f"Error: no secret with name or id {argv[3]}")
            del self.secrets[argv[3]]
            return Result(argv, 0, argv[3], "")
        if argv[:3] == ["podman", "secret", "create"]:
            replace = "--replace" in argv
            name = argv[-2]
            if replace and self.podman == "4.9.3" and name not in self.secrets:
                return Result(argv, 125, "", "Error: deleting secret : : no secret data with ID")
            if name in self.secrets and not replace:
                return Result(argv, 125, "", f"Error: secret name in use: {name}")
            self.secrets[name] = (input_data or b"").decode()
            return Result(argv, 0, "id", "")
        return Result(argv, 0, "", "")


class NoVault:
    def reveal(self, secret_id):
        return f"value-of-{secret_id}"


def _with_allowlist_secret():
    adapter = CATALOG["jellyfin"]
    from opstend.workloads import manager

    w = adapter.instantiate("jf", "Media", {}, manager.secret_placeholders(adapter))
    w.network.egress = Egress.ALLOWLIST
    w.network.egress_hosts = ["api.example.org"]
    return w


@pytest.mark.parametrize("podman", ["4.9.3", "5.4.2"])
async def test_secrets_of_an_application_with_an_allowlist_are_created_on_old_and_new_podman(
    podman,
):
    from opstend.workloads import manager

    w = _with_allowlist_secret()
    host = SecretHost(podman)
    await manager.execute(podman_plan(w, "10.0.0.5", []), host, NoVault())
    assert "opstend-jf-egress-config" in host.secrets, "the proxy's configuration is stored"
    assert "http_port 3128" in host.secrets["opstend-jf-egress-config"]
    assert not [c for c in host.calls if c[:3] == ["podman", "secret", "rm"]], "nothing to remove"
    assert not [c for c in host.calls if "--replace" in c and c[1] == "secret"], (
        "--replace fails on Podman 4.9.3 for a secret that is not there yet"
    )


@pytest.mark.parametrize("podman", ["4.9.3", "5.4.2"])
async def test_a_second_deployment_replaces_the_secrets_it_finds(podman):
    from opstend.workloads import manager

    w = _with_allowlist_secret()
    w.files = [{"service": w.services[0].name, "path": "/etc/app.conf", "content": "new"}]
    first = SecretHost(podman)
    await manager.execute(podman_plan(w, "10.0.0.5", []), first, NoVault())
    host = SecretHost(podman, existing=first.secrets)
    host.secrets["opstend-jf-egress-config"] = "old"
    await manager.execute(podman_plan(w, "10.0.0.5", []), host, NoVault())
    assert host.secrets["opstend-jf-egress-config"] != "old"
    assert host.secrets[f"opstend-jf-file-{w.services[0].name}-0"] == "new"
    calls = host.calls
    exists = calls.index(
        ["podman", "secret", "inspect", "--format", "{{.ID}}", "opstend-jf-egress-config"]
    )
    gone = calls.index(["podman", "secret", "rm", "opstend-jf-egress-config"])
    made = next(i for i, c in enumerate(calls) if c[:3] == ["podman", "secret", "create"])
    assert exists < gone < made, "removed only after it was found, created right after"
    assert calls[gone + 1][:3] == ["podman", "secret", "create"], "nothing in between"


async def test_a_failing_secret_still_undoes_the_plan():
    from opstend.adapters.runner import Result
    from opstend.workloads import manager

    class Broken(SecretHost):
        async def run(self, argv, **kw):
            if argv[:3] == ["podman", "secret", "create"] and argv[-2].endswith("-key"):
                self.calls.append(list(argv))
                return Result(argv, 125, "", "Error: disk full")
            return await super().run(argv, **kw)

    adapter = CATALOG["vaultwarden"]
    w = adapter.instantiate("vault", "Safe", {}, {"admin_token": "s1"})
    w.secrets = {"KEY": "s1"}
    host = Broken("4.9.3")
    with pytest.raises(RuntimeError, match="disk full"):
        await manager.execute(podman_plan(w, "10.0.0.5", []), host, NoVault())
    assert ["podman", "network", "rm", "opstend-wl-vault"] in host.calls


class FailingHost(SecretHost):
    """Podman of a host whose containers, networks and secrets are remembered. `fails`: the
    container that cannot be made."""

    def __init__(self, fails, containers=(), networks=(), secrets=(), blind=False):
        super().__init__("5.4.2", secrets)
        self.fails, self.blind = fails, blind
        self.containers, self.networks = dict.fromkeys(containers, "old"), set(networks)

    async def run(self, argv, **kw):
        from opstend.adapters.runner import Result

        words = argv[1:3] if argv[0] == "podman" else []
        if words[:1] == ["inspect"]:
            if self.blind:
                return Result(argv, 124, "", "timed out")
            lines = [f"{n}\ttrue\trunning\t0\t{{}}" for n in argv if n in self.containers]
            return Result(argv, 0, "\n".join(lines), "")
        if words == ["network", "create"]:
            if argv[-1] in self.networks:
                return Result(argv, 125, "", "Error: network already exists")
            self.networks.add(argv[-1])
        elif words == ["network", "rm"]:
            assert "-f" not in argv, "it would take the containers in it along"
            self.networks.discard(argv[-1])
        elif words[:1] == ["rm"]:
            self.containers.pop(argv[-1], None)
        elif "--name" in argv and argv[0] == "podman":
            name = argv[argv.index("--name") + 1]
            if name == self.fails:
                return Result(argv, 125, "", "Error: disk full")
            self.containers[name] = "new"
        return await super().run(argv, **kw)


def vault_app():
    w = CATALOG["vaultwarden"].instantiate("vault", "Safe", {}, {"admin_token": "s1"})
    w.secrets = {"KEY": "s1"}
    return w


async def failed_plan(w, host):
    from opstend.workloads import manager

    with pytest.raises(RuntimeError, match="disk full") as failed:
        await manager.execute(podman_plan(w, "10.0.0.5", []), host, NoVault())
    # Only where the very containers from before were seen running.
    as_before = bool(host.containers) and set(host.containers.values()) == {"old"}
    assert isinstance(failed.value, manager.PutBack) is (as_before and not host.blind)
    return str(failed.value)


async def test_a_failed_first_installation_leaves_nothing():
    w = vault_app()
    host = FailingHost(w.container(w.services[-1].name))
    said = await failed_plan(w, host)
    assert (host.containers, host.networks, host.secrets) == ({}, set(), {})
    assert "Not everything" not in said


@pytest.mark.parametrize("blind", [False, True])
async def test_a_failed_plan_takes_away_only_what_it_made(blind):
    """The container from before runs on: with `network rm -f` it would go with its network,
    and it could not start again without its secret."""
    w = vault_app()
    old = w.container(w.services[0].name)
    host = FailingHost(old, [old], [w.network_name], ["opstend-vault-key"], blind)
    said = await failed_plan(w, host)
    assert host.containers[old] == "old"
    assert w.network_name in host.networks and "opstend-vault-key" in host.secrets
    assert ("Not everything" in said) is blind, "what cannot be seen is not promised"


async def test_what_took_the_place_of_a_running_container_stays_when_the_plan_fails():
    """The one before it is gone: without its entry nobody would reach the application."""
    from test_backups import app

    w = app()
    db, web = (w.container(s.name) for s in w.services)
    entry = next(c for c in container_names(w) if c not in (db, web))
    host = FailingHost(entry, [db, web], [w.network_name])
    await failed_plan(w, host)
    assert host.containers == {db: "new", web: "new"}


async def test_a_failed_plan_says_what_does_not_run_any_more():
    w = vault_app()
    old = w.container(w.services[0].name)

    class Replaced(FailingHost):
        async def run(self, argv, **kw):
            if "--replace" in argv:
                self.containers.pop(argv[argv.index("--name") + 1], None)
            return await super().run(argv, **kw)

    said = await failed_plan(w, Replaced(old, [old], [w.network_name]))
    assert f"{old} may not run any more" in said and "Start the application again" in said


# --- a small single node -------------------------------------------------------------------
def solo(cores=2, mem=4096, used=900, measured=True):
    return Host(
        id="linux:solo",
        name="solo",
        platform=Platform.LINUX,
        address="10.0.0.5",
        capacity=Resources(cpu_cores=cores if measured else 0, memory_mb=mem if measured else 0),
        usage=Usage(memory_mb=used),
        tags=["arch=amd64"],
    )


def want(adapter_id, host_id=None, settings=None):
    from opstend.workloads import manager

    adapter = CATALOG[adapter_id]
    w = adapter.instantiate("app", "App", settings or {}, manager.secret_placeholders(adapter))
    w.host_id = host_id
    return adapter, w


@pytest.mark.parametrize("chosen", [None, "linux:solo"])
@pytest.mark.parametrize(
    ("app", "cores", "mem"),
    [
        ("advisories", 2, 4096),  # asks 2 CPU as a ceiling, on a machine with 2 cores
        ("jellyfin", 2, 4096),
        ("vaultwarden", 1, 2048),  # asks 1 CPU on a machine with 1 core
    ],
)
def test_a_small_single_node_takes_an_application_when_it_has_room(app, cores, mem, chosen):
    from opstend.workloads import manager

    adapter, w = want(app, chosen)
    result = manager.preview(w, adapter, [solo(cores, mem)], [])
    assert result["host"] == "linux:solo", result["problems"]
    assert not result["problems"]


def test_automatic_choice_and_a_named_host_agree_on_a_single_node():
    from opstend.workloads import manager

    for node in (solo(), solo(mem=1100), solo(measured=False), solo(cores=1, mem=8192)):
        for app in ("advisories", "vaultwarden", "paperless"):
            adapter, auto = want(app)
            _, named = want(app, "linux:solo")
            asked = manager.preview(auto, adapter, [node], [])["host"]
            assert manager.preview(named, adapter, [node], [])["host"] == asked, (app, node)


def test_a_host_without_room_says_how_much_is_needed_and_how_much_is_free():
    from opstend.workloads import manager

    adapter, w = want("advisories")  # 2 CPU, 1024 MB
    result = manager.preview(w, adapter, [solo(cores=2, mem=1500, used=800)], [])
    assert result["host"] is None
    text = str(result["problems"][0])
    assert "needs 1.8 CPU and 1024 MB memory" in text
    assert "solo: only 475 MB memory not yet promised to applications, 1024 MB needed" in text
    assert "CPU not yet promised" not in text, "the CPU is enough: only what is lacking is said"


@pytest.mark.parametrize("lang", ["de", "es", "fr", "it"])
def test_the_lack_of_room_is_told_in_every_language(lang):
    from opstend import i18n
    from opstend.workloads import manager

    adapter, w = want("advisories")
    token = i18n.current.set(lang)
    try:
        problem = manager.preview(w, adapter, [solo(cores=1, mem=1500, used=800)], [])["problems"][
            0
        ]
        measured = manager.preview(w, adapter, [solo(measured=False)], [])["problems"][0]
    finally:
        i18n.current.reset(token)
    for text in (str(problem), str(measured)):
        assert "{" not in text
        for english in ("No host", "needs", "memory", "only", "measured", "not yet promised"):
            assert english not in text, (lang, english, text)
    for number in ("1024", "475", "solo"):
        assert number in str(problem), (lang, problem)


def test_a_host_that_is_not_measured_yet_is_not_called_full():
    from opstend.workloads import manager

    adapter, w = want("vaultwarden")
    problem = manager.preview(w, adapter, [solo(measured=False)], [])["problems"][0]
    assert "not been measured yet" in str(problem) and "0 MB" not in str(problem)


def test_without_any_host_there_is_nowhere_to_run():
    from opstend.workloads import manager

    adapter, w = want("vaultwarden")
    problem = manager.preview(w, adapter, [], [])["problems"][0]
    assert "nowhere to run App" in str(problem)


# --- what a host has left ------------------------------------------------------------------
def placed(app_id, name, host_id="linux:solo", state="running", **kw):
    adapter = CATALOG[app_id]
    from opstend.workloads import manager

    w = adapter.instantiate(name, name, {}, manager.secret_placeholders(adapter))
    w.host_id, w.state = host_id, state
    for key, value in kw.items():
        setattr(w, key, value)
    return w


def test_a_first_install_that_failed_before_anything_ran_reserves_nothing():
    from opstend.workloads import manager
    from opstend.workloads.plan import reservations

    broken = placed("gitea", "git", state="failed")  # never started: nothing pinned
    adapter, w = want("advisories")
    assert reservations([broken]) == {}
    result = manager.preview(w, adapter, [solo(cores=2, mem=4096, used=700)], [broken])
    assert result["host"] == "linux:solo", result["problems"]


def test_a_failed_application_that_ran_before_still_holds_its_room_and_is_named():
    from opstend.workloads import manager

    ran = placed("gitea", "git", state="failed", pins={"server": "x@sha256:" + "a" * 64})
    adapter, w = want("advisories")
    result = manager.preview(w, adapter, [solo(cores=2, mem=4096, used=700)], [ran])
    assert result["host"] is None
    text = str(result["problems"][0])
    assert "only 0.8 CPU not yet promised to applications, 1.8 needed" in text
    assert "git failed on solo and still holds its room" in text and "Remove it" in text


def test_a_failed_application_is_only_named_when_it_is_part_of_the_reason():
    from opstend.workloads import manager

    ran = placed("gitea", "git", state="failed", pins={"server": "x@sha256:" + "a" * 64})
    adapter, w = want("vaultwarden")
    other = Host(
        id="linux:arm", name="arm", platform=Platform.LINUX, address="10.0.0.9",
        capacity=Resources(cpu_cores=8, memory_mb=16384), tags=["arch=riscv64"],
    )  # fmt: skip
    result = manager.preview(w, adapter, [solo(cores=8, mem=16384, used=700), other], [ran])
    assert result["host"] == "linux:solo", "it fits with the failed one in place"
    adapter = CATALOG["advisories"]
    _, big = want("advisories")
    big.resources = big.resources.model_copy(update={"memory_mb": 100_000})
    text = str(
        manager.preview(big, adapter, [solo(cores=8, mem=16384, used=700)], [ran])["problems"][0]
    )
    assert "git failed" not in text, "its room is not why this does not fit"


def test_a_running_application_is_counted_once_not_twice():
    from opstend.workloads.plan import candidates, reservations

    running = placed("advisories", "adv")  # reserves 1024 MB

    def free(host, others):
        return candidates(want("vaultwarden")[1], [host], [], reservations(others))[
            0
        ].free_memory_mb

    # Measured use already holds the running application: its limit is not added again.
    assert free(solo(mem=4096, used=1900), [running]) == int(4096 * 0.85) - 1900
    # Little measured use yet: its limit counts instead, the larger of the two.
    assert free(solo(mem=4096, used=300), [running]) == int(4096 * 0.85) - 1024
    # Nothing running: only what is measured.
    assert free(solo(mem=4096, used=300), []) == int(4096 * 0.85) - 300
    # A stopped application uses nothing now, but keeps its room for when it starts.
    stopped = placed("advisories", "adv", state="stopped")
    assert free(solo(mem=4096, used=1900), [stopped]) == int(4096 * 0.85) - 1900 - 1024
    both = free(solo(mem=4096, used=1900), [running, stopped])
    assert both == int(4096 * 0.85) - max(1900, 1024) - 1024


def test_the_refusal_names_the_cpu_a_host_is_asked_for_not_more_than_it_has():
    from opstend.workloads import manager

    adapter, w = want("inference-gateway", settings={"names": "lab"})  # asks for 6 CPU
    text = str(manager.preview(w, adapter, [solo(cores=2, mem=4096)], [])["problems"][0])
    assert "needs 1.8 CPU and 7168 MB memory" in text, text
    assert "6.0" not in text
    # With a bigger host in the fleet the larger need is the one that counts.
    text = str(
        manager.preview(w, adapter, [solo(cores=2, mem=4096), solo(cores=4, mem=4096)], [])[
            "problems"
        ][0]
    )
    assert "needs 3.6 CPU" in text


@pytest.mark.parametrize("lang", ["de", "es", "fr", "it"])
def test_the_failed_application_that_holds_a_host_is_named_in_every_language(lang):
    from opstend import i18n
    from opstend.workloads import manager

    ran = placed("gitea", "git", state="failed", pins={"server": "x@sha256:" + "a" * 64})
    adapter, w = want("advisories")
    token = i18n.current.set(lang)
    try:
        auto = str(
            manager.preview(w, adapter, [solo(cores=2, mem=4096, used=700)], [ran])["problems"][0]
        )
        w.host_id = "linux:solo"
        named = str(
            manager.preview(w, adapter, [solo(cores=2, mem=4096, used=700)], [ran])["problems"][0]
        )
    finally:
        i18n.current.reset(token)
    for text in (auto, named):
        assert "git" in text and "solo" in text and "0.8" in text and "1.8" in text, (lang, text)
        for english in ("failed", "Remove", "only", "needed", "cannot take", "No host"):
            assert english not in text, (lang, english, text)


def test_podman_is_installed_after_whoever_holds_the_package_manager(monkeypatch):
    # Found live on a fresh Ubuntu 24.04: unattended-upgrades held the dpkg lock right
    # after the first boot, apt gave up at once, and OpenBao could not be set up.
    from opstend.workloads import hostprep

    ran = []
    monkeypatch.setattr(
        hostprep.shutil, "which", lambda tool: "/usr/bin/x" if tool == "apt-get" else None
    )
    monkeypatch.setattr(hostprep.subprocess, "run", lambda argv, **kw: ran.append(argv))
    assert "installed" in hostprep.ensure_podman()
    assert [argv[0] for argv in ran] == ["apt-get", "apt-get"]
    for argv in ran:
        assert f"DPkg::Lock::Timeout={hostprep.LOCK_WAIT_S}" in argv, argv
    assert hostprep.LOCK_WAIT_S >= 300


def test_a_failed_preparation_says_what_failed_without_a_traceback(monkeypatch, capsys):
    import subprocess

    from opstend import cli
    from opstend.workloads import hostprep

    def fails():
        raise subprocess.CalledProcessError(100, ["apt-get", "install", "podman"],
                                            stderr=b"E: Unable to locate package podman\n")  # fmt: skip

    monkeypatch.setattr(hostprep, "prepare", fails)
    assert cli.main(["prepare-containers"]) == 1
    err = capsys.readouterr().err
    assert "Unable to locate package podman" in err and "Traceback" not in err


async def test_container_preparation_reports_repository_access_and_can_be_retried(
    monkeypatch, capsys
):
    import subprocess

    from opstend import cli
    from opstend.adapters.runner import Result, Runner
    from opstend.workloads import hostprep, manager
    from opstend.workloads.plan import OPSTEND, Command

    allowed = False
    package_calls = []

    def apt(argv, **kwargs):
        package_calls.append(argv)
        if "update" in argv and not allowed:
            raise subprocess.CalledProcessError(
                100, argv,
                stderr=b"E: Failed to fetch https://account:secret@repo.example/debian  401 Unauthorized",
            )  # fmt: skip

    class Agent(Runner):
        async def run(self, argv, **kwargs):
            assert argv == [OPSTEND, "prepare-containers"]
            code = cli.main(argv[1:])
            output = capsys.readouterr()
            return Result(argv, code, output.out, output.err)

    monkeypatch.setattr(
        hostprep.shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in {"podman", "apt-get"} else None,
    )
    monkeypatch.setattr(hostprep, "has_container_dns", lambda: False)
    monkeypatch.setattr(hostprep.subprocess, "run", apt)
    monkeypatch.setattr(hostprep, "prepare", lambda: [hostprep.ensure_podman()])
    agent = Agent()
    argv = [OPSTEND, "prepare-containers"]
    plan = [Command(argv, "Prepare the host", check=True)]
    with pytest.raises(RuntimeError, match=r"cn-test.*APT.*repository refused access") as failure:
        await manager.execute(plan, agent, None, host_name="cn-test")
    assert "secret" not in str(failure.value)
    assert len(package_calls) == 1 and "update" in package_calls[0]

    allowed = True
    assert await manager.execute(plan, agent, None, host_name="cn-test") == [argv]
    assert len(package_calls) == 3 and package_calls[-1][-1] == "aardvark-dns"


def _every_network_created(plan):
    return [c.argv for c in plan if c.argv[:3] == ["podman", "network", "create"]]


def test_networks_on_a_host_behind_the_directory_name_its_dns_servers(monkeypatch):
    """On a host whose resolv.conf has the Directory first, every network OpsTend makes
    forwards other names to the servers the host had: internal ones too (an egress proxy
    asks its internal network first) and the way to the Directory."""
    from opstend import agent
    from opstend.workloads.models import Connection, Workload

    w = _with_allowlist_secret()
    w.connections = [Connection(to_workload="db", to_service="sql", port=5432)]
    monkeypatch.setattr(Workload, "direct_ways", lambda self: [("10.96.0.10", 636)])
    dns = ["192.0.2.1", "2001:db8::53"]
    plain = _every_network_created(podman_plan(w, "10.0.0.5", []))
    made = _every_network_created(podman_plan(w, "10.0.0.5", [], dns=dns))
    names = [argv[-1] for argv in made]
    assert names == [argv[-1] for argv in plain]
    assert {"opstend-wl-jf", "opstend-wl-jf-out", "opstend-wl-jf-dir",
            "opstend-link-jf-db"} <= set(names)  # fmt: skip
    assert "--internal" in made[names.index("opstend-wl-jf")]
    for before, argv in zip(plain, made, strict=True):
        assert argv == [*before[:-1], "--dns", "192.0.2.1", "--dns", "2001:db8::53", before[-1]]
        assert "--dns" not in before  # a host without the Directory first: as ever
        agent.check(argv)


def test_vaultwarden_brings_a_sealed_client_for_opstend():
    adapter = CATALOG["vaultwarden"]
    assert [str(s) for s in adapter.provides] == ["password-manager"]
    # Neither the admin page's token nor the sign-in service's secret reaches the client.
    signed_in = {"sso": True, "sso_client_id": "made-up", "domain": "https://vault.example.org"}
    w = adapter.instantiate(
        "vault", "Safe", signed_in, {"admin_token": "s1", "sso_client_secret": "s2"}
    )
    server = next(s for s in w.services if s.name == "app")
    assert {"ADMIN_TOKEN", "SSO_CLIENT_SECRET"} <= {e.name for e in server.env}
    client = next(s for s in w.services if s.name == "vault-client")
    assert (
        client.image.startswith("ghcr.io/grethel-labs/vault-client:") and "@sha256:" in client.image
    )
    assert client.ports == [] and client.read_only and client.env == []
    # It holds the API key's secret in the clear: never in a backup, signing in again is free.
    assert [(v.name, v.path, v.backup) for v in client.volumes] == [("client", "/data", False)]
    check = next(t for t in adapter.tests if t.service == "vault-client")
    assert check.command == ["opstend-vault-read", "--version"]
