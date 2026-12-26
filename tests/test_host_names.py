"""A host that runs an OpsTend node is known by the node's name: people named the node
when they joined it, while the machine's own name is often the provider's label. The
machine name stays visible as a detail."""

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace

from fastapi.testclient import TestClient

from opstend import actions, directory_hosts, settings_index
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.host_names import display_name
from opstend.core.models import Host, Node, NodeState, Platform
from opstend.core.store import Store
from opstend.entry.endpoint import Endpoint, Resolved, resolve
from opstend.runtime import Runtime
from opstend.state import Fleet

MACHINE = "vmd000000"


def joined(store: Store, node_name: str = "ext") -> None:
    host = Host(id="linux:ext", name=MACHINE, platform=Platform.LINUX, address="192.0.2.40")
    node = Node(
        id="node-ext",
        name=node_name,
        address="192.0.2.40",
        state=NodeState.HEALTHY,
        host_id=host.id,
    )
    store.put("host", host.id, host.model_dump(mode="json"))
    store.put("node", node.id, node.model_dump(mode="json"))


@contextmanager
def demo() -> Iterator[TestClient]:
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        c.get("/api/session", headers={"accept-language": "en"})
        joined(rt.store)
        yield c


def test_a_nodes_host_is_named_after_the_node():
    store = Store()
    joined(store)
    other = Host(id="linux:nas", name="nas", platform=Platform.LINUX, address="192.0.2.41")
    store.put("host", other.id, other.model_dump(mode="json"))
    names = {h.id: h.name for h in Fleet(store).hosts()}
    assert names == {"linux:ext": "ext", "linux:nas": "nas"}, "a host without a node keeps its name"
    assert display_name(store, Host.model_validate(store.get("host", "linux:ext"))) == "ext"
    # Renamed later: the host's label follows the node.
    joined(store, "outside")
    assert {h.id: h.name for h in Fleet(store).hosts()}["linux:ext"] == "outside"


def test_the_machine_name_stays_visible_as_detail():
    store = Store()
    joined(store)
    hosts = {h.id: h for h in Fleet(store).hosts()}
    assert hosts["linux:ext"].hostname == MACHINE
    # Found by either name.
    found = Fleet(store).find(MACHINE)
    assert [(kind, oid) for kind, oid, _ in found] == [("host", "linux:ext")]
    with demo() as c:
        shown = c.get("/api/hosts/linux:ext").json()["host"]
        assert shown["name"] == "ext" and shown["hostname"] == MACHINE
        listed = next(h for h in c.get("/api/hosts").json() if h["id"] == "linux:ext")
        assert listed["name"] == "ext"
        assert c.get(f"/api/hosts/{MACHINE}").json()["host"]["id"] == "linux:ext"


def test_entry_host_list_uses_node_names():
    with demo() as c:
        offered = {h["id"]: h["name"] for h in c.get("/api/public-entry").json()["hosts"]}
        assert offered["linux:ext"] == "ext"
        assert MACHINE not in offered.values()


def test_a_publication_and_a_job_title_name_the_host_as_opstend_does():
    store = Store()
    joined(store)
    found = resolve(store, Endpoint(kind="host", host="linux:ext", port=8000))
    assert isinstance(found, Resolved) and found.name == "ext, port 8000"
    assert actions._name(store, "host", "linux:ext") == "ext"
    assert directory_hosts._name(SimpleNamespace(store=store), "linux:ext") == "ext"


def test_the_choice_of_what_to_publish_names_the_host_as_opstend_does():
    with demo() as c:
        targets = c.get("/api/publications/targets").json()
        by = {h["id"]: h["name"] for h in targets["hosts"]}
        assert by["linux:ext"] == "ext"


def test_the_settings_of_a_host_name_it_as_opstend_does():
    store = Store()
    joined(store)
    rt = SimpleNamespace(store=store, machines={"linux:ext": object()})
    names = [s.name for s in settings_index.GROUPS["hosts"].settings(rt, "linux:ext", {})]
    assert names and all(n.startswith("ext: ") for n in names), names
