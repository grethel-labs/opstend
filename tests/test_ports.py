"""Ports another program already holds on a host: found before a deployment is offered."""

import json

import httpx
import pytest

from opstend import i18n
from opstend.core.models import Host, Platform, Resources, Usage
from opstend.workloads import manager
from opstend.workloads.catalog import load_builtin
from opstend.workloads.plan import host_ports_on, port_conflicts
from opstend.workloads.ports import Listener, parse_listeners, read_listeners
from wired import followed

CATALOG = load_builtin()

# `ss -Htulnp` on a small Ubuntu 24.04 server: sshd on every address, the stub resolver
# on its own, a program that listens on IPv4 and IPv6 at once, and UDP.
SS = """\
udp   UNCONN 0      0       127.0.0.54:53         0.0.0.0:*    users:(("systemd-resolve",pid=612,fd=16))
udp   UNCONN 0      0    127.0.0.53%lo:53         0.0.0.0:*    users:(("systemd-resolve",pid=612,fd=14))
udp   UNCONN 0      0          0.0.0.0:5353       0.0.0.0:*    users:(("avahi-daemon",pid=700,fd=12))
tcp   LISTEN 0      4096     127.0.0.54:53         0.0.0.0:*    users:(("systemd-resolve",pid=612,fd=17))
tcp   LISTEN 0      128        0.0.0.0:22          0.0.0.0:*    users:(("sshd",pid=801,fd=3))
tcp   LISTEN 0      511              *:3000              *:*    users:(("node",pid=920,fd=19))
tcp   LISTEN 0      128           [::]:22             [::]:*    users:(("sshd",pid=801,fd=4))
tcp   LISTEN 0      4096    10.0.0.5:8081         0.0.0.0:*
"""


def host(**kw):
    return Host(
        id="linux:solo",
        name="solo",
        platform=Platform.LINUX,
        address="10.0.0.5",
        capacity=Resources(cpu_cores=4, memory_mb=8192),
        usage=Usage(memory_mb=1000),
        tags=["arch=amd64"],
        **kw,
    )


def gitea(address=None):
    w = CATALOG["gitea"].instantiate("git", "Gitea", {}, {})
    w.address = address
    return w


def test_listening_sockets_are_read_with_their_program():
    found = parse_listeners(SS)
    assert Listener("0.0.0.0", 22, "tcp", "sshd") in found
    assert Listener("::", 22, "tcp", "sshd") in found
    assert Listener("0.0.0.0", 3000, "tcp", "node") in found, "* is every IPv4 address"
    assert Listener("127.0.0.53", 53, "udp", "systemd-resolve") in found, "no interface suffix"
    assert Listener("10.0.0.5", 8081, "tcp", "") in found, "the program may not be readable"
    assert len(found) == 8
    assert parse_listeners("garbage\n\n tcp LISTEN x") == []


class Said:
    def __init__(self, code=0, out=SS):
        self.code, self.out, self.calls = code, out, []

    async def run(self, argv, **kw):
        from opstend.adapters.runner import Result

        self.calls.append(list(argv))
        return Result(argv, self.code, self.out, "boom" if self.code else "")


async def test_a_host_is_asked_with_the_one_command_the_agent_allows():
    from opstend.agent_rules import check

    runner = Said()
    assert await read_listeners(runner) == parse_listeners(SS)
    assert runner.calls == [["ss", "-Htulnp"]]
    check("ss", ["-Htulnp"])  # the agent refuses anything else


async def test_a_host_that_cannot_be_asked_is_not_known_to_be_free():
    assert await read_listeners(Said(code=1)) is None

    class Gone:
        async def run(self, argv, **kw):
            raise ConnectionError("no route")

    assert await read_listeners(Gone()) is None

    class Unreachable:  # another node, over the network
        async def run(self, argv, **kw):
            raise httpx.ConnectError("refused")

    assert await read_listeners(Unreachable()) is None


def reasons(w, listening, **kw):
    ranked = [*manager.candidates(w, [host(**kw)], [], {}, None, [], listening)]
    return ranked[0]


def held(address="0.0.0.0", port=22, protocol="tcp", program="sshd"):
    return {"linux:solo": [Listener(address, port, protocol, program)]}


def test_an_application_with_a_fixed_address_still_cannot_use_a_port_every_address_holds():
    """gitea wants 22 for ssh; the host's sshd listens on 0.0.0.0:22."""
    c = reasons(gitea("10.0.0.40/24"), held())
    assert not c.fits and c.reasons == ["port 22 is used by sshd"]


def test_an_application_on_the_hosts_address_cannot_use_a_port_a_program_holds_there():
    assert not reasons(gitea(), held("10.0.0.5", 3000)).fits
    assert not reasons(gitea(), held("10.0.0.5", 3000, program="")).fits


def test_a_port_every_host_uses_is_published_on_a_free_one_instead():
    """#1143: gitea's SSH port cannot be 22 on the host's own address; nobody has to
    give it an address of its own for that."""
    from opstend.workloads.plan import MOVED_PORTS

    listening = held("0.0.0.0", 22) | {}
    listening["linux:solo"] += held("0.0.0.0", MOVED_PORTS[0])["linux:solo"]
    shown = preview(gitea(), listening)
    assert shown["problems"] == [] and shown["host"] == "linux:solo"
    assert shown["workload"]["host_ports"] == {"22/tcp": MOVED_PORTS[1]}


def test_an_application_with_an_address_of_its_own_keeps_22():
    shown = preview(gitea("10.0.0.40/24"), {})
    assert shown["problems"] == [] and shown["workload"]["host_ports"] == {}


@pytest.mark.parametrize(
    "listener",
    [
        ("10.0.0.99", 22, "tcp"),  # another address of the host
        ("127.0.0.1", 22, "tcp"),  # only this machine
        ("::", 22, "tcp"),  # IPv6 only (ss prints * when one socket serves both)
        ("0.0.0.0", 22, "udp"),  # the same number, another protocol
        ("0.0.0.0", 2222, "tcp"),
    ],
)
def test_a_port_held_elsewhere_does_not_block_a_fixed_address(listener):
    assert reasons(gitea("10.0.0.40/24"), held(*listener[:1], *listener[1:])).fits


def test_a_listener_on_the_fixed_address_itself_blocks_it():
    assert not reasons(gitea("10.0.0.40/24"), held("10.0.0.40", 22)).fits


def test_udp_is_checked_like_tcp():
    w = CATALOG["gitea"].instantiate("git", "Gitea", {}, {})
    w.services[0].ports[0].protocol = "udp"
    port = w.services[0].ports[0].container
    assert not reasons(w, held("0.0.0.0", port, "udp", "avahi-daemon")).fits


def test_what_is_already_known_is_not_said_twice(monkeypatch):
    """Port 22 of a managed host is known to be SSH; the real listener must not repeat it.
    (Said only when there is no free port left to publish it on instead.)"""
    monkeypatch.setattr("opstend.workloads.plan.MOVED_PORTS", range(0))
    c = reasons(gitea(), held("0.0.0.0", 22))
    assert c.reasons == ["port 22 is used by SSH"]


def preview(w, listening):
    return manager.preview(w, CATALOG["gitea"], [host()], [], listening)


def test_the_deployment_is_refused_and_says_what_holds_the_port_and_what_to_do():
    w = gitea("10.0.0.40/24")
    result = preview(w, held())
    assert result["host"] is None
    text = str(result["problems"][0])
    assert "port 22" in text and "sshd" in text and "solo" in text
    assert "which needs 1.0 CPU and 512 MB memory" in text
    assert "another port" in text and "one address only" in text, "what to do with the holder"
    # The same application on a host where nothing holds it is fine.
    assert preview(w, {"linux:solo": []})["host"] == "linux:solo"
    assert preview(w, {})["host"] == "linux:solo", "a host that could not be asked is not refused"


def test_a_chosen_host_is_refused_the_same_way():
    w = gitea("10.0.0.40/24")
    w.host_id = "linux:solo"
    result = preview(w, held())
    text = str(result["problems"][0])
    assert result["host"] is None and "sshd" in text and "Choose another host" in text
    assert "another port" in text and "one address only" in text


def test_a_program_that_holds_one_address_leaves_the_others_to_a_fixed_address():
    result = preview(gitea(), held("10.0.0.5", 3000, program="node"))
    text = str(result["problems"][0])
    assert "port 3000 is used by node" in text and "fixed address" in text
    assert "one address only" not in text
    w = gitea()
    w.host_id = "linux:solo"
    text = str(preview(w, held("10.0.0.5", 3000, program="node"))["problems"][0])
    assert "Choose another host" in text and "fixed address" in text


@pytest.mark.parametrize("lang", ["de", "es", "fr", "it"])
def test_the_refusal_is_translated(lang):
    """Every part of it: the sentence, what each host lacks, what the person can do."""
    token = i18n.current.set(lang)
    try:
        shown = str(preview(gitea("10.0.0.40/24"), held())["problems"][0])
        chosen = gitea("10.0.0.40/24")
        chosen.host_id = "linux:solo"
        said = str(preview(chosen, held())["problems"][0])
    finally:
        i18n.current.reset(token)
    for text in (shown, said):
        for kept in ("22", "sshd", "solo"):
            assert kept in text, (lang, text)
        assert "{" not in text
        for english in ("No host", "listens on", "another port", "is used by", "cannot take"):
            assert english not in text, (lang, english, text)


# --- when the deployment starts -------------------------------------------------------------
class Started(Exception):
    """The deployment got as far as starting a container."""


def starting(argv) -> bool:
    """Podman starts a container: `podman run --detach`, or `podman start` after
    `podman create` (a service with volumes, see `plan._data_follows`)."""
    return (argv[:2] == ["podman", "run"] and "--detach" in argv) or argv[:2] == [
        "podman",
        "start",
    ]


class Machine:
    """A host for a deployment: what `ss` says, and what Podman does when it starts."""

    def __init__(
        self, listening=SS, bind_failure="", fail_on=("podman", "run"), stop_at_start=False
    ):
        self.listening, self.bind_failure, self.fail_on = listening, bind_failure, fail_on
        self.stop_at_start = stop_at_start
        self.calls: list[list[str]] = []
        self.inputs: list[tuple[list[str], bytes]] = []

    async def run(self, argv, **kw):
        from opstend.adapters.runner import Result

        self.calls.append(list(argv))
        if kw.get("input_data") is not None:
            self.inputs.append((list(argv), kw["input_data"]))
        if argv[:2] == ["ss", "-Htulnp"]:
            return Result(argv, 0, self.listening, "")
        # A container binds its ports when it starts: `podman run`, or `podman start` after
        # `podman create` (a service with volumes, see `plan._data_follows`).
        starts = tuple(argv[:2]) in (("podman", "run"), ("podman", "start"))
        if self.stop_at_start and starts:
            raise Started()
        fails = starts if self.fail_on == ("podman", "run") else tuple(argv[:2]) == self.fail_on
        if self.bind_failure and fails and "server" in " ".join(argv):
            return Result(argv, 126, "", self.bind_failure)
        return Result(argv, 0, "", "")


def backend_with(machine, workload, others=(), moving=False):
    from opstend import actions
    from opstend.core.store import Store

    store = Store(":memory:")
    for h in ("solo", "other"):
        doc = host().model_dump(mode="json")
        store.put("host", f"linux:{h}", {**doc, "id": f"linux:{h}", "name": h})
        store.put("node", f"node-{h}", {"id": f"node-{h}", "host_id": f"linux:{h}"})
    store.put("workload", workload.id, workload.model_dump(mode="json"))
    for o in others:
        store.put("workload", o.id, o.model_dump(mode="json"))
    shown = type("Linux", (), {"runner": machine})
    backend = actions.LiveBackend(store, {}, {}, {"linux:solo": shown(), "linux:other": shown()})

    async def write(command):
        store.apply(command)

    backend.write = write
    return backend, store


def fresh_gitea():
    w = gitea("10.0.0.40/24")
    w.host_id = "linux:solo"
    return w


async def test_a_fresh_install_is_checked_again_when_it_starts():
    machine = Machine()
    backend, store = backend_with(machine, fresh_gitea())
    params = {"workload": "git", "host": "linux:solo", "fresh": True}
    with pytest.raises(RuntimeError) as refused:
        await backend.call("workload.deploy", params)
    text = str(refused.value.args[0])
    assert "port 22 is used by sshd" in text and "solo" in text
    assert "another port or one address only" in text and "Choose another host" in text
    assert [c for c in machine.calls if c[0] == "podman"] == [], "nothing was started"
    doc = store.get("workload", "git")
    assert doc["state"] == "failed" and "sshd" in doc["message"]


async def test_the_refusal_when_it_starts_is_the_same_in_every_language():
    backend, store = backend_with(Machine(), fresh_gitea())
    with pytest.raises(RuntimeError) as refused:
        await backend.call(
            "workload.deploy", {"workload": "git", "host": "linux:solo", "fresh": True}
        )
    shown = followed(store.get("workload", "git"))
    for lang in ("de", "es", "fr", "it"):
        said = i18n.localize(shown, lang)["message"]
        assert "sshd" in said and "22" in said, (lang, said)
        for english in ("is used by", "listens on", "cannot take"):
            assert english not in said, (lang, said)
    assert refused.value


async def test_a_copy_next_to_the_original_is_not_refused_for_its_ports():
    """Promote and sandbox copies deploy while the original still holds the port."""
    machine = Machine(stop_at_start=True)
    backend, _ = backend_with(machine, fresh_gitea())
    with pytest.raises(Started):
        await backend.call("workload.deploy", {"workload": "git", "host": "linux:solo"})
    assert not [c for c in machine.calls if c[:2] == ["ss", "-Htulnp"]]


async def test_a_host_that_cannot_be_asked_does_not_stop_a_fresh_install():
    machine = Machine(listening="", stop_at_start=True)
    machine.run_ss = machine.run

    async def silent(argv, **kw):
        from opstend.adapters.runner import Result

        if argv[:1] == ["ss"]:
            return Result(argv, 1, "", "ss: not found")
        return await machine.run_ss(argv, **kw)

    machine.run = silent
    backend, _ = backend_with(machine, fresh_gitea())
    with pytest.raises(Started):
        await backend.call(
            "workload.deploy", {"workload": "git", "host": "linux:solo", "fresh": True}
        )


async def test_a_move_is_refused_before_anything_is_copied():
    w = fresh_gitea()
    w.host_id, w.state = "linux:other", "running"
    machine = Machine()
    backend, store = backend_with(machine, w)
    with pytest.raises(RuntimeError) as refused:
        await backend.call(
            "workload.move", {"workload": "git", "host": "linux:solo", "address": "10.0.0.40/24"}
        )
    text = str(refused.value.args[0])
    assert "port 22 is used by sshd" in text and "solo" in text
    assert [c for c in machine.calls if c[0] == "podman"] == []
    assert store.get("workload", "git")["state"] == "running", "it stays where it was"


BIND = (
    "Error: cannot listen on the TCP port: listen tcp4 10.0.0.40:3000: bind: address already in use"
)


async def test_a_port_taken_in_the_last_moment_is_told_in_plain_words():
    """Between the check and `podman run` another program took the port."""
    machine = Machine(
        listening='tcp LISTEN 0 511 0.0.0.0:3000 0.0.0.0:* users:(("nginx",pid=7,fd=6))\n',
        bind_failure=BIND,
    )
    from opstend.workloads import manager
    from opstend.workloads.plan import podman_plan

    w = gitea("10.0.0.40/24")
    with pytest.raises(RuntimeError) as failed:
        await manager.execute(podman_plan(w, "10.0.0.40", []), machine, None)
    text = str(failed.value.args[0])
    assert "cannot listen" not in text and "bind:" not in text, "no podman line"
    assert "port 3000" in text and "10.0.0.40" in text and "nginx" in text
    assert "Choose another host" in text and "another port or one address only" in text
    assert "Start server" in text, "which step"


async def test_a_bind_failure_without_a_known_holder_still_says_what_to_do():
    from opstend.workloads import manager
    from opstend.workloads.plan import podman_plan

    machine = Machine(listening="", bind_failure=BIND)
    with pytest.raises(RuntimeError) as failed:
        await manager.execute(podman_plan(gitea("10.0.0.40/24"), "10.0.0.40", []), machine, None)
    text = str(failed.value.args[0])
    assert "port 3000" in text and "another program" in text and "Choose another host" in text
    assert "bind:" not in text


async def test_other_failures_of_a_step_keep_their_own_words():
    from opstend.workloads import manager
    from opstend.workloads.plan import podman_plan

    machine = Machine(listening="", bind_failure="Error: no space left on device")
    with pytest.raises(RuntimeError) as failed:
        await manager.execute(podman_plan(gitea("10.0.0.40/24"), "10.0.0.40", []), machine, None)
    assert "no space left on device" in str(failed.value.args[0])


@pytest.mark.parametrize("lang", ["de", "es", "fr", "it"])
async def test_the_bind_failure_is_translated(lang):
    from opstend.workloads import manager
    from opstend.workloads.plan import podman_plan

    machine = Machine(
        listening='tcp LISTEN 0 511 0.0.0.0:3000 0.0.0.0:* users:(("nginx",pid=7,fd=6))\n',
        bind_failure=BIND,
    )
    token = i18n.current.set(lang)
    try:
        with pytest.raises(RuntimeError) as failed:
            await manager.execute(
                podman_plan(gitea("10.0.0.40/24"), "10.0.0.40", []), machine, None
            )
    finally:
        i18n.current.reset(token)
    text = str(failed.value.args[0])
    for kept in ("3000", "nginx", "10.0.0.40"):
        assert kept in text, (lang, text)
    for english in ("Choose", "another port", "already used", "Start ", "cannot", "bind"):
        assert english not in text, (lang, english, text)


@pytest.mark.parametrize("published, exit_code", [(True, 132), (True, 0), (False, 132)])
async def test_deploy_checks_generated_ingress_before_marking_the_application_up(
    monkeypatch, published, exit_code
):
    from opstend.adapters.runner import Result
    from opstend.deploy.spec import Exposure
    from opstend.workloads.models import Egress

    w = fresh_gitea()
    w.network.egress = Egress.NONE
    for service in w.services:
        for port in service.ports:
            port.exposure = Exposure.LAN if published else Exposure.INTERNAL
    machine = Machine()
    original = machine.run

    async def run(argv, **kwargs):
        if argv[-1] == "ingress-probe":
            machine.calls.append(argv)
            if exit_code:
                told = i18n.tr(
                    "Forwarder {name} stopped (exit code {code})",
                    name="git-in-3000",
                    code=exit_code,
                )
                return Result(argv, 1, json.dumps(i18n.with_text({}, "problem", told)), "")
        elif argv[1:3] == ["run", "--rm"]:
            # The main application stays healthy while its generated forwarder fails.
            return Result(argv, 0, "OK\n200", "")
        return await original(argv, **kwargs)

    async def no_wait(_seconds):
        pass

    machine.run = run
    monkeypatch.setattr(manager.asyncio, "sleep", no_wait)
    backend, store = backend_with(machine, w)
    params = {"workload": w.id, "host": w.host_id}
    if published and exit_code:
        with pytest.raises(RuntimeError, match=r"git-in-3000 stopped.*132"):
            await backend.call("workload.deploy", params)
        saved = store.get("workload", w.id)
        assert saved["state"] == "failed" and "git-in-3000" in saved["message"]
        assert saved["tests"] and all(t["ok"] for t in saved["tests"])
        german = i18n.localize(saved, "de")["message"]
        assert "fehlgeschlagen" in german and "wurde beendet" in german
    else:
        await backend.call("workload.deploy", params)
        assert store.get("workload", w.id)["state"] == "running"
    assert bool([args for args in machine.calls if args[-1] == "ingress-probe"]) == published


async def test_a_start_that_fails_because_the_service_died_says_why_and_keeps_its_log():
    """Live test: on Debian 13 with a 7.0 kernel the service died at start, and the job
    only said "Forwarder ... cannot reach its service"."""
    from opstend.adapters.runner import Result
    from opstend.core.jobs import StepFailed

    class Dies(Machine):
        async def run(self, argv, **kw):
            if argv[:2] == ["podman", "inspect"] and argv[-1].endswith("-server"):
                return Result(argv, 0, "exited|1|2|false\n", "")
            if argv[:2] == ["podman", "logs"] and argv[-1].endswith("-server"):
                return Result(argv, 0, "boot\nPermissionError: [Errno 13] Permission denied\n", "")
            if starting(argv) and any(a.endswith("-server") for a in argv):
                return Result(argv, 125, "", "the container exited")
            return await super().run(argv, **kw)

    backend, store = backend_with(Dies(listening=""), fresh_gitea())
    backend.vault = type("Vault", (), {"reveal": staticmethod(lambda sid: "s3cret-value")})()
    with pytest.raises(StepFailed) as failed:
        await backend.call("workload.deploy", {"workload": "git", "host": "linux:solo"})
    said = str(failed.value)
    assert "Log of server: PermissionError: [Errno 13] Permission denied" in said
    [server] = failed.value.output["trial"]["containers"]
    assert server["service"] == "server" and server["exit"] == 1 and server["restarts"] == 2
    assert "PermissionError" in server["log"]
    assert "PermissionError" in store.get("workload", "git")["message"]


# --- beside the public entry ------------------------------------------------------------------
# The entry holds 80 and 443 on every address of its host. An application whose own port is
# 80 or 443 gets another host port there; inside, it keeps its own.

ENTRY_SS = SS + (
    "tcp   LISTEN 0      4096       0.0.0.0:80          0.0.0.0:*    "
    'users:(("rootlessport",pid=990,fd=10))\n'
    "tcp   LISTEN 0      4096       0.0.0.0:443         0.0.0.0:*    "
    'users:(("rootlessport",pid=990,fd=11))\n'
)


def the_entry(host_id="linux:solo"):
    from opstend.workloads.models import WorkloadState

    w = CATALOG["caddy"].instantiate("entry", "Public entry", {}, {})
    w.host_id, w.state = host_id, WorkloadState.RUNNING
    return w


def web_app(workload_id="media", exposure="lan", host_id=None, state="running"):
    """whoami: one service, `web`, on port 80."""
    w = CATALOG["whoami"].instantiate(workload_id, workload_id.title(), {}, {})
    w.services[0].ports[0].exposure = exposure
    w.host_id, w.state = host_id, state
    return w


def test_an_app_with_port_80_on_the_entry_host_gets_another_host_port():
    from opstend.workloads.plan import MOVED_PORTS, host_ports_on, podman_plan, port_clashes

    solo, entry = host(), the_entry()
    first = web_app("media", host_id="linux:solo")
    ports = host_ports_on(first, solo, [entry])
    assert ports == {"80/tcp": MOVED_PORTS[0]} and MOVED_PORTS[0] not in (80, 443)
    first.host_ports = ports
    assert port_clashes(first, solo, [entry]) == [], "the entry no longer stands in its way"
    publish = [a for c in podman_plan(first, "10.0.0.5", []) for a in c.argv if "10.0.0.5:" in a]
    assert publish == [f"10.0.0.5:{MOVED_PORTS[0]}:80/tcp"], "inside, it keeps port 80"
    # A second one gets the next port, also when another program holds the next one.
    second = web_app("blog", host_id="linux:solo")
    holder = [Listener("0.0.0.0", MOVED_PORTS[1], "tcp", "node")]
    second.host_ports = host_ports_on(second, solo, [entry, first], holder)
    assert second.host_ports == {"80/tcp": MOVED_PORTS[2]}
    # Worked out again (a redeploy, a restart of OpsTend): each keeps its own, even while
    # its own container holds it.
    running = [Listener("10.0.0.5", MOVED_PORTS[0], "tcp", "rootlessport")]
    assert host_ports_on(first, solo, [entry, second], running) == first.host_ports
    assert host_ports_on(second, solo, [entry, first]) == second.host_ports
    # A host without an entry: its own port, as before.
    assert host_ports_on(first, solo, []) == {}
    assert host_ports_on(entry, solo, [first]) == {}, "the entry keeps 80 and 443"


async def test_its_publication_targets_the_chosen_host_port():
    from opstend.entry import service
    from opstend.entry.hostside import Guard, Reach
    from opstend.workloads.plan import MOVED_PORTS
    from test_entry_service import EDGE, HOME, World, app, entry, routes

    w = web_app("media", exposure="public", host_id="linux:solo")
    w.host_ports = {"80/tcp": MOVED_PORTS[0]}
    assert service.target_of(w, host(), 80) == f"10.0.0.5:{MOVED_PORTS[0]}"
    assert w.host_port(80) == MOVED_PORTS[0] and w.host_port(8080) == 8080
    # Two entries: the one beside the application talks to port 80 over their own
    # network; the other one reaches it at the host port, and only that port is opened.
    media = {**app("media", HOME), "host_ports": {"80/tcp": MOVED_PORTS[0]}}
    world = World(entry(), entry("entry-2", HOME), media)
    await world.publish()
    assert world.stored()["target"] == f"192.168.1.21:{MOVED_PORTS[0]}"
    want = world.desired()
    assert routes(want.configs["entry"]) == {"media.example.org": f"192.168.1.21:{MOVED_PORTS[0]}"}
    assert routes(want.configs["entry-2"]) == {"media.example.org": "media-web:80"}
    assert want.rules[EDGE].reach == [
        Reach(network="opstend-wl-entry", address="192.168.1.21", port=MOVED_PORTS[0])
    ]
    assert want.rules[HOME].guards == [
        Guard(address="192.168.1.21", port=MOVED_PORTS[0], sources=("192.168.1.20",))
    ]


async def test_install_on_the_entry_host_is_not_refused_for_port_80():
    from opstend.workloads.plan import MOVED_PORTS

    w = web_app("media", host_id="linux:solo", state="draft")
    entry = the_entry()
    # The preview a person approves: the entry's host fits, port 80 inside, another outside.
    shown = manager.preview(
        w, CATALOG["whoami"], [host()], [entry], {"linux:solo": parse_listeners(ENTRY_SS)}
    )
    assert shown["problems"] == [] and shown["host"] == "linux:solo"
    assert shown["workload"]["host_ports"] == {"80/tcp": MOVED_PORTS[0]}

    # The deployment: not refused, and the port it publishes is kept with the application.
    class Answers(Machine):
        async def run(self, argv, **kw):
            from opstend.adapters.runner import Result

            if argv[1:3] == ["run", "--rm"]:  # its own check, from inside its network
                return Result(argv, 0, "Hostname: media-web\n200", "")
            return await super().run(argv, **kw)

    machine = Answers(listening=ENTRY_SS)
    backend, store = backend_with(machine, w, [entry])
    await backend.call(
        "workload.deploy", {"workload": "media", "host": "linux:solo", "fresh": True}
    )
    assert store.get("workload", "media")["host_ports"] == {"80/tcp": MOVED_PORTS[0]}
    published = [c for c in machine.calls if c[:2] == ["podman", "run"] and "--publish" in c]
    assert [c[c.index("--publish") + 1] for c in published] == [f"10.0.0.5:{MOVED_PORTS[0]}:80/tcp"]
    # Its forwarder is checked where it really is published.
    [probe] = [kw for c, kw in machine.inputs if c[-1] == "ingress-probe"]
    assert json.loads(probe)["outside"] == MOVED_PORTS[0]


async def test_a_service_that_may_not_open_sockets_is_stopped_and_named_once():
    """Live test on Ubuntu 24.04 (#312): AppArmor refused whoami's socket, the job said only
    that, and its forwarder restarted thousands of times afterwards."""
    from opstend.adapters.runner import Result
    from opstend.core.jobs import StepFailed

    class Refuses(Machine):
        async def run(self, argv, **kw):
            if argv[:2] == ["podman", "inspect"] and argv[-1].endswith("-server"):
                return Result(argv, 0, "exited|1|1|false\n", "")
            if argv[:2] == ["podman", "logs"] and argv[-1].endswith("-server"):
                log = "Starting up on port 3000\nlisten tcp :3000: socket: permission denied\n"
                return Result(argv, 0, log, "")
            if starting(argv) and any(a.endswith("-server") for a in argv):
                return Result(argv, 125, "", "the container exited")
            return await super().run(argv, **kw)

    machine = Refuses(listening="")
    backend, store = backend_with(machine, fresh_gitea())
    backend.vault = type("Vault", (), {"reveal": staticmethod(lambda sid: "s3cret-value")})()
    with pytest.raises(StepFailed) as failed:
        await backend.call("workload.deploy", {"workload": "git", "host": "linux:solo"})
    said = str(failed.value)
    assert "server may not open network sockets" in said and "AppArmor" in said
    assert failed.value.output["trial"]["cause"]["kind"] == "sockets_refused"
    # Its containers are stopped and lose `always`, so that nothing restarts in a loop.
    stops = [c for c in machine.calls if c[:2] == ["podman", "stop"]]
    assert any("git-server" in c for c in stops)
    assert any(c[:3] == ["podman", "update", "--restart=no"] for c in machine.calls)
    doc = store.get("workload", "git")
    assert doc["state"] == "failed" and "may not open network sockets" in doc["message"]


async def test_a_service_that_crashed_for_another_reason_is_left_to_its_restarts():
    from opstend.adapters.runner import Result
    from opstend.core.jobs import StepFailed

    class Crashes(Machine):
        async def run(self, argv, **kw):
            if argv[:2] == ["podman", "inspect"] and argv[-1].endswith("-server"):
                return Result(argv, 0, "exited|1|1|false\n", "")
            if argv[:2] == ["podman", "logs"] and argv[-1].endswith("-server"):
                return Result(argv, 0, "fatal: database not ready\n", "")
            if starting(argv) and any(a.endswith("-server") for a in argv):
                return Result(argv, 125, "", "the container exited")
            return await super().run(argv, **kw)

    machine = Crashes(listening="")
    backend, _ = backend_with(machine, fresh_gitea())
    backend.vault = type("Vault", (), {"reveal": staticmethod(lambda sid: "s3cret-value")})()
    with pytest.raises(StepFailed):
        await backend.call("workload.deploy", {"workload": "git", "host": "linux:solo"})
    assert not [c for c in machine.calls if c[:2] == ["podman", "stop"]]


async def test_checks_that_fail_after_an_install_name_the_container_that_ended():
    """#1048: the job said only what the probe saw, not that the service had ended."""
    from opstend.adapters.runner import Result
    from opstend.core.jobs import StepFailed

    class Ends(Machine):
        async def run(self, argv, **kw):
            if argv[:2] == ["podman", "inspect"] and argv[-1].endswith("-server"):
                return Result(argv, 0, "exited|3|0|false\n", "")
            if argv[:2] == ["podman", "logs"] and argv[-1].endswith("-server"):
                return Result(argv, 0, "fatal: cannot read /data\n", "")
            if argv[1:3] == ["run", "--rm"]:
                return Result(argv, 0, "Could not resolve host: server\n000", "")
            return await super().run(argv, **kw)

    machine = Ends(listening="")
    backend, _ = backend_with(machine, fresh_gitea())
    backend.vault = type("Vault", (), {"reveal": staticmethod(lambda sid: "s3cret-value")})()
    with pytest.raises(StepFailed) as failed:
        await backend.call("workload.deploy", {"workload": "git", "host": "linux:solo"})
    said = str(failed.value)
    assert "server (exit code 3)" in said and "cannot read /data" in said
    assert failed.value.output["trial"]["containers"][0]["exit"] == 3


def test_a_new_installation_tells_gitea_where_to_clone_from():
    """#1143: it showed "localhost:22", which answers for nobody."""
    w = gitea()
    shown = preview(w, held())["workload"]
    assert shown["settings"]["ssh_domain"] == host().address
    assert shown["settings"]["ssh_port"] == "20000"
    env = {e["name"]: e["value"] for e in shown["services"][0]["env"]}
    assert env["GITEA__server__SSH_DOMAIN"] == host().address
    assert env["GITEA__server__SSH_PORT"] == "20000"


def test_the_clone_address_follows_a_move_only_while_opstend_wrote_it():
    from opstend.workloads import clone_address

    w = gitea()
    w.host_ports = {"22/tcp": 20000}
    assert clone_address.follow(w, "10.0.0.5", fresh=True) == {}
    before = clone_address.told(w, "10.0.0.5")
    there = w.model_copy(deep=True, update={"host_ports": {"22/tcp": 20007}})
    changed = clone_address.follow(there, "10.0.0.9", before)
    assert changed == {"ssh_domain": ("10.0.0.5", "10.0.0.9"), "ssh_port": ("20000", "20007")}
    own = w.model_copy(deep=True)
    own.settings["ssh_domain"] = "git.example.org"
    changed = clone_address.follow(own, "10.0.0.9", before)
    assert own.settings["ssh_domain"] == "git.example.org" and "ssh_domain" not in changed


def test_an_installation_from_before_is_left_to_its_own_configuration():
    from opstend.workloads import clone_address

    w = gitea()
    w.host_ports = {"22/tcp": 20000}
    assert clone_address.follow(w, "10.0.0.5", clone_address.told(w, "10.0.0.9")) == {}
    assert "ssh_domain" not in w.settings
    assert not {e.name for e in w.services[0].env} & {
        "GITEA__server__SSH_DOMAIN",
        "GITEA__server__SSH_PORT",
    }


def test_a_proxmox_container_is_not_said_to_publish_on_another_port():
    """It publishes on its own address; only Podman publishes on the host's."""
    from opstend.workloads.plan import host_ports_on

    w = gitea()
    w.runtime = "proxmox-lxc"
    assert host_ports_on(w, host(), []) == {}


def test_gitea_serves_ssh_itself():
    """The image's sshd needs chroot, which an application of OpsTend does not have."""
    env = {e.name: e.value for e in gitea().services[0].env}
    assert env["GITEA__server__START_SSH_SERVER"] == "true"
    assert env["GITEA__server__SSH_LISTEN_PORT"] == "22" != env["SSH_LISTEN_PORT"]


def test_the_job_names_a_port_published_under_another_number():
    from opstend import actions

    w = gitea()
    w.host_ports = {"22/tcp": 20000}
    _, store = backend_with(Machine(), w)
    said = actions._and_passed_on(store, {"workload": w.id}, "Deploy")
    assert "Port 22 is published on port 20000." in said


class BeforeSetup(Machine):
    """Gitea before and after its first setup: it starts its SSH server only afterwards."""

    def __init__(self, *, installed=False, ssh=False):
        super().__init__(listening="")
        self.installed, self.ssh = installed, ssh

    async def run(self, argv, **kw):
        from opstend.adapters.runner import Result

        if argv[-1] == "ingress-probe":
            self.calls.append(list(argv))
            wanted = json.loads(kw["input_data"])
            self.inputs.append((list(argv), kw["input_data"]))
            if wanted["port"] == 22 and not self.ssh and wanted["backend_ready"]:
                told = i18n.tr("Forwarder {name} stopped (exit code {code})", name="x", code=1)
                return Result(argv, 1, json.dumps(i18n.with_text({}, "problem", told)), "")
            return Result(argv, 0, "", "")
        if argv[1:3] == ["run", "--rm"]:
            if argv[-1].endswith("/api/v1/version"):
                return Result(argv, 0, "\n200" if self.installed else "\n404", "")
            if "telnet://server:22" in argv:
                return Result(argv, 0 if self.ssh else 7, "", "")
            return Result(argv, 0, "OK\n200", "")
        return await super().run(argv, **kw)


async def deployed(monkeypatch, machine):
    async def no_wait(_seconds):
        pass

    monkeypatch.setattr(manager.asyncio, "sleep", no_wait)
    backend, store = backend_with(machine, fresh_gitea())
    params = {"workload": "git", "host": "linux:solo", "fresh": True}
    result = await backend.call("workload.deploy", params)
    return result, store.get("workload", "git")


async def test_ssh_is_not_asked_to_answer_before_gitea_is_set_up(monkeypatch):
    _, saved = await deployed(monkeypatch, BeforeSetup())
    assert saved["state"] == "running" and saved["setup_open"] is True
    assert "Finish the setup" in saved["message"]
    assert i18n.localize(saved, "de")["message"] != saved["message"]


async def test_a_gitea_that_is_set_up_must_answer_on_ssh(monkeypatch):
    with pytest.raises(RuntimeError, match="server"):
        await deployed(monkeypatch, BeforeSetup(installed=True))


async def test_ssh_is_checked_once_the_setup_is_finished(monkeypatch):
    from opstend.workloads import first_setup
    from opstend.workloads.models import Workload

    _, saved = await deployed(monkeypatch, BeforeSetup())
    w = Workload.model_validate(saved)
    assert await first_setup.look(w, saved, BeforeSetup()) is None  # still open
    broken = await first_setup.look(w, saved, BeforeSetup(installed=True))
    assert broken["setup_open"] is True and "does not answer" in broken["message"]
    fine = await first_setup.look(w, broken, BeforeSetup(installed=True, ssh=True))
    assert "setup_open" not in fine and not fine.get("message")


class LeftRunning(Machine):
    """A first installation that failed left its containers running: Podman holds their
    ports, which `ss` shows as `conmon`."""

    def __init__(self, containers):
        super().__init__(
            listening="".join(
                f"tcp LISTEN 0 4096 10.0.0.40:{port} 0.0.0.0:* "
                f'users:(("conmon",pid=900,fd={port % 90}))\n'
                for port in (22, 3000)
            )
        )
        self.containers = containers

    async def run(self, argv, **kw):
        from opstend.adapters.runner import Result

        if argv[:2] == ["podman", "ps"]:
            self.calls.append(list(argv))
            owner = argv[argv.index("--filter") + 1].removeprefix("label=opstend.workload=")
            found = [{"Ports": ports} for of, ports in self.containers if of == owner]
            return Result(argv, 0, json.dumps(found), "")
        return await super().run(argv, **kw)


def publishing(*ports):
    return [
        {"host_ip": "10.0.0.40", "host_port": p, "container_port": p, "protocol": "tcp"}
        for p in ports
    ]


async def test_an_application_is_deployed_again_over_its_own_containers():
    """Else "deploy again" after a failed installation could never succeed."""
    machine = LeftRunning([("git", publishing(22)), ("git", publishing(3000))])
    machine.stop_at_start = True
    backend, _ = backend_with(machine, fresh_gitea())
    with pytest.raises(Started):
        await backend.call(
            "workload.deploy", {"workload": "git", "host": "linux:solo", "fresh": True}
        )


@pytest.mark.parametrize("other", ["web", "gi", "git2", "git-2"])
async def test_ports_another_applications_containers_hold_are_still_refused(other):
    machine = LeftRunning([(other, publishing(22, 3000))])
    backend, _ = backend_with(machine, fresh_gitea())
    with pytest.raises(RuntimeError, match="port 3000 is used by conmon"):
        await backend.call(
            "workload.deploy", {"workload": "git", "host": "linux:solo", "fresh": True}
        )


@pytest.mark.parametrize("protocol", ["tcp", "udp"])
async def test_every_port_of_a_range_is_the_containers_own(protocol):
    """`podman ps` names consecutive ports as one entry: the first and how many."""
    held = {"host_ip": "", "host_port": 5000, "range": 3, "protocol": protocol}
    listening = "".join(
        f'{protocol} LISTEN 0 4096 0.0.0.0:{port} 0.0.0.0:* users:(("conmon",pid=900,fd=4))\n'
        for port in range(5000, 5004)
    )
    machine = LeftRunning([("git", [held])])
    machine.listening = listening
    left = await manager.held_by_others(fresh_gitea(), host(), machine, [])
    assert [x.port for x in left] == [5003]


async def test_the_wait_for_the_setup_survives_a_rewrite_of_the_record(monkeypatch):
    """Changes elsewhere write the application back from its model."""
    from opstend.workloads.models import Workload

    _, saved = await deployed(monkeypatch, BeforeSetup())
    assert Workload.model_validate(saved).model_dump(mode="json")["setup_open"] is True
    assert "setup_open" not in fresh_gitea().model_dump(mode="json")


async def test_the_note_is_taken_away_even_when_an_older_node_dropped_the_flag(monkeypatch):
    """An older node writes the application back without the field it does not know; the
    note stays in its message and is still looked after."""
    from opstend.workloads import first_setup
    from opstend.workloads.models import Workload

    _, saved = await deployed(monkeypatch, BeforeSetup())
    del saved["setup_open"]
    w = Workload.model_validate(saved)
    assert first_setup.waits(saved)
    broken = await first_setup.look(w, saved, BeforeSetup(installed=True))
    del broken["setup_open"]
    fine = await first_setup.look(w, broken, BeforeSetup(installed=True, ssh=True))
    assert not fine.get("message") and not first_setup.waits(fine)


def test_the_adapter_update_of_an_older_gitea_reads_in_the_persons_language():
    """It says in the job what the new version brings."""
    from opstend.workloads import redefine

    new = CATALOG["gitea"]
    old = new.model_copy(deep=True, update={"version": "1.0.0"})
    old.settings = [s for s in old.settings if not s.name.startswith("ssh_")]
    old.services[0].env = []
    w = gitea()
    w.adapter_version = "1.0.0"
    w.definition = old.model_dump(mode="json")
    w.services = [s.model_copy(deep=True) for s in old.services]
    found = redefine.offer(w, new)
    english = [str(c) for c in found.changes]
    assert "Cloning over SSH works only from this version on." in english
    german = [i18n.render(c.meta(), "de") for c in found.changes]
    assert not [c for c in german if "Address for SSH" in c or "Port for SSH" in c], german
    assert len(german) == len(english) and not set(german) & set(english), german


def test_on_a_proxmox_container_the_update_says_that_the_ssh_key_changes():
    """There the image's sshd may have worked: clients would see a new key unannounced.
    Its keys belong to root, so Gitea's own server cannot take them over."""
    from opstend.workloads import redefine

    new = CATALOG["gitea"]
    old = new.model_copy(deep=True, update={"version": "1.0.0"})
    old.settings = [s for s in old.settings if not s.name.startswith("ssh_")]
    old.services[0].env = []
    w = gitea("10.0.0.40/24")
    w.runtime = "proxmox-lxc"
    w.adapter_version = "1.0.0"
    w.definition = old.model_dump(mode="json")
    w.services = [s.model_copy(deep=True) for s in old.services]
    found = redefine.offer(w, new)
    said = " ".join(str(c) for c in found.changes)
    assert "new SSH key" in said and "gitea.rsa.pub" in said, said
    assert "only from this version on" not in said
    assert found.asks, "a person reads it before clients are asked about the key"
    german = [i18n.render(c.meta(), "de") for c in found.changes]
    assert not set(german) & {str(c) for c in found.changes}, german


def test_an_installation_from_before_is_offered_its_clone_address():
    """#1155: it shows what its own configuration says, often "localhost"."""
    from opstend.workloads import clone_address

    w = gitea()
    w.host_ports = {"22/tcp": 20000}
    w.state = "running"
    assert clone_address.offer(w, "10.0.0.5") == {"ssh_domain": "10.0.0.5", "ssh_port": "20000"}
    w.settings["ssh_domain"] = "git.example.org"
    assert clone_address.offer(w, "10.0.0.5") is None
    del w.settings["ssh_domain"]
    w.settings["ssh_port"] = "2222"  # typed: nothing is offered beside it
    assert clone_address.offer(w, "10.0.0.5") is None
    del w.settings["ssh_port"]
    w.state = "stopped"
    assert clone_address.offer(w, "10.0.0.5") is None


def on(runtime, *, guest=None, ident="git"):
    w = gitea()
    w.id, w.runtime, w.guest, w.host_id = ident, runtime, guest, "linux:solo"
    return w


MACHINE = {"kind": "proxmox-vm", "host": "linux:git", "address": "10.0.0.9"}


@pytest.mark.parametrize(
    "runtime, guest, refused",
    [
        pytest.param("proxmox-vm", None, False, id="a new Proxmox VM has ports of its own"),
        pytest.param("libvirt-vm", None, True, id="behind its server it is reached there"),
        pytest.param("proxmox-vm", MACHINE, True, id="with a machine made: as before"),
        pytest.param("", None, True, id="Podman on the server"),
        pytest.param("something-new", None, True, id="an unknown runtime: as before"),
    ],
)
def test_a_port_of_the_server_counts_only_where_the_application_would_hold_it(
    runtime, guest, refused
):
    listening = parse_listeners(SS)  # node holds 3000 on every address
    found = port_conflicts(on(runtime, guest=guest), host(), [], listening)
    assert bool(found) is refused, found


@pytest.mark.parametrize(
    "guest, refused",
    [
        pytest.param(None, False, id="its machine is not made"),
        pytest.param(MACHINE, True, id="made"),
    ],
)
def test_an_application_waiting_for_its_machine_holds_no_port_of_the_server(guest, refused):
    vm = on("proxmox-vm", guest=guest, ident="vm")
    vm.state = "deploying"
    assert bool(port_conflicts(on(""), host(), [vm], [])) is refused


def test_a_port_the_server_passes_on_is_taken_by_what_listens_there():
    passed = [Listener("10.0.0.5", 3000, "tcp", "conmon")]
    assert port_conflicts(on(""), host(), [], passed)


def test_a_new_virtual_machine_keeps_its_port_beside_the_public_entry():
    entry = on("", ident="entry")
    entry.listen_all = True
    entry.state = "running"
    for service in entry.services:
        for port in service.ports:
            port.container = 3000
    assert host_ports_on(on("proxmox-vm"), host(), [entry]) == {}
    assert host_ports_on(on(""), host(), [entry])
