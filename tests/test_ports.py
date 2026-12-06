"""Ports another program already holds on a host: found before a deployment is offered."""

import httpx
import pytest

from opstend import i18n
from opstend.core.models import Host, Platform, Resources, Usage
from opstend.workloads import manager
from opstend.workloads.catalog import load_builtin
from opstend.workloads.ports import Listener, parse_listeners, read_listeners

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
