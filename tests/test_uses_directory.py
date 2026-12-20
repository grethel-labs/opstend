"""Applications that use the Directory (`uses: [{slot: directory}]`, contract C3).

The Directory is a fake FreeIPA behind OpsTend's real client: it makes system accounts
and users with random passwords, marks a password an administrator set as expired, and
removes them by name. What OpsTend does is real: the account it asks for, the sealed
password, the variables, the host entry, the network that leads only to LDAPS, the
one-off containers of panel commands, and what a person is told and asked.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
import yaml

from opstend import directory
from opstend.adapters import freeipa
from opstend.deploy.spec import ServiceSpec
from opstend.entry import guard, hostside
from opstend.workloads import isolation, plan, uses
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import (
    Egress,
    Environment,
    NetworkPolicy,
    Use,
    Workload,
    WorkloadState,
)
from test_freeipa import trust  # noqa: F401 - fixture
from test_service_uses import DIGEST, world  # noqa: F401 - fixture

VENDORED = Path(__file__).parent / "data" / "vendored"
HOSTNAME = "ipa01.example.org"
ADDRESS = "10.20.30.10"  # private, as the Directory must be
BASE = "dc=example,dc=org"
# Some options FreeIPA's user_add knows; it refuses any other (OptionError).
USER_ADD_OPTIONS = frozenset({
    "givenname", "sn", "cn", "displayname", "gecos", "mail", "title", "ou",
    "userpassword", "random", "loginshell", "homedirectory", "noprivate",
})  # fmt: skip


class Directory:
    """FreeIPA as far as applications' accounts go."""

    def __init__(self, pem: bytes) -> None:
        self.pem = pem
        self.accounts: dict[str, dict] = {}  # uid -> {kind, password, expired, groups}
        self.calls: list[tuple[str, list, dict]] = []
        self.signed_in: list[str] = []
        self.old = False  # a FreeIPA before 4.13: no system accounts
        self.down = False  # it does not answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if self.down:
            return httpx.Response(503)
        if path == "/ipa/config/ca.crt":
            return httpx.Response(200, content=self.pem)
        if path == "/ipa/session/login_password":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            found = self.accounts.get(form["user"])
            if form["user"] != "opstend" and (
                found is None or found["password"] != form["password"] or found["expired"]
            ):
                return httpx.Response(401, headers={"X-IPA-Rejection-Reason": "invalid-password"})
            self.signed_in.append(form["user"])
            return httpx.Response(200, headers={"set-cookie": "ipa_session=x"})
        if path == "/ipa/session/change_password":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            found = self.accounts.get(form["user"])
            if found is None or found["password"] != form["old_password"]:
                return httpx.Response(200, headers={"X-IPA-Pwchange-Result": "invalid-password"})
            found.update(password=form["new_password"], expired=False)
            return httpx.Response(200, headers={"X-IPA-Pwchange-Result": "ok"})
        data = json.loads(request.content)
        method, args, options = data["method"], data["params"][0], data["params"][1]
        self.calls.append((method, args, options))
        name = args[0] if args else None

        def error(kind: str) -> httpx.Response:
            return httpx.Response(200, json={"result": None,
                                             "error": {"name": kind, "message": kind}})  # fmt: skip

        if method == "env":
            return httpx.Response(200, json={"result": {"result": {"basedn": BASE,
                                                                   "domain": "example.org"}}})  # fmt: skip
        if method.startswith("sysaccount_") and self.old:
            return error("CommandError")
        if method == "user_add" and set(options) - USER_ADD_OPTIONS:
            # Like FreeIPA: user_add knows no description, for example.
            return error("OptionError")
        if method in ("sysaccount_add", "user_add"):
            password = f"Random{len(self.accounts)}Password"
            self.accounts[name] = {
                "kind": method.split("_")[0], "password": password,
                # An administrator set it: FreeIPA wants it changed first (not for sysaccounts).
                "expired": method == "user_add", "groups": [],
            }  # fmt: skip
            return httpx.Response(200, json={"result": {"result": {"randompassword": password}}})
        if method in ("sysaccount_show", "user_show"):
            if self.accounts.get(name, {}).get("kind") != method.split("_")[0]:
                return error("NotFound")
        if method in ("sysaccount_del", "user_del"):
            kind = method.split("_")[0]
            if self.accounts.get(name, {}).get("kind") != kind:
                # Like FreeIPA 4.13: deleting a system account that is not there is
                # refused for lack of access, not as not found.
                return error("ACIError" if kind == "sysaccount" else "NotFound")
            del self.accounts[name]
        if method == "group_add_member":
            for user in options["user"]:
                self.accounts[user]["groups"].append(name)
        return httpx.Response(200, json={"result": {"result": {}}})


@pytest.fixture
async def ipa(world, trust, monkeypatch):  # noqa: F811
    pem, config = trust
    fake = Directory(pem)
    real = freeipa.FreeIPA.__init__
    monkeypatch.setattr(
        freeipa.FreeIPA, "__init__",
        lambda self, *a, **k: real(self, *a, **{**k, "transport": httpx.MockTransport(fake)}),
    )  # fmt: skip
    return fake, directory.ExternalConnection(
        hostname=HOSTNAME, address=ADDRESS, ca_pem=pem.decode(), ca_sha256=config.ca_sha256
    )


async def connected(world, ipa, account: bool = True) -> None:  # noqa: F811
    """The Directory connected, and OpsTend's account in it."""
    _fake, connection = ipa
    rt = world.rt
    rt.store.put(directory.KIND, directory.SETTINGS,
                 {"mode": "own", "connection": connection.model_dump()})  # fmt: skip
    if account:
        await directory._keep_password(rt, directory.ACCOUNT_SECRET, "opstend-password")
        await directory._save_account(rt, connection)


def consumer(world, scope: str | None = None, required: bool = False,  # noqa: F811
             egress: Egress = Egress.NONE) -> Workload:  # fmt: skip
    adapter = Adapter(
        id="people", name="People", version="1.0.0", description="Knows people",
        services=[ServiceSpec(name="server", image="registry.example/people:1" + DIGEST),
                  ServiceSpec(name="glue", image="registry.example/glue:1" + DIGEST)],
        uses=[Use.model_validate({"slot": "directory", "required": required, "service": "glue",
                                  **({"scope": scope} if scope else {})})],
        network=NetworkPolicy(egress=egress),
    )  # fmt: skip
    w = adapter.instantiate("people", "People", {}, {})
    w.environment, w.state, w.host_id = Environment.PRODUCTION, WorkloadState.RUNNING, "linux:app"
    world.rt.store.put("workload", w.id, w.model_dump(mode="json"))
    return w


def stored(world) -> Workload:  # noqa: F811
    return Workload.model_validate(world.rt.store.get("workload", "people"))


async def wire(world) -> dict:  # noqa: F811
    made = await uses.action(world.rt, "wire", {"workload": "people", "host": "linux:app"})
    doc = world.rt.store.get("workload", "people")
    await world.rt.write({"op": "put", "kind": "workload", "id": "people",
                          "data": {**doc, **made["fields"]}})  # fmt: skip
    return made


# -- the adapter field -------------------------------------------------------------------------


def test_the_directory_can_be_used_to_read_or_to_manage():
    assert Use(slot="directory").scope == "read"
    assert Use.model_validate({"slot": "directory", "scope": "manage"}).scope == "manage"
    for bad in ("local", "cloud", "admin"):
        with pytest.raises(ValueError, match="read, manage"):
            Use.model_validate({"slot": "directory", "scope": bad})
    with pytest.raises(ValueError, match="local, subscription, cloud"):
        Use.model_validate({"slot": "ai-model", "scope": "manage"})
    assert not uses.asks("read") and uses.asks("manage")


def test_the_identity_and_directory_panel_adapters_load_as_their_repositories_have_them():
    from opstend.workloads.panel import check_file

    for name in ("identity-adapter.yaml", "directory-panel-adapter.yaml"):
        assert check_file(VENDORED / name) == [], name
    identity = Adapter.model_validate(
        yaml.safe_load((VENDORED / "identity-adapter.yaml").read_text())
    )
    assert identity.panel is not None and identity.forward_auth is not None
    assert guard.can_guard(identity)
    assert [(u.slot, u.scope, u.service) for u in identity.uses] == [("directory", "read", "glue")]
    panel = Adapter.model_validate(
        yaml.safe_load((VENDORED / "directory-panel-adapter.yaml").read_text())
    )
    assert panel.panel is not None
    assert [(u.slot, u.scope, u.required) for u in panel.uses] == [("directory", "manage", True)]


# -- read: a system account over LDAPS ------------------------------------------------------------


async def test_an_application_using_the_directory_gets_its_own_bind_account(world, ipa):  # noqa: F811
    fake, _ = ipa
    await connected(world, ipa)
    consumer(world)
    made = await wire(world)
    w = stored(world)
    (x,) = w.wiring
    assert (x.slot, x.url, x.address, x.port, x.hostname) == (
        "directory",
        f"ldaps://{HOSTNAME}:636",
        ADDRESS,
        636,
        HOSTNAME,
    )
    # A system account of its own, under a name never used before, read-only.
    assert x.key_name.startswith("opstend-people-") and len(x.key_name) <= 32
    assert fake.accounts[x.key_name]["kind"] == "sysaccount"
    assert ("sysaccount_add", [x.key_name]) in [(m, a) for m, a, _ in fake.calls]
    assert x.bind_dn == f"uid={x.key_name},cn=sysaccounts,cn=etc,{BASE}" and x.base_dn == BASE
    password = fake.accounts[x.key_name]["password"]
    assert world.rt.vault.reveal(x.secret_id) == password
    assert world.rt.store.get("secret", x.secret_id)["owner"] == "workload/people"
    # The receiving service gets the variables; the password only as a secret.
    env = {e.name: e for e in next(s for s in w.services if s.name == "glue").env}
    assert env["OPSTEND_DIRECTORY_URL"].value == f"ldaps://{HOSTNAME}:636"
    assert env["OPSTEND_DIRECTORY_TOKEN"].secret and env["OPSTEND_DIRECTORY_TOKEN"].value is None
    assert env["OPSTEND_DIRECTORY_BIND_DN"].value == x.bind_dn
    assert env["OPSTEND_DIRECTORY_BASE_DN"].value == BASE
    assert env["OPSTEND_DIRECTORY_CA_FILE"].value == "/run/secrets/opstend-directory-ca.pem"
    for text in (json.dumps(made["fields"]), json.dumps(world.rt.store.get("workload", "people")),
                 repr(made["outcome"])):  # fmt: skip
        assert password not in text
    # Every container reaches the Directory by its name; LDAPS has a network of its own
    # that the host firewall opens to that one address and port.
    steps = plan.podman_plan(w, "10.0.0.6", [])
    text = "\n".join(" ".join(c.argv) for c in steps)
    for s in ("server", "glue"):
        argv = next(c.argv for c in steps if f"--name people-{s}" in " ".join(c.argv))
        assert f"--add-host={HOSTNAME}:{ADDRESS}" in argv
        assert argv[argv.index("--network", argv.index("--network") + 1) + 1] == w.direct_network
    assert "--label opstend.ways=yes --opt isolate=true opstend-wl-people-dir" in text
    assert "mode=0444" in text  # the authority is readable by the application's own user
    reach = uses.reaches(world.rt)["linux:app"]
    assert hostside.Reach(network="opstend-wl-people-dir", address=ADDRESS, port=636) in reach
    removed = " ".join(" ".join(c.argv) for c in plan.removal_plan(w))
    assert "network rm -f opstend-wl-people-dir" in removed


def test_the_way_to_the_directory_leads_there_and_nowhere_else():
    networks = isolation.parse_networks([
        {"name": "opstend-wl-people", "network_interface": "podman5",
         "labels": {"opstend.workload": "people"}},
        {"name": "opstend-wl-people-dir", "network_interface": "podman6",
         "labels": {"opstend.workload": "people", "opstend.ways": "yes", "opstend.lan": "yes"}},
    ])  # fmt: skip
    assert [(n.name, n.ways_only, n.lan) for n in networks] == [
        ("opstend-wl-people", False, False),
        ("opstend-wl-people-dir", True, False),
    ]
    rules = isolation.rules(
        networks,
        hostside.HostRules(reach=[hostside.Reach(network="opstend-wl-people-dir",
                                                 address=ADDRESS, port=636)]),
    )  # fmt: skip
    forward = rules[rules.index("chain forward") :]
    way = forward.index(f"ct original ip daddr {ADDRESS} ct original proto-dst 636 accept")
    closed = forward.index('iifname { "podman6" } drop')
    assert way < closed < forward.index("ip daddr { 0.0.0.0/8")  # the internet is closed too


async def test_a_panel_command_sees_what_the_service_sees(world, ipa):  # noqa: F811
    await connected(world, ipa)
    consumer(world)
    await wire(world)
    w = stored(world)
    glue = next(s for s in w.services if s.name == "glue")
    argv = plan.one_off_args(w, glue, ["glue", "users"], "people-glue-run", stdin=True)
    joined = " ".join(argv)
    assert f"--env OPSTEND_DIRECTORY_URL=ldaps://{HOSTNAME}:636" in joined
    assert f"--env OPSTEND_DIRECTORY_BIND_DN={w.wiring[0].bind_dn}" in joined
    assert "type=env,target=OPSTEND_DIRECTORY_TOKEN" in joined
    assert "target=/run/secrets/opstend-directory-ca.pem,mode=0444" in joined
    assert f"--add-host={HOSTNAME}:{ADDRESS}" in argv
    nets = [argv[i + 1] for i, a in enumerate(argv) if a == "--network"]
    assert nets == [w.network_name, w.direct_network]


async def test_the_bind_account_goes_with_the_application(world, ipa):  # noqa: F811
    fake, _ = ipa
    await connected(world, ipa)
    consumer(world)
    await wire(world)
    (x,) = stored(world).wiring
    await uses.action(world.rt, "unwire", {"workload": "people"})
    assert x.key_name not in fake.accounts
    assert world.rt.store.get("secret", x.secret_id) is None
    # A Directory that cannot be asked keeps the name in the list until it can.
    consumer(world)
    await wire(world)
    (y,) = stored(world).wiring
    fake.down = True
    await uses.action(world.rt, "unwire", {"workload": "people"})
    assert {"provider": directory.APPS, "key_name": y.key_name} in uses._pending(world.rt)
    fake.down = False
    await uses.settle(world.rt)
    assert uses._pending(world.rt) == [] and y.key_name not in fake.accounts


async def test_the_name_of_an_account_that_was_never_made_leaves_the_list(world, ipa):  # noqa: F811
    """A failed try leaves the name in the list; FreeIPA refuses to delete a system
    account that is not there for lack of access, which must not keep it there."""
    fake, _ = ipa
    await connected(world, ipa)
    for name in ("opstend-people-0000aaaa", "opstend-people-0000bbbb"):
        await uses._forget(world.rt, directory.APPS, name)
    assert uses._pending(world.rt) == []
    # A user account of an application (scope manage) goes as well.
    consumer(world, scope="manage")
    await wire(world)
    (x,) = stored(world).wiring
    await uses.action(world.rt, "unwire", {"workload": "people"})
    assert x.key_name not in fake.accounts and uses._pending(world.rt) == []


async def test_without_a_directory_a_required_use_blocks_the_start_and_says_why(world, ipa):  # noqa: F811
    consumer(world, required=True)
    with pytest.raises(RuntimeError, match="needs the Linux directory"):
        await uses.action(world.rt, "wire", {"workload": "people", "host": "linux:app"})
    blocked, _ = uses.preview(world.rt, stored(world))
    assert "There is no Linux directory" in str(blocked)
    # Connected, but without OpsTend's own account there: it says what to do.
    await connected(world, ipa, account=False)
    with pytest.raises(RuntimeError, match="OpsTend has no account in the Directory yet"):
        await uses.action(world.rt, "wire", {"workload": "people", "host": "linux:app"})
    # Not required: it starts without, and the person is told.
    consumer(world)
    made = await uses.action(world.rt, "wire", {"workload": "people", "host": "linux:app"})
    assert made["outcome"].wired == [] and made["outcome"].lines[0].state == "unable"


async def test_an_older_freeipa_without_system_accounts_says_so(world, ipa):  # noqa: F811
    fake, _ = ipa
    fake.old = True
    await connected(world, ipa)
    consumer(world, required=True)
    with pytest.raises(RuntimeError, match=r"did not make an account.*CommandError"):
        await uses.action(world.rt, "wire", {"workload": "people", "host": "linux:app"})
    assert fake.accounts == {}


# -- manage: a user in the group of applications ------------------------------------------------


async def test_manage_scope_makes_a_user_with_the_admin_role_and_is_shown_in_the_preview(
    world,  # noqa: F811
    ipa,
):
    fake, _ = ipa
    await connected(world, ipa)
    w = consumer(world, scope="manage", required=True)
    # Said before installing, and only a person can approve it.
    said = " ".join(str(t) for t in uses.warnings(w))
    assert "add, change and remove people and groups in the Directory" in said
    [due] = uses.due(world.rt)
    assert due["ask"] and "people and groups" in str(due["reason"])
    await wire(world)
    (x,) = stored(world).wiring
    assert (x.url, x.port, x.scope) == (f"https://{HOSTNAME}/ipa", 443, "manage")
    assert x.bind_dn == f"uid={x.key_name},cn=users,cn=accounts,{BASE}"
    account = fake.accounts[x.key_name]
    assert account["kind"] == "user" and account["groups"] == [freeipa.APPS_GROUP]
    # Through the outbound proxy, which finds the Directory by its name too.
    w = stored(world)
    assert w.direct_ways() == [] and w.ways() == [(ADDRESS, 443)]
    steps = plan.podman_plan(w, "10.0.0.6", [])
    egress = next(c.argv for c in steps if "--name" in c.argv and "people-egress" in c.argv)
    assert f"--add-host={HOSTNAME}:{ADDRESS}" in egress
    assert not uses.due(world.rt)


async def test_manage_account_password_is_not_expired(world, ipa):  # noqa: F811
    fake, _ = ipa
    await connected(world, ipa)
    consumer(world, scope="manage")
    await wire(world)
    (x,) = stored(world).wiring
    account = fake.accounts[x.key_name]
    assert not account["expired"], "OpsTend changed the password an administrator set"
    key = world.rt.vault.reveal(x.secret_id)
    assert key == account["password"] and not key.startswith("Random")
    # It signs in with it; a refused password is found and replaced.
    assert await uses.accepted(world.rt, x) is True
    account["password"] = "changed-elsewhere"
    assert await uses.accepted(world.rt, x) is False
    # Well before FreeIPA lets it run out, it is replaced too.
    account["password"] = key
    old = x.model_copy(update={"made_at": "2026-01-01T00:00:00Z"})
    assert await uses.accepted(world.rt, old) is False


async def test_opstends_account_may_make_the_accounts_of_applications(trust):  # noqa: F811
    pem, config = trust
    calls: list[tuple[str, list, dict]] = []

    def respond(request):
        if request.url.path == "/ipa/config/ca.crt":
            return httpx.Response(200, content=pem)
        if request.url.path == "/ipa/session/login_password":
            return httpx.Response(200, headers={"set-cookie": "ipa_session=x"})
        if request.url.path == "/ipa/session/change_password":
            return httpx.Response(200, headers={"X-IPA-Pwchange-Result": "ok"})
        data = json.loads(request.content)
        calls.append((data["method"], data["params"][0], data["params"][1]))
        if data["method"].endswith("_show"):
            return httpx.Response(200, json={"result": None,
                                             "error": {"name": "NotFound", "message": "x"}})  # fmt: skip
        return httpx.Response(200, json={"result": {"result": {}}})

    ipa = freeipa.FreeIPA(config, transport=httpx.MockTransport(respond))
    await ipa.ensure_account("admin", "admin-password")
    asked = {(m, tuple(a)): o for m, a, o in calls}
    assert asked["role_add_privilege", (freeipa.ROLE,)] in (
        {"privilege": list(freeipa.PRIVILEGES)},
        {"privilege": [freeipa.SYSTEM_ACCOUNTS]},
    )
    assert ("role_add_privilege", [freeipa.ROLE], {"privilege": [freeipa.SYSTEM_ACCOUNTS]}) in calls
    assert asked["role_add_privilege", (freeipa.APPS_ROLE,)] == {
        "privilege": [
            "User Administrators",
            "Group Administrators",
            freeipa.APPS_PRIVILEGE,
            freeipa.APPS_HOSTS_PRIVILEGE,
        ]
    }
    # Applications that manage people may also add and remove the hosts that join: three
    # permissions, not the whole of Host Administrators (which changes every host).
    assert asked["privilege_add_permission", (freeipa.APPS_HOSTS_PRIVILEGE,)] == {
        "permission": [
            "System: Add Hosts",
            "System: Remove Hosts",
            "System: Manage Host Enrollment Password",
        ]
    }
    assert any(m == "privilege_add" and a == [freeipa.APPS_HOSTS_PRIVILEGE] for m, a, _ in calls)
    assert "Host Administrators" not in json.dumps(
        asked[("role_add_privilege", (freeipa.APPS_ROLE,))]
    )
    assert asked["privilege_add_permission", (freeipa.APPS_PRIVILEGE,)] == {
        "permission": ["System: Read DNS Entries"]
    }
    assert asked["role_add_member", (freeipa.APPS_ROLE,)] == {"group": [freeipa.APPS_GROUP]}
    # OpsTend's own role gets no right to make roles: it could raise its own rights.
    assert not any("Delegation" in json.dumps(o) for _, _, o in calls)
