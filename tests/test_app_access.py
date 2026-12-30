"""Access to OpenBao for applications outside OpsTend (opstend.appaccess).

Paths and policies are checked in code: an access reads only below `apps/<name>/` and
never writes. See docs/design-app-access.md.
"""

import base64
import json
import logging

import pytest

from appbao import (
    FORWARDER,
    OLD_RULES,
    as_app,
    behind_forwarder,
    in_use,
    install,
    on_host,
    real_runtime,
)
from opstend import appaccess, openbao, secretstore
from opstend.onboarding.tasks import Progress, Task

# -- names, prefixes and the policy ----------------------------------------------------


@pytest.mark.parametrize("name", ["workstation", "ws-1", "a", "x" * 40])
def test_names_that_are_allowed(name):
    assert appaccess.valid_name(name) == name


@pytest.mark.parametrize("name", ["", "-ws", "Work", "ws_1", "ws/1", "x" * 41, "ws.1", "a b"])
def test_names_that_are_refused(name):
    with pytest.raises(ValueError):
        appaccess.valid_name(name)


def test_the_role_and_policy_are_named_after_the_access():
    assert appaccess.role_name("workstation") == "opstend-app-workstation"


@pytest.mark.parametrize(
    ("raw", "wanted"),
    [
        ("apps/workstation/", "apps/workstation/"),
        ("apps/workstation", "apps/workstation/"),
        ("apps/workstation/ws-main", "apps/workstation/ws-main/"),
        ("apps/workstation/ws-main/", "apps/workstation/ws-main/"),
        ("/apps/workstation/ws.tv_1/", "apps/workstation/ws.tv_1/"),
    ],
)
def test_prefixes_below_the_access_are_taken(raw, wanted):
    assert appaccess.prefix("workstation", raw) == wanted


@pytest.mark.parametrize(
    "raw",
    [
        "apps/other/",
        "apps/workstationx/",
        "apps/workstation-2/",
        "apps/",
        "apps",
        "",
        "../",
        "apps/workstation/../other/",
        "apps/workstation/./",
        "apps/workstation//x/",
        "*",
        "apps/*",
        "apps/workstation/*",
        "apps/workstation/+/",
        "apps/workstation/a*/",
        "services/workstation/",
        "opstend/apps/workstation/",
        "apps/workstation/ws\n/",
        'apps/workstation/ws"/',
        "apps/workstation/WS/",
        "apps/workstation/" + "a/" * 9,
    ],
)
def test_prefixes_outside_the_access_are_refused(raw):
    with pytest.raises(ValueError):
        appaccess.prefix("workstation", raw)


def test_the_policy_reads_and_lists_below_each_prefix_and_nothing_else():
    rules = appaccess.rules("workstation", ["apps/workstation/"])
    assert 'path "opstend/data/apps/workstation/*" { capabilities = ["read"] }' in rules
    assert 'path "opstend/metadata/apps/workstation/*" { capabilities = ["read", "list"] }' in rules
    assert [line for line in rules.splitlines() if line.startswith("path")] == [
        'path "opstend/data/apps/workstation/*" { capabilities = ["read"] }',
        'path "opstend/metadata/apps/workstation/*" { capabilities = ["read", "list"] }',
    ]
    appaccess.check_rules("workstation", rules)


def test_the_policy_is_checked_again_before_it_is_written():
    good = appaccess.rules("workstation", ["apps/workstation/"])
    for bad in (
        good + '\npath "opstend/data/apps/other/*" { capabilities = ["read"] }',
        good + '\npath "sys/*" { capabilities = ["read"] }',
        good.replace('["read"]', '["read", "update"]'),
        good.replace('["read", "list"]', '["read", "list", "delete"]'),
        good + '\npath "opstend/data/apps/workstation/*" { capabilities = ["create"] }',
        good + "\nsomething else",
    ):
        with pytest.raises(ValueError):
            appaccess.check_rules("workstation", bad)


def test_rules_refuse_a_prefix_that_did_not_pass_the_check():
    with pytest.raises(ValueError):
        appaccess.rules("workstation", ["apps/other/"])


@pytest.mark.parametrize(
    ("rel", "wanted"),
    [("ws-tv/tv", "apps/workstation/ws-tv/tv"), ("ws-main/anna", "apps/workstation/ws-main/anna")],
)
def test_a_value_path_lies_below_the_access(rel, wanted):
    assert appaccess.value_path("workstation", rel) == wanted


@pytest.mark.parametrize("rel", ["", "/", "a/", "../x", "a//b", "*", "a/*", "/x", "A"])
def test_value_paths_outside_or_odd_are_refused(rel):
    with pytest.raises(ValueError):
        appaccess.value_path("workstation", rel)


@pytest.mark.parametrize("field", ["password", "api_key", "a.b-c", "P1"])
def test_fields_that_are_allowed(field):
    assert appaccess.valid_field(field) == field


@pytest.mark.parametrize("field", ["", "a b", "a/b", "x" * 65, 'a"'])
def test_fields_that_are_refused(field):
    with pytest.raises(ValueError):
        appaccess.valid_field(field)


def test_a_generated_value_is_long_and_of_letters_and_digits():
    values = {appaccess.generate() for _ in range(20)}
    assert len(values) == 20
    assert all(len(v) == 32 and v.isalnum() and v.isascii() for v in values)
    assert len(appaccess.generate(64)) == 64


@pytest.fixture
def rt():
    return real_runtime()


@pytest.fixture
def bao(monkeypatch):
    return install(monkeypatch)


# -- accesses ----------------------------------------------------------------------------


async def test_an_access_reads_below_its_prefix_and_nothing_else(rt, bao):
    await in_use(rt, bao)
    made = await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    assert made["role_id"] == "rid-workstation" and made["secret_id"].startswith("sid-")
    assert bao.policies["opstend-app-workstation"] == appaccess.rules(
        "workstation", ["apps/workstation/"]
    )
    role = bao.app_roles["workstation"]
    assert role["token_policies"] == ["opstend-app-workstation"]
    assert (role["token_ttl"], role["token_max_ttl"]) == ("15m", "1h")
    assert (role["secret_id_ttl"], role["secret_id_num_uses"]) == ("8760h", 0)
    bao.data["apps/workstation/ws-main/anna"] = {"data": {"password": "pw-a"}, "version": 1}
    bao.data["apps/other/x"] = {"data": {"password": "pw-o"}, "version": 1}
    app = as_app(made["role_id"], made["secret_id"])
    got = app.request("GET", "opstend/data/apps/workstation/ws-main/anna")
    assert got["data"]["data"] == {"password": "pw-a"}
    assert app.request("LIST", "opstend/metadata/apps/workstation/")["data"]["keys"] == ["ws-main/"]
    with pytest.raises(openbao.Unavailable, match="403"):
        app.request("GET", "opstend/data/apps/other/x")
    with pytest.raises(openbao.Unavailable, match="403"):
        app.request("POST", "opstend/data/apps/workstation/ws-main/anna", {"data": {"x": "y"}})


async def test_the_record_keeps_neither_role_id_nor_secret_id(rt, bao):
    await in_use(rt, bao)
    behind_forwarder(rt)
    made = await appaccess.create(
        rt,
        appaccess.AccessRequest(name="workstation", secret_id_days=30, secret_id_uses=5,
                          cidrs=["10.20.10.0/24"]),
        "ada",
    )  # fmt: skip
    doc = rt.store.get(appaccess.KIND, "workstation")
    assert doc["prefixes"] == ["apps/workstation/"] and doc["by"] == "ada"
    assert doc["secret_id_days"] == 30 and doc["expires_at"]
    dumped = json.dumps(rt.store.dump())
    assert made["role_id"] not in dumped and made["secret_id"] not in dumped
    role = bao.app_roles["workstation"]
    assert (role["secret_id_ttl"], role["secret_id_num_uses"]) == ("720h", 5)
    assert role["secret_id_bound_cidrs"] == ["10.20.10.0/24"]
    assert role["token_bound_cidrs"] == ["10.20.10.0/24"]


async def test_an_access_is_refused_where_an_application_of_opstend_lives(rt, bao):
    await in_use(rt, bao)
    rt.store.put("workload", "wiki", {"id": "wiki", "name": "Wiki", "host_id": "linux:a"})
    with pytest.raises(appaccess.Conflict):
        await appaccess.create(rt, appaccess.AccessRequest(name="wiki"), "ada")
    assert "opstend-app-wiki" not in bao.policies


async def test_a_second_access_of_the_same_name_is_refused(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    with pytest.raises(appaccess.Conflict):
        await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")


async def test_a_failed_create_leaves_nothing_behind(rt, bao, monkeypatch):
    await in_use(rt, bao)

    def broken(self, role):
        raise openbao.Unavailable("OpenBao refused it")

    monkeypatch.setattr(openbao.Client, "new_secret_id", broken)
    with pytest.raises(openbao.Unavailable):
        await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    assert "workstation" not in bao.app_roles
    assert "opstend-app-workstation" not in bao.policies
    assert rt.store.get(appaccess.KIND, "workstation") is None


async def test_renewing_gives_a_new_secret_id_and_ends_the_old_ones(rt, bao):
    await in_use(rt, bao)
    first = await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    second = await appaccess.renew(rt, "workstation", keep_old=False, user="ada")
    assert second["secret_id"] != first["secret_id"]
    assert list(bao.secret_ids["workstation"].values()) == [second["secret_id"]]
    third = await appaccess.renew(rt, "workstation", keep_old=True, user="ada")
    assert set(bao.secret_ids["workstation"].values()) == {second["secret_id"], third["secret_id"]}
    assert rt.store.get(appaccess.KIND, "workstation")["renewed_by"] == "ada"


async def test_removing_an_access_ends_its_role_and_policy(rt, bao):
    await in_use(rt, bao)
    made = await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    await appaccess.remove(rt, "workstation", "ada")
    assert "workstation" not in bao.app_roles and "opstend-app-workstation" not in bao.policies
    assert rt.store.get(appaccess.KIND, "workstation") is None
    with pytest.raises(openbao.Unavailable):
        as_app(made["role_id"], made["secret_id"]).request("GET", "opstend/data/apps/x")


async def test_the_overview_says_whether_openbao_still_knows_each_access(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    await appaccess.create(rt, appaccess.AccessRequest(name="printer"), "ada")
    bao.app_roles.pop("printer")
    seen = await appaccess.overview(rt)
    assert seen["rights"]["state"] == "ok"
    present = {a["name"]: a["present"] for a in seen["accesses"]}
    assert present == {"printer": False, "workstation": True}
    assert "role_id" not in json.dumps(seen)


# -- values ----------------------------------------------------------------------------


async def test_a_generated_value_is_stored_and_shown_once(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    made = await appaccess.put_value(rt, "workstation", "ws-tv/tv", "password", None, 32, "ada")
    assert len(made["value"]) == 32
    assert bao.data["apps/workstation/ws-tv/tv"]["data"] == {"password": made["value"]}
    record = rt.store.get(appaccess.VALUE, "workstation:ws-tv/tv")
    assert record["fields"] == ["password"] and record["by"] == "ada"
    assert made["value"] not in json.dumps(rt.store.dump())


async def test_a_typed_value_is_not_given_back(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    made = await appaccess.put_value(
        rt, "workstation", "ws-main/anna", "password", "typed-pw", 32, "ada"
    )
    assert made.get("value") is None
    assert bao.data["apps/workstation/ws-main/anna"]["data"] == {"password": "typed-pw"}


async def test_a_second_field_keeps_the_first(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    await appaccess.put_value(rt, "workstation", "ws-main/ben", "password", "a", 32, "ada")
    await appaccess.put_value(rt, "workstation", "ws-main/ben", "pin", "1234", 32, "ada")
    assert bao.data["apps/workstation/ws-main/ben"]["data"] == {"password": "a", "pin": "1234"}
    assert rt.store.get(appaccess.VALUE, "workstation:ws-main/ben")["fields"] == ["password", "pin"]


async def test_values_are_listed_by_path_and_field_never_by_value(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    await appaccess.put_value(rt, "workstation", "ws-main/anna", "password", "pw-1", 32, "ada")
    # One made in OpenBao by hand: its path shows, its fields are not known here.
    bao.data["apps/workstation/ws-tv/tv"] = {"data": {"password": "pw-2"}, "version": 1}
    found = await appaccess.values(rt, "workstation")
    assert [(v["path"], v["fields"]) for v in found] == [
        ("ws-main/anna", ["password"]),
        ("ws-tv/tv", []),
    ]
    assert "pw-1" not in json.dumps(found) and "pw-2" not in json.dumps(found)


async def test_a_value_is_revealed_and_that_is_recorded_without_it(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    await appaccess.put_value(rt, "workstation", "ws-main/anna", "password", "pw-1", 32, "ada")
    assert await appaccess.reveal(rt, "workstation", "ws-main/anna", "password", "ada") == "pw-1"
    rows = [r for r in rt.audit.entries(limit=50) if r["action"] == "secrets.app_value.reveal"]
    assert rows and rows[0]["detail"] == {"path": "ws-main/anna", "field": "password"}
    with pytest.raises(LookupError):
        await appaccess.reveal(rt, "workstation", "ws-main/anna", "pin", "ada")


async def test_values_need_their_access_and_stay_below_it(rt, bao):
    await in_use(rt, bao)
    with pytest.raises(LookupError):
        await appaccess.put_value(rt, "workstation", "a/b", "password", "x", 32, "ada")
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    with pytest.raises(ValueError):
        await appaccess.put_value(rt, "workstation", "../other/x", "password", "x", 32, "ada")
    with pytest.raises(ValueError):
        await appaccess.put_value(rt, "workstation", "a/b", "pass word", "x", 32, "ada")


async def test_removing_a_value_deletes_it_everywhere(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    await appaccess.put_value(rt, "workstation", "ws-main/anna", "password", "pw-1", 32, "ada")
    await appaccess.remove_value(rt, "workstation", "ws-main/anna", "ada")
    assert "apps/workstation/ws-main/anna" not in bao.data
    assert rt.store.get(appaccess.VALUE, "workstation:ws-main/anna") is None


# -- OpsTend's own rights, once ----------------------------------------------------------


def progress() -> Progress:
    return Progress(Task(id="t", kind="secrets-rights", title="x"), lambda task: None)


async def made_before(rt, bao, socket=True, **kw):
    """An installation made before this feature: OpsTend's policy without the rights.
    `socket`: OpenBao was updated to the adapter version with the local socket."""
    settings = await in_use(rt, bao, **kw)
    bao.policies["opstend"] = OLD_RULES
    return settings, on_host(rt, bao, socket=socket)


async def test_a_new_installation_has_the_rights(rt, bao):
    await in_use(rt, bao)
    assert appaccess.rights(rt)["state"] == "ok"


async def test_an_installation_made_before_gets_the_rights_once_with_kept_shares(rt, bao):
    _, agent = await made_before(rt, bao)
    assert appaccess.rights(rt)["state"] == "missing"
    with pytest.raises(appaccess.Conflict, match="more rights"):
        await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    step = progress()
    await appaccess.upgrade(rt, [], restart=False, progress=step)
    assert [s.state for s in step.task.steps] == ["done"] * 5
    assert bao.policies["opstend"] == openbao.OPSTEND_RULES
    assert len(bao.ever_root) == 1 and not bao.root_tokens and bao.attempt is None
    # Only the agent on OpenBao's host spoke to generate-root, over the socket.
    assert len(agent.calls) == 1
    assert {p for _, p in bao.socket_requests} >= {"sys/generate-root/attempt",
                                                   "sys/generate-root/update"}  # fmt: skip
    assert appaccess.rights(rt)["state"] == "ok"
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")


async def test_the_server_never_asks_openbao_for_a_root_token_itself(rt, bao):
    await made_before(rt, bao)
    await appaccess.upgrade(rt, [], restart=False, progress=progress())
    tcp = [p for m, p in bao.requests if p.startswith("sys/generate-root")]
    assert len(tcp) == len([p for _, p in bao.socket_requests if p.startswith("sys/generate")])


async def test_the_shares_reach_the_agent_and_nothing_else(rt, bao, caplog):
    caplog.set_level(logging.DEBUG)
    _, agent = await made_before(rt, bao, unseal="manual", shares=3, threshold=2)
    step = progress()
    await appaccess.upgrade(rt, ["share-0", "share-2"], restart=False, progress=step)
    sent = json.loads(agent.calls[0][1])
    assert sent == {"workload": "openbao", "shares": ["share-0", "share-2"], "restart": False}
    shown = json.dumps([s.model_dump(mode="json") for s in step.task.steps])
    for text in (shown, caplog.text, json.dumps(rt.store.dump()),
                 json.dumps(rt.audit.entries(limit=100))):  # fmt: skip
        assert "share-0" not in text and "o" * 28 not in text
        assert not any(root in text for root in bao.ever_root)


async def test_in_manual_mode_the_person_gives_the_shares(rt, bao):
    _, agent = await made_before(rt, bao, unseal="manual", shares=3, threshold=2)
    with pytest.raises(ValueError):
        await appaccess.upgrade(rt, ["share-0"], restart=False, progress=progress())
    assert not agent.calls  # nothing started with too few shares
    await appaccess.upgrade(rt, ["share-0", "share-2"], restart=False, progress=progress())
    assert bao.policies["opstend"] == openbao.OPSTEND_RULES and not bao.root_tokens


async def test_the_root_token_is_revoked_even_when_the_policy_write_fails(rt, bao):
    await made_before(rt, bao)
    bao.fail_policy_write = True
    step = progress()
    with pytest.raises(openbao.Unavailable, match="storage is full"):
        await appaccess.upgrade(rt, [], restart=False, progress=step)
    assert bao.ever_root and not bao.root_tokens  # generated, then revoked
    assert bao.policies["opstend"] == OLD_RULES
    assert [s.state for s in step.task.steps][:4] == ["done", "done", "done", "failed"]


async def test_a_token_the_agent_could_not_revoke_is_said(rt, bao):
    await made_before(rt, bao)
    bao.fail_revoke = True
    step = progress()
    with pytest.raises(openbao.Unavailable, match="revoke"):
        await appaccess.upgrade(rt, [], restart=False, progress=step)
    assert step.task.steps[-1].state == "failed"


async def test_a_wrong_share_cancels_the_attempt(rt, bao):
    await made_before(rt, bao, unseal="manual", shares=3, threshold=2)
    with pytest.raises(openbao.Unavailable, match="share"):
        await appaccess.upgrade(rt, ["share-0", "wrong"], restart=False, progress=progress())
    assert bao.attempt is None and not bao.root_tokens


async def test_an_attempt_under_way_is_left_alone_unless_the_person_says_so(rt, bao):
    await made_before(rt, bao)
    bao.attempt = {"nonce": "someone-else", "otp": "x" * 28, "given": []}
    with pytest.raises(appaccess.Conflict, match="under way"):
        await appaccess.upgrade(rt, [], restart=False, progress=progress())
    assert bao.attempt["nonce"] == "someone-else"
    await appaccess.upgrade(rt, [], restart=True, progress=progress())
    assert bao.policies["opstend"] == openbao.OPSTEND_RULES


async def test_openbao_without_the_socket_must_be_updated_first(rt, bao):
    _, agent = await made_before(rt, bao, socket=False)
    seen = appaccess.rights(rt)
    assert seen["state"] == "update" and seen["workload"] == "openbao"
    with pytest.raises(appaccess.Conflict, match="Update OpenBao"):
        await appaccess.upgrade(rt, [], restart=False, progress=progress())
    assert not agent.calls and bao.attempt is None


async def test_a_host_whose_agent_cannot_be_reached_is_said(rt, bao):
    await made_before(rt, bao)
    rt.host_runner = lambda host_id: None
    with pytest.raises(appaccess.Conflict, match="host"):
        await appaccess.upgrade(rt, [], restart=False, progress=progress())


async def test_with_your_own_openbao_opstend_names_the_lines_and_tries_nothing(rt, bao):
    await made_before(rt, bao)
    settings = secretstore.load(rt)
    await secretstore.save(rt, settings.model_copy(update={"provider": "external"}))
    seen = appaccess.rights(rt)
    assert seen["state"] == "missing" and 'path "auth/approle/role"' in seen["lines"]
    assert 'path "sys/policies/acl/opstend-app-*"' in seen["lines"]
    with pytest.raises(appaccess.Conflict):
        await appaccess.upgrade(rt, [], restart=False, progress=progress())
    assert not any(p.startswith("sys/generate-root") for _, p in bao.requests)


def test_a_root_token_is_decoded_from_its_one_time_password():
    otp = "abcdefghijklmnopqrstuvwxyz12"
    token = "s.0123456789abcdefghijklmno"[:28].ljust(28, "x")
    encoded = base64.b64encode(
        bytes(a ^ b for a, b in zip(token.encode(), otp.encode(), strict=True))
    ).decode()
    assert openbao.decode_root(encoded.rstrip("="), otp) == token


# -- the optional writer role --------------------------------------------------------------


def test_the_writer_policy_creates_and_updates_below_each_prefix_and_nothing_else():
    rules = appaccess.writer_rules("workstation", ["apps/workstation/"])
    assert [line for line in rules.splitlines() if line.startswith("path")] == [
        'path "opstend/data/apps/workstation/*" { capabilities = ["create", "update"] }',
    ]  # no read, no list, no metadata (so no delete)
    appaccess.check_writer_rules("workstation", rules)


def test_the_writer_policy_is_checked_again_before_it_is_written():
    good = appaccess.writer_rules("workstation", ["apps/workstation/"])
    for bad in (
        good + '\npath "opstend/data/apps/other/*" { capabilities = ["create", "update"] }',
        good.replace('["create", "update"]', '["create", "update", "delete"]'),
        good.replace('["create", "update"]', '["create", "update", "read"]'),
        good + '\npath "opstend/metadata/apps/workstation/*" { capabilities = ["delete"] }',
        appaccess.rules("workstation", ["apps/workstation/"]),
    ):
        with pytest.raises(ValueError):
            appaccess.check_writer_rules("workstation", bad)


async def test_without_the_switch_there_is_no_writer(rt, bao):
    await in_use(rt, bao)
    made = await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    assert "writer_secret_id" not in made
    assert (
        "workstation.writer" not in bao.app_roles
        and "opstend-app-workstation.writer" not in bao.policies
    )


async def test_the_writer_writes_below_its_prefix_and_the_reader_stays_read_only(rt, bao):
    await in_use(rt, bao)
    made = await appaccess.create(
        rt, appaccess.AccessRequest(name="workstation", writer=True), "ada"
    )
    reader = as_app(made["role_id"], made["secret_id"])
    writer = as_app(made["writer_role_id"], made["writer_secret_id"])
    assert made["role_id"] != made["writer_role_id"]
    assert bao.app_roles["workstation.writer"]["token_policies"] == [
        "opstend-app-workstation.writer"
    ]
    assert bao.app_roles["workstation"]["token_policies"] == [
        "opstend-app-workstation"
    ]  # unchanged
    entry = "opstend/data/apps/workstation/ws-main/anna"
    writer.request("POST", entry, {"data": {"vault": "v1"}})
    assert bao.data["apps/workstation/ws-main/anna"]["data"] == {"vault": "v1"}
    writer.request("POST", entry, {"data": {"vault": "v2"}})
    with pytest.raises(openbao.Unavailable, match="403"):
        writer.request("GET", entry)  # cannot read
    with pytest.raises(openbao.Unavailable, match="403"):
        writer.request("POST", "opstend/data/apps/other/x", {"data": {"x": "y"}})
    with pytest.raises(openbao.Unavailable, match="403"):
        writer.request("DELETE", "opstend/metadata/apps/workstation/ws-main/anna")
    with pytest.raises(openbao.Unavailable, match="403"):
        reader.request("POST", entry, {"data": {"vault": "v3"}})  # the read role still cannot write
    assert reader.request("GET", entry)["data"]["data"] == {"vault": "v2"}


async def test_the_record_says_that_there_is_a_writer_and_keeps_none_of_its_ids(rt, bao):
    await in_use(rt, bao)
    made = await appaccess.create(
        rt, appaccess.AccessRequest(name="workstation", writer=True), "ada"
    )
    assert rt.store.get(appaccess.KIND, "workstation")["writer"] is True
    dumped = json.dumps(rt.store.dump())
    assert made["writer_role_id"] not in dumped and made["writer_secret_id"] not in dumped


async def test_switching_the_writer_on_and_off_later(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    on = await appaccess.set_writer(rt, "workstation", True, "ada")
    assert on["writer_secret_id"] and rt.store.get(appaccess.KIND, "workstation")["writer"] is True
    again = await appaccess.set_writer(
        rt, "workstation", True, "ada"
    )  # a new secret, the old one ends
    assert again["writer_secret_id"] != on["writer_secret_id"]
    assert list(bao.secret_ids["workstation.writer"].values()) == [again["writer_secret_id"]]
    off = await appaccess.set_writer(rt, "workstation", False, "ada")
    assert (
        "writer_secret_id" not in off
        and rt.store.get(appaccess.KIND, "workstation")["writer"] is False
    )
    assert (
        "workstation.writer" not in bao.app_roles
        and "opstend-app-workstation.writer" not in bao.policies
    )
    assert "workstation" in bao.app_roles  # the read role stays


async def test_removing_an_access_removes_its_writer_too(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation", writer=True), "ada")
    await appaccess.remove(rt, "workstation", "ada")
    assert not bao.app_roles and "opstend-app-workstation.writer" not in bao.policies


async def test_a_failed_create_with_a_writer_leaves_nothing_behind(rt, bao, monkeypatch):
    await in_use(rt, bao)
    calls = []
    original = openbao.Client.new_secret_id

    def second_fails(self, role):
        calls.append(role)
        if role.endswith(".writer"):
            raise openbao.Unavailable("OpenBao refused it")
        return original(self, role)

    monkeypatch.setattr(openbao.Client, "new_secret_id", second_fails)
    with pytest.raises(openbao.Unavailable):
        await appaccess.create(rt, appaccess.AccessRequest(name="workstation", writer=True), "ada")
    assert not bao.app_roles and not any(p.startswith("opstend-app-") for p in bao.policies)
    assert rt.store.get(appaccess.KIND, "workstation") is None


async def test_a_writer_role_never_collides_with_another_access(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation", writer=True), "ada")
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation-writer"), "ada")
    assert {"workstation", "workstation.writer", "workstation-writer"} == set(bao.app_roles)


# -- a network limit behind the forwarder ----------------------------------------------


LIMITED = appaccess.AccessRequest(name="workstation", cidrs=["10.20.10.0/24"])


async def test_a_network_limit_is_taken_where_openbao_sees_the_real_address(rt, bao):
    await in_use(rt, bao)
    behind_forwarder(rt)
    await appaccess.create(rt, LIMITED, "ada")
    assert bao.app_roles["workstation"]["token_bound_cidrs"] == ["10.20.10.0/24"]
    assert set(bao.app_roles) == {"workstation"}  # nothing of the question stays


@pytest.mark.parametrize(
    ("case", "says"),
    [
        ("sees the forwarder", "Update OpenBao"),
        ("host does not answer", "could not make sure"),
        ("host not managed", "could not make sure"),
        ("guest of its own", "guest of its own"),
        ("a Proxmox container", "guest of its own"),
    ],
)
async def test_a_network_limit_that_could_lock_the_application_out_is_refused(rt, bao, case, says):
    await in_use(rt, bao)
    guests = {"guest of its own": "proxmox-vm", "a Proxmox container": "proxmox-lxc"}
    host = behind_forwarder(rt, guests.get(case, "podman"))
    if case == "sees the forwarder":
        bao.seen_from = FORWARDER
    if case == "host does not answer":
        host.answers = False
    if case == "host not managed":
        rt.host_runner = lambda host_id: None
    with pytest.raises(appaccess.Conflict, match=says):
        await appaccess.create(rt, LIMITED, "ada")
    assert not bao.app_roles and rt.store.get(appaccess.KIND, "workstation") is None


async def test_without_a_network_limit_nothing_is_asked(rt, bao):
    await in_use(rt, bao)
    host = behind_forwarder(rt)
    bao.seen_from = FORWARDER
    await appaccess.create(rt, appaccess.AccessRequest(name="workstation"), "ada")
    assert not host.calls
