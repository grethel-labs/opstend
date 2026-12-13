"""Part 7 of the Directory design: an incident while it does not answer, and what Zorec and
the overview read about it."""

from datetime import UTC, datetime, timedelta

from opstend import directory
from opstend.ai_tools import catalog
from opstend.config import Config
from opstend.runtime import Runtime

BOUND = ["ipa01.fleet.test", "10.20.30.10", "ab" * 32]


async def runtime(tmp_path, mode="directory"):
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    await rt.write(
        {"op": "put", "kind": directory.KIND, "id": directory.SETTINGS, "data": {"mode": mode}}
    )
    return rt


async def test_an_incident_once_the_directory_missed_three_observations(tmp_path):
    rt = await runtime(tmp_path)
    await directory._observed(rt, "unavailable", BOUND, {})
    start = datetime.fromisoformat(
        rt.store.get(directory.KIND, directory.OBSERVATION)["unavailable_since"]
    )
    # Later observations keep the moment it stopped answering.
    await directory._observed(rt, "unavailable", BOUND, {})
    seen = rt.store.get(directory.KIND, directory.OBSERVATION)
    assert datetime.fromisoformat(seen["unavailable_since"]) == start
    assert directory.incident(rt, start + directory.DOWN_AFTER - timedelta(seconds=1)) is None
    found = directory.incident(rt, start + directory.DOWN_AFTER)
    assert found is not None
    assert found.id == "directory-unreachable" and found.target == "system/directory"
    assert "ipa01.fleet.test" in found.detail and "10.20.30.10" in found.detail
    assert directory.overview(rt)["unavailable_since"] == seen["unavailable_since"]
    # It ends by itself once the Directory answers.
    await directory._observed(rt, "connected", BOUND, {})
    assert directory.incident(rt, start + timedelta(days=1)) is None
    assert directory.overview(rt)["unavailable_since"] is None
    await rt.stop()


async def test_another_directory_starts_its_own_clock(tmp_path):
    rt = await runtime(tmp_path)
    await directory._observed(rt, "unavailable", BOUND, {})
    old = rt.store.get(directory.KIND, directory.OBSERVATION)["unavailable_since"]
    await directory._observed(rt, "unavailable", ["ipa02.fleet.test", *BOUND[1:]], {})
    assert rt.store.get(directory.KIND, directory.OBSERVATION)["unavailable_since"] != old
    await rt.stop()


async def test_no_incident_without_a_selected_directory(tmp_path):
    rt = await runtime(tmp_path, mode="disabled")
    await directory._observed(rt, "unavailable", BOUND, {})
    later = datetime.now(UTC) + timedelta(days=1)
    assert directory.incident(rt, later) is None
    await rt.stop()


async def test_the_overview_names_what_opstend_keeps(tmp_path):
    rt = await runtime(tmp_path)
    for doc, data in (
        ("records", {"records": {"grafana": {}, "cn-0001": {}}, "taken": ["mail"]}),
        ("resolvers", {"nodes": {"cn-0001": {}}}),
        ("hosts", {"hosts": {"cn-0002": {}}}),
    ):
        await rt.write({"op": "put", "kind": directory.KIND, "id": doc, "data": data})
    seen = directory.overview(rt)
    assert seen["names"] == ["cn-0001", "grafana"] and seen["taken"] == ["mail"]
    assert seen["resolving_nodes"] == ["cn-0001"] and seen["enrolled_hosts"] == ["cn-0002"]
    await rt.stop()


def test_zorec_reads_the_directory():
    tool = next(t for t in catalog.TOOLS if t.name == "directory_overview")
    assert tool.path == "/api/directory"
