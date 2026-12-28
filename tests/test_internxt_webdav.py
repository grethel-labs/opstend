"""The catalog entry for Internxt's own WebDAV server keeps its promises."""

import re

from opstend.workloads.catalog import SettingType, load_builtin
from opstend.workloads.models import Exposure


def entry():
    return load_builtin()["internxt-webdav"]


def test_image_is_pinned_by_digest():
    for service in entry().services:
        assert re.search(r"@sha256:[0-9a-f]{64}$", service.image), service.image


def test_the_port_is_never_published():
    ports = [p for s in entry().services for p in s.ports]
    assert [(p.container, p.exposure) for p in ports] == [(3005, Exposure.INTERNAL)]


def test_no_devices_and_session_volume_is_not_backed_up():
    adapter = entry()
    assert not adapter.devices and not any(
        s.requires.devices for s in adapter.services if s.requires
    )
    volumes = [v for s in adapter.services for v in s.volumes]
    assert volumes and all(not v.backup for v in volumes)


def test_credentials_are_secrets_and_the_server_login_is_generated():
    by_name = {s.name: s for s in entry().settings}
    for name in ("account_password", "otp_token", "webdav_user", "webdav_password"):
        assert by_name[name].type == SettingType.SECRET
    assert by_name["otp_token"].required is False
    assert by_name["webdav_user"].generate and by_name["webdav_password"].generate
    assert "both factors" in by_name["otp_token"].help


def test_the_action_shows_no_secret_because_their_values_are_masked():
    """The user name and password are read on the application's page, "Generated secrets"."""
    adapter = entry()
    action = next(a for a in adapter.actions if a.id == "connection")
    script = " ".join(action.command)
    assert "WEBDAV_USERNAME" not in script and "WEBDAV_PASSWORD" not in script
    assert "Generated secrets" in script and "Generated secrets" in action.help
    by_name = {s.name: s for s in adapter.settings}
    for name in ("webdav_user", "webdav_password"):
        assert by_name[name].type == SettingType.SECRET and by_name[name].generate
        assert "Generated secrets" in by_name[name].help


def test_fixed_settings_network_and_health():
    adapter = entry()
    service = adapter.services[0]
    assert {e.name: e.value for e in service.env} == {
        "WEBDAV_PROTOCOL": "http",
        "WEBDAV_PORT": "3005",
        "WEBDAV_CUSTOM_AUTH": "true",
        "PM2_HOME": "/tmp/pm2",
        "NODE_ENV": "production",
        "NODE_OPTIONS": "--require=/opstend/signin.js",
    }
    assert adapter.network.egress == "internet"
    assert service.health.kind == "tcp" and service.health.port == 3005
