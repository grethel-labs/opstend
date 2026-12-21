"""`apply` after a move and a relocation, both ways: wherever the application starts
anew, the value is passed on again after its checks."""

import json

from opstend.adapters.runner import Result
from opstend.workloads import move, relocate
from opstend.workloads.catalog import Adapter
from test_move import Host
from test_relocate import Pulls, _nothing, target_for

PW = "a-password-long-enough"

ADAPTER = {
    "id": "mqtt",
    "name": "MQTT",
    "version": "1.0.0",
    "description": "A broker.",
    "services": [{"name": "broker", "image": "docker.io/library/eclipse-mosquitto:2",
                  "ports": [{"container": 1883, "exposure": "lan"}],
                  "volumes": [{"name": "data", "path": "/mosquitto/data"}]}],
    "actions": [{"id": "set-password", "label": "Set the password", "service": "broker",
                 "command": ["set-password"],
                 "input": {"type": "object", "properties": {"value": {"type": "string"}}}}],
    "settings": [{"name": "password", "label": "Password", "type": "secret", "env": "PW",
                  "apply": {"action": "set-password"}}],
}  # fmt: skip


class Vault:
    def reveal(self, sid):
        return {"pw": PW}[sid]


class Applying(Host):
    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        if '--entrypoint=["set-password"]' in argv:
            self.log.append(f"{self.name}: apply {json.loads(input_data)['value'] == PW}")
            return Result(argv, 0, json.dumps({"format": 1, "data": {}}), "")
        return await super().run(argv, check=check, input_data=input_data, timeout=timeout)


def app():
    w = Adapter.model_validate(ADAPTER).instantiate("mqtt", "MQTT", {}, {"password": "pw"})
    w.host_id, w.state = "linux:a", "running"
    return w


def sides(log):
    old = move.Side("linux:a", "node-a", "10.0.0.1", Applying(log, "a"))
    new = move.Side("linux:b", "node-b", "10.0.0.2", Applying(log, "b"))
    return old, new


async def test_after_a_move_the_value_is_passed_on_where_it_runs_now():
    log: list[str] = []
    w = app()
    source, target = sides(log)
    moved = w.model_copy(update={"host_id": "linux:b"})
    await move.move(w, moved, source, target, [], {}, Vault(), Pulls(log), settle=0)
    assert "b: apply True" in log and "a: apply True" not in log
    assert log.index("b: apply True") > max(
        i for i, x in enumerate(log) if x.startswith("b: podman start")
    )


async def test_a_relocation_and_its_way_back_pass_the_value_on_each_time():
    log: list[str] = []
    w = app()
    old, new = sides(log)
    target = target_for(w, new)
    record = await relocate.relocate(w, old, target, Vault(), Pulls(log), settle=0)
    assert "b: apply True" in log
    log.clear()
    await relocate.go_back(
        record, target.workload, old, target, Vault(), Pulls(log), sleep=lambda _s: _nothing()
    )
    assert "a: apply True" in log
    assert log.index("a: apply True") > max(
        i for i, x in enumerate(log) if x.startswith("a: podman start")
    )
