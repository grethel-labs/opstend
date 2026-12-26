"""A sandbox runs beside the application it is a copy of, on the same host: it publishes
on another port instead of asking for the one the application has (#801)."""

from opstend.core.models import Host
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import WorkloadState, promote, sandbox_from
from opstend.workloads.plan import MOVED_PORTS, host_ports_on, port_clashes, published

HOST = Host(id="linux:solo", name="solo", platform="linux", address="192.0.2.10")


def app(state: WorkloadState = WorkloadState.RUNNING):
    w = load_builtin()["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})
    w.host_id, w.state = HOST.id, state
    return w


def copy_of(w):
    sbx = sandbox_from(w)
    sbx.host_id, sbx.state = HOST.id, WorkloadState.DEPLOYING
    return sbx


def placed(w, others):
    return w.model_copy(update={"host_ports": host_ports_on(w, HOST, others)})


def test_the_sandbox_of_a_running_or_stopped_application_gets_a_port_of_its_own():
    for state in (WorkloadState.RUNNING, WorkloadState.STOPPED):
        original = app(state)
        sbx = placed(copy_of(original), [original])
        assert [p for p, _ in published(sbx)] == [MOVED_PORTS[0]]
        assert not port_clashes(sbx, HOST, [original])


def test_the_port_given_once_stays():
    original = app()
    sbx = copy_of(original)
    sbx.host_ports = {"3001/tcp": MOVED_PORTS[7]}
    assert host_ports_on(sbx, HOST, [original]) == {"3001/tcp": MOVED_PORTS[7]}


def test_the_sandbox_leaves_the_port_to_an_application_that_is_to_be_installed_again():
    original = app(WorkloadState.REMOVED)
    assert placed(copy_of(original), [original]).host_port(3001) == MOVED_PORTS[0]


def test_alone_on_its_host_the_sandbox_keeps_the_port():
    original = app()
    original.host_id = "linux:other"
    assert host_ports_on(copy_of(original), HOST, [original]) == {}


def test_a_sandbox_with_an_address_of_its_own_keeps_a_port_only_the_host_has_taken():
    original = app()
    original.host_id = "linux:other"
    sbx = copy_of(original)
    sbx.services[0].ports[0].container = 8443
    assert host_ports_on(sbx, HOST, []) == {"8443/tcp": MOVED_PORTS[0]}
    sbx.address = "192.0.2.77"
    assert host_ports_on(sbx, HOST, []) == {}


def test_the_application_and_every_other_one_are_placed_as_before():
    original = app()
    other = app()
    other.id = "kuma-two"
    assert host_ports_on(original, HOST, [copy_of(original)]) == {}
    assert host_ports_on(other, HOST, [original]) == {}


def test_the_sandbox_port_never_becomes_the_application_port():
    sbx = placed(copy_of(app()), [app()])
    assert sbx.host_ports
    assert promote(sbx).host_ports == {}
    sbx.production_network = None  # a sandbox installed as one, not copied
    assert promote(sbx).host_ports == {}
