"""#1047: taking away one application never removes the containers of another one. They
share a network where the first leads to the second; `podman network rm -f` would remove
every container in it."""

from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import Connection
from opstend.workloads.plan import podman_plan, removal_plan

CATALOG = load_builtin()
LINK = "opstend-link-web-mqtt"


class Podman:
    """Containers and who is in which network, as far as removing them goes."""

    def __init__(self, **networks: set[str]) -> None:
        self.networks = {n.replace("_", "-"): set(m) for n, m in networks.items()}
        self.containers = set().union(*self.networks.values())

    def run(self, argv: list[str]) -> None:
        if argv[1] == "rm":
            self._remove(argv[-1])
        elif argv[1:3] == ["network", "disconnect"]:
            self.networks.get(argv[-2], set()).discard(argv[-1])
        elif argv[1:3] == ["network", "rm"]:
            if "-f" in argv:
                for container in list(self.networks.get(argv[-1], ())):
                    self._remove(container)
            if not self.networks.get(argv[-1]):
                self.networks.pop(argv[-1], None)

    def _remove(self, container: str) -> None:
        self.containers.discard(container)
        for members in self.networks.values():
            members.discard(container)


def web():
    w = CATALOG["whoami"].instantiate("web", "Web", {}, {})
    w.connections = [
        Connection(to_workload="mqtt", to_service="broker", port=1883, reason="metrics"),
        Connection(to_workload="mqtt", to_service="in-9001", port=9001, reason="public entry"),
    ]
    return w


def removed(*others: str) -> Podman:
    own = web().container("web")
    podman = Podman(opstend_link_web_mqtt={own, "mqtt-broker", "mqtt-in-9001", *others})
    for command in removal_plan(web()):
        if command.argv[0] == "podman":
            podman.run(command.argv)
    return podman


def test_removing_an_application_leaves_the_ones_it_led_to_running():
    podman = removed()
    assert {"mqtt-broker", "mqtt-in-9001"} <= podman.containers
    assert LINK not in podman.networks, "and the empty network goes"


def test_a_network_that_holds_something_unknown_stays():
    podman = removed("someone")
    assert "someone" in podman.containers and podman.networks[LINK] == {"someone"}


def test_nothing_in_a_deployment_forces_a_shared_network_away():
    for command in podman_plan(web(), "10.0.0.5", []):
        undo = command.undo or []
        assert not (undo[1:3] == ["network", "rm"] and undo[-1] == LINK and "-f" in undo)
