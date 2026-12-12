"""Ports another program already holds on a host: found before a deployment is offered."""

import json

import httpx
import pytest

from opstend import i18n
from opstend.core.models import Host, Platform, Resources, Usage
from opstend.workloads import manager
from opstend.workloads.catalog import load_builtin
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
    assert not reasons(gitea(), held("10.0.0.5", 22)).fits
    assert not reasons(gitea(), held("10.0.0.5", 22, program="")).fits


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


def test_what_is_already_known_is_not_said_twice():
    """Port 22 of a managed host is known to be SSH; the real listener must not repeat it."""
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


class Machine:
    """A host for a deployment: what `ss` says, and what Podman does when it starts."""

    def __init__(
        self, listening=SS, bind_failure="", fail_on=("podman", "run"), stop_at_start=False
    ):
        self.listening, self.bind_failure, self.fail_on = listening, bind_failure, fail_on
        self.stop_at_start = stop_at_start
        self.calls: list[list[str]] = []

    async def run(self, argv, **kw):
        from opstend.adapters.runner import Result

        self.calls.append(list(argv))
        if argv[:2] == ["ss", "-Htulnp"]:
            return Result(argv, 0, self.listening, "")
        if self.stop_at_start and argv[:2] == ["podman", "run"]:
            raise Started()
        if self.bind_failure and tuple(argv[:2]) == self.fail_on and "server" in " ".join(argv):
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
            if (
                argv[:2] == ["podman", "run"]
                and "--detach" in argv
                and any(a.endswith("-server") for a in argv)
            ):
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
