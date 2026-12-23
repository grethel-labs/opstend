"""A password an application is given only as its hash (`hash` on a setting)."""

import pytest
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from pydantic import ValidationError

from opstend import runtime
from opstend.adapters.runner import Result
from opstend.workloads import catalog, hashed, manager, redefine
from opstend.workloads.catalog import Adapter, load_builtin
from opstend.workloads.plan import podman_plan

CATALOG = load_builtin()
SECRET_ID = "vault-admin_token-1a2b3c4d"
PASSWORD = "correct horse"


def vault():
    w = CATALOG["vaultwarden"].instantiate("vault", "Vault", {}, {"admin_token": SECRET_ID})
    w.host_id = "linux:a"
    return w


class Vault:
    store = None

    def reveal(self, secret_id):
        assert secret_id == SECRET_ID
        return PASSWORD


class Recorder:
    def __init__(self):
        self.given = {}

    async def run(self, argv, input_data=None, check=True, timeout=None, **_):
        if argv[:3] == ["podman", "secret", "create"]:
            self.given[argv[3]] = (input_data or b"").decode()
        return Result(list(argv), 1 if "exists" in argv or "inspect" in argv else 0, "", "")


def test_the_hash_is_one_the_software_can_check_and_the_same_each_time():
    made = hashed.argon2id(PASSWORD, SECRET_ID)
    assert made.startswith("$argon2id$v=19$m=65536,t=3,p=4$") and PASSWORD not in made
    Argon2id.verify_phc_encoded(PASSWORD.encode(), made)
    with pytest.raises(Exception):  # noqa: B017 - whatever the library calls a mismatch
        Argon2id.verify_phc_encoded(b"another", made)
    assert hashed.argon2id(PASSWORD, SECRET_ID) == made
    assert hashed.argon2id(PASSWORD, SECRET_ID + "x") != made, "another salt"
    assert hashed.argon2id(made, SECRET_ID) == made, "a hash a person typed stays"


async def test_the_host_is_given_the_hash_and_never_the_password():
    w = vault()
    plan = [c for c in podman_plan(w, "192.168.1.21", [], {}) if c.stdin_secret]
    assert [c.stdin_hashed for c in plan] == [True]
    runner = Recorder()
    await manager.execute(plan, runner, Vault())
    [given] = runner.given.values()
    Argon2id.verify_phc_encoded(PASSWORD.encode(), given)


def test_a_proxmox_container_is_given_the_hash_too():
    from opstend.workloads.backends import proxmox_lxc

    w = vault()
    unit = proxmox_lxc.unit_request(w, w.services[0], [], False)
    assert unit["secret_env"] == {"ADMIN_TOKEN": f"{proxmox_lxc.HASHED_PREFIX}{SECRET_ID}"}


def test_hash_is_for_a_secret_variable_only():
    data = CATALOG["vaultwarden"].model_dump(mode="json")
    token = next(s for s in data["settings"] if s["name"] == "admin_token")
    for wrong in ({"type": "string"}, {"env": None}, {"template": "x{domain}"}):
        settings = [{**token, **wrong}, *(s for s in data["settings"] if s is not token)]
        with pytest.raises(ValidationError, match="hash is for a secret"):
            Adapter.model_validate({**data, "settings": settings})
    # Written as before where unused.
    assert not any("hash" in s for s in data["settings"] if s is not token)
    assert catalog.HASH_FEATURE in runtime.FEATURES


def test_the_update_of_an_installed_vaultwarden_says_so_and_keeps_the_password():
    data = CATALOG["vaultwarden"].model_dump(mode="json")
    data["version"] = "1.2.0"
    for s in data["settings"]:
        s.pop("hash", None)
    before = Adapter.model_validate(data).instantiate(
        "vault", "Vault", {}, {"admin_token": SECRET_ID}
    )
    assert hashed.variables(before) == frozenset()
    offered = redefine.offer(before, CATALOG["vaultwarden"])
    assert any("Admin page password is handed" in str(line) for line in offered.changes)
    target, _ = redefine.rebuilt(before, CATALOG["vaultwarden"], redefine.stored(before))
    assert target.secrets == {"ADMIN_TOKEN": SECRET_ID}
    assert hashed.variables(target) == {"ADMIN_TOKEN"}
