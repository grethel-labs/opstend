"""One run of the password manager's client, and what OpsTend takes from it."""

# ruff: noqa: F811 - the fixtures imported from other tests are used as arguments

import asyncio
import base64
import json
import logging
import traceback
from types import SimpleNamespace

import pytest

from opstend.adapters.runner import Result, Runner
from opstend.subscriptions.vault import client
from opstend.subscriptions.vault.client import Credentials, RunFailed
from opstend.workloads.update_ops import UpdateOps
from test_openbao import rt  # noqa: F401 - the fixture
from vaultfake import (
    CLIENT_ID,
    CLIENT_SECRET,
    PASSWORD,
    SECRETS,
    contents,
    item,
    sealed,
    with_vaultwarden,
)

CREDS = Credentials(CLIENT_ID, CLIENT_SECRET, PASSWORD)


def everything(exc: BaseException) -> str:
    """What a log with a traceback would show, causes and context included."""
    said, seen = [], [exc]
    while seen:
        found = seen.pop()
        said += [repr(found), str(found), repr(getattr(found, "__dict__", {}))]
        said += [repr(getattr(found, "doc", "")), *traceback.format_exception(found)]
        seen += [e for e in (found.__cause__, found.__context__) if e is not None]
    return " ".join(said)


async def test_the_credentials_go_in_on_stdin_and_nowhere_else(rt):
    run = with_vaultwarden(rt)
    got = await client.read(rt, "vaultwarden", "OpsTend", CREDS)
    (call,) = run.calls
    key = call["stdin"].pop("key")
    assert len(base64.b64decode(key, validate=True)) == 32
    assert call["stdin"] == {"format": 1, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                             "password": PASSWORD, "organisation": "OpsTend"}  # fmt: skip
    assert call["env"] == {} and call["service"] == client.SERVICE
    assert not any(s in " ".join(call["command"]) for s in SECRETS)
    assert [i.id for i in got.items] == ["i1"]


async def test_each_run_has_a_key_of_its_own(rt):
    run = with_vaultwarden(rt)
    await client.read(rt, "vaultwarden", "OpsTend", CREDS)
    await client.read(rt, "vaultwarden", "OpsTend", CREDS)
    first, second = (call["stdin"]["key"] for call in run.calls)
    assert first != second


@pytest.mark.parametrize(
    "printed",
    [json.dumps({"format": 1, "data": contents(item(1))}),
     sealed(base64.b64encode(bytes(32)).decode(), contents(item(1))),
     '{"format": 1, "sealed": "bWFkZS11cA=="}', '{"format": 1, "sealed": "made-up-value!"}',
     '{"format": 1, "sealed": 7}'],
    ids=["in the clear", "another key", "too short", "not base64", "not a text"],
)  # fmt: skip
async def test_only_an_answer_sealed_with_this_runs_key_counts(rt, printed):
    run = with_vaultwarden(rt)
    run.printed = printed
    with pytest.raises(RunFailed) as caught:
        await client.read(rt, "vaultwarden", "OpsTend", CREDS)
    assert caught.value.code == "unreachable"
    assert "made-up-value" not in everything(caught.value)


async def test_neither_credentials_nor_contents_show_their_values(rt):
    with_vaultwarden(rt)
    got = await client.read(rt, "vaultwarden", "OpsTend", CREDS)
    said = f"{CREDS!r} {CREDS} {got!r} {got} {got.items[0]!r}"
    assert not any(s in said for s in SECRETS)


@pytest.mark.parametrize(
    ("error", "code"),
    [("sign_in_failed", "sign_in_failed"), ("wrong_password", "wrong_password"),
     ("rate_limited", "rate_limited"), ("unreachable", "unreachable"),
     ("something made-up-value free", "unreachable")],
)  # fmt: skip
async def test_a_failure_is_one_of_the_known_codes(rt, error, code):
    run = with_vaultwarden(rt)
    run.error = error
    with pytest.raises(RunFailed) as caught:
        await client.read(rt, "vaultwarden", "OpsTend", CREDS)
    assert caught.value.code == code
    assert not any(s in everything(caught.value) for s in SECRETS)


@pytest.mark.parametrize(
    "printed",
    ['{"format": 1, "data": {"items": [{"password": "made-up-value"',
     "made-up-value", '{"format": 1, "data": {"items": "made-up-value"}}',
     '{"format": 2, "data": {}}', '["made-up-value"]'],
)  # fmt: skip
async def test_an_answer_that_is_not_as_agreed_leaves_no_trace_of_itself(rt, printed):
    run = with_vaultwarden(rt)
    run.printed = printed
    with pytest.raises(RunFailed) as caught:
        await client.read(rt, "vaultwarden", "OpsTend", CREDS)
    assert caught.value.code == "unreachable"
    assert "made-up-value" not in everything(caught.value)


@pytest.mark.parametrize(
    "raised",
    [TimeoutError("made-up-value"), RuntimeError("made-up-value"),
     ConnectionError("made-up-value"), PermissionError("made-up-value")],
)  # fmt: skip
async def test_what_the_run_raises_is_not_passed_on(rt, raised):
    run = with_vaultwarden(rt)
    run.raises = raised
    with pytest.raises(RunFailed) as caught:
        await client.read(rt, "vaultwarden", "OpsTend", CREDS)
    assert "made-up-value" not in everything(caught.value)


async def test_a_cancelled_run_stays_cancelled(rt):
    run = with_vaultwarden(rt)
    run.raises = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await client.read(rt, "vaultwarden", "OpsTend", CREDS)


def test_the_application_that_fills_the_slot_is_found(rt):
    assert client.provider(rt) is None
    with_vaultwarden(rt)
    assert client.provider(rt) == "vaultwarden"
    doc = rt.store.get("workload", "vaultwarden")
    rt.store.put("workload", "vaultwarden", {**doc, "state": "stopped"})
    assert client.provider(rt) is None


async def test_over_the_real_exchange_nothing_is_argued_logged_or_stored(rt, caplog):
    """`update_ops.exchange` itself, with only the node's runner simulated."""
    with_vaultwarden(rt)
    doc = rt.store.get("workload", "vaultwarden")
    service = {"name": client.SERVICE, "image": "example.org/vault-client:1"}
    rt.store.put("workload", "vaultwarden", {**doc, "services": [service]})
    seen: list[tuple[list[str], bytes | None]] = []

    class Node(Runner):
        async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
            seen.append((argv, input_data))
            if not input_data:
                return Result(argv, 0, "", "")
            return Result(argv, 0, sealed(json.loads(input_data)["key"], contents(item(1))), "")

    ops = UpdateOps(
        store=rt.store, write=rt.write, vault=rt.vault, pull=None,
        side=lambda _host: (SimpleNamespace(runner=Node()), None), restore_checks=lambda _w: [],
    )  # fmt: skip
    rt.backend = SimpleNamespace(backup_ops=lambda: ops)
    before = len(rt.audit.entries())
    caplog.set_level(logging.DEBUG)

    got = await client.read(rt, "vaultwarden", "OpsTend", CREDS)

    assert [i.id for i in got.items] == ["i1"]
    argvs = " ".join(a for argv, _ in seen for a in argv)
    stored = json.dumps([rt.store.list(k) for k in ("workload", "job", "incident")], default=str)
    for text in (argvs, caplog.text, stored):
        assert not any(s in text for s in SECRETS)
    assert [i for _, i in seen if i] and CLIENT_SECRET.encode() in seen[0][1]
    assert len(rt.audit.entries()) == before


def on_proxmox(rt, node):
    """The password manager as an application on Proxmox LXC, its server answering as `node`."""
    with_vaultwarden(rt)
    doc = rt.store.get("workload", "vaultwarden")
    service = {"name": client.SERVICE, "image": "example.org/vault-client:1"}
    on_lxc = {**doc, "services": [service], "runtime": "proxmox-lxc"}
    rt.store.put("workload", "vaultwarden", on_lxc)
    ops = UpdateOps(
        store=rt.store, write=rt.write, vault=rt.vault, pull=None,
        side=lambda _host: (SimpleNamespace(runner=node), None), restore_checks=lambda _w: [],
    )  # fmt: skip
    rt.backend = SimpleNamespace(backup_ops=lambda: ops)


async def test_a_password_manager_where_nothing_can_be_run_is_said_as_that(rt):
    """The real `exchange` against a Proxmox server whose helper is of an OpsTend that cannot
    run a command for a panel (#525). That is not "unreachable", which would send a person
    looking for a fault in Vaultwarden or the network."""

    class OldHelper(Runner):
        async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
            return Result(argv, 2, "", "invalid request: env, mode")

    on_proxmox(rt, OldHelper())
    with pytest.raises(RunFailed) as caught:
        await client.read(rt, "vaultwarden", "OpsTend", CREDS)
    assert caught.value.code == "unsupported"
    assert not any(s in everything(caught.value) for s in SECRETS)


async def test_a_password_manager_in_a_proxmox_container_is_read(rt):
    """The secrets reach the server's helper as input only, never in its command line."""
    seen: list[list[str]] = []

    class Helper(Runner):
        async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
            seen.append(argv)
            sent = base64.b64decode(json.loads(input_data)["stdin"])
            out = sealed(json.loads(sent)["key"], contents(item(1)))
            return Result(argv, 0, json.dumps({"code": 0, "stdout": out, "stderr": ""}), "")

    on_proxmox(rt, Helper())

    got = await client.read(rt, "vaultwarden", "OpsTend", CREDS)

    assert [i.id for i in got.items] == ["i1"]
    assert not any(s in " ".join(a for argv in seen for a in argv) for s in SECRETS)
