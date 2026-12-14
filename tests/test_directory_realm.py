"""Part 8b: OpsTend installs FreeIPA in the Directory's own VM, selects it and makes its
account there; the passwords stay sealed, and a person sees the administrator's on request."""

import json

from fastapi.testclient import TestClient

from opstend import directory, directory_realm, directory_vm
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import JobState
from opstend.runtime import Runtime
from opstend.vpn.manager import Vpn
from test_directory_vm import fake_vm, rt, run_job  # noqa: F401 - fixture


async def test_the_realm_is_installed_selected_and_has_opstends_account(rt, monkeypatch):  # noqa: F811
    server, seen, _ = fake_vm(rt, monkeypatch)
    done = await run_job(rt)
    assert done.state == JobState.SUCCEEDED, [s.error for s in done.steps]
    install = server.calls[-1]
    admin = rt.vault.reveal(directory_realm.ADMIN_SECRET)
    manager = rt.vault.reveal(directory_realm.MANAGER_SECRET)
    assert install["admin_password"] == admin and install["manager_password"] == manager
    assert admin != manager
    assert install["fqdn"] == "ipa01.ipa.home.arpa" and install["address"] == "10.0.0.20"
    assert install["forwarders"] == ["10.0.0.1"] and "10.0.0.0/24" in install["clients"]
    assert seen["account"] == ("admin", admin)
    assert directory.selected(rt) == "directory"
    assert directory.managed(rt) == {"hostname": "ipa01.ipa.home.arpa", "realm": "IPA.HOME.ARPA",
                                     "node": "node-ipa01", "vm": 9301}  # fmt: skip
    assert directory.account(rt) is not None
    kept = json.dumps([rt.store.list(k) for k in ("directory", "job")])
    assert admin not in kept and manager not in kept


async def test_a_failed_install_takes_the_vm_and_its_passwords_away(rt, monkeypatch):  # noqa: F811
    server, _, _ = fake_vm(rt, monkeypatch)
    server.serve_code = 1
    done = await run_job(rt)
    assert done.state != JobState.SUCCEEDED
    assert "did not become healthy" in (done.steps[1].error or "")
    assert server.calls[-1] == {"action": "remove", "vmid": 9301}
    assert directory_vm.current(rt) is None
    assert not directory_realm.has_secret(rt, directory_realm.ADMIN_SECRET)
    assert not directory_realm.has_secret(rt, directory_realm.MANAGER_SECRET)
    assert directory.selected(rt) != "directory" or directory.managed(rt) is None


async def test_a_run_again_uses_the_sealed_passwords(rt):  # noqa: F811
    first = await directory_realm.passwords(rt)
    assert await directory_realm.passwords(rt) == first
    await directory_realm.forget_passwords(rt)
    assert await directory_realm.passwords(rt) != first


async def test_undoing_the_step_selects_no_directory(rt, monkeypatch):  # noqa: F811
    fake_vm(rt, monkeypatch)
    done = await run_job(rt)
    step = done.steps[1]
    await directory_realm.MakeRealm(rt).rollback(step.params, None, step.output)
    assert directory.selected(rt) == "disabled" and directory.managed(rt) is None


async def test_the_fleet_may_ask_the_directory(rt):  # noqa: F811
    vpn = Vpn(subnet="10.213.0.0/24", hub_node="node-pve", vip="10.10.1.251/24",
              listen_port=51820, endpoint="10.10.1.251:51820", public_key="k",
              networks=["10.10.1.0/24"])  # fmt: skip
    await rt.write({"op": "put", "kind": "vpn", "id": "site", "data": vpn.model_dump(mode="json")})
    await rt.write({"op": "put", "kind": "node", "id": "node-far",
                    "data": {"id": "node-far", "address": "192.168.7.4:8443"}})  # fmt: skip
    assert directory_realm.clients(rt, "10.0.0.20/24") == [
        "10.0.0.0/24", "10.10.1.0/24", "10.213.0.0/24", "192.168.7.4/32",
    ]  # fmt: skip
    assert directory_realm.forwarders({"address": "10.0.0.20",
                                       "nameservers": ["10.0.0.20", "1.1.1.1"]}) == ["1.1.1.1"]  # fmt: skip


def test_the_administrator_password_is_shown_on_request_and_recorded(monkeypatch):
    demo = Runtime(Config(), demo=True, demo_delay=0.0)
    monkeypatch.setattr(demo, "fresh", lambda: True)
    with TestClient(build_app(demo)) as web:
        setup = web.post("/api/setup", json={"username": "first", "password": "test-only-password"})
        headers = {"X-CSRF-Token": setup.json()["csrf"]}
        assert web.post("/api/directory/admin-password", headers=headers).status_code == 404
        assert web.get("/api/directory/vm").json()["admin_password"] is False
        web.portal.call(directory_realm.passwords, demo)
        shown = web.post("/api/directory/admin-password", headers=headers)
        assert shown.status_code == 200 and shown.headers["cache-control"] == "no-store"
        assert shown.json() == {"username": "admin",
                                "password": demo.vault.reveal(directory_realm.ADMIN_SECRET)}  # fmt: skip
        assert web.get("/api/directory/vm").json()["admin_password"] is True
        assert any(e["action"] == "directory.admin_password.reveal" for e in demo.audit.entries())
        token = web.post("/api/tokens", json={"name": "t", "role": "admin"}, headers=headers)
        assert token.status_code == 201, token.text
        web.cookies.clear()
        bearer = {"Authorization": f"Bearer {token.json()['token']}"}
        assert web.post("/api/directory/admin-password", headers=bearer).status_code == 403
