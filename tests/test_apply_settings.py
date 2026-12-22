"""Settings passed on through an action of the adapter (`apply`): the value only on stdin,
the answer read like a panel's, nothing of a secret in what is kept."""

import asyncio
import json

import pytest
import yaml

from opstend.adapters.runner import Result
from opstend.workloads import apply_settings
from opstend.workloads.catalog import Adapter

ADAPTER = """
id: docs
name: Docs
version: "1.0.0"
description: Keeps documents.
services:
  - name: web
    image: docker.io/library/nginx:1.29
    ports: [{container: 80, exposure: lan}]
network: {egress: none}
tests:
  - {name: Answers, service: web, port: 80}
actions:
  - id: set-admin-password
    label: Set the password of the first account
    service: web
    command: [python3, manage.py, shell, -c, "import json,sys; v=json.load(sys.stdin)['value']"]
    input: {type: object, properties: {value: {type: string}}, required: [value]}
  - id: set-language
    label: Set the language
    service: web
    command: [set-language]
    input: {type: object, properties: {value: {type: string}}}
settings:
  - {name: language, label: Language, type: select, options: [de, en], default: en,
     env: LANG, apply: {action: set-language}}
  - {name: title, label: Title, env: TITLE}
  - {name: admin_password, label: Admin password, type: secret, env: ADMIN_PASSWORD,
     apply: {action: set-admin-password}}
"""

SECRET = "correct-horse-battery"
OK = json.dumps({"format": 1, "data": {}})


class Vault:
    def reveal(self, sid):
        return {"sec-admin": SECRET}[sid]


class Host:
    def __init__(self, answers=None):
        self.calls = []
        self.answers = list(answers or [])

    async def run(self, argv, **kw):
        self.calls.append((argv, kw))
        if argv[:2] == ["podman", "run"] and self.answers:
            code, out = self.answers.pop(0)
            return Result(argv, code, out, "")
        return Result(argv, 0, OK if argv[:2] == ["podman", "run"] else "", "")

    def runs(self):
        return [(a, kw) for a, kw in self.calls if a[:2] == ["podman", "run"]]


def app(values=None):
    adapter = Adapter.model_validate(yaml.safe_load(ADAPTER))
    w = adapter.instantiate(
        "d1", "Docs", values or {"language": "de"}, {"admin_password": "sec-admin"}
    )
    w.host_id = "linux:a"
    return w


def run(coro):
    return asyncio.run(coro)


def test_each_value_goes_on_stdin_only():
    host = Host()
    done = run(apply_settings.apply_all(app(), host, Vault()))
    assert done == ["language", "admin_password"]
    (_lang, lang_kw), (pw, pw_kw) = host.runs()
    assert json.loads(lang_kw["input_data"]) == {"value": "de"}
    assert json.loads(pw_kw["input_data"]) == {"value": SECRET}
    assert "--interactive" in pw
    for argv, _ in host.calls:
        assert SECRET not in " ".join(argv)
    # The one-off container is removed afterwards.
    assert any(a[:3] == ["podman", "rm", "-f"] or "rm" in a for a, _ in host.calls[1:])


def test_only_the_named_settings():
    host = Host()
    assert run(apply_settings.apply_all(app(), host, Vault(), names=["language"])) == ["language"]
    assert len(host.runs()) == 1


def test_a_setting_without_a_value_is_not_passed_on():
    w = app()
    w.settings.pop("language")
    w.secrets.clear()
    host = Host()
    assert run(apply_settings.apply_all(w, host, Vault())) == []
    assert host.runs() == []


def test_an_adapter_without_apply_runs_nothing():
    w = app()
    w.definition["settings"] = [
        {k: v for k, v in s.items() if k != "apply"} for s in w.definition["settings"]
    ]
    host = Host()
    assert run(apply_settings.apply_all(w, host, Vault())) == []
    assert host.calls == []


@pytest.mark.parametrize(
    "answer",
    [
        (1, json.dumps({"format": 1, "error": f"password {SECRET} too weak"})),
        (2, f"Traceback: {SECRET}"),
        (0, "not an envelope"),
    ],
)
def test_a_failing_action_says_so_without_the_secret(answer):
    host = Host([(0, OK), answer])
    with pytest.raises(apply_settings.ApplyFailed) as caught:
        run(apply_settings.apply_all(app(), host, Vault()))
    assert "Admin password" in str(caught.value)
    assert SECRET not in str(caught.value)
