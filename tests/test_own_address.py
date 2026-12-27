"""A node brings the address line of its configuration file along when its address was
followed, and leaves alone what a person wrote there (#923)."""

import json
import os
from types import SimpleNamespace

import pytest

from opstend.cluster import addresses, own_address

OLD, NEW = "192.168.122.50", "192.168.122.60"
CONF = """# written by the installer
node:
  id: node-mqtt   # keep
  address: {}   # where the others reach it
  labels: {{}}
directory:
  address: 10.9.9.9
"""


def write(path, address):
    path.write_text(CONF.format(address))
    path.chmod(0o640)
    return path


def run(path, address=NEW, expected=OLD):
    return own_address.handle(own_address.Request(address=address, expected=expected), path)


def test_only_the_address_line_of_the_node_changes(tmp_path):
    path = write(tmp_path / "opstend.yaml", OLD)
    assert run(path) == {"state": "written", "file": NEW}
    assert path.read_text() == CONF.format(NEW)
    assert path.stat().st_mode & 0o777 == 0o640 and os.listdir(tmp_path) == ["opstend.yaml"]


def test_a_file_that_says_it_already_is_not_written(tmp_path):
    path = write(tmp_path / "opstend.yaml", NEW)
    before = path.stat().st_mtime_ns
    assert run(path) == {"state": "same", "file": NEW}
    assert path.stat().st_mtime_ns == before


@pytest.mark.parametrize(("written", "state"), [("10.1.2.3", "by_hand"), ("mqtt.lan", "name")])
def test_what_a_person_wrote_stays(tmp_path, written, state):
    path = write(tmp_path / "opstend.yaml", written)
    assert run(path) == {"state": state, "file": written}
    assert path.read_text() == CONF.format(written)


def test_only_an_address_is_ever_written():
    for bad in ("1.2.3.4\n  labels: {x: y}", "mqtt.lan", "127.0.0.1", ""):
        with pytest.raises(ValueError):
            own_address.Request(address=bad, expected=OLD)


def node(tmp_path, answer, *, confirmed=NEW):
    metas = {}
    if confirmed:
        metas[addresses.META] = json.dumps({"opr-mqtt": confirmed})
        metas["address_moves"] = json.dumps({"opr-mqtt": [["t", OLD, confirmed]]})
    asked = []

    class Runner:
        async def run(self, argv, *, input_data, timeout):
            asked.append(json.loads(input_data))
            if isinstance(answer, Exception):
                raise answer
            return SimpleNamespace(stdout=json.dumps(answer))

    rt = SimpleNamespace(
        store=SimpleNamespace(meta=metas.get),
        config=SimpleNamespace(node=SimpleNamespace(id="opr-mqtt", address=OLD), data_dir=tmp_path),
        runner_for=lambda node_id: Runner(),
        own_address_note={},
        integrations=SimpleNamespace(
            linux={"linux:mqtt": SimpleNamespace(address=OLD)}, local={"linux:mqtt"}
        ),
    )
    return rt, asked


async def test_a_followed_node_brings_its_file_along_and_remembers_what_it_wrote(tmp_path):
    rt, asked = node(tmp_path, {"state": "written", "file": NEW})
    await own_address.keep(rt)
    assert asked == [{"address": NEW, "expected": OLD}] and rt.own_address_note == {}
    await own_address.keep(rt)
    assert asked[-1] == {"address": NEW, "expected": NEW}


async def test_a_followed_node_reports_its_machine_at_the_new_address(tmp_path):
    rt, _ = node(tmp_path, {"state": "written", "file": NEW})
    await own_address.keep(rt)
    assert rt.integrations.linux["linux:mqtt"].address == NEW


async def test_a_node_nobody_followed_leaves_its_file_alone(tmp_path):
    rt, asked = node(tmp_path, {}, confirmed="")
    await own_address.keep(rt)
    assert asked == []


@pytest.mark.parametrize(
    ("answer", "note"),
    [
        ({"state": "by_hand", "file": "10.1.2.3"}, {"by_hand": "10.1.2.3"}),
        (RuntimeError("read-only file system"), {"failed": "yes"}),
    ],
)
async def test_what_could_not_be_brought_along_is_said(tmp_path, answer, note):
    rt, _ = node(tmp_path, answer)
    await own_address.keep(rt)
    assert rt.own_address_note == note


def test_a_configuration_that_is_a_link_is_not_written_through(tmp_path):
    target = write(tmp_path / "elsewhere", OLD)
    link = tmp_path / "opstend.yaml"
    link.symlink_to(target)
    with pytest.raises(RuntimeError, match="link"):
        run(link)
    assert target.read_text() == CONF.format(OLD)


def test_the_address_of_the_node_block_itself_is_meant(tmp_path):
    path = tmp_path / "opstend.yaml"
    path.write_text(
        "node:\n\n  # where\n  labels:\n    address: x\n  address: 192.168.122.50\n"
        "listen:\n  address: 0.0.0.0\n",
        encoding="utf-8",
    )
    own_address.handle(own_address.Request(address=NEW, expected=OLD), path)
    assert path.read_text().splitlines()[4:] == [
        "    address: x", f"  address: {NEW}", "listen:", "  address: 0.0.0.0",
    ]  # fmt: skip


async def test_a_node_that_was_forgotten_forgets_what_it_wrote(tmp_path):
    rt, asked = node(tmp_path, {"state": "written", "file": NEW})
    await own_address.keep(rt)
    rt.store.meta = {}.get  # restored, or removed and joined again
    await own_address.keep(rt)
    assert not (tmp_path / own_address.WRITTEN).exists() and len(asked) == 1


async def test_rules_that_failed_at_boot_are_told_also_by_a_node_nobody_followed(
    tmp_path, monkeypatch
):
    rt, _ = node(tmp_path, {}, confirmed="")
    marker = tmp_path / "rules-failed"
    marker.write_text("nft", encoding="utf-8")
    monkeypatch.setattr(own_address.bootgate, "RULES_FAILED", marker)
    await own_address.keep(rt)
    assert rt.own_address_note == {"boot_rules": "failed"}
    marker.unlink()
    await own_address.keep(rt)
    assert rt.own_address_note == {}
